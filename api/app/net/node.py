"""The node's side of publishing: the preview, the licence, the files the browser uploads, and
the attestation the node writes from its own account."""

import json
import os
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import httpx
import structlog
from dbos import DBOS, SetWorkflowID
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import or_, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_engine
from app.models import PublicationRow, RunRow
from app.net import atproto, bundles, lexicon, writer

log = structlog.get_logger()
router = APIRouter(prefix="/api/node")
# The node's PDS access token, by (PDS, DID), for the life of the process. A PDS limits
# createSession per account per day, and a retry loop would otherwise open one per attempt.
_sessions: dict[tuple[str, str], str] = {}


class StrongRef(BaseModel):
    uri: str
    cid: str


class NodeFile(BaseModel):
    path: str
    bytes: int
    mime_type: str


class NodeRun(BaseModel):
    id: str
    question: str
    kind: str
    origin: str
    status: str
    license: str | None
    published: StrongRef | None
    problems: list[str]


class Preview(NodeRun):
    node: str | None
    created_at: str | None
    fork_of: StrongRef | None
    reproduces: StrongRef | None
    files: list[NodeFile]
    total_bytes: int
    left_out: list[str]
    can_rebuild: bool


class LicenceIn(BaseModel):
    license: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9.+-]{0,63}$")


class AttestIn(BaseModel):
    uri: str
    cid: str


class Attestation(BaseModel):
    state: Literal["none", "draft", "queued", "written"]
    uri: str | None
    error: str | None


def _runs_dir() -> Path:
    runs = get_settings().node_runs_dir
    if not runs:
        raise HTTPException(501, "this node publishes no runs: NODE_RUNS_DIR is not set")
    if not Path(runs).is_dir():
        raise HTTPException(501, f"this node publishes no runs: {runs} is not a folder")
    return Path(runs)


def _bundle(run_dir: Path) -> dict | None:
    """The run's bundle.json as an object, or None when it does not parse as one."""
    try:
        bundle = json.loads((run_dir / "bundle.json").read_text())
    except ValueError:
        return None
    return bundle if isinstance(bundle, dict) else None


def _refusal(run_dir: Path) -> HTTPException | None:
    """Why the node deals with this folder at no endpoint. A run that is not a plain bundle.json
    (bundles.files() skips links) or whose origin cannot be read is refused like a hackathon
    run."""
    bundle_json = run_dir / "bundle.json"
    if not bundle_json.exists():
        return HTTPException(404, f"this node holds no run {run_dir.name}")
    if bundle_json.is_symlink() or not bundle_json.is_file():
        return HTTPException(422, f"run {run_dir.name} has a bundle.json that is not a plain file")
    bundle = _bundle(run_dir)
    if bundle is None:
        return HTTPException(422, f"run {run_dir.name} has a bundle.json that does not parse")
    if bundle.get("origin") == "hackathon":
        return HTTPException(403, "runs from the hackathon are never published")
    return None


def _run_dir(run_id: str) -> Path:
    run_dir = _runs_dir() / run_id
    if not bundles.RUN_ID.fullmatch(run_id):
        raise HTTPException(404, f"this node holds no run {run_id}")
    if (refusal := _refusal(run_dir)) is not None:
        raise refusal
    return run_dir


def _publication(run_id: str) -> PublicationRow | None:
    with Session(get_engine()) as s:
        return s.get(PublicationRow, run_id)


def _set(run_id: str, **fields) -> None:
    with Session(get_engine()) as s:
        pub = s.get(PublicationRow, run_id)
        for name, value in fields.items():
            setattr(pub, name, value)
        s.commit()


LEFT_OUT = ".left-out.json"


def _left_out_file(run_dir: Path) -> Path:
    # Beside the folder, not in it: a bundle holds only the files bundle.json lists.
    return run_dir.parent / f"{run_dir.name}{LEFT_OUT}"


def _left_out(run_dir: Path) -> list[str]:
    try:
        stored = json.loads(_left_out_file(run_dir).read_text())
    except (OSError, ValueError):
        return []
    return [str(x) for x in stored.get("left_out", [])] if isinstance(stored, dict) else []


def _offered(run_id: str) -> RunRow | None:
    """The finished run of this node that a bundle id names, or None."""
    with Session(get_engine(), expire_on_commit=False) as s:
        return writer.find(s, run_id)


def _write_bundle(run: RunRow, run_dir: Path, **carried) -> None:
    try:
        left_out = writer.write(run.id, run_dir, **carried)
    except ValueError as e:  # the writer refuses a file that holds a track token or the GPU key
        raise HTTPException(422, str(e)) from e
    note = {"schema_version": 1, "left_out": left_out}
    _left_out_file(run_dir).write_text(json.dumps(note, indent=1) + "\n")


def _registry_problems(run_dir: Path) -> list[str]:
    """The evidence gate as the registry runs it at ingest, in a child process with its time and
    memory limits: a run this node passes can still be refused there."""
    try:
        problems, more = bundles.evidence_problems_bounded(run_dir)
    except bundles.GateTimeoutError:
        return [f"the registry's evidence gate would stop after {bundles.GATE_SECONDS} seconds"]
    except bundles.GateError as e:
        return [str(e)]
    return [bundles.summary(problems, more)] if problems else []


def _unwritten(run: RunRow) -> NodeRun:
    """A finished run whose folder is written when the owner opens it."""
    return NodeRun(
        id=writer.bundle_id(run), question=run.question, kind=run.plan.get("kind", "explore"),
        origin=writer.ORIGIN, status=run.status, license=None, published=None, problems=[],
    )  # fmt: skip


def _node_run(run_dir: Path) -> NodeRun:
    bundle, pub = _bundle(run_dir) or {}, _publication(run_dir.name)
    published = pub is not None and pub.state != "draft"
    return NodeRun(
        id=run_dir.name,
        question=str(bundle.get("question", "")),
        kind=str(bundle.get("kind", "")),
        origin=str(bundle.get("origin", "")),
        status=str(bundle.get("status", "")),
        license=bundle.get("license"),
        published=StrongRef(uri=pub.uri, cid=pub.cid) if published else None,
        problems=bundles.check(run_dir),
    )


def _preview(run_dir: Path) -> Preview:
    bundle, pub = _bundle(run_dir) or {}, _publication(run_dir.name)
    files = bundles.files(run_dir)
    listed = _node_run(run_dir)
    return Preview(
        **listed.model_dump(exclude={"problems"}),
        problems=listed.problems or _registry_problems(run_dir),
        node=bundle.get("node"),
        created_at=pub.record_created_at if pub else None,
        fork_of=bundle.get("fork_of"),
        reproduces=bundle.get("reproduces"),
        files=[
            NodeFile(
                path=p, bytes=len(d), mime_type=bundles.mime_type(p) or "application/octet-stream"
            )
            for p, d in files.items()
        ],
        total_bytes=sum(len(d) for d in files.values()),
        left_out=_left_out(run_dir),
        can_rebuild=listed.published is None and _offered(run_dir.name) is not None,
    )


def _attestation(pub: PublicationRow | None) -> Attestation:
    if pub is None:
        return Attestation(state="none", uri=None, error=None)
    return Attestation(state=pub.state, uri=pub.attestation_uri, error=pub.error)


@router.get("/runs")
def list_runs() -> list[NodeRun]:
    runs_dir = _runs_dir()
    found = [d for d in sorted(runs_dir.iterdir()) if bundles.RUN_ID.fullmatch(d.name)]
    listed = [_node_run(d) for d in found if _refusal(d) is None]
    with Session(get_engine()) as s:
        waiting = [r for r in writer.offered(s) if not (runs_dir / writer.bundle_id(r)).exists()]
        return listed + [_unwritten(r) for r in waiting]


@router.get("/runs/{run_id}")
def preview_run(run_id: str) -> Preview:
    return _preview(_run_dir(run_id))


@router.post("/runs/{run_id}/open")
def open_run(run_id: str) -> Preview:
    """The run's preview. A finished run of this node that has no folder yet is written first;
    a folder that exists is never written again here, so a licence chosen on it stays."""
    run_dir = _runs_dir() / run_id
    if bundles.RUN_ID.fullmatch(run_id) and not run_dir.exists():
        run = _offered(run_id)
        if run is not None:
            _write_bundle(run, run_dir)
    return _preview(_run_dir(run_id))


@router.post("/runs/{run_id}/rebuild")
def rebuild_run(run_id: str) -> Preview:
    """Writes the run's folder again from this node's records, keeping its licence and node.
    Refused once a record may name the folder's bundle.json, whose CID is the record's key."""
    run_dir, run = _run_dir(run_id), _offered(run_id)
    if run is None:
        raise HTTPException(404, f"this node did not write run {run_id}")
    pub = _publication(run_id)
    if pub is not None and pub.state != "draft":
        raise HTTPException(409, "a published run's files are fixed")
    bundle = _bundle(run_dir) or {}
    _write_bundle(run, run_dir, license=bundle.get("license"), node=bundle.get("node"))
    return _preview(run_dir)


def _replace_bundle(run_dir: Path, bundle: dict) -> None:
    # The temp file sits beside the run folder, not in it, so files() never sees it, and a crash
    # mid-write cannot truncate the only bundle.json.
    with tempfile.NamedTemporaryFile(
        "w", dir=run_dir.parent, prefix=".bundle-", delete=False
    ) as tmp:
        tmp.write(json.dumps(bundle, indent=1) + "\n")
    os.replace(tmp.name, run_dir / "bundle.json")


@router.put("/runs/{run_id}/license")
def set_license(run_id: str, body: LicenceIn) -> Preview:
    """Writes the chosen licence, and this node as the one that ran it, into bundle.json."""
    run_dir, st = _run_dir(run_id), get_settings()
    if not st.node_did:
        raise HTTPException(501, "this node has no AT Protocol account: NODE_DID is not set")
    pub = _publication(run_id)
    if pub is not None and pub.state != "draft":
        raise HTTPException(409, "a published run keeps its licence")
    bundle = _bundle(run_dir)
    if not bundle:
        raise HTTPException(422, "bundle.json is not a JSON object")
    if bundle.get("node") not in (None, st.node_did):
        raise HTTPException(409, f"this run names another node, {bundle['node']}")
    bundle["license"], bundle["node"] = body.license, st.node_did
    _replace_bundle(run_dir, bundle)
    if pub is None:
        created = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        with Session(get_engine()) as s:
            s.add(PublicationRow(run_id=run_id, state="draft", record_created_at=created))
            s.commit()
    return _preview(run_dir)


@router.get("/runs/{run_id}/files/{path:path}")
def run_file(run_id: str, path: str) -> FileResponse:
    run_dir = _run_dir(run_id)
    mime = bundles.mime_type(path)
    f = run_dir / path
    # mime_type checked the path's shape; resolving catches a symlink that leads out of the run.
    if mime is None or not f.resolve().is_relative_to(run_dir.resolve()) or not f.is_file():
        raise HTTPException(404, f"run {run_id} holds no file {path}")
    # The files are what the browser uploads, so they pass the gate the attestation checks.
    if problems := bundles.check(run_dir):
        raise HTTPException(403, bundles.summary(problems))
    return FileResponse(f, media_type=mime, headers={"X-Content-Type-Options": "nosniff"})


@router.post("/runs/{run_id}/attest", status_code=202)
async def request_attestation(run_id: str, body: AttestIn) -> Attestation:
    """Checks the run record the browser has just written against this run's files, then writes
    the attestation, or queues it while the node's PDS is out of reach."""
    run_dir, pub = _run_dir(run_id), _publication(run_id)
    if not get_settings().node_app_password.get_secret_value():
        raise HTTPException(
            501, "this node cannot write attestations: NODE_APP_PASSWORD is not set"
        )
    if pub is None:
        raise HTTPException(409, "choose a licence before publishing")
    if pub.state != "draft" and pub.uri != body.uri:
        raise HTTPException(409, f"this run is already published at {pub.uri}")
    if pub.state == "written" and pub.cid == body.cid:
        return _attestation(pub)
    # A queued row with this CID was checked by the request that queued it; this request only
    # makes sure something is still trying to write it.
    if not (pub.state == "queued" and pub.cid == body.cid):
        await _check_record(run_dir, body)
        _check_attestation(run_dir, pub, body)
        if not _queue(run_id, body):
            raise HTTPException(409, "this run was published by another request meanwhile")
    await _ensure_attesting(run_id)
    return _attestation(_publication(run_id))


def _check_attestation(run_dir: Path, pub: PublicationRow, body: AttestIn) -> None:
    """The attestation the registry will read must pass the lexicon, or it drops it at ingest
    while the node reports it written."""
    planned = PublicationRow(uri=body.uri, cid=body.cid, record_created_at=pub.record_created_at)
    problems = lexicon.validate_record(atproto.ATTESTATION, _attestation_record(planned, run_dir))
    if problems:
        raise HTTPException(422, bundles.summary(problems))


def _queue(run_id: str, body: AttestIn) -> bool:
    """Queues the attestation unless another request published this run in the meantime. The
    check before it can take minutes."""
    with Session(get_engine()) as s:
        queued = s.execute(
            update(PublicationRow)
            .where(
                PublicationRow.run_id == run_id,
                or_(PublicationRow.state == "draft", PublicationRow.uri == body.uri),
            )
            .values(uri=body.uri, cid=body.cid, state="queued", error=None)
        )
        s.commit()
        return queued.rowcount == 1


@router.get("/publishers/{did}")
def publisher_allowed(did: str) -> dict[str, bool]:
    """Lets the browser learn before it writes a record whether attest would answer 403."""
    return {"allowed": did in get_settings().node_publishers}


@router.get("/runs/{run_id}/attestation")
def attestation_state(run_id: str) -> Attestation:
    _run_dir(run_id)
    return _attestation(_publication(run_id))


def _publisher_uri(uri: str) -> atproto.AtUri:
    try:
        at = atproto.parse_uri(uri)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    if at.collection != atproto.RUN:
        raise HTTPException(422, f"a node attests {atproto.RUN} records")
    if at.did not in get_settings().node_publishers:
        raise HTTPException(403, "this node attests runs only for the accounts its operator lists")
    return at


async def _fetch_record(at: atproto.AtUri) -> atproto.Record:
    try:
        return await atproto.get_record(await atproto.pds_for(at.did), at)
    except (atproto.NotFoundError, atproto.MismatchError, atproto.UnsafeError) as e:
        raise HTTPException(422, str(e)) from e
    except httpx.HTTPError as e:
        raise HTTPException(502, "the publisher's PDS could not be reached") from e


async def _check_record(run_dir: Path, body: AttestIn) -> None:
    at = _publisher_uri(body.uri)
    local = bundles.files(run_dir)
    if "bundle.json" not in local:
        raise HTTPException(422, "bundle.json is not a plain file")
    if at.rkey != atproto.blob_cid(local["bundle.json"]):
        raise HTTPException(422, "the record key is not the CID of this run's bundle.json")
    bundle = json.loads(local["bundle.json"])
    problems = bundles.check(run_dir) + bundles.publishing_problems(bundle)
    if problems:
        raise HTTPException(422, bundles.summary(problems))
    record = await _fetch_record(at)
    if record.cid != body.cid:
        raise HTTPException(409, "the record changed after it was written; publish again")
    # agreement() and file_problems() require a record the lexicon accepts.
    problems = lexicon.validate_record(atproto.RUN, record.value)
    if not problems:
        problems = bundles.agreement(record.value, bundle) + bundles.file_problems(
            record.value, local
        )
    if problems:
        raise HTTPException(422, bundles.summary(problems))


async def _write(uri: atproto.AtUri, record: dict) -> atproto.Record:
    """Writes a record to the node's own repository."""
    st = get_settings()
    pds = await atproto.pds_for(st.node_did)
    key = (pds, st.node_did)

    async def open_session() -> str:
        password = st.node_app_password.get_secret_value()
        _sessions[key] = await atproto.create_session(pds, st.node_did, password)
        return _sessions[key]

    try:
        return await atproto.put_record(
            pds, _sessions.get(key) or await open_session(), uri, record
        )
    except atproto.TokenRejectedError:
        return await atproto.put_record(pds, await open_session(), uri, record)


def _attestation_record(pub: PublicationRow, run_dir: Path) -> dict:
    return {
        "$type": atproto.ATTESTATION,
        "schemaVersion": 1,
        "subject": {"uri": pub.uri, "cid": pub.cid},
        "checks": bundles.CHECKS,
        "harnessVersion": (_bundle(run_dir) or {}).get("harness_version"),
        "createdAt": pub.record_created_at,
    }


async def attest(run_id: str) -> bool:
    """Writes the attestation a publication is queued for. False when the write failed and should
    be tried again."""
    pub = _publication(run_id)
    if pub is None or pub.state != "queued":
        return True
    record = _attestation_record(pub, _run_dir(run_id))
    target = atproto.AtUri(
        get_settings().node_did, atproto.ATTESTATION, atproto.parse_uri(pub.uri).rkey
    )
    try:
        written = await _write(target, record)
    except (
        httpx.HTTPError,
        atproto.NotFoundError,
        atproto.MismatchError,
        atproto.UnsafeError,
    ) as e:
        _set(run_id, error=f"the attestation could not be written yet: {e}")
        return False
    with Session(get_engine()) as s:
        # A newer request may have queued another CID meanwhile; that one still needs writing.
        s.execute(
            update(PublicationRow)
            .where(
                PublicationRow.run_id == run_id,
                PublicationRow.cid == pub.cid,
                PublicationRow.state == "queued",
            )
            .values(state="written", attestation_uri=written.uri, error=None)
        )
        s.commit()
    await _tell_registry(written)
    return _publication(run_id).state != "queued"


async def _tell_registry(written: atproto.Record) -> None:
    url = get_settings().appview_url
    if not url:
        return
    try:
        await atproto.post_json(f"{url}/api/index", {"uri": written.uri, "cid": written.cid})
    except (httpx.HTTPError, atproto.MismatchError) as e:
        # The registry also looks for the attestation at its fixed address on its own schedule.
        log.warning(
            "could not tell the registry about the record", url=url, uri=written.uri, error=repr(e)
        )


@DBOS.workflow()
async def attest_workflow(run_id: str) -> None:
    wait = 30
    while not await attest_step(run_id):
        await DBOS.sleep_async(wait)
        wait = min(wait * 2, 3600)


@DBOS.step()
async def attest_step(run_id: str) -> bool:
    return await attempt(run_id)


async def attempt(run_id: str) -> bool:
    """attest() that never raises. DBOS ends a workflow whose step raises, for good, so every
    failure becomes a False the backoff loop retries, with its reason in the row."""
    try:
        return await attest(run_id)
    except Exception as e:
        log.exception("attesting failed", run_id=run_id)
        try:
            _set(run_id, error=f"the attestation could not be written yet: {e!r}")
        except Exception:
            log.exception("could not record the error", run_id=run_id)
        return False


async def _ensure_attesting(run_id: str) -> None:
    if not get_settings().dbos_enabled:
        await attempt(run_id)
        return
    live = await DBOS.list_workflows_async(
        workflow_id_prefix=f"attest-{run_id}:",
        status=["PENDING", "ENQUEUED"],
        load_input=False,
        load_output=False,
    )
    if not live:
        # A workflow that ended is never re-run under its id, so each start takes a fresh one.
        with SetWorkflowID(f"attest-{run_id}:{uuid.uuid4().hex}"):
            await DBOS.start_workflow_async(attest_workflow, run_id)


def node_record() -> dict:
    st = get_settings()
    record = {
        "$type": atproto.NODE,
        "schemaVersion": 1,
        "name": st.node_name,
        "operator": st.node_operator or st.node_did,
    }
    if st.node_description:
        record["description"] = st.node_description
    return record


async def write_node_record() -> None:
    await _write(atproto.AtUri(get_settings().node_did, atproto.NODE, "self"), node_record())


@DBOS.workflow()
async def node_record_workflow() -> None:
    await node_record_step()


@DBOS.step(retries_allowed=True, max_attempts=10, interval_seconds=30)
async def node_record_step() -> None:
    await write_node_record()
