"""Private service factory. Inject the database, object store and expiring grants."""

import re
import time
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from autopodcast.episodes.publication_state import Manifest, digest
from autopodcast.episodes.sync import Upload, Withdrawal
from autopodcast.storage.json_input import parse_json
from autopodcast.storage.library import Objects, apply, receipt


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
    return grant.owner


def create_app(engine: Engine, objects: Objects, origin: str, grants: dict[str, Grant]) -> FastAPI:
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

    return app
