"""One explicit HTTPS action. Never called on startup or library reads."""

import base64
import http.client
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from autopodcast.episodes.episode import EpisodeError
from autopodcast.episodes.publication_state import (
    Destination,
    Identifier,
    Journal,
    Manifest,
    canonical,
    checked_files,
    digest,
    find,
    locked,
    records,
    save,
)
from autopodcast.storage.json_input import parse_json
from autopodcast.summaries.summary import Contract, Hash


class Withdrawal(Contract):
    operation: Identifier
    owner: Identifier
    destination: Destination
    episode: Identifier
    previous: Identifier | None
    pending: Identifier


class Upload(Contract):
    manifest: Manifest
    files: dict[str, str]


class Receipt(Contract):
    operation: Identifier
    checksum: Hash
    state: Literal["published", "withdrawn"]


Transport = Callable[[str, str, bytes | None], bytes | None]


class Rejected(EpisodeError):
    """Non-transient HTTP rejection."""


def https(token: str) -> Transport:
    if not re.fullmatch(r"[a-zA-Z0-9_-]{43,128}", token):
        raise EpisodeError("Invalid publisher credential")

    def request(origin: str, path: str, body: bytes | None) -> bytes | None:
        client = http.client.HTTPSConnection(origin.removeprefix("https://"), timeout=30)
        try:
            client.request(
                "GET" if body is None else "POST",
                path,
                body=body,
                headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
            )
            response = client.getresponse()
            if body is None and response.status == 404:
                return None
            if 400 <= response.status < 500:
                raise Rejected("Rejected. Check access and reconcile before further uploads")
            if response.status != 200:
                raise EpisodeError(
                    "Private service rejected action. Check authorization and status"
                )
            reply = response.read(4097)
            if len(reply) > 4096:
                raise EpisodeError("Invalid service receipt")
            return reply
        except http.client.HTTPException:
            raise EpisodeError("Delivery uncertain. Check publication status") from None
        finally:
            client.close()

    return request


def sync(
    directory: Path, episode: str, destination: str, workspace: Path | None, request: Transport
) -> Journal:
    with locked(directory) as store:
        record = find(store, episode)
        plan = record.current
        if plan.destination != destination:
            raise EpisodeError("Destination differs from the reviewed plan")
        body: bytes | None = None
        consent = record.consent
        if record.state == "withdrawal" and record.withdrawal:
            action = Withdrawal(
                operation=record.withdrawal,
                owner=plan.owner,
                destination=destination,
                episode=episode,
                previous=record.acknowledged,
                pending=plan.publication,
            )
            body = canonical(action)
            expected = Receipt(operation=action.operation, checksum=digest(body), state="withdrawn")
            path = "/v1/withdraw"
        elif (
            record.state in ("approved", "unknown")
            and consent is not None
            and consent == digest(canonical(plan))
        ):
            if any(
                r.state == "withdrawal"
                or (record.state == "approved" and r.state in ("unknown", "reconcile"))
                for r in records(store)
            ):
                raise EpisodeError("Resolve withdrawals and unknown results first")
            expected = Receipt(operation=plan.publication, checksum=consent, state="published")
            path = "/v1/publish"
        else:
            raise EpisodeError("No authorized pending action")
        if expected.state == "published" and plan.expires <= time.time():
            if record.state == "unknown":
                record.state = "reconcile"
                record.consent = None
                save(store, record)
            raise EpisodeError("Expired. Withdraw uncertain delivery before replacing a plan")
        reply = None
        if record.attempts:
            reply = request(destination, "/v1/receipts/" + expected.operation, None)
        if reply is None:
            if record.attempts >= 4:
                raise EpisodeError("Retry limit reached. Reconcile with service")
            if body is None:
                if workspace is None:
                    raise EpisodeError("Supply the reviewed workspace")
                files = checked_files(record, workspace)
                body = canonical(
                    Upload(
                        manifest=plan,
                        files={
                            key: base64.b64encode(raw).decode("ascii") for key, raw in files.items()
                        },
                    )
                )
                record.state = "unknown"
            record.attempts += 1
            save(store, record)
            try:
                if expected.state == "published" and plan.expires <= time.time():
                    raise Rejected("Expired before submission")
                reply = request(destination, path, body)
            except Rejected:
                if expected.state == "published":
                    record.state = "cancelled" if record.attempts == 1 else "reconcile"
                    record.consent = None
                    save(store, record)
                raise
        if not reply or parse_json(Receipt, reply) != expected:
            raise EpisodeError("Unexpected service receipt")
        record.state = expected.state
        record.acknowledged = expected.operation
        record.consent = None
        save(store, record)
        return record
