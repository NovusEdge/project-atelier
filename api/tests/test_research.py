import httpx
import pytest
from conftest import add_source
from pydantic_ai import ModelRetry
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import research
from app.clients import keenable
from app.config import get_settings
from app.db import Base, get_engine
from app.models import ProjectRow, ReadRow, SessionRow, SourceRow

PAPER = (
    "# On rank\n\n## Abstract\n\n" + "We study rank. " * 40
    + "\n\n## Method\n\n" + "We train adapters. " * 60
    + "\n\n## Results\n\n" + "\n\n".join("Rank 16 matches rank 64 here. " * 20 for _ in range(14))
)  # fmt: skip
URL = "https://arxiv.org/abs/2401.00001"


@pytest.fixture
def session(database):
    Base.metadata.create_all(get_engine())
    with Session(get_engine()) as s:
        s.add(ProjectRow(id="p1", name="On rank"))
        s.add(SessionRow(id="s1", project_id="p1", title="", model="verda:glm-5-4"))
        s.commit()
    return "s1"


@pytest.fixture
def web(monkeypatch):
    calls = []

    async def search(query, n=8, as_of=None):
        calls.append(("search", query))
        hit = {"url": URL, "title": "On rank", "snippet": "rank", "published_at": None}
        return [hit | {"acquired_at": "x"}]

    async def fetch(url, prompt, schema):
        calls.append(("fetch", url))
        extracted = {
            "claim": "Rank 16 is enough.",
            "method": "LoRA sweep",
            "key_numbers": "64",
            "quote": "We study rank.",
        }
        return {"content": PAPER, "title": "On rank", "structured": extracted}

    monkeypatch.setattr(keenable, "search", search)
    monkeypatch.setattr(keenable, "fetch", fetch)
    return calls


async def test_search_returns_the_hits_and_counts_a_web_call(session, web):
    hits = await research.search(session, "lora rank")
    assert hits == [{"url": URL, "title": "On rank", "snippet": "rank", "published_at": None}]
    with Session(get_engine()) as s:
        row = s.get(SessionRow, session)
        assert (row.web_calls, row.paid_web_calls) == (1, 1)


async def test_reading_a_url_adds_it_once_and_serves_its_abstract(session, web):
    first = await research.read(session, "p1", URL)
    assert first["source"] == "S1" and first["section"] == 0 and first["sections"] > 2
    assert first["claim"] == "Rank 16 is enough." and first["read_depth"] == "full"
    again = await research.read(session, "p1", URL, 1)
    assert again["source"] == "S1" and "claim" not in again
    assert [c for c in web if c[0] == "fetch"] == [("fetch", "https://arxiv.org/html/2401.00001")]
    with Session(get_engine()) as s:
        cols = (ReadRow.run_id, ReadRow.session_id, ReadRow.source_id, ReadRow.section)
        reads = s.execute(select(*cols)).all()
        assert reads == [(None, session, "S1", 0), (None, session, "S1", 1)]
        row = s.get(SessionRow, session)
        assert (row.web_calls, row.paid_web_calls) == (1, 1)  # the second read fetched nothing


async def test_a_new_source_takes_the_next_id(session, web):
    add_source("p1", "S1", PAPER)
    assert (await research.read(session, "p1", URL))["source"] == "S2"


async def test_a_bad_argument_is_sent_back_with_what_to_do(session, web):
    with pytest.raises(ModelRetry, match="URL, or a source id"):
        await research.read(session, "p1", "rank paper")
    with pytest.raises(ModelRetry, match="no S9"):
        await research.read(session, "p1", "S9")
    add_source("p1", "S1", PAPER)
    with pytest.raises(ModelRetry, match="sections 0 to"):
        await research.read(session, "p1", "S1", 99)


async def test_another_projects_source_is_not_this_ones(session, web):
    with Session(get_engine()) as s:
        s.add(ProjectRow(id="p2", name="Other"))
        s.commit()
    add_source("p2", "S1", PAPER)
    with pytest.raises(ModelRetry, match="no S1"):
        await research.read(session, "p1", "S1")


async def test_a_search_that_times_out_is_a_reply(session, monkeypatch):
    async def search(query, n=8, as_of=None):
        raise httpx.ConnectTimeout("slow")

    monkeypatch.setattr(keenable, "search", search)
    reply = await research.search(session, "lora rank")
    assert isinstance(reply, str) and reply.startswith("The search failed")


async def test_a_negative_section_is_refused_and_not_recorded(session, web):
    add_source("p1", "S1", PAPER)
    with pytest.raises(ModelRetry, match="sections 0 to"):
        await research.read(session, "p1", "S1", -1)
    with Session(get_engine()) as s:
        assert s.scalars(select(ReadRow)).all() == []


async def test_a_spent_allowance_is_a_reply_and_nothing_is_fetched(session, web, monkeypatch):
    monkeypatch.setenv("LEAD_WEB_CALLS", "1")
    get_settings.cache_clear()
    await research.search(session, "lora rank")
    refusal = await research.read(session, "p1", URL)
    assert isinstance(refusal, str) and "made its 1 web calls" in refusal
    assert [c for c in web if c[0] == "fetch"] == []


async def test_a_spent_paid_allowance_keeps_what_was_fetched_and_the_cache_still_answers(
    session, web, monkeypatch
):
    async def fetch(url, prompt, schema):
        web.append(("fetch", url))
        return {"content": "Only the abstract." if "/html/" in url else PAPER, "title": "On rank"}

    monkeypatch.setattr(keenable, "fetch", fetch)
    monkeypatch.setenv("LEAD_PAID_WEB_CALLS", "2")
    get_settings.cache_clear()
    await research.search(session, "lora rank")
    first = await research.read(session, "p1", URL)
    assert first["source"] == "S1" and first["read_depth"] == "abstract"
    assert [c for c in web if c[0] == "fetch"] == [("fetch", "https://arxiv.org/html/2401.00001")]
    assert isinstance(await research.search(session, "lora rank"), list)
    refusal = await research.search(session, "lora rank 16")
    assert "made its 2 paid web calls" in refusal and "cache" in refusal
    with Session(get_engine()) as s:
        row = s.get(SessionRow, session)
        assert (row.paid_web_calls, row.web_calls) == (2, 4)


async def test_a_page_that_gives_no_text_is_a_reply(session, monkeypatch):
    async def fetch(url, prompt, schema):
        return {"content": "", "error": "blocked"}

    monkeypatch.setattr(keenable, "fetch", fetch)
    reply = await research.read(session, "p1", "https://example.org/paper")
    assert (
        reply == "https://example.org/paper could not be read: no version of it returned any text."
    )
    with Session(get_engine()) as s:
        assert s.scalars(select(SourceRow)).all() == []
