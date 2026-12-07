import json

import pytest
from conftest import add_run
from fakevms import FakeVms
from sqlalchemy.orm import Session

from app import gpubox, lead, supervise, workflows
from app.db import get_engine
from app.models import RunRow, TrackRow, VmRow

RESULTS = {
    "experiments": [],
    "next_directions": [],
    "hypotheses": [{"id": "H1", "verdict": "inconclusive", "evidence": "No job ran."}],
}


@pytest.fixture
def run_steps(database, monkeypatch):
    """The workflow's steps replaced by what they call, each noting its name when it runs, over a
    run with one open VM and one running track that has finished."""
    vms = FakeVms()
    vms.install(monkeypatch)
    monkeypatch.setattr(supervise, "POLL_WINDOW_S", 0.01)
    monkeypatch.setattr(supervise, "POLL_SLEEP_S", 0)
    monkeypatch.setattr(supervise.gate, "check_run", lambda **record: [])
    add_run(status="running")
    with Session(get_engine()) as s:
        s.get(VmRow, ("r1", "V1")).state = "open"
        s.get(VmRow, ("r1", "V1")).sandbox_id = "bx_V1"
        s.get(RunRow, "r1").finish_reason = "the lead finished"
        s.commit()
    vms.write("T1", "events.jsonl", {"type": "done", "message": "agent exited"})
    vms.files[("T1", "/work/results.json")] = json.dumps(RESULTS).encode()
    vms.files[("T1", "/work/report.md")] = b"# Report\n\nNo job ran."
    vms.labelled += ["bx_V1", "bx_lost"]
    order: list[str] = []

    def trace(step: str, call):
        async def run(*args):
            order.append(step)
            result = call(*args)
            return await result if hasattr(result, "__await__") else result

        monkeypatch.setattr(workflows, f"{step}_step", run)

    async def no_turns(turn_id: int) -> None:
        pass

    async def collected(run_id: str) -> list[dict]:
        return []

    trace("reconcile", supervise.reconcile)
    trace("poll", supervise.poll)
    trace("settle", supervise.settle)
    trace("fail_run", supervise.fail_run)
    trace("collect", collected)
    trace("record_lost_outputs", lambda run_id, found: None)
    trace("release_box", gpubox.release_run)
    trace("report", lead.report)
    trace("teardown", supervise.teardown)
    monkeypatch.setattr(lead, "start_workflow", no_turns)
    return vms, order


def _run() -> RunRow:
    with Session(get_engine(), expire_on_commit=False) as s:
        return s.get(RunRow, "r1")


async def test_a_run_settles_collects_reports_and_tears_down_in_that_order(run_steps):
    vms, order = run_steps
    await workflows._run_to_end("r1")
    assert order == [
        "reconcile",
        "poll",
        "settle",
        "collect",
        "record_lost_outputs",
        "release_box",
        "report",
        "teardown",
    ]
    assert _run().status == "done"
    assert sorted(vms.closed) == ["bx_V1", "bx_lost"]


async def test_a_step_that_raises_still_settles_reports_and_deletes_every_vm(
    run_steps, monkeypatch
):
    vms, order = run_steps

    async def broken(run_id: str) -> dict:
        order.append("poll")
        raise RuntimeError("the database went away")

    monkeypatch.setattr(workflows, "poll_step", broken)
    await workflows._run_to_end("r1")
    assert order[:3] == ["reconcile", "poll", "settle"]
    assert order[-2:] == ["report", "teardown"]
    run = _run()
    assert run.status == "failed" and "the database went away" in run.failure["message"]
    assert sorted(vms.closed) == ["bx_V1", "bx_lost"]
    with Session(get_engine()) as s:
        assert s.get(TrackRow, ("r1", "T1")).status == "ended"
