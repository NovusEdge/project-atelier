import pytest
from conftest import add_run
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_lead import agents, call, say, scripted
from test_tracks import TWO_TRACKS

from app import approvals, compute, lead
from app.config import get_settings
from app.db import get_engine
from app.main import app
from app.models import DecisionRow, InboxRow, SessionRow, TrackRow, VmRow


@pytest.fixture
def run(database, monkeypatch):
    """Run r1 of session s1 just approved: its VM and both tracks planned, the approval waiting
    for the lead."""
    monkeypatch.setenv("VERDA_INFERENCE_KEY", "v")
    get_settings.cache_clear()
    with TestClient(app):
        add_run(status="starting", plan=TWO_TRACKS)
        with Session(get_engine()) as s:
            s.get(TrackRow, ("r1", "T1")).status = "planned"
            s.add(InboxRow(session_id="s1", kind="event", text="Run r1 is starting."))
            s.commit()
        yield


def _decisions() -> list[tuple]:
    with Session(get_engine()) as s:
        rows = s.scalars(select(DecisionRow).order_by(DecisionRow.id))
        return [(d.tool, d.reason, d.detail.get("track") or d.detail.get("vm")) for d in rows]


def _status(model, key) -> str:
    with Session(get_engine()) as s:
        row = s.get(model, key)
        return row.status if model is TrackRow else row.state


async def test_the_lead_opens_the_vm_and_starts_both_tracks_giving_its_reasons(run):
    model = scripted(
        call("open_vm", vm="V1", reason="Both tracks fit one VM."),
        call("start_agent", track="T1", reason="Rank first."),
        call("start_agent", track="T2", reason="Order alongside."),
        say("Both tracks are starting."),
    )
    await lead.run(lead.claim("s1"), agents(model))
    assert _status(VmRow, ("r1", "V1")) == "wanted"
    assert _status(TrackRow, ("r1", "T1")) == _status(TrackRow, ("r1", "T2")) == "wanted"
    assert _decisions() == [
        ("open_vm", "Both tracks fit one VM.", "V1"),
        ("start_agent", "Rank first.", "T1"),
        ("start_agent", "Order alongside.", "T2"),
    ]
    with Session(get_engine()) as s:
        query = select(DecisionRow.detail).where(DecisionRow.tool == "start_agent")
        detail = s.scalars(query).first()
    assert detail["brief"] and detail["gpu_shares"] == 2


async def test_a_repeated_tool_call_changes_nothing_and_records_nothing(run):
    # A restarted API runs a turn's tool calls again: the second call of each finds its change made.
    for _ in range(2):
        compute.open_vm("s1", "V1", "Open it.")
        compute.start_agent("s1", "T1", "Start it.")
        compute.set_gpu_shares("s1", "T1", 1, "Less.")
        compute.stop_agent("s1", "T2", "Not needed.")
    assert [d[0] for d in _decisions()] == [
        "open_vm",
        "start_agent",
        "set_gpu_shares",
        "stop_agent",
    ]
    assert compute.open_vm("s1", "V1", "Again.") == "V1 is already wanted."


def test_a_vm_that_failed_to_open_is_tried_again_by_open_vm(run):
    with Session(get_engine()) as s:
        vm = s.get(VmRow, ("r1", "V1"))
        vm.state, vm.error = "failed", "Boat said no"
        s.commit()
    assert "Call open_vm on V1" in compute.start_agent("s1", "T1", "Start it.")
    assert compute.open_vm("s1", "V1", "Retry.").startswith("V1 (default) is opening")
    with Session(get_engine()) as s:
        vm = s.get(VmRow, ("r1", "V1"))
        assert (vm.state, vm.error) == ("wanted", None)


def test_nothing_is_opened_for_a_session_without_a_run_in_progress(run):
    add_run(status="done", ids=("p1", "s2", "r2"))
    assert compute.open_vm("s2", "V1", "Go.") == compute.NO_RUN
    assert compute.finish_run("s2", "Done.") == compute.NO_RUN
    assert _status(VmRow, ("r2", "V1")) == "planned" and _decisions() == []


def test_compute_beyond_the_approved_plan_is_refused(run):
    assert compute.open_vm("s1", "V2", "More.").startswith(
        "Refused: the plan opens no V2; its VMs are V1."
    )
    assert compute.start_agent("s1", "T9", "More.").startswith("Refused: the plan has no track T9")
    assert "Open it with open_vm first" in compute.start_agent("s1", "T1", "Too early.")
    assert compute.set_gpu_shares("s1", "T1", 5, "All.").startswith("Refused: a track holds 0 to 4")
    refused = compute.set_gpu_shares("s1", "T1", 3, "More of the GPU.")
    assert refused == (
        "Refused: the box has 4 GPU shares at once, and the run's other tracks hold 2."
    )
    assert compute.set_gpu_shares("s1", "T2", 0, "Order needs no GPU.").startswith(
        "T2 may hold up to 0"
    )
    assert compute.set_gpu_shares("s1", "T1", 4, "Now T1 can.").startswith("T1 may hold up to 4")
    assert [d[0] for d in _decisions()] == ["set_gpu_shares", "set_gpu_shares"]


def test_at_most_four_tracks_run_at_once(run):
    compute.open_vm("s1", "V1", "Open it.")
    with Session(get_engine()) as s:
        s.get(TrackRow, ("r1", "T2")).status = "running"
        template = s.get(TrackRow, ("r1", "T2"))
        for n in (3, 4, 5):
            s.add(TrackRow(run_id="r1", id=f"T{n}", title="More", vm="V1", cpus=0.5, memory_gb=1,
                           gpu_shares=0, harness="claude", model="m", plan=template.plan,
                           token=f"{n}" * 48, status="running"))  # fmt: skip
        s.commit()
    refused = compute.start_agent("s1", "T1", "One more.")
    assert (
        refused == "Refused: 4 tracks are live, the most at once; stop one or wait for one to end."
    )


def test_stopping_keeps_the_leads_reason_for_the_record(run):
    compute.open_vm("s1", "V1", "Open it.")
    compute.start_agent("s1", "T1", "Start it.")
    with Session(get_engine()) as s:
        s.get(TrackRow, ("r1", "T1")).status = "running"
        s.commit()
    assert compute.stop_agent("s1", "T1", "Rank is settled.").startswith("T1 is stopping")
    assert compute.stop_agent("s1", "T2", "Not needed.").startswith("T2 is stopped")
    with Session(get_engine()) as s:
        t1, t2 = s.get(TrackRow, ("r1", "T1")), s.get(TrackRow, ("r1", "T2"))
        assert (t1.status, t1.failure["message"]) == ("stopping", "Rank is settled.")
        assert (t2.status, t2.outcome) == ("ended", "stopped")
    assert "T1 still runs on V1" in compute.close_vm("s1", "V1", "Done with it.")


def test_a_wanted_track_is_stopped_at_once_and_never_started(run):
    compute.open_vm("s1", "V1", "Open it.")
    compute.start_agent("s1", "T1", "Start it.")
    assert compute.stop_agent("s1", "T1", "Changed my mind.").startswith("T1 is stopped")
    with Session(get_engine()) as s:
        t1 = s.get(TrackRow, ("r1", "T1"))
        assert (t1.status, t1.outcome, t1.failure["message"]) == (
            "ended",
            "stopped",
            "Changed my mind.",
        )


def test_a_vm_closes_once_none_of_its_tracks_is_live_or_still_planned(run):
    compute.open_vm("s1", "V1", "Open it.")
    stranded = compute.close_vm("s1", "V1", "Too soon.")
    assert stranded.startswith("Refused: T1, T2 would be stranded")
    compute.stop_agent("s1", "T1", "Not needed.")
    compute.stop_agent("s1", "T2", "Not needed.")
    assert compute.close_vm("s1", "V1", "All ended.") == "V1 is closing."
    assert compute.close_vm("s1", "V1", "Again.") == "V1 is already closing."
    assert _status(VmRow, ("r1", "V1")) == "closing"
    assert [d[0] for d in _decisions()] == ["open_vm", "stop_agent", "stop_agent", "close_vm"]


def test_a_vm_is_not_closed_while_a_new_track_waits_to_run_on_it(run):
    compute.open_vm("s1", "V1", "Open it.")
    compute.stop_agent("s1", "T1", "Not needed.")
    compute.stop_agent("s1", "T2", "Not needed.")
    with Session(get_engine()) as s:
        detail = {"track": {"id": "T3", "vm": "V1"}}
        approvals.ask(s, "r1", "track", detail, "Push.")
        s.commit()
    assert compute.close_vm("s1", "V1", "All ended.").startswith("Refused: a new track waits")


def test_a_finishing_run_refuses_every_tool_but_stop_agent(run):
    compute.open_vm("s1", "V1", "Open it.")
    compute.start_agent("s1", "T1", "Start it.")
    compute.finish_run("s1", "Enough.")
    before = _decisions()
    finishing = "Refused: the run is finishing; only stop_agent still acts."
    assert compute.open_vm("s1", "V1", "More.") == finishing
    assert compute.start_agent("s1", "T2", "More.") == finishing
    assert compute.set_gpu_shares("s1", "T2", 1, "More.") == finishing
    assert compute.close_vm("s1", "V1", "More.") == finishing
    assert compute.stop_agent("s1", "T1", "Stop.").startswith("T1 is already stopped")
    assert _decisions() == before


def test_a_blank_reason_is_refused_and_records_nothing(run):
    refused = "Refused: give a reason; the run's record keeps it."
    assert compute.open_vm("s1", "V1", "") == refused
    assert compute.start_agent("s1", "T1", "  ") == refused
    assert compute.set_gpu_shares("s1", "T1", 1, "\n") == refused
    assert compute.stop_agent("s1", "T1", " ") == refused
    assert compute.close_vm("s1", "V1", "") == refused
    assert compute.finish_run("s1", "") == refused
    assert _decisions() == [] and _status(VmRow, ("r1", "V1")) == "planned"


def test_finishing_the_run_ends_unstarted_tracks_and_leaves_running_ones_to_the_workflow(run):
    with Session(get_engine()) as s:
        s.get(TrackRow, ("r1", "T2")).status = "running"
        s.commit()
    assert compute.finish_run("s1", "The question is answered.").startswith("The run finishes")
    assert compute.finish_run("s1", "Again.") == "The run is already finishing."
    assert _status(TrackRow, ("r1", "T1")) == "ended"  # planned: it never started
    assert _status(TrackRow, ("r1", "T2")) == "running"  # supervise.settle reads it back
    assert [d[0] for d in _decisions()] == ["finish_run"]


def test_the_lead_sees_its_runs_compute(run):
    compute.open_vm("s1", "V1", "Open it.")
    with Session(get_engine()) as s:
        text = lead.context(s, s.get(SessionRow, "s1"))
    assert "V1: default VM, wanted" in text
    assert "T2 'Order' on V1: planned; 1.5 CPUs, 3 GB, 2 GPU shares; experiments E2" in text
