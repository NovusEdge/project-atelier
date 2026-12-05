import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.schemas import Event, Project


@pytest.fixture
def client(database, monkeypatch):
    monkeypatch.setenv("SERVE_FIXTURES", "true")
    with TestClient(app) as c:
        yield c


@pytest.mark.parametrize(
    "pid", ["fx-mapping", "fx-planning", "fx-planned", "fx-running", "fx-done", "fx-failed"]
)
def test_fixture_projects_match_the_contract(client, pid):
    body = client.get(f"/api/projects/{pid}").json()
    assert Project.model_validate(body).id == pid


def test_unknown_project_is_404(client):
    assert client.get("/api/projects/nope").status_code == 404


def test_events_after_seq(client):
    events = [
        Event.model_validate(e)
        for e in client.get("/api/projects/fx-running/events?after=10").json()
    ]
    assert events and all(e.seq > 10 for e in events)


def test_question_length_is_validated(client):
    assert client.post("/api/projects", json={"question": ""}).status_code == 422
    assert client.post("/api/projects", json={"question": "x" * 5000}).status_code == 422


def test_done_fixture_citations_resolve(client):
    p = Project.model_validate(client.get("/api/projects/fx-done").json())
    metric_ids = {m.id for m in p.findings.provenance.metrics}
    source_ids = {s.id for s in p.sources}
    assert "[E1:exact_match]" in p.findings.report_md
    assert {"E1:exact_match", "E2:exact_match"} <= metric_ids and "S7" in source_ids
