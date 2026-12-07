"""The API in registry mode: the network's appview, which indexes, mirrors and serves runs."""

import base64
import re
import secrets
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

import structlog
from dbos import DBOS, SetEnqueueOptions, SetWorkflowID, error
from fastapi import APIRouter, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_engine
from app.models import NetBlockRow, NetRunRow
from app.net import atproto, bundles, ingest

log = structlog.get_logger()
router = APIRouter()
queue = None  # the DBOS ingest queue, registered when the app starts (app/main.py)

# About 24 hours of looking for an attestation, most often at first. Each wait precedes a check.
ATTESTATION_CHECKS = (60, 240, 900, 3600, 3 * 3600, 6 * 3600, 14 * 3600)


# A record refused for a reason that may pass later is not fetched and checked again for this long,
# whatever CID is posted. Anyone may post a record, so a re-post cannot count against its publisher.
RETRY_COOLDOWN = timedelta(minutes=5)
MAX_DID = 300  # the length of net_runs.did
MAX_URI = 600  # the length of net_runs.uri
CID_PATTERN = r"^b[a-z2-7]{50,98}$"  # net_runs.cid holds 100 characters


_clock = time.monotonic
# Client address to (window start, requests in the window).
_index_hits: dict[str, tuple[float, int]] = {}


class IndexIn(BaseModel):
    uri: str = Field(max_length=MAX_URI)
    cid: str = Field(pattern=CID_PATTERN)


def _check_bounds(at: atproto.AtUri, cid: str | None = None) -> None:
    """Refuses what a column cannot hold: Postgres raises on insert, and a 500 is a poison event
    that Tap delivers again for ever. SQLite does not enforce lengths, so only this sees it."""
    if len(at.did) > MAX_DID:
        raise HTTPException(422, f"a DID of more than {MAX_DID} characters is not accepted")
    if len(str(at)) > MAX_URI:
        raise HTTPException(
            422, f"a record address of more than {MAX_URI} characters is not accepted"
        )
    if cid is not None and not re.fullmatch(CID_PATTERN, cid):
        raise HTTPException(422, "the CID is not a base32 CID of the length the registry stores")


def _check_index_rate(client: str) -> None:
    """A fixed window per client address. The route is unauthenticated and every new record
    claims a queue slot before its DID is resolved, so one client could keep the queue full.
    ponytail: counted in this process only, so put the limit in the proxy if the registry ever
    runs more than one."""
    now, limit = _clock(), get_settings().index_requests_per_minute
    started, count = _index_hits.get(client, (now, 0))
    if now - started >= 60:
        started, count = now, 0
    if len(_index_hits) > 10_000:
        for address in [a for a, (t, _) in _index_hits.items() if now - t >= 60]:
            del _index_hits[address]
    if count >= limit:
        raise HTTPException(429, "too many requests from this address; try again in a minute")
    _index_hits[client] = (started, count + 1)


@router.post("/api/index", status_code=202)
async def index_record(body: IndexIn, request: Request) -> dict[str, str]:
    """Asks the registry to index a record its author or node has just written."""
    _check_index_rate(request.client.host if request.client else "unknown")
    try:
        at = atproto.parse_uri(body.uri)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    if at.collection == atproto.ATTESTATION:
        _check_bounds(at)
        await ingest.ingest_attestation(str(at))
        return {"state": "indexed"}
    if at.collection != atproto.RUN:
        raise HTTPException(
            422, f"the registry indexes {atproto.RUN} and {atproto.ATTESTATION} records"
        )
    return {"state": await queue_run(at, body.cid)}


async def queue_run(at: atproto.AtUri, cid: str, *, live: bool = True) -> str:
    """Queues a run record for ingest and returns its state. The block list and the limits are
    checked before anything is fetched. The CID posted only decides whether a refused record
    is worth another look: ingest always fetches the record's current version. The daily limit
    applies to every first sight of a record, unless `registry_rebuilding` is on and Tap marks the
    record as not live (replayed history)."""
    _check_bounds(at, cid)
    uri = str(at)
    try:
        settled = _claim(at, cid, live)
    except IntegrityError:
        # Another request inserted the row first; this one finds it queued.
        settled = _claim(at, cid, live)
    if settled is not None:
        return settled
    await _start_ingest(uri)
    with Session(get_engine()) as s:
        row = s.get(NetRunRow, uri)
        # No row: the record does not exist, and ingest deleted the row it had made for it.
        return "refused" if row is None else row.state


def _claim(at: atproto.AtUri, cid: str, live: bool = True) -> str | None:
    """Puts the record's row in the queued state. Returns the state to answer with when nothing
    needs queuing. A queued row is left as it is and returned for another enqueue: the earlier
    request may have died before it got one."""
    uri, now = str(at), datetime.now(UTC)
    with Session(get_engine()) as s:
        blocked = s.get(NetBlockRow, at.did)
        if blocked is not None:
            raise HTTPException(403, f"this account is blocked: {blocked.reason}")
        row = s.get(NetRunRow, uri)
        if row is not None and row.state in ("accepted", "withdrawn"):
            return row.state  # a published run's record is never replaced
        if row is not None and row.state == "queued":
            return None
        if row is not None and row.cid == cid and not row.retryable:
            return row.state
        # The posted CID is never checked against the record, so it cannot lift the hold.
        if row is not None and row.state == "refused" and row.retryable and _cooling_down(row, now):
            return row.state
        if row is None and (live or not get_settings().registry_rebuilding):
            _check_daily_limit(s, at.did, now)
        _check_queue_bound(s)
        if row is None:
            row = NetRunRow(uri=uri, did=at.did, rkey=at.rkey, cid=cid)
            s.add(row)
        row.state, row.reason, row.retryable = "queued", None, False
        row.queued_at = now
        s.commit()
    return None


def _cooling_down(row: NetRunRow, now: datetime) -> bool:
    if row.indexed_at is None:
        return False
    # SQLite hands back the time without its zone.
    return now - row.indexed_at.replace(tzinfo=row.indexed_at.tzinfo or UTC) < RETRY_COOLDOWN


def _check_queue_bound(s: Session) -> None:
    queued = s.scalar(
        select(func.count()).select_from(NetRunRow).where(NetRunRow.state == "queued")
    )
    if queued >= get_settings().ingest_max_queued:
        raise HTTPException(503, "the registry's queue is full; try again in a few minutes")


def _check_daily_limit(s: Session, did: str, now: datetime) -> None:
    limit = get_settings().runs_per_day
    recent = s.scalar(
        select(func.count())
        .select_from(NetRunRow)
        .where(NetRunRow.did == did, NetRunRow.queued_at > now - timedelta(days=1))
    )
    if recent >= limit:
        raise HTTPException(
            429, f"this account published {recent} runs in the last day; the limit is {limit}"
        )


async def _start_ingest(uri: str) -> None:
    if not get_settings().dbos_enabled:
        await ingest.ingest(uri)
        return
    # The URI is the deduplication id, so at most one ingest of it is queued or running. The
    # workflow id is new each time: DBOS answers a repeated id with the finished workflow
    # and runs nothing.
    try:
        with SetWorkflowID(f"ingest-{uuid.uuid4()}"), SetEnqueueOptions(deduplication_id=uri):
            await queue.enqueue_async(ingest_workflow, uri)
    except error.DBOSQueueDeduplicatedError:
        pass


@DBOS.workflow()
async def ingest_workflow(uri: str) -> None:
    """Runs on the ingest queue, whose few worker slots must not wait on a node, so the wait for
    an attestation is a workflow of its own."""
    if await ingest_step(uri):
        await DBOS.start_workflow_async(watch_attestation, uri)


@DBOS.workflow()
async def watch_attestation(uri: str) -> None:
    for wait in ATTESTATION_CHECKS:
        await DBOS.sleep_async(wait)
        if await attestation_step(uri):
            return


@DBOS.step()
async def ingest_step(uri: str) -> bool:
    """True when the run was accepted and a trusted node's attestation is still to come."""
    await ingest.ingest(uri)
    return ingest.awaiting_attestation(uri)


@DBOS.step()
async def attestation_step(uri: str) -> bool:
    return await ingest.check_attestation(uri)


MIRROR_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; sandbox",
    # Short, because a withdrawal changes what an address serves.
    "Cache-Control": "public, max-age=300",
}


class RunStatus(BaseModel):
    uri: str
    cid: str
    key: str
    state: Literal["queued", "refused", "accepted", "withdrawn"]
    reason: str | None
    attestation: Literal["attested", "awaiting", "unattested"] | None
    attestation_uri: str | None
    publisher: str | None  # None once the publisher's account is deleted
    node: str | None
    license: str | None
    fork_of: str | None
    reproduces: str | None
    forks: list[str]
    reproductions: list[str]


def _key(uri: str | None) -> str | None:
    if uri is None:
        return None
    try:
        return atproto.parse_uri(uri).key
    except ValueError:
        return None


def _children(s: Session, column, uri: str) -> list[str]:
    rows = s.scalars(
        select(NetRunRow.uri).where(column == uri, NetRunRow.state.in_(("accepted", "withdrawn")))
    )
    return [_key(u) for u in rows]


@router.get("/runs/index.json")
def record_index() -> dict:
    """Every attested run, newest first, in the shape bundle/index.py gives a folder of runs."""
    now = datetime.now(UTC)
    with Session(get_engine()) as s:
        rows = s.scalars(select(NetRunRow).where(NetRunRow.state == "accepted")).all()
        # ponytail: one attestation query per run; join them once the record holds thousands.
        runs = [r.summary for r in rows if ingest.attestation_state(s, r, now)[0] == "attested"]
    runs.sort(key=lambda r: (datetime.fromisoformat(r["created_at"]), r["key"]), reverse=True)
    return {"schema_version": 1, "runs": runs}


@router.get("/api/runs/{did}/{rkey}")
def run_status(did: str, rkey: str) -> RunStatus:
    uri = f"at://{did}/{atproto.RUN}/{rkey}"
    with Session(get_engine()) as s:
        row = s.get(NetRunRow, uri)
        if row is None:
            raise HTTPException(404, "the registry has no such run")
        attestation, found = None, None
        if row.state in ("accepted", "withdrawn"):
            attestation, found = ingest.attestation_state(s, row, datetime.now(UTC))
        return RunStatus(
            uri=uri,
            cid=row.cid,
            key=f"{did}/{rkey}",
            state=row.state,
            reason=row.reason,
            attestation=attestation,
            attestation_uri=found.uri if found else None,
            publisher=None if row.publisher_deleted else row.did,
            node=row.node,
            license=(row.record or {}).get("license"),
            fork_of=_key(row.fork_of),
            reproduces=_key(row.reproduces),
            forks=_children(s, NetRunRow.fork_of, uri),
            reproductions=_children(s, NetRunRow.reproduces, uri),
        )


@router.get("/runs/{did}/{rkey}/{path:path}")
def run_file(did: str, rkey: str, path: str) -> Response:
    """A file of a mirrored run. Browsers read bundles only from here, never from a PDS."""
    with Session(get_engine()) as s:
        row = s.get(NetRunRow, f"at://{did}/{atproto.RUN}/{rkey}")
    mime = bundles.mime_type(path)
    if row is None or row.state not in ("accepted", "withdrawn") or mime is None:
        raise HTTPException(404, "the registry holds no such file")
    if row.state == "withdrawn":
        return _withdrawn_file(row, path, mime)
    f = ingest.mirror_dir(atproto.AtUri(did, atproto.RUN, rkey)) / path
    if not f.is_file():
        raise HTTPException(404, "the registry holds no such file")
    return FileResponse(f, media_type=mime, headers=MIRROR_HEADERS)


def _withdrawn_file(row: NetRunRow, path: str, mime: str) -> Response:
    if path == "bundle.json":
        return JSONResponse(row.stub, headers=MIRROR_HEADERS)
    if path == "events.jsonl":
        return Response("", media_type=mime, headers=MIRROR_HEADERS)
    f = ingest.mirror_dir(atproto.parse_uri(row.uri)) / path
    if not path.startswith("code/") or not f.is_file():
        raise HTTPException(404, "a withdrawn run keeps only its stub and code/")
    return FileResponse(f, media_type=mime, headers=MIRROR_HEADERS)


# The same scope as SCOPE in web/src/net/oauth.ts, which the development client uses.
OAUTH_SCOPE = f"atproto repo:{atproto.RUN} blob:*/*"


@router.get("/oauth-client-metadata.json")
def client_metadata() -> dict:
    """The web app's OAuth client document. Its URL is the client's id."""
    base = get_settings().public_base_url.rstrip("/")
    return {
        "client_id": f"{base}/oauth-client-metadata.json",
        "client_name": "Atelier",
        "client_uri": base,
        "redirect_uris": [f"{base}/oauth/callback"],
        "scope": OAUTH_SCOPE,
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
        "application_type": "web",
        "dpop_bound_access_tokens": True,
    }


@router.get("/xrpc/com.atproto.identity.resolveHandle")
async def resolve_handle(handle: str) -> JSONResponse:
    """Handle lookups for the web app's OAuth client, so a sign-in does not pass through Bluesky."""
    did = await atproto.resolve_handle(handle)
    if did is None:
        return JSONResponse(
            {"error": "HandleNotFound", "message": f"{handle} names no DID"}, status_code=400
        )
    return JSONResponse({"did": did})


@router.post("/api/tap")
async def tap_event(event: dict, authorization: str | None = Header(None)) -> dict[str, str]:
    """Events from Tap, delivered by webhook. A 200 acknowledges one; any other status makes Tap
    deliver it again."""
    _check_tap(authorization)
    if event.get("type") == "identity":
        identity = event.get("identity") or {}
        if identity.get("status") == "deleted":
            ingest.withdraw_account(identity["did"])
        return {"ok": "identity"}
    record = event.get("record") or {}
    if event.get("type") != "record" or record.get("collection") not in (
        atproto.RUN,
        atproto.ATTESTATION,
    ):
        return {"ok": "ignored"}
    uri = f"at://{record['did']}/{record['collection']}/{record['rkey']}"
    if record["collection"] == atproto.ATTESTATION:
        await _tap_attestation(uri, record["action"])
        return {"ok": "attestation"}
    return {"ok": await _tap_run(uri, record)}


def _check_tap(authorization: str | None) -> None:
    password = get_settings().tap_password.get_secret_value()
    expected = "Basic " + base64.b64encode(f"admin:{password}".encode()).decode()
    # Bytes: compare_digest raises TypeError on a str with a non-ASCII character, and Starlette
    # decodes headers as latin-1.
    if not password or not secrets.compare_digest(
        (authorization or "").encode(), expected.encode()
    ):
        raise HTTPException(401, "not from this registry's Tap")


async def _tap_attestation(uri: str, action: str) -> None:
    if action == "delete":
        ingest.forget_attestation(uri)
    else:
        await ingest.ingest_attestation(uri)


async def _tap_run(uri: str, record: dict) -> str:
    if record["action"] == "delete":
        ingest.withdraw(uri)
        return "withdrawn"
    try:
        return await queue_run(atproto.parse_uri(uri), record["cid"], live=record.get("live", True))
    except ValueError:
        return "ignored"
    except HTTPException as e:
        if e.status_code == 503:
            raise  # a full queue: Tap delivers the event again later
        # Blocked, over the daily limit or past a size bound. Acknowledged,
        # so Tap does not retry it forever; a publisher's browser posts to the direct index
        # path too and sees the refusal there.
        return f"dropped: {e.detail}"


async def add_nodes_to_tap() -> None:
    """Tells Tap to track the trusted nodes' repos. Tap follows a repo only when it holds a run
    record, and a node's repo holds attestations, so without this its attestations and its
    account's deletion never arrive."""
    st = get_settings()
    if not st.tap_url:
        return
    nodes = sorted(ingest.trusted_nodes())
    if not nodes:
        return  # Tap answers an empty list with a 500
    password = st.tap_password.get_secret_value()
    async with atproto._client() as c:
        r = await c.post(
            f"{st.tap_url}/repos/add",
            json={"dids": nodes},
            auth=("admin", password),
        )
        r.raise_for_status()


@DBOS.workflow()
async def track_nodes_workflow() -> None:
    try:
        await track_nodes_step()
    except Exception:
        log.exception("could not add the trusted nodes to Tap; restart the registry to try again")


@DBOS.step(retries_allowed=True, max_attempts=6, interval_seconds=10, backoff_rate=3.0)
async def track_nodes_step() -> None:
    await add_nodes_to_tap()


def serve_web(app: FastAPI) -> None:
    """Serves the built web app and answers every other page address with its index.html. Call it
    after every other route is added, so theirs match first."""
    dist = get_settings().web_dist_dir
    if not dist:
        return
    root = Path(dist).resolve()

    @app.get("/{path:path}", include_in_schema=False)
    def web(path: str) -> FileResponse:
        if path.startswith(("api/", "runs/", "xrpc/")):
            raise HTTPException(404, "not found")
        f = (root / path).resolve()
        if path and f.is_file() and f.is_relative_to(root):
            return FileResponse(f)
        return FileResponse(root / "index.html")
