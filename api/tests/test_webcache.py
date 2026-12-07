import asyncio
from datetime import timedelta

import pytest
from conftest import add_run
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app import research, webcache
from app.clients import keenable
from app.db import Base, get_engine
from app.main import app
from app.models import EventRow, SourceRow, WebCacheRow, WebTextRow, now

URL = "https://example.org/paper"
PAGE = "# A paper\n\n## Abstract\n\nWe study rank."
AS_OF = "2025-06-01T00:00:00Z"
SCHEMA = {"type": "object", "properties": {"claim": {"type": "string"}}}


def free() -> bool:
    return True


@pytest.fixture
def provider(database, monkeypatch):
    """Keenable's three calls, faked; the list records each call that reached it."""
    Base.metadata.create_all(get_engine())
    calls = []

    async def search(query, n=8, as_of=None):
        calls.append(("search", query, n, as_of))
        return [{"url": URL, "title": "A paper"}]

    async def fetch_page(url, as_of=None):
        calls.append(("page", url, as_of))
        return {"url": url, "status": "ok", "title": "A paper", "content": PAGE}

    async def fetch(url, prompt, schema):
        calls.append(("extract", url, prompt))
        return {"url": url, "content": PAGE, "structured": {"claim": "Rank matters."}}

    monkeypatch.setattr(keenable, "search", search)
    monkeypatch.setattr(keenable, "fetch_page", fetch_page)
    monkeypatch.setattr(keenable, "fetch", fetch)
    return calls


def lifetimes() -> list[timedelta | None]:
    """Each stored entry's lifetime, None for one kept for good."""
    with Session(get_engine()) as s:
        rows = s.scalars(select(WebCacheRow).order_by(WebCacheRow.captured_at)).all()
        return [r.expires_at and r.expires_at - r.captured_at for r in rows]


async def test_a_repeated_call_is_answered_from_the_cache_and_a_new_prompt_is_not(provider):
    first = await webcache.fetch(URL, "claims", SCHEMA, pay=free)
    second = await webcache.fetch(URL, "claims", SCHEMA, pay=free)
    assert (first.cached, second.cached) == (False, True)
    assert second.reply == first.reply and second.captured_at == first.captured_at
    assert (await webcache.fetch(URL, "methods", SCHEMA, pay=free)).cached is False
    assert [c[2] for c in provider] == ["claims", "methods"]


async def test_two_spellings_of_a_url_or_a_query_share_an_entry(provider):
    await webcache.fetch_page("HTTPS://Example.ORG/p?b=2&utm_source=x&a=1#part", None, pay=free)
    assert (await webcache.fetch_page("https://example.org/p?a=1&b=2", None, pay=free)).cached
    await webcache.search("  LoRA   Rank ", 8, None, pay=free)
    assert (await webcache.search("lora rank", 8, None, pay=free)).cached
    assert not (await webcache.search("lora rank", 3, None, pay=free)).cached
    assert len(provider) == 3


async def test_two_urls_that_differ_in_a_percent_escape_or_a_repeated_key_do_not_share_an_entry(
    provider,
):
    for url in (
        "https://e.org/s?name=M%FCller",
        "https://e.org/s?name=M%E4ller",
        "https://e.org/s?a=1&a=2",
        "https://e.org/s?a=2&a=1",
    ):
        assert not (await webcache.fetch_page(url, None, pay=free)).cached
    assert len(provider) == 4


async def test_a_storage_failure_still_returns_the_paid_answer_and_keeps_nothing(
    provider, monkeypatch
):
    def broken(*_):
        raise ValueError("no storage")

    monkeypatch.setattr(webcache, "_keep", broken)
    first = await webcache.fetch_page(URL, None, pay=free)
    assert first.reply["content"] == PAGE and not first.cached
    assert lifetimes() == []


async def test_a_nul_in_a_page_is_removed_before_it_is_stored(provider, monkeypatch):
    async def nul(url, as_of=None):
        return {"url": url, "status": "ok", "content": "a\x00b"}

    monkeypatch.setattr(keenable, "fetch_page", nul)
    assert (await webcache.fetch_page(URL, None, pay=free)).reply["content"] == "ab"
    assert (await webcache.fetch_page(URL, None, pay=free)).reply["content"] == "ab"


async def test_a_doi_page_that_is_not_a_full_paper_expires_in_7_days(provider):
    await webcache.fetch_page("https://doi.org/10.1000/182", None, pay=free)
    assert lifetimes() == [timedelta(days=7)]


async def test_a_live_fetch_is_kept_7_days_unless_it_is_a_versioned_paper(provider, monkeypatch):
    full = "## Method\n\n" + "We train adapters. " * 600

    async def paper(url, as_of=None):
        return {"url": url, "status": "ok", "content": full}

    monkeypatch.setattr(keenable, "fetch_page", paper)
    week = timedelta(days=7)
    kept = {
        "https://example.org/a": week,
        "https://arxiv.org/abs/2401.00001": week,
        "https://arxiv.org/abs/2401.00001v2": None,
        "https://arxiv.org/pdf/2401.00001v2": None,
        "https://doi.org/10.1000/182": None,
    }
    for url in kept:
        await webcache.fetch_page(url, None, pay=free)
    assert lifetimes() == list(kept.values())


async def test_a_call_as_of_a_date_is_kept_for_good_and_apart_from_a_live_one(provider):
    for as_of in (AS_OF, None):
        await webcache.fetch_page(URL, as_of, pay=free)
        await webcache.search("lora rank", 8, as_of, pay=free)
    assert len(provider) == 4
    with Session(get_engine()) as s:
        for_good = s.scalars(select(WebCacheRow.kind).where(WebCacheRow.expires_at.is_(None)))
        assert sorted(for_good) == ["page", "search"]


async def test_a_live_search_is_kept_one_day(provider):
    await webcache.search("lora rank", 8, None, pay=free)
    assert lifetimes() == [timedelta(days=1)]


async def test_an_expired_entry_is_fetched_again_and_replaced(provider):
    await webcache.fetch_page(URL, None, pay=free)
    with Session(get_engine()) as s:
        s.execute(update(WebCacheRow).values(expires_at=now() - timedelta(seconds=1)))
        s.commit()
    assert (await webcache.fetch_page(URL, None, pay=free)).cached is False
    assert len(provider) == 2 and lifetimes() == [timedelta(days=7)]


async def test_concurrent_misses_share_one_call_even_when_the_first_caller_leaves(
    provider, monkeypatch
):
    answered = asyncio.Event()

    async def slow(url, as_of=None):
        provider.append(("page", url, as_of))
        await answered.wait()
        return {"url": url, "status": "ok", "title": "A paper", "content": PAGE}

    monkeypatch.setattr(keenable, "fetch_page", slow)
    first = asyncio.create_task(webcache.fetch_page(URL, None, pay=free))
    await asyncio.sleep(0)
    second = asyncio.create_task(webcache.fetch_page(URL, None, pay=free))
    await asyncio.sleep(0)
    first.cancel()
    answered.set()
    joined = await second
    assert joined.cached and joined.reply["content"] == PAGE
    assert provider == [("page", URL, None)]
    with pytest.raises(asyncio.CancelledError):
        await first


async def test_a_page_that_gave_no_text_is_asked_for_again(provider, monkeypatch):
    async def empty(url, as_of=None):
        provider.append(("page", url, as_of))
        return {"url": url, "status": "no_content", "title": None, "content": ""}

    monkeypatch.setattr(keenable, "fetch_page", empty)
    for _ in range(2):
        assert (await webcache.fetch_page(URL, None, pay=free)).cached is False
    assert len(provider) == 2 and lifetimes() == []


async def test_an_empty_search_is_asked_for_again(provider, monkeypatch):
    async def none(query, n=8, as_of=None):
        provider.append(("search", query, n, as_of))
        return []

    monkeypatch.setattr(keenable, "search", none)
    for _ in range(2):
        assert not (await webcache.search("q", 8, AS_OF, pay=free)).cached
    assert len(provider) == 2 and lifetimes() == []


async def test_a_runs_fetch_and_a_leads_read_of_one_page_store_its_text_once(provider):
    add_run()
    with TestClient(app) as client:
        r = client.post(
            "/api/runs/r1/web/fetch",
            json={"url": URL},
            headers={"Authorization": "Bearer " + "t" * 48},
        )
        assert r.status_code == 200
    assert (await research.read("s1", "p1", URL))["source"] == "S1"
    with Session(get_engine()) as s:
        texts = s.scalars(select(WebTextRow.sha256)).all()
        assert texts == [s.get(SourceRow, ("p1", "S1")).text_sha256]
        assert s.scalars(select(EventRow.payload)).one()["sha256"] == texts[0]
