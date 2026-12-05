import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app import fixtures
from app.config import get_settings
from app.db import get_engine
from app.main import app
from app.models import EventRow, ProjectRow, RunRow
from app.schemas import Graph

T0 = datetime(2026, 12, 3, 13, 0, tzinfo=UTC)


@pytest.fixture
def client(database):
    with TestClient(app) as c:
        yield c


@pytest.mark.parametrize("pid", ["fx-planned", "fx-running", "fx-done", "fx-failed"])
def test_fixture_graphs_match_the_contract(database, monkeypatch, pid):
    monkeypatch.setenv("SERVE_FIXTURES", "true")
    with TestClient(app) as c:
        g = Graph.model_validate(c.get(f"/api/projects/{pid}/graph").json())
    ids = {n.id for n in g.nodes}
    assert len(ids) == len(g.nodes)  # node ids are unique
    assert all(e.source in ids and e.target in ids for e in g.edges)
    assert {"project", "H1", "E1"} <= ids if pid != "fx-failed" else ids == {"project"}  # no plan


def _seed_running_run(tmp_path, monkeypatch):
    monkeypatch.setenv("ARTIFACTS_DIR", str(tmp_path / "artifacts"))
    get_settings.cache_clear()
    with Session(get_engine()) as s:
        s.add(
            ProjectRow(
                id="p1",
                question="Does X beat Y?",
                status="running",
                sources=[],
                plan=fixtures.PLAN.model_dump(mode="json"),
            )
        )
        s.add(
            RunRow(
                id="r1",
                project_id="p1",
                status="running",
                gpu_budget_seconds=1200,
                gpu_seconds=250.0,
                web_calls=7,
                started_at=T0,
                experiments=[
                    {"id": "E1", "status": "done", "gpu_seconds": 200.0, "metrics": []},
                    {"id": "E2", "status": "running", "gpu_seconds": 50.0, "metrics": []},
                ],
            )
        )
        payloads = [
            {
                "type": "experiment",
                "experiment_id": "E1",
                "job_id": "J1",
                "status": "running",
                "message": "J1 GPU job started: python train.py --block standard",
            },
            {
                "type": "metric",
                "experiment_id": "E1",
                "job_id": "J1",
                "name": "val_loss",
                "value": 2.31,
                "baseline": 2.40,
            },
            {
                "type": "experiment",
                "experiment_id": "E1",
                "job_id": "J1",
                "status": "done",
                "gpu_seconds": 200.0,
                "message": "J1 GPU job done (exit 0)",
            },
            {
                "type": "experiment",
                "experiment_id": "E2",
                "job_id": "J2",
                "status": "running",
                "message": "J2 GPU job started: python train.py --block diff",
            },
            {  # a CPU job: ph run-cpu ends it with a step event, never a done one
                "type": "experiment",
                "experiment_id": "E1",
                "job_id": "J3",
                "status": "running",
                "message": "J3 started: python summarize.py",
            },
            {"type": "step", "experiment_id": "E1", "job_id": "J3", "message": "J3 exited 0"},
        ]
        for i, p in enumerate(payloads, 1):
            s.add(
                EventRow(run_id="r1", source="run", seq=i, ts=T0 + timedelta(seconds=i), payload=p)
            )
        s.commit()
    art = tmp_path / "artifacts" / "r1" / "E1"
    art.mkdir(parents=True)
    (art / "artifact.json").write_text(
        json.dumps(
            {"kind": "model", "run": "r1", "name": "E1", "size": 4_200_000, "sha256": "ab" * 32}
        )
    )


def test_live_run_graph_has_training_and_sandbox_summaries(client, tmp_path, monkeypatch):
    _seed_running_run(tmp_path, monkeypatch)
    g = Graph.model_validate(client.get("/api/projects/p1/graph").json())

    j1, j2 = g.trainings
    assert (j1.job_id, j1.status, j1.gpu_seconds) == ("J1", "done", 200.0)
    assert j1.command == "python train.py --block standard"
    assert j1.metrics[0].delta_pct == pytest.approx(-3.75)
    assert j1.summary == "J1 on E1: done after 3m20s GPU; val_loss 2.31 vs baseline 2.4 (-3.8%)"
    assert (j2.status, j2.summary) == ("running", "J2 on E2: running")

    (sb,) = g.sandboxes
    assert (sb.jobs_total, sb.jobs_done, sb.jobs_failed, sb.web_calls, sb.artifacts) == (
        2,
        1,
        0,
        7,
        1,
    )
    assert sb.experiments_total == 2 and sb.experiments_done == 1
    assert "2 GPU jobs (1 ok, 0 failed), 4.2 of 20 GPU-min" in sb.summary
    assert "best E1 val_loss 2.31" in sb.summary and "1 model(s) saved" in sb.summary

    ids = {n.id: n for n in g.nodes}
    assert ids["artifact:E1"].summary.startswith("4.2 MB, sha256 abababababab")
    edges = {(e.source, e.target, e.kind) for e in g.edges}
    assert {
        ("project", "sandbox:T1", "runs"),
        ("H1", "E1", "tested_by"),
        ("sandbox:T1", "E1", "runs"),
        ("E1", "job:J1", "ran"),
        ("job:J1", "artifact:E1", "produced"),
    } <= edges
    assert all(e.source in ids and e.target in ids for e in g.edges)


def test_project_without_a_run_has_no_sandbox(client):
    with Session(get_engine()) as s:
        s.add(
            ProjectRow(
                id="p2",
                question="q?",
                status="planned",
                sources=[],
                plan=fixtures.PLAN.model_dump(mode="json"),
            )
        )
        s.commit()
    g = Graph.model_validate(client.get("/api/projects/p2/graph").json())
    assert g.sandboxes == [] and g.trainings == []
    assert {n.status for n in g.nodes if n.kind == "experiment"} == {"pending"}
