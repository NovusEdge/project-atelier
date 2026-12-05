"""ph web's side of the API: Keenable for the run's agent, keyed per run.

Outside basic auth in Caddy: the run token is the only credential, and it works only while
its run is running.
"""

import hashlib
import hmac
import json
from datetime import UTC, datetime

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.clients import keenable
from app.db import get_engine
from app.models import EventRow, RunRow

router = APIRouter(prefix="/api/runs", include_in_schema=False)
WEB_CALLS_PER_RUN = 30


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


def _log(run_id: str, seq: int, message: str, **fields) -> None:
    """The API's own record of a web call, in the run's event log as source "web"."""
    with Session(get_engine()) as s:
        payload = {"type": "web", "message": message, **fields}
        s.add(EventRow(run_id=run_id, source="web", seq=seq, ts=datetime.now(UTC), payload=payload))
        s.commit()


def _digest(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def _admit(run_id: str, authorization: str | None) -> int:
    """Checks the token and counts the call, atomically, so parallel calls cannot pass 30.

    Returns this call's number, which is unique within the run, for its log entry."""
    token = (authorization or "").removeprefix("Bearer ").strip()
    with Session(get_engine()) as s:
        run = s.get(RunRow, run_id)
        valid = (
            run is not None
            and run.web_token is not None
            and run.status in ("starting", "running")
            and hmac.compare_digest(run.web_token, token)
        )
        if not valid:
            raise HTTPException(401, "bad token, or the run is no longer running")
        counted = s.execute(
            update(RunRow)
            .where(RunRow.id == run_id, RunRow.web_calls < WEB_CALLS_PER_RUN)
            .values(web_calls=RunRow.web_calls + 1)
            .returning(RunRow.web_calls)
        ).scalar_one_or_none()
        s.commit()
        if counted is None:
            raise HTTPException(429, f"this run has made {WEB_CALLS_PER_RUN} web calls")
        return counted


@router.post("/{run_id}/web/search")
async def web_search(run_id: str, body: SearchIn, authorization: str | None = Header(None)) -> dict:
    as_of = _as_of(body.as_of)
    seq = _admit(run_id, authorization)
    try:
        results = await keenable.search(body.query, body.max_results, as_of=as_of)
    except keenable.KeenableError as e:
        _log(
            run_id,
            seq,
            f"search {body.query!r} as of {as_of or 'now'} failed: {e}",
            query=body.query,
        )
        raise HTTPException(502, str(e)) from e
    out = {"as_of": as_of, "results": results}
    _log(
        run_id,
        seq,
        f"search {body.query!r} as of {as_of or 'now'}: {len(results)} results",
        query=body.query,
        as_of=as_of,
        urls=[r.get("url") for r in results],
        sha256=_digest(out),
    )
    return out


@router.post("/{run_id}/web/fetch")
async def web_fetch(run_id: str, body: FetchIn, authorization: str | None = Header(None)) -> dict:
    as_of = _as_of(body.as_of)
    seq = _admit(run_id, authorization)
    try:
        page = await keenable.fetch_page(body.url, as_of=as_of)
    except keenable.KeenableError as e:
        _log(run_id, seq, f"fetch {body.url} as of {as_of or 'now'} failed: {e}", url=body.url)
        raise HTTPException(502, str(e)) from e
    _log(
        run_id,
        seq,
        f"fetch {body.url} as of {as_of or 'now'}: {page['status']}, {len(page['content'])} chars",
        url=body.url,
        as_of=as_of,
        acquired_at=page.get("acquired_at"),
        sha256=hashlib.sha256(page["content"].encode()).hexdigest(),
    )
    return page
