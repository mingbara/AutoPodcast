"""Private service factory. Inject the database, object store and expiring grants."""

import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from autopodcast.episodes.publication_state import Manifest, digest
from autopodcast.episodes.sync import Upload, Withdrawal
from autopodcast.storage.json_input import parse_json
from autopodcast.storage.library import Objects, apply, receipt
from autopodcast.storage.reading import catalog, read, versions


@dataclass(frozen=True)
class Grant:
    owner: UUID
    role: Literal["publisher", "reader"]
    expires: int


def authenticate(request: Request, role: str) -> UUID:
    header = request.headers.get("authorization", "")
    if not re.fullmatch("Bearer [A-Za-z0-9_-]{43,128}", header):
        raise HTTPException(401)
    grant: Grant | None = request.app.state.grants.get(digest(header[7:].encode()))
    if not grant or grant.expires <= time.time() or grant.role != role:
        raise HTTPException(403)
    request.state.expires = grant.expires
    return grant.owner


def create_app(
    engine: Engine,
    objects: Objects,
    origin: str,
    grants: dict[str, Grant],
    reader: Path | None = None,
) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.grants = grants

    @app.exception_handler(HTTPException)
    async def denied(request: Request, exc: HTTPException) -> Response:
        return Response(status_code=exc.status_code, headers={"Cache-Control": "no-store"})

    @app.get("/v1/receipts/{operation}")
    def status(operation: str, request: Request) -> Response:
        owner = authenticate(request, "publisher")
        if not re.fullmatch("[0-9a-f]{32}", operation):
            raise HTTPException(404)
        with engine.connect() as conn:
            result = receipt(conn, owner, UUID(operation))
        if not result:
            raise HTTPException(404)
        return JSONResponse(result.model_dump(), headers={"Cache-Control": "no-store"})

    @app.post("/v1/publish")
    @app.post("/v1/withdraw")
    async def write(request: Request) -> Response:
        owner = authenticate(request, "publisher")
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 28 * 1024 * 1024:
                raise HTTPException(413)
            raw.extend(chunk)
        try:
            action: Upload | Withdrawal
            plan: Manifest | Withdrawal
            if request.url.path == "/v1/publish":
                action = parse_json(Upload, bytes(raw))
                plan = action.manifest
            else:
                action = parse_json(Withdrawal, bytes(raw))
                plan = action
            if plan.owner != owner.hex or plan.destination != origin:
                raise HTTPException(403)
            result = await run_in_threadpool(apply, engine, objects, action)
        except ValueError:
            raise HTTPException(409) from None
        except (OSError, SQLAlchemyError):
            raise HTTPException(503) from None
        return JSONResponse(result.model_dump(), headers={"Cache-Control": "no-store"})

    def result(request: Request, data: dict[str, object]) -> Response:
        remaining = int(request.state.expires - time.time())
        if remaining <= 0:
            raise HTTPException(403)
        return JSONResponse(
            {**data, "ttl": remaining}, headers={"Cache-Control": "private, no-store"}
        )

    @app.get("/v1/library")
    def listing(request: Request, q: str = "", after: str = "") -> Response:
        owner = authenticate(request, "reader")
        if len(q) > 120 or "\0" in q or (after and not re.fullmatch("[0-9a-f]{32}", after)):
            raise HTTPException(400)
        with engine.connect() as conn:
            return result(request, catalog(conn, owner, q.strip(), UUID(after) if after else None))

    @app.get("/v1/library/{episode}")
    def history(request: Request, episode: UUID, before: int = 0) -> Response:
        owner = authenticate(request, "reader")
        if not 0 <= before < 2**63:
            raise HTTPException(400)
        try:
            with engine.connect() as conn:
                return result(request, versions(conn, owner, episode, before))
        except LookupError:
            raise HTTPException(404) from None

    @app.get("/v1/library/{episode}/{publication}")
    def content(request: Request, episode: UUID, publication: UUID) -> Response:
        owner = authenticate(request, "reader")
        try:
            with engine.begin() as conn:
                return result(request, read(conn, objects, owner, episode, publication))
        except LookupError:
            raise HTTPException(404) from None
        except (ValueError, OSError):
            raise HTTPException(503) from None

    if reader is not None:

        @app.get("/{asset:path}")
        def assets(asset: str) -> Response:
            if asset not in ("", "assets/reader.js", "assets/reader.css"):
                raise HTTPException(404)
            return FileResponse(
                reader / (asset or "reader.html"),
                headers={
                    "Content-Security-Policy": (
                        "default-src 'self'; object-src 'none'; "
                        "base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
                    ),
                    "Referrer-Policy": "no-referrer",
                    "X-Content-Type-Options": "nosniff",
                    "Cache-Control": "no-store",
                },
            )

    return app
