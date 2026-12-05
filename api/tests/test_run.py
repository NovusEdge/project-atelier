from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app import fixtures
from app.db import get_engine
from app.main import app
from app.models import EventRow, ProjectRow, RunRow
from app.runlog import findings_from

RESULTS = {
    "experiments": [
        {
            "id": "E1",
            "status": "done",
            "gpu_seconds": 209.4,
            "metrics": [
                {
                    "id": "E1:exact_match",
                    "name": "exact_match",
                    "value": 0.862,
                    "baseline": 0.412,
                    "job_id": "J2",
                }
            ],
        }
    ],
    "hypotheses": [
        {"id": "H1", "verdict": "supported", "evidence": "Rose to 0.862 [E1:exact_match]."}
    ],
    "next_directions": ["Try three seeds."],
}
JOB = {
    "job_id": "J2",
    "experiment_id": "E1",
    "kind": "gpu",
    "command": "bash run.sh",
    "inputs": [{"path": "E1/config.yaml", "sha256": "ab", "bytes": 10}],
    "started_at": "2026-12-03T15:00:00+00:00",
    "ended_at": "2026-12-03T15:03:30+00:00",
    "exit_code": 0,
    "gpu_seconds": 209.4,
    "log_path": "E1/J2.log",
    "outputs": [],
}


def test_findings_carry_report_and_provenance():
    f = findings_from(RESULTS, "# Report\nRose [E1:exact_match].", [JOB, {"not": "a job"}])
    assert f.report_md.startswith("# Report")
    assert f.hypotheses[0].verdict == "supported"
    assert [j.job_id for j in f.provenance.jobs] == ["J2"]
    assert f.provenance.metrics[0].id == "E1:exact_match"


def test_findings_reject_a_bad_verdict():
    bad = {**RESULTS, "hypotheses": [{"id": "H1", "verdict": "probably", "evidence": "x"}]}
    with pytest.raises(ValueError):
        findings_from(bad, "", [])


@pytest.fixture
def client(database):
    with TestClient(app) as c:
        yield c


def _planned(pid: str = "p1") -> str:
    with Session(get_engine()) as s:
        s.add(
            ProjectRow(
                id=pid,
                question="q?",
                status="planned",
                sources=[],
                plan=fixtures.PLAN.model_dump(mode="json"),
            )
        )
        s.commit()
    return pid


def test_approve_starts_a_run_with_the_plans_gpu_budget(client):
    pid = _planned()
    r = client.post(f"/api/projects/{pid}/approve")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "running"
    run = r.json()["run"]
    assert run["gpu_budget_seconds"] == fixtures.PLAN.limits.gpu_budget_seconds
    with Session(get_engine()) as s:
        assert len(s.query(RunRow).one().web_token) == 48  # ph web's bearer for this run
    # A second approve (a double click) returns the same project and starts nothing more.
    again = client.post(f"/api/projects/{pid}/approve")
    assert again.status_code == 200 and again.json()["run"] == run
    with Session(get_engine()) as s:
        assert s.query(RunRow).count() == 1


def test_approve_reads_a_plan_stored_when_plans_still_carried_credits(client):
    with Session(get_engine()) as s:
        plan = {**fixtures.PLAN.model_dump(mode="json"), "est_credits": 24, "reserve_credits": 29}
        s.add(ProjectRow(id="old", question="q?", status="planned", sources=[], plan=plan))
        s.commit()
    r = client.post("/api/projects/old/approve")
    assert r.status_code == 200, r.text
    assert r.json()["run"]["gpu_budget_seconds"] == fixtures.PLAN.limits.gpu_budget_seconds


def test_events_after_a_seq_in_order(client):
    pid = _planned()
    with Session(get_engine()) as s:
        s.add(
            RunRow(
                id="r1",
                project_id=pid,
                status="running",
                gpu_budget_seconds=60,
            )
        )
        for seq, src in ((1, "run"), (1, "agent"), (2, "run")):
            s.add(
                EventRow(
                    run_id="r1",
                    source=src,
                    seq=seq,
                    ts=datetime.now(UTC),
                    payload={"type": "step", "message": f"{src}{seq}"},
                )
            )
        s.commit()
    # seq is one cursor across both sources, in insertion order.
    events = client.get(f"/api/projects/{pid}/events", params={"after": 2}).json()
    assert [(e["seq"], e["source"], e["message"]) for e in events] == [(3, "run", "run2")]
    assert len(client.get(f"/api/projects/{pid}/events").json()) == 3


def test_provenance_metrics_come_from_recorded_events_not_the_agents_file():
    results = {
        **RESULTS,
        "experiments": [
            {
                **RESULTS["experiments"][0],
                "metrics": [
                    {
                        "id": "E1:exact_match",
                        "name": "exact_match",
                        "value": 0.862,
                        "baseline": 0.412,
                    }
                ],
            }
        ],
    }
    recorded = [
        {
            "type": "metric",
            "id": "E1:exact_match",
            "experiment_id": "E1",
            "name": "exact_match",
            "value": 0.862,
            "baseline": 0.412,
            "job_id": "J2",
        },
    ]
    f = findings_from(results, "", [JOB], recorded)
    assert [(m.id, m.job_id) for m in f.provenance.metrics] == [("E1:exact_match", "J2")]
    assert f.experiments[0].metrics[0].job_id == "J2"


def test_gpu_key_file_ends_with_one_newline():
    from app.workflows import gpu_key_file

    pem = "-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----"
    assert gpu_key_file(pem) == pem + "\n"  # .env loaders drop it; ssh refuses the key without it
    assert gpu_key_file(pem + "\n\n") == pem + "\n"
