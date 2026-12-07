import pytest
from conftest import add_run, add_source
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import models
from app.config import get_settings
from app.db import get_engine
from app.main import app
from app.models import EventRow, ReadRow, SessionRow


@pytest.fixture
def client(database, monkeypatch):
    monkeypatch.setenv("VERDA_INFERENCE_KEY", "v")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    get_settings.cache_clear()
    with TestClient(app) as c:
        yield c


def new_project(client, name="On rank") -> str:
    r = client.post("/api/projects", json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def new_session(client, pid, model="verda:glm-5-4") -> dict:
    r = client.post(f"/api/projects/{pid}/sessions", json={"model": model})
    assert r.status_code == 201, r.text
    return r.json()


def test_the_picker_lists_the_offered_models(client):
    ids = [m["id"] for m in client.get("/api/models").json()]
    assert ids == ["verda:deepseek-4-1-flash-1017", "verda:glm-5-4", "verda:kimi-k3-1-pro"]


def test_a_project_is_created_renamed_archived_and_listed(client):
    pid = new_project(client)
    renamed = client.patch(f"/api/projects/{pid}", json={"name": "On rank, again"})
    assert renamed.json()["name"] == "On rank, again"
    assert client.patch(f"/api/projects/{pid}", json={"archived": True}).json()["archived"] is True
    assert client.get("/api/projects").json() == []
    assert [p["id"] for p in client.get("/api/projects", params={"archived": True}).json()] == [pid]
    restored = client.patch(f"/api/projects/{pid}", json={"archived": False})
    assert restored.json()["archived"] is False


def test_a_project_shows_its_sessions_runs_and_reading_list(client):
    pid, sid, rid = add_run(status="done")
    add_source(pid, "S1", "text")
    body = client.get(f"/api/projects/{pid}").json()
    assert [s["id"] for s in body["sessions"]] == [sid]
    assert [(r["id"], r["kind"], r["status"]) for r in body["runs"]] == [(rid, "explore", "done")]
    assert [s["id"] for s in body["sources"]] == ["S1"]


def test_a_session_needs_an_offered_model_and_an_open_project(client):
    pid = new_project(client)
    r = client.post(f"/api/projects/{pid}/sessions", json={"model": "anthropic:claude-sonnet-5-5"})
    assert r.status_code == 422 and "not offered" in r.json()["detail"]
    client.patch(f"/api/projects/{pid}", json={"archived": True})
    assert (
        client.post(f"/api/projects/{pid}/sessions", json={"model": "verda:glm-5-4"}).status_code
        == 409
    )


def test_a_session_is_renamed_archived_and_read(client):
    pid = new_project(client)
    sid = new_session(client, pid)["id"]
    renamed = client.patch(f"/api/sessions/{sid}", json={"title": "Rank sweep"})
    assert renamed.json()["title"] == "Rank sweep"
    body = client.patch(f"/api/sessions/{sid}", json={"archived": True}).json()
    assert body["archived"] is True and body["working"] is False and body["tokens_used"] == 0
    assert client.get("/api/sessions/nope").status_code == 404


def test_an_archived_session_or_project_is_not_open(client):
    from fastapi import HTTPException

    from app.projects import open_session

    pid = new_project(client)
    sid = new_session(client, pid)["id"]
    with Session(get_engine()) as s:
        assert open_session(s, sid).id == sid
    client.patch(f"/api/sessions/{sid}", json={"archived": True})
    client.patch(f"/api/sessions/{sid}", json={"archived": False})
    client.patch(f"/api/projects/{pid}", json={"archived": True})
    with Session(get_engine()) as s, pytest.raises(HTTPException) as caught:
        open_session(s, sid)
    assert caught.value.status_code == 409
    with Session(get_engine()) as s, pytest.raises(HTTPException) as caught:
        open_session(s, "nope")
    assert caught.value.status_code == 404


def test_nothing_is_deleted_while_a_run_or_a_turn_is_in_progress(client):
    pid, sid, rid = add_run(status="running")
    assert client.delete(f"/api/projects/{pid}").status_code == 409
    assert client.delete(f"/api/sessions/{sid}").status_code == 409
    with Session(get_engine()) as s:
        s.get(models.RunRow, rid).status = "done"
        s.get(SessionRow, sid).working_turn = 7
        s.commit()
    assert client.delete(f"/api/sessions/{sid}").status_code == 409


def test_deleting_a_project_leaves_no_row_of_it(client):
    pid, sid, rid = add_run(status="done")
    add_source(pid, "S1", "text")
    other = new_project(client, "Kept")
    with Session(get_engine()) as s:
        s.add(EventRow(run_id=rid, source="run", seq=1, ts=models.now(), payload={}))
        s.add(ReadRow(run_id=rid, source_id="S1", section=0, chars=4, sha256="x" * 64))
        s.add(ReadRow(session_id=sid, source_id="S1", section=1, chars=4, sha256="x" * 64))
        s.add(models.RunFileRow(run_id=rid, track="T1", path="exp/E1/a.py", sha256="0" * 64,
                                content=b"a = 1\n"))  # fmt: skip
        s.add(models.InboxRow(session_id=sid, kind="owner", text="hi"))
        s.add(models.TurnRow(session_id=sid, status="done"))
        s.add(models.PlanRow(session_id=sid, version=1, body={}, author="lead", status="proposed"))
        s.commit()
    assert client.delete(f"/api/projects/{pid}").status_code == 204
    with Session(get_engine()) as s:
        for table in models.Base.metadata.sorted_tables:
            if table.name in ("web_texts", "web_cache"):
                continue  # the node's web cache, which no project owns
            if table.name == "projects":
                assert s.scalar(select(func.count()).select_from(table)) == 1  # the other one
                continue
            assert s.scalar(select(func.count()).select_from(table)) == 0, table.name
    assert [p["id"] for p in client.get("/api/projects").json()] == [other]


def test_deleting_a_session_keeps_the_project_and_its_reading_list(client):
    pid, sid, rid = add_run(status="failed")
    add_source(pid, "S1", "text")
    assert client.delete(f"/api/sessions/{sid}").status_code == 204
    body = client.get(f"/api/projects/{pid}").json()
    assert (
        body["sessions"] == []
        and body["runs"] == []
        and [s["id"] for s in body["sources"]] == ["S1"]
    )
