"""atelier web's side of the API: searches and fetches for the run's agent, through the web
cache, counted per run.

Outside basic auth in Caddy: a track's token is the credential, and it works only while that
track runs.
"""

import hashlib
import hmac
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

import httpx
from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import approvals, webcache
from app.clients import keenable
from app.config import get_settings
from app.db import get_engine
from app.models import EventRow, RunRow, TrackRow

router = APIRouter(prefix="/api/runs", include_in_schema=False)


class SearchIn(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    as_of: datetime | None = None
    max_results: int = Field(8, ge=1, le=10)


class FetchIn(BaseModel):
    url: str = Field(min_length=8, max_length=2000)
    as_of: datetime | None = None


def _as_of(value: datetime | None) -> str | None:
    if value is None:
        return None
    value = value if value.tzinfo else value.replace(tzinfo=UTC)
    if value > datetime.now(UTC):
        raise HTTPException(422, "as_of is in the future")
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _log(run_id: str, seq: int, track: str | None, message: str, **fields) -> None:
    """The API's own record of a web call, in the run's event log as source "web"."""
    with Session(get_engine()) as s:
        payload = {"type": "web", "message": message, **fields}
        s.add(
            EventRow(
                run_id=run_id,
                source="web",
                seq=seq,
                track=track,
                ts=datetime.now(UTC),
                payload=payload,
            )
        )
        s.commit()


def _digest(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def check_token(s: Session, run_id: str, token: str) -> TrackRow:
    """The track whose token this is, while that track starts or runs and its run is in progress.
    The model gateway, atelier read, the web proxy and the GPU route all take this check."""
    run = s.get(RunRow, run_id)
    if token and run is not None and run.status in ("starting", "running"):
        for track in s.scalars(select(TrackRow).where(TrackRow.run_id == run_id)):
            if hmac.compare_digest(track.token.encode(), token.encode()) and track.status in (
                "starting",
                "running",
            ):
                return track
    raise HTTPException(401, "bad token, or its track is no longer running")


def _admit(run_id: str, authorization: str | None) -> tuple[int, str]:
    """Checks the token and counts the call against the run's limit on all calls, cached ones
    included. Returns this call's number, unique within the run, and the calling track."""
    token = (authorization or "").removeprefix("Bearer ").strip()
    with Session(get_engine()) as s:
        track = check_token(s, run_id, token).id
    limit = get_settings().run_web_calls + approvals.raised(run_id, "web_calls")
    counted = webcache.count_call(RunRow, run_id, "web_calls", limit)
    if counted is None:
        raise HTTPException(429, f"this run has made {limit} web calls")
    return counted, track


def _pay(run_id: str) -> Callable[[], bool]:
    limit = approvals.paid_limit(run_id)
    return lambda: webcache.count_call(RunRow, run_id, "paid_web_calls", limit) is not None


async def _ask(
    run_id: str, seq: int, track: str, what: str, lookup: Awaitable[webcache.Answer], **fields
) -> webcache.Answer:
    """Awaits a cache lookup. A refusal or a provider failure is logged and becomes the HTTP
    error the agent reads."""
    try:
        return await lookup
    except webcache.PaidLimitError as e:
        limit = approvals.paid_limit(run_id)
        message = (
            f"this run has made {limit} paid web calls; a search or page the cache "
            "already holds still answers"
        )
        _log(run_id, seq, track, f"{what} refused: {message}", **fields)
        raise HTTPException(429, message) from e
    except (keenable.KeenableError, httpx.HTTPError) as e:
        _log(run_id, seq, track, f"{what} failed: {e}", **fields)
        raise HTTPException(502, str(e)) from e


def _origin(found: webcache.Answer) -> dict:
    """The log fields that say where an answer came from. A cached answer carries the date the
    provider gave it."""
    return {"cached": found.cached, "captured_at": found.captured_at}


def _from_cache(found: webcache.Answer) -> str:
    if found.shared:
        return f", shared with a concurrent call made at {found.captured_at}"
    return f", from the cache of {found.captured_at}" if found.cached else ""


@router.post("/{run_id}/web/search")
async def web_search(run_id: str, body: SearchIn, authorization: str | None = Header(None)) -> dict:
    as_of = _as_of(body.as_of)
    seq, track = _admit(run_id, authorization)
    what = f"search {body.query!r} as of {as_of or 'now'}"
    lookup = webcache.search(body.query, body.max_results, as_of, pay=_pay(run_id))
    found = await _ask(run_id, seq, track, what, lookup, query=body.query)
    out = {"as_of": as_of, "results": found.reply}
    _log(
        run_id,
        seq,
        track,
        f"{what}: {len(found.reply)} results{_from_cache(found)}",
        query=body.query,
        as_of=as_of,
        urls=[r.get("url") for r in found.reply],
        sha256=_digest(out),
        **_origin(found),
    )
    return out


@router.post("/{run_id}/web/fetch")
async def web_fetch(run_id: str, body: FetchIn, authorization: str | None = Header(None)) -> dict:
    as_of = _as_of(body.as_of)
    seq, track = _admit(run_id, authorization)
    what = f"fetch {body.url} as of {as_of or 'now'}"
    lookup = webcache.fetch_page(body.url, as_of, pay=_pay(run_id))
    found = await _ask(run_id, seq, track, what, lookup, url=body.url)
    page = found.reply
    _log(
        run_id,
        seq,
        track,
        f"{what}: {page['status']}, {len(page['content'])} chars{_from_cache(found)}",
        url=body.url,
        as_of=as_of,
        acquired_at=page.get("acquired_at"),
        sha256=hashlib.sha256(page["content"].encode()).hexdigest(),
        **_origin(found),
    )
    return page
