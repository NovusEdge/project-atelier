import pytest
from conftest import add_run
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.clients import keenable
from app.config import get_settings
from app.db import get_engine
from app.main import app
from app.models import EventRow, RunRow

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
        add_run()
        c.calls = calls
        yield c


def _auth(token: str = TOKEN) -> dict:
    return {"Authorization": f"Bearer {token}"}


def test_search_and_fetch_answer_and_the_api_logs_both(client):
    # The agent holds PH_RUN_TOKEN and could curl this route around atelier web, so the API's own
    # record, not jobs.jsonl alone, is what shows which web data the run saw.
    r = client.post(
        "/api/runs/r1/web/search",
        json={"query": "LoRA", "as_of": "2025-06-01T00:00:00Z"},
        headers=_auth(),
    )
    assert r.status_code == 200, r.text
    assert r.json()["results"][0]["url"] == "https://a.test"
    r = client.post("/api/runs/r1/web/fetch", json={"url": "https://a.test"}, headers=_auth())
    assert r.status_code == 200 and r.json()["content"] == "body"
    assert client.calls == [
        ("search", "LoRA", 8, "2025-06-01T00:00:00Z"),
        ("fetch", "https://a.test", None),
    ]
    events = [e for e in client.get("/api/runs/r1/events").json() if e["source"] == "web"]
    assert [e["type"] for e in events] == ["web", "web"]
    assert "LoRA" in events[0]["message"] and "2025-06-01" in events[0]["message"]
    assert "https://a.test" in events[1]["message"]
    with Session(get_engine()) as s:
        assert s.scalars(select(EventRow.track).where(EventRow.source == "web")).all() == ["T1"] * 2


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


def _search(client, query: str):
    return client.post("/api/runs/r1/web/search", json={"query": query}, headers=_auth())


def test_the_paid_limit_counts_only_calls_that_reach_the_provider(client, monkeypatch):
    monkeypatch.setenv("RUN_PAID_WEB_CALLS", "2")
    get_settings.cache_clear()
    for query in ("a", "b", "a", "b"):
        assert _search(client, query).status_code == 200
    refused = _search(client, "c")
    assert refused.status_code == 429 and "cache" in refused.json()["detail"]
    assert _search(client, "a").status_code == 200
    assert [c[1] for c in client.calls] == ["a", "b"]
    with Session(get_engine()) as s:
        run = s.get(RunRow, "r1")
        assert (run.paid_web_calls, run.web_calls) == (2, 6)


def test_the_limit_on_all_calls_stops_a_run_that_repeats_itself(client, monkeypatch):
    monkeypatch.setenv("RUN_WEB_CALLS", "3")
    get_settings.cache_clear()
    for _ in range(3):
        assert _search(client, "q").status_code == 200
    refused = _search(client, "q")
    assert refused.status_code == 429
    assert refused.json()["detail"] == "this run has made 3 web calls"
    assert len(client.calls) == 1


def test_a_cached_answer_is_logged_as_a_call_with_its_capture_date_and_the_same_hash(client):
    for _ in range(2):
        r = client.post("/api/runs/r1/web/fetch", json={"url": "https://a.test"}, headers=_auth())
        assert r.status_code == 200 and r.json()["content"] == "body"
    with Session(get_engine()) as s:
        first, second = s.scalars(select(EventRow.payload).order_by(EventRow.id)).all()
    assert (first["cached"], second["cached"]) == (False, True)
    assert second["sha256"] == first["sha256"] and second["captured_at"] == first["captured_at"]
    assert "from the cache" in second["message"] and len(client.calls) == 1


def test_a_keenable_failure_is_a_502_with_its_message_and_is_not_kept(client, monkeypatch):
    attempts = []

    async def broken(query, n=8, as_of=None):
        attempts.append(query)
        raise keenable.KeenableError("Feature not enabled")

    monkeypatch.setattr(keenable, "search", broken)
    for _ in range(2):
        r = _search(client, "q")
        assert r.status_code == 502 and "Feature not enabled" in r.json()["detail"]
    assert attempts == ["q", "q"]
