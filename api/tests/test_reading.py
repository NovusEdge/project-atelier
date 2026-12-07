import hashlib

import pytest
from conftest import add_run, add_source
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_engine
from app.main import app
from app.models import ReadRow, RunRow
from app.reading import serve
from app.sources import sections

TOKEN = "t" * 48
AUTH = {"Authorization": f"Bearer {TOKEN}"}
PAPER = (
    "# On rank\n\n## Abstract\n\n"
    + "We study rank. " * 40
    + "\n\n## Introduction\n\n"
    + "Rank matters in several ways. " * 30
    + "\n\n## Method\n\n"
    + "We train adapters of several ranks. " * 250
)
NOTE = "A short note with only an abstract."


@pytest.fixture
def client(database):
    with TestClient(app) as c:
        add_run()
        add_source("p1", "S1", PAPER)
        add_source("p1", "S2", NOTE, depth="abstract")
        yield c


def rows() -> list[tuple]:
    with Session(get_engine()) as s:
        found = s.scalars(select(ReadRow).order_by(ReadRow.id)).all()
        return [(r.run_id, r.source_id, r.section, r.chars, r.sha256) for r in found]


def test_a_read_returns_one_section_with_the_outline_and_is_recorded(client):
    r = client.post("/api/runs/r1/read", json={"source": "S1", "section": 1}, headers=AUTH)
    assert r.status_code == 200, r.text
    body, parts = r.json(), sections(PAPER)
    assert body["text"] == parts[1]["text"] and body["text"].startswith("## Introduction")
    assert (body["source"], body["section"], body["sections"]) == ("S1", 1, len(parts))
    first = {"section": 0, "heading": "Title and abstract", "chars": len(parts[0]["text"])}
    assert body["outline"][0] == first
    assert len(body["outline"]) == len(parts) > 3
    digest = hashlib.sha256(parts[1]["text"].encode()).hexdigest()
    assert rows() == [("r1", "S1", 1, len(parts[1]["text"]), digest)]


def test_a_read_without_a_section_is_the_abstract_and_a_section_read_twice_is_one_row(client):
    for _ in range(2):
        r = client.post("/api/runs/r1/read", json={"source": "S1"}, headers=AUTH)
        assert r.status_code == 200 and "We study rank." in r.json()["text"]
    assert [row[2] for row in rows()] == [0]
    client.post("/api/runs/r1/read", json={"source": "S1", "section": 1}, headers=AUTH)
    assert [row[2] for row in rows()] == [0, 1]


def test_a_section_that_no_longer_matches_what_was_served_does_not_count_as_read(client):
    from app.reading import served

    client.post("/api/runs/r1/read", json={"source": "S1", "section": 1}, headers=AUTH)
    client.post("/api/runs/r1/read", json={"source": "S1", "section": 2}, headers=AUTH)
    parts = sections(PAPER)
    with Session(get_engine()) as s:
        s.scalars(select(ReadRow).where(ReadRow.section == 2)).one().sha256 = "0" * 64
        s.commit()
        assert served(s, "r1", {"S1": PAPER}) == [("S1", 1, parts[1]["text"])]


def test_a_source_with_only_an_abstract_has_one_section(client):
    r = client.post("/api/runs/r1/read", json={"source": "S2"}, headers=AUTH)
    assert r.json()["sections"] == 1 and r.json()["text"] == NOTE
    r = client.post("/api/runs/r1/read", json={"source": "S2", "section": 1}, headers=AUTH)
    assert r.status_code == 404 and r.json()["detail"] == "S2 has sections 0 to 0"


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ({"source": "S9"}, 404),
        ({"source": "../etc/passwd"}, 422),
        ({"source": "S1", "section": -1}, 422),
    ],
)
def test_what_cannot_be_served_is_refused_and_not_recorded(client, body, status):
    assert client.post("/api/runs/r1/read", json=body, headers=AUTH).status_code == status
    assert rows() == []


def test_only_the_runs_own_token_reads_and_only_while_it_runs(client):
    assert client.post("/api/runs/r1/read", json={"source": "S1"}).status_code == 401
    wrong = {"Authorization": "Bearer " + "x" * 48}
    assert client.post("/api/runs/r1/read", json={"source": "S1"}, headers=wrong).status_code == 401
    assert (
        client.post("/api/runs/nope/read", json={"source": "S1"}, headers=AUTH).status_code == 401
    )
    with Session(get_engine()) as s:
        s.get(RunRow, "r1").status = "done"
        s.commit()
    assert client.post("/api/runs/r1/read", json={"source": "S1"}, headers=AUTH).status_code == 401
    assert rows() == []


def test_a_leads_read_is_recorded_once_per_session_whatever_other_sessions_read(database):
    add_run(status="done", ids=("p1", "s1", "r1"))
    add_run(status="done", ids=("p2", "s2", "r2"))
    with Session(get_engine()) as s:
        for session_id in ("s1", "s2", "s2"):
            serve(s, {"S1": "text"}, "S1", 0, session_id=session_id)
            s.commit()
        rows = s.execute(select(ReadRow.session_id).order_by(ReadRow.id)).scalars().all()
    assert rows == ["s1", "s2"]
