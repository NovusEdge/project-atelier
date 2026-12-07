"""What the registry does with a record: fetch it and its files, check them, mirror an accepted
run, and work out whether a trusted node attests it."""

import asyncio
import json
import shutil
import tempfile
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path, PurePosixPath

import httpx
import structlog
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_engine
from app.models import NetAttestationRow, NetRunRow
from app.net import atproto, bundles, lexicon

log = structlog.get_logger()

TRUSTED_NODES = Path(__file__).resolve().parents[3] / "network" / "trusted-nodes.json"
AWAITING = timedelta(hours=24)
# A record may name 256 files, each allowed its own fetch deadline; this bounds them together.
INGEST_DEADLINE = 600
DELETED_RECORD = "the publisher deleted this record"
# Matches registry.RETRY_COOLDOWN: a post sooner than that is answered without a check.
RETRY_NOTE = "publishing again after five minutes retries"


class RefusalError(Exception):
    def __init__(self, reason: str, retryable: bool = False):
        super().__init__(reason)
        self.reason = reason
        self.retryable = retryable


@cache
def _trusted(path: str) -> frozenset[str]:
    doc = json.loads(Path(path).read_text())
    if doc.get("schema_version") != 1:
        raise ValueError(f"{path}: schema_version {doc.get('schema_version')!r}, expected 1")
    return frozenset(node["did"] for node in doc["nodes"])


def trusted_nodes() -> frozenset[str]:
    return _trusted(get_settings().trusted_nodes_file or str(TRUSTED_NODES))


def mirror_dir(at: atproto.AtUri) -> Path:
    return Path(get_settings().mirror_dir) / at.did / at.rkey


def attestation_state(
    s: Session, row: NetRunRow, now: datetime
) -> tuple[str, NetAttestationRow | None]:
    """attested, awaiting or unattested, with the attestation when there is one."""
    found = s.scalar(
        select(NetAttestationRow).where(
            NetAttestationRow.subject_uri == row.uri,
            NetAttestationRow.subject_cid == row.cid,
            NetAttestationRow.node == row.node,
        )
    )
    if found is not None and found.node in trusted_nodes():
        return "attested", found
    indexed = row.indexed_at or row.queued_at
    if indexed.tzinfo is None:  # SQLite drops the zone
        indexed = indexed.replace(tzinfo=UTC)
    return ("awaiting" if now - indexed < AWAITING else "unattested"), None


async def ingest(uri: str) -> None:
    """Fetches the current version of a queued run record, checks it and its files, and mirrors
    an accepted run. A refusal is stored with its reason, for the run page to show."""
    at = atproto.parse_uri(uri)
    # An ingest that starts on a settled row is late: a re-post queued it before the first
    # ingest finished, or recovery re-ran a step after the row was stored. Fetching would
    # rewrite the mirror of a run whose row is already fixed, and a version that differs only
    # in events.jsonl passes the gate.
    if not _is_queued(uri):
        return
    cid = None  # the version fetched; None while the record itself has not been
    try:
        pds = await atproto.pds_for(at.did)
        record = await atproto.get_record(pds, at)
        cid = record.cid
        if not _mark_fetched(uri):
            # Withdrawn while the record was being fetched: fetch no file.
            return
        if _repeats_refusal(uri, cid):
            return
        async with asyncio.timeout(INGEST_DEADLINE):
            bundle = await _fetch_check_mirror(pds, at, record)
        if not _accept(at, record, bundle):
            # The row was withdrawn while this ingest ran.
            _drop_stray_mirror(at)
            return
    except Exception as e:  # noqa: BLE001 - every outcome ends in a stored state
        _fail(uri, at, e, cid)
        return
    try:
        await check_attestation(uri)
    except Exception:
        # The run is accepted. A failed step here would stop the attestation watch from starting;
        # node notifications and Tap deliver the attestation anyway.
        log.exception("could not look for the attestation", uri=uri)


def _is_queued(uri: str) -> bool:
    with Session(get_engine()) as s:
        row = s.get(NetRunRow, uri)
        return row is not None and row.state == "queued"


def awaiting_attestation(uri: str) -> bool:
    """Whether an accepted run is still waiting for the attestation of a node on the trusted list.
    A run whose node is not listed never gets one that counts, so nothing waits for it."""
    with Session(get_engine()) as s:
        row = s.get(NetRunRow, uri)
        if row is None or row.state != "accepted" or row.node not in trusted_nodes():
            return False
        return attestation_state(s, row, datetime.now(UTC))[0] == "awaiting"


async def _fetch_check_mirror(pds: str, at: atproto.AtUri, record: atproto.Record) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        run_dir = await _fetch_files(pds, at, record.value, Path(tmp))
        bundle = _checked_bundle(run_dir, record.value)
        await _evidence_gate(run_dir)
        _mirror(run_dir, at)
    return bundle


def _repeats_refusal(uri: str, cid: str) -> bool:
    """A record already refused for good, fetched again at the same version: refuse it again
    without fetching a file. Posting a different CID cannot make a publisher's file fetches run
    twice, because the CID posted is never what is fetched."""
    with Session(get_engine()) as s:
        row = s.get(NetRunRow, uri)
        if row is None or row.cid != cid or row.refused_reason is None:
            return False
        reason = row.refused_reason
    _refuse(uri, reason, False, cid)
    return True


def _fail(uri: str, at: atproto.AtUri, error: Exception, cid: str | None) -> None:
    """Stores why an ingest ended, and removes what it mirrored. A record that is not there is
    deleted instead, so posting addresses that hold nothing cannot use up an account's limit. A
    record fetched before and deleted since keeps its row, refused: see `fetched_at`."""
    if cid is None and isinstance(error, atproto.NotFoundError):
        _forget_unfetched(uri)
        return
    reason, retryable = _explain(uri, error)
    _refuse(uri, reason, retryable, cid)
    _drop_stray_mirror(at)


def _drop_stray_mirror(at: atproto.AtUri) -> None:
    """Removes the files an ingest wrote, unless the row they belong to holds a published run.
    DBOS deduplication means no other ingest of this address owns the folder."""
    with Session(get_engine()) as s:
        row = s.get(NetRunRow, str(at))
        if row is not None and row.state in ("accepted", "withdrawn"):
            return
    shutil.rmtree(mirror_dir(at), ignore_errors=True)


def _mark_fetched(uri: str) -> bool:
    """Records that the record was fetched. False when the row is no longer queued."""
    with Session(get_engine()) as s:
        row = s.get(NetRunRow, uri, with_for_update=True)
        if row is None or row.state != "queued":
            return False
        if row.fetched_at is None:
            row.fetched_at = datetime.now(UTC)
            s.commit()
    return True


def _explain(uri: str, error: Exception) -> tuple[str, bool]:
    if isinstance(error, RefusalError):
        return error.reason, error.retryable
    if isinstance(error, atproto.NotFoundError | atproto.MismatchError | atproto.UnsafeError):
        return str(error), False
    if isinstance(error, httpx.HTTPError):
        log.warning("ingest could not reach the PDS", uri=uri, error=repr(error))
        return f"the publisher's PDS could not be reached; {RETRY_NOTE}", True
    if isinstance(error, TimeoutError):
        return f"fetching and checking the run took too long; {RETRY_NOTE}", True
    # A bug here, not the publisher's fault. Left queued, the row would count against
    # ingest_max_queued for ever.
    log.error("ingest failed", uri=uri, exc_info=error)
    return f"the run could not be checked; {RETRY_NOTE}", True


def _forget_unfetched(uri: str) -> None:
    with Session(get_engine()) as s:
        row = s.get(NetRunRow, uri, with_for_update=True)
        if row is not None and row.state == "queued":
            _forget_or_refuse(s, row)
            s.commit()


def _forget_or_refuse(s: Session, row: NetRunRow) -> None:
    """A row of a record the registry never fetched is deleted. A fetched one stays, refused for
    good, because it counts toward its account's daily limit."""
    if row.fetched_at is None:
        s.delete(row)
        return
    row.state, row.reason, row.retryable = "refused", DELETED_RECORD, False
    row.indexed_at = datetime.now(UTC)


def _check_paths(paths: list[str]) -> None:
    if len(set(paths)) != len(paths):
        raise RefusalError("the record names a file twice")
    # code/a and code/a/b.py cannot both be written to a folder.
    folders = {str(parent) for p in paths for parent in PurePosixPath(p).parents}
    clash = sorted(folders & set(paths))
    if clash:
        raise RefusalError(f"{clash[0]!r} is named as a file and as a folder")


def _named_files(at: atproto.AtUri, value: dict) -> list[dict]:
    """The files a run record names, once the record is shown safe to fetch them for."""
    problems = lexicon.validate_record(atproto.RUN, value)
    if problems:
        raise RefusalError("the record is not a valid run record: " + "; ".join(problems[:5]))
    files = value["files"]
    paths = [f["path"] for f in files]
    _check_paths(paths)
    if not {"bundle.json", "events.jsonl"} <= set(paths):
        raise RefusalError("the record must name bundle.json and events.jsonl")
    if files[paths.index("bundle.json")]["blob"]["ref"]["$link"] != at.rkey:
        raise RefusalError("the record key is not the CID of bundle.json")
    for f in files:
        _check_named_file(f)
    total = sum(f["bytes"] for f in files)
    if total > bundles.validate.MAX_BYTES:
        raise RefusalError(
            f"the files total {total} bytes; the limit is {bundles.validate.MAX_BYTES}"
        )
    return files


def _check_named_file(f: dict) -> None:
    expected = bundles.mime_type(f["path"])
    if expected is None:
        raise RefusalError(f"{f['path']!r} is not a path a bundle may hold")
    if f["blob"]["mimeType"] != expected:
        raise RefusalError(f"{f['path']} is declared as {f['blob']['mimeType']}, not {expected}")
    if f["blob"]["size"] != f["bytes"]:
        raise RefusalError(f"{f['path']}: its blob and the record give different sizes")


async def _fetch_files(pds: str, at: atproto.AtUri, value: dict, tmp: Path) -> Path:
    """Fetches every file a run record names into a folder named after the bundle's id, which is
    where the bundle validator expects a bundle to be."""
    staging = tmp / "staging"
    for f in _named_files(at, value):
        data = await atproto.get_blob(pds, at.did, f["blob"]["ref"]["$link"], f["bytes"])
        dest = staging / f["path"]
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    run_dir = tmp / _bundle_id(staging / "bundle.json")
    staging.rename(run_dir)
    return run_dir


def _bundle_id(path: Path) -> str:
    try:
        bundle_id = json.loads(path.read_bytes()).get("id")
    except (ValueError, AttributeError):
        raise RefusalError("bundle.json is not a JSON object") from None
    if not isinstance(bundle_id, str) or not bundles.RUN_ID.fullmatch(bundle_id):
        raise RefusalError("bundle.json has no valid id")
    return bundle_id


def _checked_bundle(run_dir: Path, value: dict) -> dict:
    problems = bundles.bundle_problems(run_dir)
    if problems:
        raise RefusalError("the run failed the gate: " + bundles.summary(problems))
    bundle = json.loads((run_dir / "bundle.json").read_text())
    problems = bundles.publishing_problems(bundle) + bundles.agreement(value, bundle)
    if problems:
        raise RefusalError("; ".join(problems))
    return bundle


async def _evidence_gate(run_dir: Path) -> None:
    """Runs the evidence gate in its own process, off the event loop. A refusal here may be
    tried again: the gate is a heuristic that changes between releases, and a node on a newer one
    may have attested a run this registry's gate refuses."""
    try:
        problems, left_out = await asyncio.to_thread(bundles.evidence_problems_bounded, run_dir)
    except (bundles.GateTimeoutError, bundles.GateError) as e:
        log.warning("evidence gate failed", run=run_dir.name, error=repr(e))
        raise RefusalError(
            f"the evidence gate could not finish; {RETRY_NOTE}", retryable=True
        ) from None
    if problems:
        raise RefusalError(
            "the run failed the evidence gate: " + bundles.summary(problems, left_out),
            retryable=True,
        )


def _mirror(run_dir: Path, at: atproto.AtUri) -> None:
    dest = mirror_dir(at)
    if dest.exists():
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(run_dir, dest)


def _accept(at: atproto.AtUri, record: atproto.Record, bundle: dict) -> bool:
    """Stores an accepted run. False when the row is no longer queued, so a late ingest never
    replaces a run another one settled."""
    with Session(get_engine()) as s:
        row = s.get(NetRunRow, str(at), with_for_update=True)
        if row is None or row.state != "queued":
            return False
        row.state, row.reason, row.retryable = "accepted", None, False
        row.refused_reason = None
        row.cid, row.record, row.node = record.cid, record.value, bundle["node"]
        extra = {"key": at.key, "license": bundle["license"], "node": bundle["node"]}
        row.summary = bundles.index.summary(bundle) | extra
        row.fork_of = (record.value.get("forkOf") or {}).get("uri")
        row.reproduces = (record.value.get("reproduces") or {}).get("uri")
        row.indexed_at = datetime.now(UTC)
        s.commit()
    return True


def _refuse(uri: str, reason: str, retryable: bool, cid: str | None) -> bool:
    """Stores a refusal, with the version it was made for when one was fetched. False when the
    row is no longer queued."""
    with Session(get_engine()) as s:
        row = s.get(NetRunRow, uri, with_for_update=True)
        if row is None or row.state != "queued":
            return False
        row.state, row.reason, row.retryable = "refused", reason, retryable
        row.refused_reason = None
        if cid is not None:
            row.cid = cid
            row.refused_reason = None if retryable else reason
        row.indexed_at = datetime.now(UTC)
        s.commit()
    return True


async def ingest_attestation(uri: str) -> None:
    """Stores an attestation from a trusted node, or forgets one its node deleted. Attestations
    from any other account are ignored."""
    at = atproto.parse_uri(uri)
    if at.collection != atproto.ATTESTATION or at.did not in trusted_nodes():
        return
    try:
        record = await atproto.get_record(await atproto.pds_for(at.did), at)
    except atproto.NotFoundError:
        forget_attestation(uri)
        return
    except (atproto.MismatchError, atproto.UnsafeError, httpx.HTTPError) as e:
        log.warning("attestation check failed", uri=uri, error=repr(e))
        return
    if lexicon.validate_record(atproto.ATTESTATION, record.value):
        return
    v = record.value
    with Session(get_engine()) as s:
        row = s.get(NetAttestationRow, uri) or NetAttestationRow(uri=uri)
        row.node, row.cid = at.did, record.cid
        row.subject_uri, row.subject_cid = v["subject"]["uri"], v["subject"]["cid"]
        row.checks, row.harness_version = v["checks"], v["harnessVersion"]
        row.indexed_at = datetime.now(UTC)
        s.add(row)
        s.commit()


def forget_attestation(uri: str) -> None:
    with Session(get_engine()) as s:
        row = s.get(NetAttestationRow, uri)
        if row is not None:
            s.delete(row)
            s.commit()


async def check_attestation(run_uri: str) -> bool:
    """Looks for the run's attestation at its fixed address: the node's DID and the run's record
    key. True when there is nothing left to wait for."""
    with Session(get_engine()) as s:
        row = s.get(NetRunRow, run_uri)
        if row is None or row.state != "accepted" or not row.node:
            return True
        node = row.node
    await ingest_attestation(f"at://{node}/{atproto.ATTESTATION}/{atproto.parse_uri(run_uri).rkey}")
    with Session(get_engine()) as s:
        state, _ = attestation_state(s, s.get(NetRunRow, run_uri), datetime.now(UTC))
    return state != "awaiting"


def withdraw(uri: str, publisher_deleted: bool = False) -> None:
    """Applies a deleted run record. An accepted run shrinks to its stub and keeps code/; a run
    that was never accepted is forgotten, or refused when the registry fetched its record."""
    at = atproto.parse_uri(uri)
    with Session(get_engine()) as s:
        row = s.get(NetRunRow, uri, with_for_update=True)
        if row is None:
            return
        row.publisher_deleted = row.publisher_deleted or publisher_deleted
        if row.state in ("queued", "refused"):
            _forget_or_refuse(s, row)
            s.commit()
            shutil.rmtree(mirror_dir(at), ignore_errors=True)
            return
        if row.state == "accepted":
            mirror = mirror_dir(at)
            row.stub = bundles.stub(json.loads((mirror / "bundle.json").read_text()))
            row.state, row.withdrawn_at = "withdrawn", datetime.now(UTC)
        s.commit()
    # After the commit, and run again for a row already withdrawn: a failure here leaves a
    # withdrawn row, and the next withdrawal finishes the cleanup.
    _keep_only_code(mirror_dir(at))


def _keep_only_code(mirror: Path) -> None:
    if not mirror.is_dir():
        return
    # ponytail: no dated dataset release exists yet. Once one does, a run in a release keeps its
    # full bytes here.
    for child in mirror.iterdir():
        if child.name == "code":
            continue
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()


def withdraw_account(did: str) -> None:
    """Applies a deleted account: every run of it is withdrawn and the stubs stop naming it."""
    with Session(get_engine()) as s:
        uris = s.scalars(select(NetRunRow.uri).where(NetRunRow.did == did)).all()
        # A deleted node can no longer vouch for what it attested.
        s.execute(delete(NetAttestationRow).where(NetAttestationRow.node == did))
        s.commit()
    for uri in uris:
        withdraw(uri, publisher_deleted=True)
