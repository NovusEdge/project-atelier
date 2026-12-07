from datetime import UTC, datetime

import pytest
from conftest import PLAN, add_run, add_source
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import gate, plans, tracks
from app.config import get_settings
from app.db import get_engine
from app.llm import PlanProposal
from app.main import app
from app.models import (
    EventRow,
    GpuBoxRow,
    InboxRow,
    PlanRow,
    ProjectRow,
    ReadRow,
    RunRow,
    SessionRow,
    TrackRow,
)

RULE = {
    "hypothesis": "H1",
    "experiment": "E1",
    "metric": "exact_match",
    "compare_to": "base",
    "better": "higher",
    "seeds": 1,
    "supported": {"mean_gain_min": 0.05, "every_seed_improves": True},
    "refuted": {"mean_gain_max": 0.01},
}
EXPERIMENT = {
    "id": "E1",
    "hypothesis_id": "H1",
    "title": "rank 16",
    "measures": "exact_match",
    "est_gpu_minutes": 3,
}
PROPOSAL = {
    "kind": "explore",
    "intent": "Find whether fine-tuning beats the base model, by exact match.",
    "hypotheses": [{"id": "H1", "text": "Fine-tuning beats the base model [S1]."}],
    "experiments": [EXPERIMENT],
}
FORCE_PROPOSAL = {
    **PROPOSAL,
    "kind": "test",
    "experiments": [{**EXPERIMENT, "measures": "mean_abs_force"}],
}
FORCE_RULE = {**RULE, "metric": "mean_abs_force", "better": "higher"}
FOUND = {
    "hypotheses": [
        {"id": "H1", "verdict": "supported", "evidence": "It rose [E1:exact_match_r16]."}
    ],
    "experiments": [],
    "report_md": "",
    "next_directions": [],
    "provenance": {
        "jobs": [],
        "metrics": [
            {"id": "E1:exact_match_r8", "name": "exact_match_r8", "value": 0.7, "baseline": 0.412},
            {
                "id": "E1:exact_match_r16",
                "name": "exact_match_r16",
                "value": 0.862,
                "baseline": 0.412,
            },
            {
                "id": "E1:lenient_match_r16",
                "name": "lenient_match_r16",
                "value": 0.99,
                "baseline": 0.1,
            },
        ],
    },
}


@pytest.fixture
def client(database, monkeypatch):
    monkeypatch.setenv("VERDA_INFERENCE_KEY", "v")
    get_settings.cache_clear()
    with TestClient(app) as c:
        with Session(get_engine()) as s:
            s.add(ProjectRow(id="p1", name="On rank"))
            s.add(SessionRow(id="s1", project_id="p1", title="", model="verda:glm-5-4"))
            s.commit()
        add_source("p1", "S1", "text")
        add_source("p1", "S2", "text")
        yield c


def read_past_abstract(sid="S1", session="s1"):
    with Session(get_engine()) as s:
        s.add(ReadRow(session_id=session, source_id=sid, section=1, chars=4, sha256="x" * 64))
        s.commit()


def propose(proposal=PROPOSAL, author="lead") -> int:
    with Session(get_engine()) as s:
        row = plans.propose(s, "s1", PlanProposal.model_validate(proposal), author)
        s.commit()
        return row.version


def store(body: dict) -> None:
    """A plan version written past the checks a proposal passes, as an older one could be."""
    with Session(get_engine()) as s:
        row = plans.to_plan(PlanProposal.model_validate(PROPOSAL)).model_dump(mode="json")
        s.add(
            PlanRow(
                session_id="s1", version=1, body={**row, **body}, author="owner", status="proposed"
            )
        )
        s.commit()


def test_a_proposal_becomes_a_version_with_limits_and_supersedes_the_waiting_one(client):
    read_past_abstract()
    assert propose() == 1
    assert propose({**PROPOSAL, "intent": "Find it again, by exact match."}) == 2
    with Session(get_engine()) as s:
        rows = s.scalars(select(PlanRow).order_by(PlanRow.version)).all()
        assert [(r.version, r.status) for r in rows] == [(1, "superseded"), (2, "proposed")]
        assert rows[1].body["version"] == 2 and rows[1].body["limits"]["gpu_budget_seconds"] == 276


def test_a_plan_may_cite_only_what_a_lead_of_the_project_read_past_its_abstract(client):
    msg = "H1 cites .S1., which no lead of this project has read past its abstract"
    with pytest.raises(plans.PlanProblems, match=msg):
        propose()
    with Session(get_engine()) as s:
        s.add(ReadRow(run_id=None, session_id="s1", source_id="S1", section=0, chars=4, sha256="x"))
        s.commit()
    with pytest.raises(plans.PlanProblems):
        propose()  # section 0 is the abstract
    with Session(get_engine()) as s:
        s.add(ProjectRow(id="p2", name="Other"))
        s.add(SessionRow(id="s2", project_id="p2", title="", model="verda:glm-5-4"))
        s.commit()
    read_past_abstract(session="s2")
    with pytest.raises(plans.PlanProblems):
        propose()  # read in another project
    read_past_abstract()
    assert propose() == 1


def test_the_owner_edits_the_plan_into_a_new_version(client):
    read_past_abstract()
    propose()
    r = client.put("/api/sessions/s1/plan", json={**PROPOSAL, "kind": "test", "pass_rules": [RULE]})
    assert r.status_code == 200, r.text
    plan = r.json()["plan"]
    assert (plan["version"], plan["author"], plan["status"]) == (2, "owner", "proposed")
    bad = client.put("/api/sessions/s1/plan", json={**PROPOSAL, "kind": "test"})  # no rules
    assert bad.status_code == 422 and client.get("/api/sessions/s1").json()["plan"]["version"] == 2


def test_approval_names_its_version_freezes_it_and_starts_one_run(client):
    read_past_abstract()
    propose()
    propose()
    stale = client.post("/api/sessions/s1/approve", json={"version": 1})
    assert stale.status_code == 409 and "version 2" in stale.json()["detail"]
    r = client.post("/api/sessions/s1/approve", json={"version": 2})
    assert r.status_code == 200, r.text
    assert r.json()["plan"]["status"] == "approved" and len(r.json()["runs"]) == 1
    again = client.post("/api/sessions/s1/approve", json={"version": 2})  # a double click
    assert again.status_code == 200 and again.json()["runs"] == r.json()["runs"]
    with Session(get_engine()) as s:
        run = s.scalars(select(RunRow)).one()
        assert run.session_id == "s1" and run.question == PROPOSAL["intent"]
        assert run.plan["approved_at"] and run.plan["version"] == 2
        assert run.gpu_budget_seconds == PLAN.limits.gpu_budget_seconds
        assert [(t.id, t.status, len(t.token)) for t in s.scalars(select(TrackRow))] == [
            ("T1", "planned", 48)
        ]
        assert [e.payload["type"] for e in s.scalars(select(EventRow))] == ["approved"]
        inbox = s.scalars(select(InboxRow.text)).all()
        assert inbox == [
            f"The owner approved plan version 2. Run {run.id} is starting: open its VMs with "
            "open_vm and start its tracks with start_agent."
        ]
        assert s.get(SessionRow, "s1").working_turn is not None


def test_approval_freezes_the_rules_and_writes_the_event_first(client):
    read_past_abstract()
    r = client.put("/api/sessions/s1/plan", json={**PROPOSAL, "kind": "test", "pass_rules": [RULE]})
    assert r.json()["plan"]["plan"]["rules_sha256"] is None  # frozen only at approval
    r = client.post("/api/sessions/s1/approve", json={"version": 1})
    assert r.status_code == 200, r.text
    with Session(get_engine()) as s:
        run = s.scalars(select(RunRow)).one()
        digest = gate.verify.verdicts.rules_hash([RULE])
        assert run.plan["rules_sha256"] == digest and run.plan["approved_at"]
        (event,) = s.scalars(select(EventRow).where(EventRow.run_id == run.id)).all()
        assert (event.source, event.seq, event.payload["type"]) == ("run", 0, "approved")
        assert event.payload["rules_sha256"] == digest
        assert event.payload["message"] == "The plan is approved and its pass rules are frozen."
        assert s.scalars(select(PlanRow)).one().body["rules_sha256"] == digest


def test_approval_names_harness(client):
    read_past_abstract()
    propose()
    assert client.post("/api/sessions/s1/approve", json={"version": 1}).status_code == 200
    with Session(get_engine()) as s:
        (event,) = s.scalars(select(EventRow)).all()
    assert event.payload["harness_version"] == tracks.harness_version()


def test_an_explore_plan_is_approved_with_no_hash(client):
    read_past_abstract()
    propose()
    assert client.post("/api/sessions/s1/approve", json={"version": 1}).status_code == 200
    with Session(get_engine()) as s:
        run = s.scalars(select(RunRow)).one()
        assert run.plan["rules_sha256"] is None and run.plan["approved_at"]
        assert s.scalars(select(EventRow)).one().payload["message"] == "The plan is approved."


def test_a_test_plan_without_a_rule_for_every_hypothesis_is_not_approved(client):
    store({"kind": "test", "pass_rules": []})
    r = client.post("/api/sessions/s1/approve", json={"version": 1})
    assert r.status_code == 409 and "H1 has no pass rule" in r.json()["detail"]
    with Session(get_engine()) as s:
        assert s.scalars(select(RunRow)).first() is None
        assert s.scalars(select(PlanRow)).one().status == "proposed"


def test_a_rule_that_calls_the_wrong_direction_better_is_refused_wherever_rules_enter(client):
    read_past_abstract()
    put = client.put("/api/sessions/s1/plan", json={**FORCE_PROPOSAL, "pass_rules": [FORCE_RULE]})
    assert put.status_code == 422
    for word in ("H1", "mean_abs_force", "lower"):
        assert word in put.json()["detail"]
    right = {**FORCE_RULE, "better": "lower"}
    assert (
        client.put(
            "/api/sessions/s1/plan", json={**FORCE_PROPOSAL, "pass_rules": [right]}
        ).status_code
        == 200
    )

    with Session(get_engine()) as s:
        s.query(PlanRow).delete()
        s.commit()
    store(
        {
            "kind": "test",
            "experiments": FORCE_PROPOSAL["experiments"],
            "pass_rules": [FORCE_RULE],
        }
    )
    r = client.post("/api/sessions/s1/approve", json={"version": 1})
    assert r.status_code == 409 and "mean_abs_force" in r.json()["detail"]


def test_nothing_is_approved_when_nothing_waits_or_the_session_is_archived(client):
    assert client.post("/api/sessions/s1/approve", json={"version": 1}).status_code == 409
    read_past_abstract()
    propose()
    client.patch("/api/sessions/s1", json={"archived": True})
    assert client.post("/api/sessions/s1/approve", json={"version": 1}).status_code == 409


def test_a_third_run_waits_for_one_of_two_to_end(client):
    add_run(status="running", ids=("p1", "s1", "r1"))
    add_run(status="starting", ids=("p1", "s1", "r2"))
    read_past_abstract()
    propose()
    r = client.post("/api/sessions/s1/approve", json={"version": 1})
    assert r.status_code == 409 and "2 runs are in progress" in r.json()["detail"]


def test_the_loser_of_two_approvals_starts_no_second_run(client, monkeypatch):
    read_past_abstract()
    propose()
    real_claim = plans.claim

    def winner_goes_first(s, plan_id):
        with Session(get_engine()) as other:
            assert real_claim(other, plan_id)
            row = other.get(PlanRow, plan_id)
            at = datetime.now(UTC)
            row.body = gate.freeze(row.body, at)
            row.run_id = plans.start_run(other, other.get(SessionRow, "s1"), row.body, at)
            other.commit()
        return real_claim(s, plan_id)

    monkeypatch.setattr(plans, "claim", winner_goes_first)
    r = client.post("/api/sessions/s1/approve", json={"version": 1})
    assert r.status_code == 200, r.text
    with Session(get_engine()) as s:
        run = s.scalars(select(RunRow)).one()
        assert s.scalars(select(EventRow)).one().payload["type"] == "approved"
    assert r.json()["plan"]["status"] == "approved" and r.json()["plan"]["run_id"] == run.id
    assert [x["id"] for x in r.json()["runs"]] == [run.id]


def test_a_test_run_is_drafted_from_a_finished_explore_run(client):
    pid, sid, rid = add_run(status="done", ids=("p1", "s1", "r1"))
    with Session(get_engine()) as s:
        s.get(RunRow, rid).findings = FOUND
        s.commit()
    r = client.post(f"/api/runs/{rid}/test")
    assert r.status_code == 201, r.text
    plan = r.json()["plan"]
    assert plan["plan"]["kind"] == "test" and plan["author"] == "owner"
    assert plan["plan"]["approved_at"] is None and plan["plan"]["rules_sha256"] is None
    # The best-moving form of the planned measure, supported at half the gain it showed.
    assert plan["plan"]["pass_rules"] == [
        {
            "hypothesis": "H1",
            "experiment": "E1",
            "metric": "exact_match_r16",
            "compare_to": "baseline",
            "better": "higher",
            "seeds": 1,
            "supported": {"mean_gain_min": 0.23, "every_seed_improves": True},
            "refuted": {"mean_gain_max": 0.0},
        }
    ]
    with Session(get_engine()) as s:
        assert "drafted from its metrics" in s.scalars(select(InboxRow.text)).one()
        assert s.get(SessionRow, "s1").working_turn == 1  # the lead is asked to check the rules
    assert (
        client.post(f"/api/runs/{rid}/test").status_code == 201
    )  # a second draft is a new version
    assert client.post("/api/sessions/s1/approve", json={"version": 2}).status_code == 200


def test_only_a_finished_explore_run_can_be_followed_by_a_test_run(client):
    running = add_run(status="running", ids=("p1", "s1", "r9"))[2]
    tested = add_run(
        status="done",
        plan={**PLAN.model_dump(mode="json"), "kind": "test", "pass_rules": [RULE]},
        ids=("p1", "s1", "r8"),
    )[2]
    assert client.post(f"/api/runs/{running}/test").status_code == 409
    assert client.post(f"/api/runs/{tested}/test").status_code == 409
    assert client.post("/api/runs/nope/test").status_code == 404


def test_approving_a_plan_with_gpu_time_starts_the_box(client, monkeypatch):
    monkeypatch.setenv("GPU_BOX_COMMAND", "box")
    get_settings.cache_clear()
    read_past_abstract()
    propose()
    assert client.post("/api/sessions/s1/approve", json={"version": 1}).status_code == 200
    with Session(get_engine()) as s:
        box = s.get(GpuBoxRow, "box")
        assert (box.state, box.generation) == ("starting", 1)


def test_a_proposal_gets_the_default_compute_and_an_edit_past_the_cpu_limit_is_refused(client):
    read_past_abstract()
    propose()
    with Session(get_engine()) as s:
        body = plans.latest(s, "s1").body
    assert [t["id"] for t in body["tracks"]] == ["T1"] and body["vms"][0]["id"] == "V1"
    tracks = [{**body["tracks"][0], "cpus": 9}]
    r = client.put("/api/sessions/s1/plan", json={**PROPOSAL, "vms": body["vms"], "tracks": tracks})
    assert r.status_code == 422  # 9 CPUs is past the model's limit of 8


def test_a_session_runs_one_plan_at_a_time(client):
    add_run(status="running", ids=("p1", "s1", "r1"))
    read_past_abstract()
    propose()
    r = client.post("/api/sessions/s1/approve", json={"version": 1})
    assert r.status_code == 409 and "run r1 of this session is in progress" in r.json()["detail"]


def test_a_pi_track_names_a_verda_model_on_offer(monkeypatch):
    monkeypatch.setenv("VERDA_INFERENCE_KEY", "v")
    monkeypatch.setenv("LEAD_MODELS", "verda:glm-5-4,anthropic:claude-sonnet-5-5")
    get_settings.cache_clear()
    track = PLAN.tracks[0]
    assert (
        plans.agent_problems([track.model_copy(update={"harness": "pi", "model": "verda:glm-5-4"})])
        == []
    )
    unknown = plans.agent_problems(
        [track.model_copy(update={"harness": "pi", "model": "verda:none"})]
    )
    assert unknown == ["T1: a pi track names one of verda:glm-5-4"]
    named = plans.agent_problems([track.model_copy(update={"model": "verda:glm-5-4"})])
    assert named == ["T1: a Claude Code track runs the node's agent model; leave its model empty"]
