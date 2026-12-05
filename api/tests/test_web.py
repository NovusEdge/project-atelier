import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app import fixtures
from app.clients import keenable
from app.db import get_engine
from app.main import app
from app.models import ProjectRow, RunRow

TOKEN = "t" * 48


@pytest.fixture
def client(database, monkeypatch):
    calls = []

    async def search(query, n=8, as_of=None):
        calls.append(("search", query, n, as_of))
        return [
            {
                "title": "T",
                "url": "https://a.test",
                "snippet": "s",
                "acquired_at": "2025-05-01T00:00:00Z",
            }
        ]

    async def fetch_page(url, as_of=None):
        calls.append(("fetch", url, as_of))
        return {
            "url": url,
            "status": "ok",
            "title": "T",
            "content": "body",
            "truncated": False,
            "total_chars": 4,
        }

    monkeypatch.setattr(keenable, "search", search)
    monkeypatch.setattr(keenable, "fetch_page", fetch_page)
    with TestClient(app) as c:
        with Session(get_engine()) as s:
            s.add(
                ProjectRow(
                    id="p1",
                    question="q?",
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
                    gpu_budget_seconds=60,
                    web_token=TOKEN,
                )
            )
            s.commit()
        c.calls = calls
        yield c


def _auth(token: str = TOKEN) -> dict:
    return {"Authorization": f"Bearer {token}"}


def test_search_as_of_goes_to_the_time_machine(client):
    r = client.post(
        "/api/runs/r1/web/search",
        json={"query": "LoRA", "as_of": "2025-06-01T00:00:00Z"},
        headers=_auth(),
    )
    assert r.status_code == 200, r.text
    assert r.json()["results"][0]["url"] == "https://a.test"
    assert client.calls == [("search", "LoRA", 8, "2025-06-01T00:00:00Z")]


def test_fetch_returns_the_page(client):
    r = client.post("/api/runs/r1/web/fetch", json={"url": "https://a.test"}, headers=_auth())
    assert r.status_code == 200 and r.json()["content"] == "body"


def test_wrong_token_or_finished_run_is_401(client):
    assert (
        client.post(
            "/api/runs/r1/web/search", json={"query": "q"}, headers=_auth("x" * 48)
        ).status_code
        == 401
    )
    assert client.post("/api/runs/r1/web/search", json={"query": "q"}).status_code == 401
    with Session(get_engine()) as s:
        s.get(RunRow, "r1").status = "done"
        s.commit()
    assert (
        client.post("/api/runs/r1/web/search", json={"query": "q"}, headers=_auth()).status_code
        == 401
    )


def test_future_as_of_is_422(client):
    r = client.post(
        "/api/runs/r1/web/search",
        json={"query": "q", "as_of": "2999-01-01T00:00:00Z"},
        headers=_auth(),
    )
    assert r.status_code == 422


def test_thirty_calls_per_run(client):
    for _ in range(30):
        assert (
            client.post("/api/runs/r1/web/search", json={"query": "q"}, headers=_auth()).status_code
            == 200
        )
    assert (
        client.post(
            "/api/runs/r1/web/fetch", json={"url": "https://a.test"}, headers=_auth()
        ).status_code
        == 429
    )


def test_keenable_failure_is_502_with_its_message(client, monkeypatch):
    async def broken(query, n=8, as_of=None):
        raise keenable.KeenableError("Feature not enabled")

    monkeypatch.setattr(keenable, "search", broken)
    r = client.post("/api/runs/r1/web/search", json={"query": "q"}, headers=_auth())
    assert r.status_code == 502 and "Feature not enabled" in r.json()["detail"]


def test_every_web_call_is_logged_by_the_api_itself(client):
    # The agent holds PH_RUN_TOKEN and could curl this route around ph web, so the API's own
    # record, not jobs.jsonl alone, is what shows which web data the run saw.
    client.post(
        "/api/runs/r1/web/search",
        json={"query": "LoRA", "as_of": "2025-06-01T00:00:00Z"},
        headers=_auth(),
    )
    client.post("/api/runs/r1/web/fetch", json={"url": "https://a.test"}, headers=_auth())
    events = [e for e in client.get("/api/projects/p1/events").json() if e["source"] == "web"]
    assert [e["type"] for e in events] == ["web", "web"]
    assert "LoRA" in events[0]["message"] and "2025-06-01" in events[0]["message"]
    assert "https://a.test" in events[1]["message"]
