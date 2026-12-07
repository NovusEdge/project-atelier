from datetime import timedelta

import pytest
from conftest import add_run
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_tracks import TWO_TRACKS

from app import approvals, compute, llm, supervise, tracks
from app.config import get_settings
from app.db import get_engine
from app.main import app
from app.models import DecisionRow, InboxRow, RequestRow, RunRow, TrackRow, TurnRow

PUSH = {
    "post": None,
    "track": {"id": "T3", "title": "Push", "brief": "Sweep the push.", "experiments": ["E3"],
              "vm": "V1", "cpus": 1, "memory_gb": 2, "gpu_shares": 0, "harness": "claude",
              "reason": "Proposed by T2."},
    "hypothesis": {"id": "H3", "text": "A harder push needs a larger gain."},
    "experiment": {"id": "E3", "hypothesis_id": "H3", "title": "Push sweep",
                   "measures": "seconds_balanced", "est_gpu_minutes": 0},
}  # fmt: skip
# T1 holds 2 GPU shares and T2 one, so the plan approves 3 of the box's 4.
PLAN = {
    **TWO_TRACKS,
    "tracks": [TWO_TRACKS["tracks"][0], {**TWO_TRACKS["tracks"][1], "gpu_shares": 1}],
}


@pytest.fixture
def run(database, monkeypatch):
    monkeypatch.setenv("VERDA_INFERENCE_KEY", "v")
    get_settings.cache_clear()
    add_run(status="running", plan=PLAN)  # V1 default; T1 and T2 take 1.5 CPUs, 3 GB each


@pytest.fixture
def client(run):
    with TestClient(app) as c:
        yield c


def _answer(client, n: int, approve: bool = True):
    return client.post(f"/api/runs/r1/requests/{n}", json={"approve": approve})


def _inbox() -> list[str]:
    with Session(get_engine()) as s:
        return list(s.scalars(select(InboxRow.text).order_by(InboxRow.id)))


def _finishing() -> None:
    with Session(get_engine()) as s:
        s.get(RunRow, "r1").finish_reason = "Enough."
        s.commit()


def test_shares_past_the_plan_wait_for_the_owner_and_move_once_approved(client):
    said = compute.set_gpu_shares("s1", "T1", 3, "E1 needs more.")
    assert said.startswith(
        "Waiting for the owner: R1, T1 holding up to 3 GPU shares, 4 for the run"
    )
    again = compute.set_gpu_shares("s1", "T1", 3, "Again.")  # a restarted turn asks nothing new
    assert again.startswith("Waiting for the owner: R1,")
    with Session(get_engine()) as s:
        assert s.get(TrackRow, ("r1", "T1")).gpu_shares == 2
    assert _answer(client, 1).status_code == 200
    with Session(get_engine()) as s:
        assert s.get(TrackRow, ("r1", "T1")).gpu_shares == 3
        assert s.get(RequestRow, 1).status == "approved"
        assert approvals.approved_shares(s, s.get(RunRow, "r1")) == 4
        assert s.scalars(select(DecisionRow.tool)).all() == ["owner"]
    assert _inbox() == ["The owner approved R1: T1 holding up to 3 GPU shares, 4 for the run."]


def test_a_share_change_the_lead_makes_directly_ends_the_tracks_waiting_request(client):
    compute.set_gpu_shares("s1", "T1", 3, "E1 needs more.")
    assert compute.set_gpu_shares("s1", "T1", 1, "E1 is cheap after all.").startswith("T1 may hold")
    stale = _answer(client, 1)
    assert stale.status_code == 409 and stale.json()["detail"] == "R1 is already expired"


def test_a_raised_limit_counts_once_the_owner_approves_it(client):
    too_much = approvals.raise_limit("s1", "model_tokens", 5_000_000, "Long papers.")
    assert too_much == "Refused: one request adds 1 to 4000000 model_tokens."
    said = approvals.raise_limit("s1", "model_tokens", 1_000_000, "T1 reads long papers.")
    assert said.startswith("Waiting for the owner: R1, 1000000 more model tokens.")
    approvals.raise_limit("s1", "gpu_seconds", 600, "One more seed.")
    approvals.raise_limit("s1", "web_calls", 30, "More reading.")
    assert approvals.raised("r1", "model_tokens") == 0
    with Session(get_engine()) as s:
        budget = s.get(RunRow, "r1").gpu_budget_seconds
    _answer(client, 1)
    _answer(client, 2)
    _answer(client, 3, approve=False)
    assert approvals.raised("r1", "model_tokens") == 1_000_000
    assert approvals.raised("r1", "web_calls") == 0
    with Session(get_engine()) as s:
        assert s.get(RunRow, "r1").gpu_budget_seconds == budget + 600
    assert _inbox()[-1] == "The owner refused R3: 30 more web calls, 7 of them paid."


def test_approved_web_calls_raise_the_paid_limit_in_proportion(client):
    st = get_settings()
    assert approvals.paid_limit("r1") == st.run_paid_web_calls
    approvals.raise_limit("s1", "web_calls", st.run_web_calls, "Much more reading.")
    _answer(client, 1)
    assert approvals.paid_limit("r1") == 2 * st.run_paid_web_calls


def test_a_request_needs_a_reason_and_is_refused_once_the_run_is_finishing(client):
    assert approvals.raise_limit("s1", "web_calls", 30, "  ").startswith("Refused: give a reason")
    _finishing()
    said = approvals.raise_limit("s1", "web_calls", 30, "More reading.")
    assert said.startswith("Refused: the run is finishing")


def test_the_owner_cannot_answer_once_the_run_is_finishing(client):
    approvals.raise_limit("s1", "web_calls", 30, "More reading.")
    _finishing()
    late = _answer(client, 1)
    assert late.status_code == 409 and late.json()["detail"] == "the run is finishing"


def test_a_new_track_needs_room_on_its_vm(client):
    with Session(get_engine()) as s:
        assert tracks.next_ids(s, s.get(RunRow, "r1")) == {"T": "T3", "H": "H3", "E": "E3"}
        approvals.ask(s, "r1", "track", PUSH, "Worth a look.")
        s.commit()
    full = _answer(client, 1)
    assert full.status_code == 409 and "V1 has 0.5 CPUs and 1 GB free" in full.json()["detail"]
    with Session(get_engine()) as s:
        t2 = s.get(TrackRow, ("r1", "T2"))
        t2.status, t2.outcome = "ended", "done"
        s.commit()
    assert _answer(client, 1).status_code == 200
    with Session(get_engine()) as s:
        t3 = s.get(TrackRow, ("r1", "T3"))
        assert (t3.status, t3.vm, t3.cpus, t3.token != "") == ("planned", "V1", 1, True)
        assert [h["id"] for h in t3.plan["hypotheses"]] == ["H3"]
        assert [e["id"] for e in t3.plan["experiments"]] == ["E3"]
        plan = s.get(RunRow, "r1").plan
        # The run's own plan grows with it, so the run's report, the GPU box's ownership of E3
        # and the approved shares all see T3.
        assert [t["id"] for t in plan["tracks"]] == ["T1", "T2", "T3"]
        assert [h["id"] for h in plan["hypotheses"]] == ["H1", "H2", "H3"]
        assert [e["id"] for e in plan["experiments"]] == ["E1", "E2", "E3"]
    assert _inbox()[-1].endswith("Start T3 with start_agent.")


def test_the_next_ids_skip_an_experiment_the_run_ran_unplanned_but_not_a_track_scoped_one(client):
    with Session(get_engine()) as s:
        run = s.get(RunRow, "r1")
        run.experiments = [{"id": "E3", "track": "T1"}, {"id": "T2E1", "track": "T2"}]
        s.commit()
        assert tracks.next_ids(s, run) == {"T": "T3", "H": "H3", "E": "E4"}


def test_a_share_request_past_the_box_is_refused_when_asked(client):
    said = compute.set_gpu_shares("s1", "T1", 4, "All of it.")
    assert said == "Refused: the box has 4 GPU shares at once, and the run's other tracks hold 1."
    with Session(get_engine()) as s:
        assert tracks.held_shares(s, "r1") == 3
        assert tracks.held_shares(s, "r1", besides="T1") == 1


def test_an_answered_request_cannot_be_answered_again(client):
    approvals.raise_limit("s1", "web_calls", 30, "More reading.")
    assert _answer(client, 1).status_code == 200
    twice = _answer(client, 1, approve=False)
    assert twice.status_code == 409 and twice.json()["detail"] == "R1 is already approved"
    assert _answer(client, 9).status_code == 404


async def test_a_waiting_request_keeps_the_run_open_and_expires_when_it_settles(run, monkeypatch):
    monkeypatch.setattr(supervise, "POLL_WINDOW_S", 0.01)
    monkeypatch.setattr(supervise, "POLL_SLEEP_S", 0)
    with Session(get_engine()) as s:
        for track_id in ("T1", "T2"):
            t = s.get(TrackRow, ("r1", track_id))
            t.status, t.outcome = "ended", "done"
        s.commit()
    assert (await supervise.poll("r1"))["over"]
    approvals.raise_limit("s1", "web_calls", 30, "More reading.")
    assert not (await supervise.poll("r1"))["over"]
    await supervise.settle("r1", None)
    with Session(get_engine()) as s:
        assert s.get(RequestRow, 1).status == "expired"


def test_a_request_waiting_with_no_track_live_is_bound_by_the_wall_clock_only(run, monkeypatch):
    with Session(get_engine()) as s:
        for track_id in ("T1", "T2"):
            t = s.get(TrackRow, ("r1", track_id))
            t.status, t.outcome = "ended", "done"
        s.commit()
    approvals.raise_limit("s1", "web_calls", 30, "More reading.")
    start, cap = supervise._now(), get_settings().run_cap_seconds

    def at(seconds: int) -> None:
        monkeypatch.setattr(supervise, "_now", lambda: start + timedelta(seconds=seconds))

    # Past the 8-minute no-progress stop, nothing has run and the run is still open.
    at(supervise.NO_PROGRESS_S + 60)
    state = supervise._state("r1", [])
    assert not state["over"] and supervise.stop_reason(state, cap) is None
    # At the wall clock the run settles as a natural end, not as a failure.
    at(cap + 1)
    state = supervise._state("r1", [])
    assert state["over"] and supervise.stop_reason(state, cap) is None


def test_an_answer_after_a_long_wait_is_progress_not_idle_time(run, monkeypatch):
    with Session(get_engine()) as s:
        for track_id in ("T1", "T2"):
            t = s.get(TrackRow, ("r1", track_id))
            t.status, t.outcome, t.started_at = "ended", "done", supervise._now()
        s.commit()
    approvals.raise_limit("s1", "web_calls", 30, "More reading.")
    later = supervise._now() + timedelta(seconds=supervise.NO_PROGRESS_S + 60)
    monkeypatch.setattr(supervise, "_now", lambda: later)
    monkeypatch.setattr(approvals, "now", lambda: later)
    approvals.answer("r1", 1, False)
    state = supervise._state("r1", [])
    assert state["idle"] == 0
    assert supervise.stop_reason(state, get_settings().run_cap_seconds) is None


def test_a_limit_asked_in_a_turn_is_not_asked_again_after_the_owner_answered(client):
    with Session(get_engine()) as s:
        s.add(TurnRow(id=1, session_id="s1", status="working"))
        s.commit()
    approvals.raise_limit("s1", "web_calls", 30, "More reading.", 1)
    assert _answer(client, 1).status_code == 200
    again = approvals.raise_limit("s1", "web_calls", 30, "More reading.", 1)
    assert again.startswith("Waiting for the owner: R1")
    with Session(get_engine()) as s:
        assert len(s.scalars(select(RequestRow)).all()) == 1


def test_new_reason_asks_again(client):
    with Session(get_engine()) as s:
        s.add(TurnRow(id=1, session_id="s1", status="working"))
        s.commit()
    approvals.raise_limit("s1", "web_calls", 30, "More reading.", 1)
    assert _answer(client, 1, approve=False).status_code == 200
    again = approvals.raise_limit("s1", "web_calls", 30, "T2 has three papers unread.", 1)
    assert again.startswith("Waiting for the owner: R2")


def test_share_replay_after_refusal(client):
    with Session(get_engine()) as s:
        s.add(TurnRow(id=1, session_id="s1", status="working"))
        s.commit()
    compute.set_gpu_shares("s1", "T1", 3, "E1 needs more.", 1)
    assert _answer(client, 1, approve=False).status_code == 200
    again = compute.set_gpu_shares("s1", "T1", 3, "E1 needs more.", 1)
    assert again.startswith("Waiting for the owner: R1")
    with Session(get_engine()) as s:
        assert len(s.scalars(select(RequestRow)).all()) == 1


def test_an_approved_track_adds_its_experiments_gpu_budget(client):
    with Session(get_engine()) as s:
        before = s.get(RunRow, "r1").gpu_budget_seconds
        t2 = s.get(TrackRow, ("r1", "T2"))
        t2.status, t2.outcome = "ended", "done"  # frees the room T3 needs
        detail = {**PUSH, "experiment": {**PUSH["experiment"], "est_gpu_minutes": 5}}
        approvals.ask(s, "r1", "track", detail, "Worth a look.")
        s.commit()
    answered = _answer(client, 1)
    assert answered.status_code == 200, answered.json()
    with Session(get_engine()) as s:
        assert s.get(RunRow, "r1").gpu_budget_seconds == before + 360


def test_a_run_that_cannot_settle_expires_its_waiting_requests(run):
    approvals.raise_limit("s1", "web_calls", 30, "More reading.")
    supervise.fail_run("r1", "the run could not be settled: Error")
    with Session(get_engine()) as s:
        assert s.get(RequestRow, 1).status == "expired"


def test_two_share_requests_that_fit_alone_but_not_together_cannot_both_be_approved(client):
    compute.set_gpu_shares("s1", "T1", 3, "E1 needs more.")  # others 1 + 3 = 4, past the plan's 3
    compute.set_gpu_shares("s1", "T2", 2, "E2 too.")  # others 2 + 2 = 4
    assert _answer(client, 1).status_code == 200
    full = _answer(client, 2)
    assert full.status_code == 409 and "the other tracks hold 3" in full.json()["detail"]
    with Session(get_engine()) as s:
        assert s.get(TrackRow, ("r1", "T2")).gpu_shares == 1
        assert s.get(RequestRow, 2).status == "waiting"


def test_a_track_past_the_cap_or_the_schema_is_refused_not_a_server_error(client, monkeypatch):
    with Session(get_engine()) as s:
        approvals.ask(s, "r1", "track", PUSH, "Worth a look.")
        approvals.ask(s, "r1", "track", {**PUSH, "track": {**PUSH["track"], "id": "T7"}}, "Seven.")
        s.commit()
    seventh = _answer(client, 2)
    assert seventh.status_code == 409 and "schema refuses the track" in seventh.json()["detail"]
    monkeypatch.setattr(llm, "MAX_TRACKS", 2)
    capped = _answer(client, 1)
    assert capped.status_code == 409 and "the run has its 2 tracks" in capped.json()["detail"]
