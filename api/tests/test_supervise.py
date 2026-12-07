import hashlib
import json
from datetime import UTC, datetime

import pytest
from conftest import PLAN as _PLAN
from conftest import add_run
from fakevms import FakeVms
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_tracks import TWO_TRACKS

from app import artifacts, compute, supervise
from app.db import get_engine
from app.models import EventRow, InboxRow, RunFileRow, RunRow, TrackRow, TurnRow, VmRow
from app.schemas import Findings, Gate, HypothesisVerdict, Provenance

GPU_JOB = {
    "job_id": "J1",
    "experiment_id": "E1",
    "kind": "gpu",
    "command": "bash train.sh",
    "inputs": [],
    "started_at": "2026-12-07T10:00:00Z",
    "ended_at": "2026-12-07T10:01:00Z",
    "exit_code": 0,
    "gpu_seconds": 60.0,
    "log_path": "logs/J1.log",
    "outputs": [],
}
RESULTS = {
    "experiments": [],
    "next_directions": [],
    "hypotheses": [{"id": "H1", "verdict": "inconclusive", "evidence": "No job ran."}],
}


@pytest.fixture
def vms(database, monkeypatch):
    fake = FakeVms()
    fake.install(monkeypatch)
    monkeypatch.setattr(supervise, "POLL_WINDOW_S", 0.01)
    monkeypatch.setattr(supervise, "POLL_SLEEP_S", 0)
    return fake


def _set(model, key, **values) -> None:
    with Session(get_engine()) as s:
        row = s.get(model, key)
        for name, value in values.items():
            setattr(row, name, value)
        s.commit()


def _track(track_id: str = "T1", run_id: str = "r1") -> TrackRow:
    with Session(get_engine(), expire_on_commit=False) as s:
        return s.get(TrackRow, (run_id, track_id))


def _inbox() -> list[str]:
    with Session(get_engine()) as s:
        return list(s.scalars(select(InboxRow.text).order_by(InboxRow.id)))


def _findings(hypothesis: str, report: str, passed: bool = True) -> dict:
    return Findings(
        hypotheses=[HypothesisVerdict(id=hypothesis, verdict="supported", evidence="It rose.")],
        experiments=[],
        report_md=report,
        next_directions=[],
        provenance=Provenance(jobs=[], metrics=[]),
        gate=Gate(passed=passed, checks=["1"], problems=[] if passed else ["a number is unbacked"]),
    ).model_dump(mode="json")


async def test_a_wanted_vm_opens_once_and_its_wanted_track_starts_on_its_slice(vms):
    add_run(status="starting")
    _set(VmRow, ("r1", "V1"), state="wanted")
    _set(TrackRow, ("r1", "T1"), status="wanted")
    assert await supervise.reconcile("r1") == []
    assert vms.created == [("r1", "V1", "default")]
    assert vms.started == [("T1", "bx_V1", 3.0, 6)]
    with Session(get_engine()) as s:
        assert s.get(VmRow, ("r1", "V1")).state == "open"
        assert s.get(TrackRow, ("r1", "T1")).status == "running"
        assert s.get(RunRow, "r1").status == "running"
    await supervise.reconcile("r1")  # a repeat after a restart
    assert len(vms.created) == len(vms.started) == 1


async def test_a_vm_that_does_not_open_fails_its_tracks_and_the_lead_hears(vms):
    add_run(status="starting")
    _set(VmRow, ("r1", "V1"), state="wanted")
    _set(TrackRow, ("r1", "T1"), status="wanted")
    vms.fail_check = True
    assert await supervise.reconcile("r1") == [1]
    with Session(get_engine()) as s:
        vm = s.get(VmRow, ("r1", "V1"))
        assert vm.state == "failed" and "not on the VM" in vm.error
    assert (_track().status, _track().outcome) == ("ended", "failed")
    inbox = _inbox()
    assert inbox[0].startswith("VM V1 did not open") and inbox[1].startswith("Track T1")


async def test_a_vm_that_will_not_close_is_marked_closed_for_teardown_to_sweep(vms, monkeypatch):
    add_run(status="running")
    _set(VmRow, ("r1", "V1"), state="closing", sandbox_id="bx_V1")

    async def refuse(sandbox_id):
        raise RuntimeError("409: already being deleted")

    monkeypatch.setattr(supervise.workspaces, "close_vm", refuse)
    assert await supervise.reconcile("r1") == []
    with Session(get_engine()) as s:
        vm = s.get(VmRow, ("r1", "V1"))
        assert vm.state == "closed" and "closing it failed" in vm.error


async def test_a_started_tracks_token_works_before_its_agent_starts(vms, monkeypatch):
    add_run(status="starting")
    _set(VmRow, ("r1", "V1"), state="open", sandbox_id="bx_V1")
    _set(TrackRow, ("r1", "T1"), status="wanted")
    seen = []

    async def start(ws, bundle, *, cpus, memory_gb):
        seen.append(_track().status)  # the agent's first request is checked against this

    monkeypatch.setattr(supervise.workspaces, "start", start)
    await supervise.reconcile("r1")
    assert seen == ["starting"]
    assert _track().status == "running"


async def test_a_track_the_lead_stopped_during_its_start_stays_stopped(vms, monkeypatch):
    add_run(status="starting")
    _set(VmRow, ("r1", "V1"), state="open", sandbox_id="bx_V1")
    _set(TrackRow, ("r1", "T1"), status="ended", outcome="stopped")
    assert await supervise._start("r1", _track()) == []
    assert vms.started == [] and _track().status == "ended"


async def test_a_stop_between_a_tracks_begin_and_its_running_mark_keeps_it_stopping(vms):
    add_run(status="starting")
    _set(VmRow, ("r1", "V1"), state="open", sandbox_id="bx_V1")
    _set(TrackRow, ("r1", "T1"), status="wanted")
    assert supervise._begin("r1", _track())
    assert compute.stop_agent("s1", "T1", "Not needed.").startswith("T1 is stopping")
    supervise._mark_running("r1", "T1")
    assert _track().status == "stopping"


async def test_a_track_that_writes_its_done_line_is_settled_and_the_lead_hears(vms, monkeypatch):
    add_run(status="running")
    _set(VmRow, ("r1", "V1"), state="open", sandbox_id="bx_V1")
    vms.write("T1", "agent.jsonl", {"type": "text", "message": "Training E1."})
    vms.write("T1", "events.jsonl", {"type": "done", "message": "agent exited"})
    vms.files[("T1", "/work/results.json")] = json.dumps(RESULTS).encode()
    vms.files[("T1", "/work/report.md")] = b"# Report\n\nNo job ran."
    monkeypatch.setattr(supervise.gate, "check_run", lambda **record: [])
    state = await supervise.poll("r1")
    track = _track()
    assert (track.status, track.outcome) == ("ended", "done")
    assert track.findings["hypotheses"][0]["id"] == "H1"
    assert vms.removed == ["T1"] and state["turns"] == [1] and not state["over"]
    assert _inbox()[-1].startswith("Track T1 (The whole plan) ended: done.")


async def test_events_of_two_tracks_are_numbered_run_wide(vms):
    add_run(status="running", plan=TWO_TRACKS)
    _set(VmRow, ("r1", "V1"), state="open", sandbox_id="bx_V1")
    _set(TrackRow, ("r1", "T2"), status="running")
    for track, exp in (("T1", "E1"), ("T2", "E2")):
        vms.write(
            track,
            "events.jsonl",
            {"type": "experiment", "experiment_id": exp, "status": "running", "message": "started"},
        )
    await supervise.poll("r1")
    with Session(get_engine()) as s:
        rows = s.execute(
            select(EventRow.track, EventRow.seq).where(EventRow.source == "run", EventRow.seq > 0)
        ).all()
        run = s.get(RunRow, "r1")
        assert sorted(rows) == [("T1", 1), ("T2", 2)] and run.events_seq == 2
        assert {(x["id"], x["track"]) for x in run.experiments} == {("E1", "T1"), ("E2", "T2")}


async def test_the_run_is_over_once_its_tracks_ended_and_the_lead_has_nothing_to_read(vms):
    add_run(status="running")
    _set(TrackRow, ("r1", "T1"), status="ended", outcome="done")
    assert (await supervise.poll("r1"))["over"]
    with Session(get_engine()) as s:
        s.add(InboxRow(session_id="s1", kind="event", text="Track T1 ended: done."))
        s.commit()
    assert not (await supervise.poll("r1"))["over"]  # the lead may still start a track
    _set(RunRow, "r1", finish_reason="The question is answered.")
    assert (await supervise.poll("r1"))["over"]


async def test_finishing_makes_the_run_over_while_a_track_still_runs(vms):
    add_run(status="running")  # T1 is running and nothing has ended
    assert not (await supervise.poll("r1"))["over"]
    _set(RunRow, "r1", finish_reason="The question is answered.")
    assert (await supervise.poll("r1"))["over"]  # settle stops and reads the track


def test_a_cap_names_why_the_run_stopped():
    state = {"elapsed": 100, "idle": 100, "started": 1}
    assert supervise.stop_reason(state, cap=1500) is None
    assert "25-minute wall-clock" in supervise.stop_reason({**state, "elapsed": 1501}, cap=1500)
    assert "without a job or metric" in supervise.stop_reason({**state, "idle": 481}, cap=1500)
    nothing = {"elapsed": 601, "idle": 601, "started": 0}
    assert "started no track" in supervise.stop_reason(nothing, cap=1500)


def test_two_tracks_settle_into_one_run_with_a_report_section_each():
    rows = [
        TrackRow(id="T1", title="Rank", outcome="done", findings=_findings("H1", "Rank helped.")),
        TrackRow(id="T2", title="Order", outcome="done", findings=_findings("H2", "Order helped.")),
    ]
    findings, failure = supervise.combine(TWO_TRACKS, rows, None)
    assert failure is None
    assert [h.id for h in findings.hypotheses] == ["H1", "H2"]
    assert findings.report_md == "## T1\n\nRank helped.\n\n## T2\n\nOrder helped."
    assert findings.gate.passed


def test_stopped_track_leaves_inconclusive():
    reason = {"stage": "run", "service": "lead", "message": "Order is a dead end."}
    rows = [
        TrackRow(id="T1", title="Rank", outcome="done", findings=_findings("H1", "Rank helped.")),
        TrackRow(id="T2", title="Order", outcome="stopped", failure=reason),
    ]
    findings, failure = supervise.combine(TWO_TRACKS, rows, None)
    assert failure is None and findings.report_md == "Rank helped."
    h2 = findings.hypotheses[-1]
    assert (h2.id, h2.verdict) == ("H2", "inconclusive")
    assert h2.evidence == "Its track T2 was stopped."


def test_a_failed_track_or_a_cap_fails_the_run():
    bad = {"stage": "gate", "service": "verify", "message": "a number matches nothing recorded"}
    rows = [
        TrackRow(id="T1", title="Rank", outcome="done", findings=_findings("H1", "x")),
        TrackRow(id="T2", title="Order", outcome="failed", failure=bad),
    ]
    _, failure = supervise.combine(TWO_TRACKS, rows, None)
    assert failure == {**bad, "message": "T2: a number matches nothing recorded"}
    _, failure = supervise.combine(
        TWO_TRACKS, rows[:1], "stopped at the 25-minute wall-clock limit"
    )
    assert failure["message"] == "stopped at the 25-minute wall-clock limit"


async def test_settling_stops_what_still_runs_and_combines_the_tracks(vms):
    add_run(status="running")
    _set(VmRow, ("r1", "V1"), state="open", sandbox_id="bx_V1")
    await supervise.settle("r1", "stopped at the 25-minute wall-clock limit")
    assert vms.stopped == ["T1"] and _track().outcome == "stopped"
    with Session(get_engine()) as s:
        run = s.get(RunRow, "r1")
        assert run.status == "failed" and run.ended_at is not None
        assert "wall-clock" in run.failure["message"]
    assert _inbox() == []  # the run's report tells the lead, not each stop


async def test_settling_ends_every_track_whatever_its_state(vms):
    add_run(status="running", plan=TWO_TRACKS)
    _set(TrackRow, ("r1", "T1"), status="planned")
    await supervise.settle("r1", "stopped at the 25-minute wall-clock limit")
    with Session(get_engine()) as s:
        statuses = [t.status for t in s.scalars(select(TrackRow).order_by(TrackRow.id))]
    assert statuses == ["ended", "ended"]


def test_a_settling_run_refuses_the_leads_tools(vms):
    add_run(status="running", plan=TWO_TRACKS)
    supervise._finishing("r1", None)
    assert compute.start_agent("s1", "T2", "More.").startswith("Refused: the run is finishing")


async def test_a_run_stopped_at_a_cap_keeps_what_its_running_track_found(vms, monkeypatch):
    add_run(status="running")
    _set(VmRow, ("r1", "V1"), state="open", sandbox_id="bx_V1")
    vms.files[("T1", "/work/jobs.jsonl")] = json.dumps(GPU_JOB).encode() + b"\n"
    vms.files[("T1", "/work/results.json")] = json.dumps(RESULTS).encode()
    vms.files[("T1", "/work/report.md")] = b"# Report\n\nCut short."
    monkeypatch.setattr(supervise.gate, "check_run", lambda **record: [])
    reason = "stopped at the 25-minute wall-clock limit"
    await supervise.settle("r1", reason)
    track = _track()
    assert (track.outcome, track.failure["message"]) == ("stopped", reason)
    assert track.findings["report_md"] == "# Report\n\nCut short."
    assert artifacts.finished_experiments(supervise.run_jobs("r1")) == ["E1"]  # reach collect_step
    with Session(get_engine()) as s:
        assert s.get(RunRow, "r1").findings["report_md"] == "# Report\n\nCut short."


async def test_a_track_the_lead_stopped_is_not_read_back(vms):
    add_run(status="running")
    _set(VmRow, ("r1", "V1"), state="open", sandbox_id="bx_V1")
    vms.files[("T1", "/work/results.json")] = json.dumps(RESULTS).encode()
    vms.files[("T1", "/work/jobs.jsonl")] = json.dumps(GPU_JOB).encode() + b"\n"
    lead_reason = {"stage": "run", "service": "lead", "message": "Rank is settled."}
    _set(TrackRow, ("r1", "T1"), status="stopping", failure=lead_reason)
    await supervise.reconcile("r1")
    track = _track()
    assert (track.outcome, track.findings, track.failure) == ("stopped", None, lead_reason)
    assert [j["job_id"] for j in track.jobs] == ["J1"]  # its GPU outputs still reach collection


async def test_teardown_deletes_every_vm_labelled_with_the_run(vms):
    add_run(status="done")
    _set(VmRow, ("r1", "V1"), state="open", sandbox_id="bx_V1")
    vms.labelled = ["bx_V1", "bx_lost"]  # bx_lost: created by Boat, never recorded
    await supervise.teardown("r1")
    assert vms.closed == ["bx_V1", "bx_lost"]
    with Session(get_engine()) as s:
        assert s.get(VmRow, ("r1", "V1")).state == "closed"


class Crash(BaseException):
    """A process death: nothing in supervise catches it."""


async def test_a_track_left_starting_by_a_crash_is_started_by_the_next_reconcile(vms, monkeypatch):
    add_run(status="starting")
    _set(VmRow, ("r1", "V1"), state="open", sandbox_id="bx_V1")
    _set(TrackRow, ("r1", "T1"), status="wanted")

    async def die(ws, bundle, *, cpus, memory_gb):
        raise Crash

    monkeypatch.setattr(supervise.workspaces, "start", die)
    with pytest.raises(Crash):
        await supervise.reconcile("r1")
    assert _track().status == "starting"
    vms.install(monkeypatch)
    await supervise.reconcile("r1")
    assert vms.started == [("T1", "bx_V1", 3.0, 6)] and _track().status == "running"


async def test_a_settle_that_crashed_is_repeated_from_the_stored_done_line(vms, monkeypatch):
    add_run(status="running")
    _set(VmRow, ("r1", "V1"), state="open", sandbox_id="bx_V1")
    vms.write("T1", "events.jsonl", {"type": "done", "message": "agent exited"})
    vms.files[("T1", "/work/results.json")] = json.dumps(RESULTS).encode()
    vms.files[("T1", "/work/report.md")] = b"# Report\n\nNo job ran."
    monkeypatch.setattr(supervise.gate, "check_run", lambda **record: [])
    real = supervise._read_back

    async def die(*args):
        raise Crash

    monkeypatch.setattr(supervise, "_read_back", die)
    with pytest.raises(Crash):
        await supervise.poll("r1")
    assert _track().status == "running" and vms.removed == []  # the container still holds the files
    monkeypatch.setattr(supervise, "_read_back", real)
    state = await supervise.poll("r1")
    assert (_track().outcome, vms.removed, state["turns"]) == ("done", ["T1"], [1])
    assert len(_inbox()) == 1


async def test_finishing_a_run_whose_running_track_passes_its_gate_is_done(vms, monkeypatch):
    add_run(status="running")
    _set(VmRow, ("r1", "V1"), state="open", sandbox_id="bx_V1")
    vms.files[("T1", "/work/results.json")] = json.dumps(RESULTS).encode()
    vms.files[("T1", "/work/report.md")] = b"# Report\n\nCut short."
    monkeypatch.setattr(supervise.gate, "check_run", lambda **record: [])
    await supervise.settle("r1", None)
    with Session(get_engine()) as s:
        run = s.get(RunRow, "r1")
        assert run.status == "done" and run.failure is None and run.findings["gate"]["passed"]


def test_a_track_whose_gate_failed_gives_inconclusive_verdicts_and_a_run_that_is_done():
    rows = [
        TrackRow(id="T1", title="Rank", outcome="done", findings=_findings("H1", "Rank helped.")),
        TrackRow(
            id="T2",
            title="Order",
            outcome="stopped",
            findings=_findings("H2", "Cut.", passed=False),
        ),
    ]
    findings, failure = supervise.combine(TWO_TRACKS, rows, None)
    assert failure is None and findings.gate.passed and findings.report_md == "Rank helped."
    h2 = findings.hypotheses[-1]
    assert (h2.id, h2.verdict) == ("H2", "inconclusive")
    assert h2.evidence == "Its track T2 did not pass the evidence gate."
    only_failed = [rows[1]]
    assert supervise.combine(TWO_TRACKS, only_failed, None)[1]["message"].startswith(
        "no track passed"
    )


EXPLORE_TWO = {**TWO_TRACKS, "kind": "explore"}


async def test_a_track_is_read_back_only_for_its_own_hypotheses_and_experiments(vms, monkeypatch):
    add_run(status="running", plan=EXPLORE_TWO)
    _set(VmRow, ("r1", "V1"), state="open", sandbox_id="bx_V1")
    _set(TrackRow, ("r1", "T2"), status="running")
    stated = {**RESULTS, "hypotheses": [
        {"id": "H1", "verdict": "supported", "evidence": "x"},
        {"id": "H2", "verdict": "inconclusive", "evidence": "No job ran."},
    ]}  # fmt: skip
    vms.files[("T2", "/work/results.json")] = json.dumps(stated).encode()
    monkeypatch.setattr(supervise.gate, "check_run", lambda **record: [])
    track = _track("T2")
    ws = supervise.Workspace("bx_V1", "T2")
    findings, *_ = await supervise._read_claims(ws, "r1", track, [])
    assert [h.id for h in findings.hypotheses] == ["H2"]

    with Session(get_engine()) as s:
        deviation = {"type": "deviation", "experiment_id": "T2E1"}
        s.add(
            EventRow(
                run_id="r1",
                source="run",
                seq=100,
                track="T2",
                payload=deviation,
                ts=datetime.now(UTC),
            )
        )
        s.commit()

    async def collect(ws, jobs):
        names = ("E1", "E2", "T2E1", "T1E1")
        return [supervise.media.Video(e, "a.mp4", "ab" * 32, None, b"v") for e in names]

    monkeypatch.setattr(supervise.media, "collect", collect)
    await supervise._videos(supervise.Workspace("bx_V1", "T2"), "r1", findings, [], track)
    assert sorted(m.experiment_id for m in findings.media) == ["E2", "T2E1"]


async def test_a_track_reporting_another_tracks_experiment_has_it_left_out_with_a_note(
    vms, monkeypatch
):
    add_run(status="running", plan=EXPLORE_TWO)
    _set(VmRow, ("r1", "V1"), state="open", sandbox_id="bx_V1")
    _set(TrackRow, ("r1", "T2"), status="running")
    metric = {"type": "metric", "name": "em", "value": 0.5}
    recorded = [
        {**metric, "id": "E1:em", "experiment_id": "E1"},
        {**metric, "id": "E2:em", "experiment_id": "E2"},
        {"type": "deviation", "experiment_id": "T2E1"},
        {**metric, "id": "T2E1:em", "experiment_id": "T2E1"},
        {"type": "deviation", "experiment_id": "T1E1"},  # another track's name
        {**metric, "id": "T1E1:em", "experiment_id": "T1E1"},
    ]
    claimed = {**RESULTS, "experiments": [{"id": e, "metrics": [metric]} for e in ("E1", "E2")]}
    vms.files[("T2", "/work/results.json")] = json.dumps(claimed).encode()
    monkeypatch.setattr(supervise.gate, "check_run", lambda **record: [])
    ws = supervise.Workspace("bx_V1", "T2")
    findings, *_ = await supervise._read_claims(ws, "r1", _track("T2"), recorded)
    assert [x.id for x in findings.experiments] == ["E2"]
    assert [m.id for m in findings.provenance.metrics] == ["E2:em", "T2E1:em"]
    with Session(get_engine()) as s:
        messages = [e.payload["message"] for e in s.scalars(select(EventRow)) if e.track == "T2"]
    notes = [m for m in messages if m.endswith("left out")]
    assert notes == [
        "T2 reported E1, not its own; left out",
        "T2 reported T1E1, not its own; left out",
    ]
    with Session(get_engine()) as s:
        run = s.get(RunRow, "r1")
        rows = list(s.scalars(select(TrackRow).where(TrackRow.run_id == "r1")))
        events = [("T2", p, None) for p in recorded]
        supervise._fold(run, rows, events)
        assert sorted(x["id"] for x in run.experiments) == ["E2", "T2E1"]


async def test_a_close_that_lands_while_boat_makes_the_vm_is_kept(vms, monkeypatch):
    add_run(status="starting")
    _set(VmRow, ("r1", "V1"), state="wanted")

    async def create(run_id, vm_id, size):
        _set(VmRow, (run_id, vm_id), state="closing")  # the lead's close_vm, mid-create
        return "bx_V1"

    monkeypatch.setattr(supervise.workspaces, "create_vm", create)
    await supervise._open("r1", supervise._vms("r1")[0])
    with Session(get_engine()) as s:
        vm = s.get(VmRow, ("r1", "V1"))
        assert (vm.state, vm.sandbox_id) == ("closing", "bx_V1")
    await supervise.reconcile("r1")
    assert vms.closed == ["bx_V1"]


async def test_an_end_event_a_crash_left_unclaimed_opens_a_turn_at_the_next_poll(vms):
    add_run(status="running")
    _set(TrackRow, ("r1", "T1"), status="ended", outcome="done")
    with Session(get_engine()) as s:
        s.add(InboxRow(session_id="s1", kind="event", text="Track T1 ended: done."))
        s.commit()
    assert (await supervise.poll("r1"))["turns"] == [1]
    assert (await supervise.poll("r1"))["turns"] == []


async def test_poll_leaves_rows_a_failed_turn_left_for_the_next_message(vms):
    add_run(status="running")
    with Session(get_engine()) as s:
        s.add(InboxRow(session_id="s1", kind="owner", text="Try rank 32."))
        s.commit()
    assert (await supervise.poll("r1"))["turns"] == []


async def test_poll_does_not_reopen_a_turn_that_failed_on_a_track_end(vms):
    add_run(status="running")
    _set(TrackRow, ("r1", "T1"), status="ended", outcome="done")
    with Session(get_engine()) as s:
        s.add(TurnRow(session_id="s1", status="failed"))
        s.add(InboxRow(session_id="s1", kind="event", text="Track T1 ended: done."))
        s.commit()
    assert (await supervise.poll("r1"))["turns"] == []


def test_a_failed_run_without_a_cap_still_shows_the_track_whose_gate_failed():
    bad = {"stage": "gate", "service": "verify", "message": "unbacked"}
    row = TrackRow(id="T1", title="Rank", outcome="failed", failure=bad)
    row.findings = _findings("H1", "x", False)
    only = [row]
    findings, failure = supervise.combine(PLAN_ONE, only, None)
    assert failure["message"] == "T1: unbacked" and findings.report_md == "x"
    assert not findings.gate.passed and findings.hypotheses[0].verdict == "inconclusive"


def test_two_tracks_one_failed_at_its_gate_give_a_failed_run_with_a_failed_gate():
    bad = {"stage": "gate", "service": "verify", "message": "unbacked"}
    rows = [
        TrackRow(id="T1", title="Rank", outcome="done", findings=_findings("H1", "Rank helped.")),
        TrackRow(id="T2", title="Order", outcome="failed", failure=bad,
                 findings=_findings("H2", "Order.", False)),
    ]  # fmt: skip
    findings, failure = supervise.combine(TWO_TRACKS, rows, None)
    assert failure is not None and not findings.gate.passed
    assert [h.verdict for h in findings.hypotheses] == ["supported", "inconclusive"]


async def test_inputs_stored_once(vms, monkeypatch):
    add_run(status="running")
    _set(VmRow, ("r1", "V1"), state="open", sandbox_id="bx_V1")
    config = b"lr: 0.1\n"
    listed = {"path": "config.yaml", "sha256": hashlib.sha256(config).hexdigest(), "bytes": 8}
    job = {**GPU_JOB, "inputs": [listed]}
    vms.files[("T1", "/work/jobs.jsonl")] = json.dumps(job).encode() + b"\n"
    vms.files[("T1", "/work/exp/E1/config.yaml")] = config
    vms.files[("T1", "/work/results.json")] = json.dumps(RESULTS).encode()
    monkeypatch.setattr(supervise.gate, "check_run", lambda **record: [])
    for _ in range(2):  # a settle repeated after a restart
        await supervise.settle_track("r1", "T1", tell=False)
    with Session(get_engine()) as s:
        rows = s.scalars(select(RunFileRow)).all()
    assert [(r.track, r.path, r.content) for r in rows] == [("T1", "exp/E1/config.yaml", config)]
    assert rows[0].sha256 == listed["sha256"]


PLAN_ONE = _PLAN.model_dump(mode="json")
