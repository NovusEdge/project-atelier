"""The GPU box's life cycle. The API creates the box when a run needs it, sets it up, lets it take
jobs once doctor passes on it, and deletes it after GPU_IDLE_MINUTES without a job.

GPU_BOX_COMMAND creates and deletes the instance, and is the only part that knows the cloud
(infra/gpu/box.py on Verda): `up NAME` prints {"id", "host"} and exits 3 while nothing is in
stock, and `down NAME` deletes the instance and keeps the cache volume. With GPU_BOX_COMMAND
empty, the box is the fixed one at GPU_HOST, which the API neither creates nor deletes.

The idle clock is `busy_at`, kept here: an approval, a run asking for the box, a keep-warm request
and a probe that finds a job running or recent work each move it forward. The box cannot end its
own billing: it holds no cloud key, and Verda bills a shut-down instance.
"""

import asyncio
import io
import json
import shlex
import tarfile
import tempfile
import time
from asyncio.subprocess import PIPE, STDOUT
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

import structlog
from dbos import DBOS, SetWorkflowID
from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import or_, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app import board, jobtokens, plans, tracks
from app.config import get_settings
from app.db import get_engine
from app.llm import SHARES_PER_GPU
from app.models import GpuBoxRow, RunRow, TrackRow, aware, now
from app.schemas import GpuBox, KeepWarm
from app.web_proxy import check_token

log = structlog.get_logger()

INFRA = Path(__file__).resolve().parents[2] / "infra" / "gpu"
# What setup.sh needs beside it on the box. The images/ folder goes as well.
BOX_FILES = (
    "setup.sh",
    "slurm-setup.sh",
    "run-job",
    "jobtoken.py",
    "doctor.py",
    "images.py",
    "images.json",
    "prep_tinystories.py",
)
SETUP = "bash /root/atelier-gpu/setup.sh /root/atelier-gpu/ph.pub /root/atelier-gpu/job.secret"
UNPACK = "rm -rf /root/atelier-gpu && mkdir /root/atelier-gpu && tar -xf - -C /root/atelier-gpu"
NO_STOCK = 3  # the box command's exit code while no instance type is in stock
STOCK_WAIT_S = 20 * 60
STOCK_RETRY_S = 60
UP_TIMEOUT_S = 20 * 60  # box.py up waits up to 15 minutes for `running`
SSH_WAIT_S = 5 * 60
SSH_RETRY_S = 10
SETUP_TIMEOUT_S = 45 * 60  # on an empty volume setup.sh pulls and builds about 60 GB
PROBE_S = 60
UNANSWERED_PROBES = 10
FAILURE_HOLD = timedelta(minutes=30)
RUN_CAP = timedelta(hours=2)  # a run that never settles stops holding the box after this

owner_router = APIRouter(prefix="/api/gpu")
vm_router = APIRouter(prefix="/api/runs", include_in_schema=False)


class BoxError(Exception):
    pass


def managed() -> bool:
    return bool(get_settings().gpu_box_command)


def _name(generation: int) -> str:
    return f"atelier-gpu-{generation}"


def _held(row: GpuBoxRow, at: datetime) -> bool:
    """A box that failed is not tried again for FAILURE_HOLD: a fault that fails every boot would
    otherwise bill a boot for every GPU job a run sends."""
    if not row.error or row.ended_at is None:
        return False
    return at - aware(row.ended_at) < FAILURE_HOLD


async def wake() -> GpuBoxRow:
    """Moves the idle clock to now, and claims a new box when there is none. Returns the row."""
    with Session(get_engine(), expire_on_commit=False) as s:
        row = s.get(GpuBoxRow, "box", with_for_update=True)
        if row is None:
            # ponytail: two first-ever wakes at the same moment fail one on the primary key;
            # its caller asks again and finds the row.
            row = GpuBoxRow(id="box", generation=0, state="off", misses=0)
            s.add(row)
        at = now()
        row.busy_at = at
        claimed = row.state == "off" and not _held(row, at)
        if claimed:
            row.generation += 1
            row.state, row.started_at, row.misses = "starting", at, 0
            row.host = row.host_key = row.error = row.doctor = None
            row.ready_at = row.ended_at = None
            row.run_ids = []
        s.commit()
    if claimed:
        await _start_workflow(row.generation)
    return row


async def _start_workflow(generation: int) -> None:
    await _launch(f"gpubox-{generation}", box_workflow, generation)


async def _launch(workflow_id: str, workflow, generation: int) -> None:
    if not get_settings().dbos_enabled:
        return
    with SetWorkflowID(workflow_id):
        await DBOS.start_workflow_async(workflow, generation)


async def _status(workflow_id: str) -> str | None:
    if not get_settings().dbos_enabled:
        return None
    found = await DBOS.get_workflow_status_async(workflow_id)
    return found.status if found else None


async def wake_for(plan: dict) -> None:
    """Starts the box for an approved plan with GPU time. A failure here must not undo the
    approval: the run's first GPU job asks for the box again."""
    if not (managed() and plans.needs_gpu(plan)):
        return
    try:
        await wake()
    except Exception:  # noqa: BLE001 - logged; the run asks again
        log.exception("starting the GPU box for an approved plan failed")


async def keep_warm(hours: int) -> None:
    """Holds the box up for `hours` from now whatever the idle clock says, starting it if it is
    off; 0 hands it back to the idle clock. A box that failed is still held back for FAILURE_HOLD:
    the switch is open to anyone who reaches the site, and must not buy a boot per request."""
    if hours:
        await wake()
    until = now() + timedelta(hours=hours) if hours else None
    with Session(get_engine()) as s:
        s.execute(update(GpuBoxRow).where(GpuBoxRow.id == "box").values(keep_warm_until=until))
        s.commit()


def collect_target() -> tuple[str, str]:
    """Where collect_step copies a run's outputs from: the ssh target and its known_hosts line,
    or ("", "") while no box is up. Holds a ready box for another idle period."""
    if not managed():
        return get_settings().gpu_host, ""
    with Session(get_engine()) as s:
        row = s.get(GpuBoxRow, "box")
        if row is None or row.state != "ready":
            return "", ""
        row.busy_at = now()
        s.commit()
        return f"ph@{row.host}", f"{row.host} {row.host_key}"


def note_run(run_id: str) -> None:
    """A run asked for the box: it is not deleted until the run has copied its outputs."""
    with Session(get_engine()) as s:
        row = s.get(GpuBoxRow, "box", with_for_update=True)
        if row is not None and run_id not in (row.run_ids or []):
            row.run_ids = [*(row.run_ids or []), run_id]
            s.commit()


def release_run(run_id: str) -> None:
    with Session(get_engine()) as s:
        row = s.get(GpuBoxRow, "box", with_for_update=True)
        if row is not None and run_id in (row.run_ids or []):
            row.run_ids = [r for r in row.run_ids if r != run_id]
            s.commit()


def _runs_still_collecting(row: GpuBoxRow) -> bool:
    """Whether a run that used the box has not finished its collect step. A run that never settled,
    or was deleted, stops counting half an hour after it ended or was last seen, so a lost
    release cannot hold the box up for good."""
    at = now()
    with Session(get_engine()) as s:
        for run_id in row.run_ids or []:
            run = s.get(RunRow, run_id)
            if run is None:
                continue
            ended = aware(run.ended_at) or aware(run.started_at) + RUN_CAP
            if at - ended < FAILURE_HOLD:
                return True
    return False


def _box(generation: int) -> GpuBoxRow:
    with Session(get_engine()) as s:
        row = s.get(GpuBoxRow, "box")
    if row is None or row.generation != generation:
        raise BoxError(f"box {generation} is no longer the current one")
    return row


def _set(generation: int, **values) -> None:
    with Session(get_engine()) as s:
        current = (GpuBoxRow.id == "box", GpuBoxRow.generation == generation)
        s.execute(update(GpuBoxRow).where(*current).values(**values))
        s.commit()


async def _provider(verb: str, name: str, timeout: float) -> tuple[int, str, str]:
    command = [*shlex.split(get_settings().gpu_box_command), verb, name]
    proc = await asyncio.create_subprocess_exec(*command, stdout=PIPE, stderr=PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise BoxError(f"`{verb} {name}` took longer than {timeout:.0f} s") from None
    return proc.returncode, out.decode(errors="replace"), err.decode(errors="replace")


def _key_file(folder: str, name: str, key: str) -> Path:
    """A private key as OpenSSH reads it: .env loaders strip the final newline it needs."""
    path = Path(folder) / name
    path.write_text(key.strip() + "\n")
    path.chmod(0o600)
    return path


async def _ssh(
    target: str,
    key: Path,
    known: Path,
    command: str,
    *,
    timeout: float,
    stdin: bytes = b"",
    first_contact: bool = False,
) -> tuple[int, str]:
    """One command on the box. Each box has its own known_hosts file: Verda hands a new box an
    address an old box had, and a shared file would refuse the new box's key."""
    checking = "accept-new" if first_contact else "yes"
    args = ["ssh", "-i", str(key), "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes"]
    args += ["-o", "ConnectTimeout=15", "-o", f"UserKnownHostsFile={known}"]
    args += ["-o", "HashKnownHosts=no", "-o", "HostKeyAlgorithms=ssh-ed25519"]
    args += ["-o", f"StrictHostKeyChecking={checking}"]
    args += ["-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4", target, command]
    proc = await asyncio.create_subprocess_exec(*args, stdin=PIPE, stdout=PIPE, stderr=STDOUT)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(stdin), timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise BoxError(f"ssh `{command.split()[0]}` took longer than {timeout:.0f} s") from None
    return proc.returncode, out.decode(errors="replace")


async def _ask(row: GpuBoxRow, verb: str, timeout: float) -> dict:
    """run-job's answer to `doctor` or `status`, asked as ph with the box's recorded host key."""
    with tempfile.TemporaryDirectory() as tmp:
        key = _key_file(tmp, "ph", get_settings().gpu_ssh_private_key.get_secret_value())
        known = Path(tmp) / "known_hosts"
        known.write_text(f"{row.host} {row.host_key}\n")
        code, out = await _ssh(f"ph@{row.host}", key, known, verb, timeout=timeout)
    lines = out.strip().splitlines()
    try:
        answer = json.loads(lines[-1]) if lines else None
    except ValueError:
        answer = None
    if not isinstance(answer, dict):
        raise BoxError(f"run-job {verb} gave no JSON object (exit {code}): {out[-300:]}")
    return answer


def setup_bundle(ph_public_key: str, job_secret: str) -> bytes:
    """setup.sh, the files it needs, ph's public key and the job secret, as one tar for the box."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name in (*BOX_FILES, "images"):
            tar.add(INFRA / name, arcname=name)
        for name, text, mode in (
            ("ph.pub", ph_public_key, 0o644),
            ("job.secret", job_secret, 0o400),
        ):
            data = (text.strip() + "\n").encode()
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), mode
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


async def _public_key(private_key: str) -> str:
    with tempfile.TemporaryDirectory() as tmp:
        key = _key_file(tmp, "ph", private_key)
        proc = await asyncio.create_subprocess_exec(
            "ssh-keygen", "-y", "-f", str(key), stdout=PIPE, stderr=PIPE
        )
        out, _ = await proc.communicate()
    if proc.returncode != 0:
        raise BoxError("ssh-keygen cannot read GPU_SSH_PRIVATE_KEY")
    return out.decode().strip()


async def start(generation: int) -> None:
    """Creates the instance, waiting out a lack of stock for up to STOCK_WAIT_S."""
    st = get_settings()
    if not jobtokens.ready():
        raise BoxError("JOB_TOKEN_SECRET must be set: the box runs no job without it")
    keys = (st.gpu_ssh_private_key, st.gpu_admin_ssh_private_key)
    if not all(k.get_secret_value() for k in keys):
        raise BoxError("GPU_SSH_PRIVATE_KEY and GPU_ADMIN_SSH_PRIVATE_KEY must both be set")
    for key in keys:  # before the instance bills, not after
        await _public_key(key.get_secret_value())
    deadline = time.monotonic() + STOCK_WAIT_S
    code, out, err = await _provider("up", _name(generation), UP_TIMEOUT_S)
    while code == NO_STOCK and time.monotonic() < deadline:
        await asyncio.sleep(STOCK_RETRY_S)
        code, out, err = await _provider("up", _name(generation), UP_TIMEOUT_S)
    if code != 0:
        raise BoxError(err.strip()[-300:] or f"the box command exited {code}")
    _set(generation, host=json.loads(out)["host"])


async def _reachable(target: str, key: Path, known: Path) -> None:
    """Waits for sshd on a box that has just reached `running`, recording its host key."""
    deadline = time.monotonic() + SSH_WAIT_S
    while True:
        code, out = await _ssh(target, key, known, "true", timeout=60, first_contact=True)
        if code == 0:
            return
        if time.monotonic() > deadline:
            raise BoxError(f"{target} refused ssh for {SSH_WAIT_S // 60} minutes: {out[-200:]}")
        await asyncio.sleep(SSH_RETRY_S)


async def prepare(generation: int) -> None:
    """Copies setup.sh and its files to the box and runs it as root. The first connection records
    the box's host key, which every later one, the API's and the workspaces', must match."""
    st = get_settings()
    root = f"root@{_box(generation).host}"
    public_key = await _public_key(st.gpu_ssh_private_key.get_secret_value())
    bundle = setup_bundle(public_key, st.job_token_secret.get_secret_value())
    with tempfile.TemporaryDirectory() as tmp:
        admin = _key_file(tmp, "admin", st.gpu_admin_ssh_private_key.get_secret_value())
        known = Path(tmp) / "known_hosts"
        await _reachable(root, admin, known)
        code, out = await _ssh(
            root, admin, known, UNPACK, stdin=bundle, timeout=120, first_contact=True
        )
        if code == 0:
            code, out = await _ssh(
                root, admin, known, SETUP, timeout=SETUP_TIMEOUT_S, first_contact=True
            )
        host_key = " ".join(known.read_text().split()[1:3])
    _set(generation, host_key=host_key)
    if code != 0:
        raise BoxError(f"setting up the box failed (exit {code}): {out[-500:]}")


async def check(generation: int) -> None:
    """Runs doctor through run-job. A box that passes is ready, and its idle clock starts now."""
    report = await _ask(_box(generation), "doctor", timeout=300)
    if report.get("passed") is not True:
        _set(generation, doctor=report)
        problems = "; ".join(str(p) for p in report.get("problems") or ["no problem named"])
        raise BoxError(f"doctor: {problems}")
    at = now()
    _set(generation, doctor=report, state="ready", ready_at=at, busy_at=at)


def _missed(generation: int) -> bool:
    with Session(get_engine()) as s:
        row = s.get(GpuBoxRow, "box")
        row.misses += 1
        gone = row.misses >= UNANSWERED_PROBES
        if gone:
            row.state = "stopping"
            row.error = f"the box did not answer for {UNANSWERED_PROBES} probes in a row"
        s.commit()
    return gone


def _seen(status: dict) -> None:
    """Moves the idle clock to the box's last work: now while a job runs, else as many seconds
    ago as run-job last saw a job or a copy."""
    at = now()
    jobs, quiet = status.get("jobs"), status.get("idle_seconds")
    worked = None
    if isinstance(jobs, int) and jobs > 0:
        worked = at
    elif isinstance(quiet, int | float) and quiet >= 0:
        worked = at - timedelta(seconds=quiet)
    box = GpuBoxRow.id == "box"
    with Session(get_engine()) as s:
        s.execute(update(GpuBoxRow).where(box).values(misses=0))
        if worked is not None:
            # Conditional, so that a run asking for the box between the read and this write keeps
            # its newer busy_at: the clock only moves forward.
            later = or_(GpuBoxRow.busy_at.is_(None), GpuBoxRow.busy_at < worked)
            s.execute(update(GpuBoxRow).where(box, later).values(busy_at=worked))
        s.commit()


def _claim_stop(generation: int) -> bool:
    """Marks a quiet box for deletion in one conditional update: a run that asks for the box at
    the same moment moves busy_at past the cutoff, and the update then changes nothing. A box that
    a run is still collecting from is not quiet."""
    if _runs_still_collecting(_box(generation)):
        return False
    at = now()
    cutoff = at - timedelta(minutes=get_settings().gpu_idle_minutes)
    cold = or_(GpuBoxRow.keep_warm_until.is_(None), GpuBoxRow.keep_warm_until <= at)
    with Session(get_engine()) as s:
        quiet = (GpuBoxRow.generation == generation, GpuBoxRow.state == "ready")
        claimed = s.execute(
            update(GpuBoxRow)
            .where(GpuBoxRow.id == "box", *quiet, GpuBoxRow.busy_at <= cutoff, cold)
            .values(state="stopping")
        ).rowcount
        s.commit()
    return claimed == 1


async def _probe(generation: int) -> bool:
    box = _box(generation)
    try:
        status = await _ask(box, "status", timeout=60)
    except BoxError:
        return _missed(generation)
    _seen(status)
    return _claim_stop(generation)


async def probe(generation: int) -> bool:
    """One look at a ready box. True once it should be deleted: quiet for GPU_IDLE_MINUTES and
    not kept warm, or silent for UNANSWERED_PROBES probes in a row. Only a failed look at the box
    counts as silence: a database error is asked again next minute, so that a Postgres restart
    never deletes a box that is running a job."""
    try:
        return await _probe(generation)
    except SQLAlchemyError:
        log.exception("probing the GPU box failed, asking again", box=_name(generation))
        return False


DELETE_FAILED = "deleting the box failed"


async def stop(generation: int) -> bool:
    """Deletes the instance and keeps the cache volume. False when it did not work, whatever the
    reason: the workflow asks again, because a box left up bills by the hour. A delete that
    works clears the error an earlier failed delete wrote, so the 30-minute hold follows only a
    failed create or a delete that never worked."""
    try:
        _set(generation, state="stopping")
        code, _, err = await _provider("down", _name(generation), timeout=300)
        if code == 0:
            _set(generation, state="off", ended_at=now(), host=None, host_key=None, misses=0)
            _forget_delete_failure(generation)
            return True
    except Exception as e:  # noqa: BLE001 - a missing command or a database error is retried too
        code, err = -1, f"{type(e).__name__}: {e}"
    log.warning("deleting the GPU box failed", box=_name(generation), code=code, error=err[-300:])
    _try_note(generation, f"{DELETE_FAILED} (exit {code}): {err[-200:]}")
    return False


def _forget_delete_failure(generation: int) -> None:
    with Session(get_engine()) as s:
        current = (GpuBoxRow.id == "box", GpuBoxRow.generation == generation)
        written_by_delete = GpuBoxRow.error.like(f"{DELETE_FAILED}%")
        s.execute(update(GpuBoxRow).where(*current, written_by_delete).values(error=None))
        s.commit()


def note_failure(generation: int, message: str) -> None:
    _set(generation, error=message[:500])


def _try_note(generation: int, message: str) -> None:
    """Shows the owner why the box is still up, unless an earlier failure already says why."""
    try:
        with Session(get_engine()) as s:
            current = (GpuBoxRow.id == "box", GpuBoxRow.generation == generation)
            s.execute(
                update(GpuBoxRow)
                .where(*current, GpuBoxRow.error.is_(None))
                .values(error=message[:500])
            )
            s.commit()
    except Exception:  # noqa: BLE001 - the note is for the owner; the delete matters more
        log.exception("recording the GPU box's error failed")


# DBOS registers steps by function name, and workflows.py already has a stop_step: hence box_.
@DBOS.step()
async def box_start_step(generation: int) -> None:
    await start(generation)


@DBOS.step()
async def box_prepare_step(generation: int) -> None:
    await prepare(generation)


@DBOS.step()
async def box_check_step(generation: int) -> None:
    await check(generation)


@DBOS.step()
async def box_probe_step(generation: int) -> bool:
    return await probe(generation)


@DBOS.step()
async def box_note_step(generation: int, message: str) -> None:
    _try_note(generation, message)


@DBOS.step()
async def box_stop_step(generation: int) -> bool:
    return await stop(generation)


@DBOS.step(retries_allowed=True, max_attempts=5)  # a read: safe to repeat
async def box_state_step(generation: int) -> str:
    return _box(generation).state


@DBOS.workflow()
async def box_workflow(generation: int) -> None:
    try:
        await box_start_step(generation)
        await box_prepare_step(generation)
        await box_check_step(generation)
        while not await box_probe_step(generation):
            await DBOS.sleep_async(PROBE_S)
    except Exception as e:  # noqa: BLE001 - a box that cannot come up is deleted all the same
        await box_note_step(generation, f"{type(e).__name__}: {e}")
    while not await box_stop_step(generation):
        await DBOS.sleep_async(PROBE_S)


@DBOS.workflow()
async def adopt_workflow(generation: int) -> None:
    """Takes over a box whose own workflow ended in ERROR or CANCELLED, or was lost: a box that is
    ready goes back to the idle clock, so one that is idle is deleted at the first probe; one that
    never became ready, or is already stopping, is deleted. Like the box's own workflow, an
    unexpected exception ends in a delete attempt."""
    await _adopt_box(generation)


async def _sleep() -> None:
    await DBOS.sleep_async(PROBE_S)


async def _adopt_box(generation: int) -> None:
    try:
        state = await box_state_step(generation)
        if state == "ready":
            while not await box_probe_step(generation):
                await _sleep()
        elif state == "starting":
            await box_note_step(generation, "the box's workflow ended before the box was ready")
    except Exception as e:  # noqa: BLE001 - a box nobody can read is deleted all the same
        await box_note_step(generation, f"{type(e).__name__}: {e}")
    while not await box_stop_step(generation):
        await _sleep()


@DBOS.step()
async def box_sweep_step() -> None:
    await resume()


@DBOS.workflow()
async def box_sweep(scheduled_time: datetime, context: object) -> None:
    """Every SWEEP_CRON: a box workflow that ends in ERROR or CANCELLED after start-up, when the
    start-up sweep has already looked, is adopted within minutes. Safe to overlap: the adoption
    ids are fixed per generation, and DBOS runs an id once."""
    await box_sweep_step()


SWEEP_CRON = "0 */5 * * * *"  # six fields, seconds first


async def schedule_sweep() -> None:
    if managed() and get_settings().dbos_enabled:
        await DBOS.apply_schedules_async(
            [{"schedule_name": "gpu-box-sweep", "workflow_fn": box_sweep, "schedule": SWEEP_CRON}]
        )


LOST = ("ERROR", "CANCELLED", "MAX_RECOVERY_ATTEMPTS_EXCEEDED")


async def resume() -> None:
    """Start-up sweep for a box that is not off. A box claimed just before the API stopped has no
    workflow yet, and gets its own. DBOS resumes a running workflow itself, and the fixed id makes
    this a no-op then. A workflow that ended in ERROR or CANCELLED, or a ready box whose workflow
    is gone, would leave the box billing with nothing to delete it (DBOS never runs an id twice),
    so a fresh workflow under a new id adopts the box."""
    if not managed():
        return
    with Session(get_engine()) as s:
        row = s.get(GpuBoxRow, "box")
    if row is None or row.state == "off":
        return
    status = await _status(f"gpubox-{row.generation}")
    if status is None and row.state == "starting":
        await _start_workflow(row.generation)
    elif status is None or status in LOST:
        await _adopt(row.generation)


async def _adopt(generation: int) -> None:
    attempt = 1
    while True:
        workflow_id = f"gpubox-{generation}-adopt-{attempt}"
        status = await _status(workflow_id)
        if status is None:
            await _launch(workflow_id, adopt_workflow, generation)
            return
        if status not in LOST:
            return  # an earlier adoption is still running, or finished
        attempt += 1


def status_out() -> GpuBox:
    st = get_settings()
    if not managed():
        state = "ready" if st.gpu_host else "off"
        return GpuBox(managed=False, state=state, idle_minutes=st.gpu_idle_minutes)
    with Session(get_engine()) as s:
        row = s.get(GpuBoxRow, "box")
    if row is None:
        return GpuBox(managed=True, state="off", idle_minutes=st.gpu_idle_minutes)
    return GpuBox(
        managed=True,
        state=row.state,
        generation=row.generation,
        ready_at=aware(row.ready_at),
        busy_at=aware(row.busy_at),
        idle_minutes=st.gpu_idle_minutes,
        keep_warm_until=aware(row.keep_warm_until),
        problems=[str(p) for p in (row.doctor or {}).get("problems", [])],
        error=row.error,
    )


@owner_router.get("")
def gpu_box() -> GpuBox:
    return status_out()


@owner_router.put("/keep-warm")
async def keep_gpu_warm(body: KeepWarm) -> GpuBox:
    """Holds the GPU box up for a demo, for at most 12 hours. 0 hands it back to the idle clock."""
    if not managed():
        raise HTTPException(409, "a fixed box at GPU_HOST: the API cannot start it")
    await keep_warm(body.hours)
    return status_out()


MIN_JOB_S = 60  # a job with less time than this is not worth a box start


class GpuAsk(BaseModel):
    experiment: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    job: str = Field(pattern=r"^J[0-9]{1,9}$")
    shares: int | None = Field(None, ge=1, le=SHARES_PER_GPU)  # None: all the track may hold


def _owner(run: RunRow, exp: str) -> str | None:
    planned = {e: t["id"] for t in run.plan.get("tracks") or [] for e in t["experiments"]}
    return planned.get(exp) or tracks.unplanned_owner(exp)


def _refusal(run: RunRow, track: TrackRow, ask: GpuAsk) -> str | None:
    """Why the track may not send this job, or None. The box keeps one folder per run and
    experiment, so an experiment is its planned track's, or the track its unplanned id names."""
    if track.gpu_shares == 0:
        return f"track {track.id} holds no GPU shares"
    if (ask.shares or track.gpu_shares) > track.gpu_shares:
        return (
            f"track {track.id} may hold up to {track.gpu_shares} GPU shares at once; ask for fewer"
        )
    owner = _owner(run, ask.experiment)
    if owner is None:
        return f"{ask.experiment} is not in the plan; an unplanned experiment is {track.id}E<n>"
    if owner != track.id:
        return f"{ask.experiment} belongs to track {owner}"
    if _timeout(run, track) < MIN_JOB_S:
        return "the run's GPU budget is spent"
    return None


def _timeout(run: RunRow, track: TrackRow) -> int:
    """From the track's cap, not this job's shares: the track's jobs together may hold the cap, so
    together they spend at most what the run has left."""
    return jobtokens.job_timeout(run.gpu_budget_seconds - run.gpu_seconds, track.gpu_shares)


def _tokens(run: RunRow, track: TrackRow, ask: GpuAsk) -> dict:
    shares = ask.shares or track.gpu_shares
    timeout = _timeout(run, track)
    token = jobtokens.job(
        run.id, track.id, ask.experiment, ask.job, shares, track.gpu_shares, timeout
    )
    fetch = jobtokens.fetch(run.id, ask.experiment)
    return {"token": token, "fetch": fetch, "shares": shares, "timeout": timeout}


async def _where(run_id: str, tokens) -> JSONResponse:
    """The box's ssh target and known_hosts line with the tokens `tokens()` mints once it is
    ready; 202 while it starts (asking starts it); 503 while a failed box is held back."""
    if not managed():
        return JSONResponse({"host": get_settings().gpu_host, "known_host": "", **tokens()})
    row = await wake()
    note_run(run_id)
    if row.state == "ready":
        where = {"host": f"ph@{row.host}", "known_host": f"{row.host} {row.host_key}"}
        return JSONResponse({**where, **tokens()})
    if row.state == "off":
        again = aware(row.ended_at) + FAILURE_HOLD
        # The raw error stays in GET /api/gpu: it holds provider tooling output.
        detail = f"the GPU box failed to start. Another can start at {again:%H:%M} UTC"
        return JSONResponse({"detail": detail}, status_code=503)
    detail = f"the GPU box is {row.state}"
    return JSONResponse({"state": row.state, "detail": detail}, status_code=202)


@vm_router.post("/{run_id}/gpu")
async def box_for_run(
    run_id: str, ask: GpuAsk, authorization: str | None = Header(None)
) -> JSONResponse:
    """Where a track's GPU job goes and the tokens it runs with: 200 with the box's ssh target, its
    known_hosts line, a job token and a fetch token; 202 while the box starts (asking starts it);
    403 with the reason this job may not go; 503 while a failed box is held back."""
    token = (authorization or "").removeprefix("Bearer ").strip()
    with Session(get_engine(), expire_on_commit=False) as s:
        track = check_token(s, run_id, token)
        # After the token: an unauthenticated caller learns nothing of how the API is set up.
        if not jobtokens.ready():
            raise HTTPException(503, "JOB_TOKEN_SECRET is not set: the GPU box takes no job")
        # Run row, then track row, the order supervise.py and compute.py lock in. The track is
        # read again under the lock so its shares are current.
        run = s.get(RunRow, run_id, with_for_update=True, populate_existing=True)
        track = s.get(TrackRow, (run_id, track.id), with_for_update=True, populate_existing=True)
        why = _refusal(run, track, ask)
        s.commit()
    if why:
        raise HTTPException(403, why)
    return await _where(run_id, lambda: _tokens(run, track, ask))


class DataAsk(BaseModel):
    name: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    use: Literal["put", "get", "done"]
    text: str | None = Field(None, max_length=4000)


def _data_refusal(s: Session, run: RunRow, ask: DataAsk) -> str | None:
    if not plans.needs_gpu(run.plan):
        return "this run has no GPU box, and datasets between tracks live on it"
    posted = board.named(s, run.id, ask.name) is not None
    if ask.use != "get" and posted:
        return f"the dataset {ask.name} is already on the board"
    if ask.use == "get" and not posted:
        return f"no track has posted the dataset {ask.name} yet"
    return None


def _on_the_board(s: Session, run_id: str, track: TrackRow, ask: DataAsk) -> JSONResponse:
    """Posts a dataset the track has put on the box. This is the only way a dataset reaches the
    board, so no name is taken without a put behind it. A put whose post then fails leaves files
    the box will not take a second time: the track uses another name."""
    body = board.PostIn(kind="dataset", text=ask.text or ask.name, name=ask.name)
    try:
        row = board.add(s, run_id, track.id, body)
        s.commit()
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    except IntegrityError as e:  # a concurrent done took the name: the board's unique (run, name)
        raise HTTPException(403, f"the dataset {ask.name} is already on the board") from e
    return JSONResponse(board.out(row), status_code=201)


@vm_router.post("/{run_id}/data")
async def data_for_run(
    run_id: str, ask: DataAsk, authorization: str | None = Header(None)
) -> JSONResponse:
    """Where a track puts a dataset for other tracks, or gets one back, and the token to do it;
    and, once the files are on the box, the post that tells the other tracks."""
    token = (authorization or "").removeprefix("Bearer ").strip()
    with Session(get_engine()) as s:
        track = check_token(s, run_id, token)
        # The run row first: it serializes the name check against a concurrent done.
        run = s.get(RunRow, run_id, with_for_update=True, populate_existing=True)
        why = _data_refusal(s, run, ask)
        if why:
            raise HTTPException(403, why)
        if ask.use == "done":
            return _on_the_board(s, run_id, track, ask)
    # After the token: an unauthenticated caller learns nothing of how the API is set up.
    if not jobtokens.ready():
        raise HTTPException(503, "JOB_TOKEN_SECRET is not set: the GPU box takes no data")
    return await _where(run_id, lambda: {"token": jobtokens.data(run_id, ask.name, ask.use)})
