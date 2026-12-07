"""Durable workflows (DBOS). Workflow bodies hold no I/O; every call to the outside is a step,
and every step is safe to re-run after a restart. What the run's steps do is in supervise.py."""

import asyncio

import structlog
from dbos import DBOS
from sqlalchemy.orm import Session

from app import artifacts, gpubox, jobtokens, lead, supervise
from app.config import get_settings
from app.db import get_engine
from app.models import RunRow

log = structlog.get_logger()


@DBOS.step()
async def reconcile_step(run_id: str) -> list[int]:
    return await supervise.reconcile(run_id)


@DBOS.step()
async def poll_step(run_id: str) -> dict:
    return await supervise.poll(run_id)


@DBOS.step()
async def settle_step(run_id: str, stop_reason: str | None) -> None:
    await supervise.settle(run_id, stop_reason)


@DBOS.step()
async def fail_run_step(run_id: str, message: str) -> None:
    supervise.fail_run(run_id, message)


@DBOS.step()
async def collect_step(run_id: str) -> list[dict]:
    """Copies the run's finished experiments' out/ (weights, metrics) from the GPU box to
    ARTIFACTS_DIR, from the jobs its tracks stored when they settled. Reads the box's address from
    gpubox, which holds a ready box for another idle period and gives an empty host while none is
    up; collect_run then returns an error entry per experiment, which _collect records on the run.
    The box is not deleted while a run that used it is collecting."""
    st = get_settings()
    jobs = supervise.run_jobs(run_id)
    finished = artifacts.finished_experiments(jobs)
    host, known_host, tokens = "", "", {}
    if finished:  # a run with nothing to copy must not hold the box up
        host, known_host = gpubox.collect_target()
        if jobtokens.ready():
            tokens = {exp: jobtokens.fetch(run_id, exp) for exp in finished}
    return await asyncio.to_thread(
        artifacts.collect_run,
        host,
        st.gpu_ssh_private_key.get_secret_value(),
        run_id,
        jobs,
        st.artifacts_dir,
        known_host,
        tokens,
    )


@DBOS.step()
async def teardown_step(run_id: str) -> None:
    await supervise.teardown(run_id)


@DBOS.step()
async def record_lost_outputs_step(run_id: str, collected: list[dict]) -> None:
    _record_lost_outputs(run_id, collected)


@DBOS.step()
async def release_box_step(run_id: str) -> None:
    gpubox.release_run(run_id)


@DBOS.step()
async def report_step(run_id: str) -> int | None:
    return lead.report(run_id)


@DBOS.workflow()
async def run_project(run_id: str) -> None:
    with structlog.contextvars.bound_contextvars(run_id=run_id):
        await _run_to_end(run_id)


async def _start_turns(turns: list[int]) -> None:
    for turn_id in turns:
        await lead.start_workflow(turn_id)


async def _supervise(run_id: str) -> str | None:
    """Carries out what the lead asks for until the run is over or a cap stops it. Returns why it
    was stopped, or None when it ended by itself."""
    cap = get_settings().run_cap_seconds
    while True:
        await _start_turns(await reconcile_step(run_id))
        state = await poll_step(run_id)
        await _start_turns(state["turns"])
        reason = supervise.stop_reason(state, cap)
        if reason or state["over"]:
            return reason


async def _run_to_end(run_id: str) -> None:
    try:
        stop_reason = await _supervise(run_id)
    except Exception as e:  # noqa: BLE001 - the run still settles and its VMs are still deleted
        stop_reason = f"run failed: {type(e).__name__}: {str(e)[:200]}"
    try:
        await settle_step(run_id, stop_reason)
    except Exception as e:  # noqa: BLE001 - a run that does not settle keeps its slot for good
        await fail_run_step(run_id, f"the run could not be settled: {type(e).__name__}")
    else:
        await _collect(run_id)
    finally:
        # _report never raises, so the teardown below always runs; a teardown that fails must not
        # keep the owner from hearing how the run ended.
        await _report(run_id)
        await teardown_step(run_id)


async def _report(run_id: str) -> None:
    """Tells the run's session how it ended. A failure here must not fail a settled run."""
    try:
        turn_id = await report_step(run_id)
        if turn_id is not None:
            await lead.start_workflow(turn_id)
    except Exception:  # noqa: BLE001 - the run is settled; the owner can still read its record
        log.exception("reporting the run to its session failed")


def _record_lost_outputs(run_id: str, collected: list[dict]) -> None:
    """Says on the run, where the owner reads its errors, which outputs were not copied. A failure
    the run already carries is not replaced."""
    lost = [c for c in collected if c.get("error")]
    if not lost:
        return
    names = ", ".join(c["name"] for c in lost)
    message = f"Model outputs of {names} were not copied from the GPU box: {lost[0]['error']}"
    with Session(get_engine()) as s:
        run = s.get(RunRow, run_id)
        if run.failure is None:
            run.failure = {"stage": "collect", "service": "gpu-box", "message": message[:500]}
            s.commit()


async def _collect(run_id: str) -> None:
    try:
        collected = await collect_step(run_id)
        log.info("artifacts collected", run_id=run_id, count=len(collected))
        await record_lost_outputs_step(run_id, collected)
    except Exception:  # noqa: BLE001 - a failed copy must not fail a finished run or keep the VM up
        log.exception("collecting artifacts failed")
    finally:
        try:
            await release_box_step(run_id)  # the box may now go idle
        except Exception:  # noqa: BLE001 - the idle clock drops the run half an hour after it ends
            log.exception("releasing the GPU box failed")
