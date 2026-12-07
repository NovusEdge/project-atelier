"""The lead's research tools: web search, and reading sources onto the project's reading list.

Searches and fetches go through the web cache. Every search and every new source counts against
the session's limit on all web calls, and each page or search the cache could not answer against
its paid ones. Each section the lead reads is a `reads` row with its session and no run, so it
never counts as a run's agent having read it.
"""

import hashlib
import re
from collections.abc import Callable

import httpx
from fastapi import HTTPException
from pydantic_ai import ModelRetry
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import reading, webcache
from app.clients import keenable
from app.config import get_settings
from app.db import get_engine
from app.models import SessionRow, SourceRow
from app.schemas import Source
from app.sources import fulltext_urls, quote_in, read_depth

SOURCE_ID = re.compile(r"^S\d+$")
HIT_FIELDS = ("url", "title", "snippet", "published_at")
EXTRACT_PROMPT = (
    "From the paper's body, not its abstract: its main claim, its method, its key numbers "
    "from the results, and one sentence quoted verbatim from the results or method section."
)
EXTRACT_SCHEMA = {
    "type": "object",
    "properties": {k: {"type": "string"} for k in ("claim", "method", "key_numbers", "quote")},
    "required": ["claim", "method", "key_numbers", "quote"],
}


def _count(session_id: str) -> str | None:
    """Counts one web call against the session's limit on all calls. Once the session has made
    its allowance, returns the refusal for the model to read: an exception would only make it
    try again."""
    limit = get_settings().lead_web_calls
    if webcache.count_call(SessionRow, session_id, "web_calls", limit) is None:
        return f"This session has made its {limit} web calls. Work from the reading list."
    return None


def _pay(session_id: str) -> Callable[[], bool]:
    limit = get_settings().lead_paid_web_calls
    return lambda: webcache.count_call(SessionRow, session_id, "paid_web_calls", limit) is not None


def _unpaid() -> str:
    limit = get_settings().lead_paid_web_calls
    return (
        f"This session has made its {limit} paid web calls. A search or page the cache already "
        "holds still answers, and the reading list stays open."
    )


async def search(session_id: str, query: str) -> list[dict] | str:
    refusal = _count(session_id)
    if refusal:
        return refusal
    try:
        found = await webcache.search(query, 8, None, pay=_pay(session_id))
    except webcache.PaidLimitError:
        return _unpaid()
    except (keenable.KeenableError, httpx.HTTPError) as e:
        return f"The search failed: {e}"
    return [{k: h.get(k) for k in HIT_FIELDS} for h in found.reply]


async def _fullest_text(url: str, pay: Callable[[], bool]) -> tuple[dict, str, str] | None:
    """The longest text among the URL's candidate pages, as (reply, text, candidate URL). Stops
    at the first one that holds the paper's body, or when `pay` refuses a further page; raises
    PaidLimitError only when no candidate gave text."""
    best: tuple[dict, str, str] | None = None
    for candidate in fulltext_urls(url):
        try:
            r = (await webcache.fetch(candidate, EXTRACT_PROMPT, EXTRACT_SCHEMA, pay=pay)).reply
        except webcache.PaidLimitError:
            if best is None:
                raise
            break
        except Exception:  # noqa: BLE001 - a failed candidate falls through to the next
            continue
        text = r.get("content") if isinstance(r.get("content"), str) else ""
        if r.get("error") or not text:
            continue
        if best is None or len(text) > len(best[1]):
            best = (r, text, candidate)
        if read_depth(text)[1] == "full":
            break
    return best


async def _fetch(url: str, pay: Callable[[], bool]) -> tuple[dict, str] | None:
    """The fullest text among the URL's candidates, with what Keenable extracted from it."""
    best = await _fullest_text(url, pay)
    if best is None:
        return None
    r, text, fetched = best
    extracted = r.get("structured") if isinstance(r.get("structured"), dict) else {}
    found, depth = read_depth(text)
    quote = str(extracted.get("quote", ""))
    info = {
        "url": url,
        "title": r.get("title") or url,
        "claim": str(extracted.get("claim", "")),
        "method": str(extracted.get("method", "")),
        "key_numbers": str(extracted.get("key_numbers", "")),
        "quote": quote,
        "fetched_url": fetched,
        "chars": len(text),
        "sha256": hashlib.sha256(text.encode()).hexdigest(),
        "sections_found": found,
        "read_depth": depth,
        "quote_verified": quote_in(quote, text),
    }
    return info, text


def _id_of(project_id: str, url: str) -> str | None:
    with Session(get_engine()) as s:
        query = select(SourceRow.id).where(SourceRow.project_id == project_id, SourceRow.url == url)
        return s.scalar(query)


def _add(project_id: str, session_id: str, info: dict, text: str) -> str:
    """Puts a source on the reading list and returns its id. Another session of the project may
    add one at the same moment: the unique keys refuse the loser, which looks again."""
    for _ in range(5):
        known = _id_of(project_id, info["url"])
        if known:
            return known
        with Session(get_engine()) as s:
            count = select(func.count()).select_from(SourceRow)
            taken = s.scalar(count.where(SourceRow.project_id == project_id))
            sid = f"S{taken + 1}"
            listed = Source(id=sid, **info).model_dump(mode="json")
            s.add(
                SourceRow(
                    project_id=project_id,
                    id=sid,
                    url=info["url"],
                    info=listed,
                    text_sha256=webcache.store_text(s, text),
                    session_id=session_id,
                )
            )
            try:
                s.commit()
                return sid
            except IntegrityError:
                s.rollback()
    raise RuntimeError(f"no free source id in project {project_id}")


async def _source_id(session_id: str, project_id: str, source: str) -> str:
    """The reading list's id for `source`, fetching and adding a URL it does not hold yet.
    A refusal comes back prefixed with a space, which no source id starts with: it is what
    this needs a web call for and cannot make."""
    if SOURCE_ID.match(source):
        return source
    if not source.startswith(("http://", "https://")):
        raise ModelRetry("Give a URL, or a source id from the reading list such as S1.")
    known = _id_of(project_id, source)
    if known:
        return known
    refusal = _count(session_id)
    if refusal:
        return " " + refusal
    try:
        fetched = await _fetch(source, _pay(session_id))
    except webcache.PaidLimitError:
        return " " + _unpaid()
    if fetched is None:
        return f" {source} could not be read: no version of it returned any text."
    return _add(project_id, session_id, *fetched)


async def read(session_id: str, project_id: str, source: str, section: int = 0) -> dict | str:
    sid = await _source_id(session_id, project_id, source.strip())
    if sid.startswith(" "):
        return sid[1:]
    with Session(get_engine()) as s:
        row = s.get(SourceRow, (project_id, sid))
        if row is None:
            raise ModelRetry(f"There is no {sid} on this project's reading list.")
        info = dict(row.info)
        try:
            paper = reading.papers(s, project_id, sid)
            reply = reading.serve(s, paper, sid, section, session_id=session_id)
        except HTTPException as e:
            raise ModelRetry(str(e.detail)) from e
        s.commit()
    reply.update(title=info["title"], url=info["url"], read_depth=info["read_depth"])
    if section == 0:
        reply.update({k: info[k] for k in ("claim", "method", "key_numbers")})
    return reply
