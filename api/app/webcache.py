"""The web cache. Every search and fetch the API makes, for a run's agent or a session's lead,
goes through here, so the cache works whatever the search provider.

A call's key is its normalized URL or query, with the date when it asks for the web as of one.
A page's text is stored once, keyed by its sha256, however many entries and reading lists point
at it. Only a miss reaches the provider, and only a miss is paid for.
"""

import asyncio
import hashlib
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit, urlunsplit

import structlog
from sqlalchemy import or_, select, update
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.clients import keenable
from app.db import get_engine
from app.models import RunRow, SessionRow, WebCacheRow, WebTextRow, now
from app.sources import read_depth

SEARCH_KEPT = timedelta(days=1)
PAGE_KEPT = timedelta(days=7)
# A versioned arXiv paper and a DOI each name one fixed text, so a full paper there is kept
# for good.
_VERSIONED_ARXIV = re.compile(r"^https?://(www\.)?arxiv\.org/(abs|pdf|html)/[^?#]+v\d+(\.pdf)?/?$")
_DOI = re.compile(r"^https?://(dx\.)?doi\.org/.")
log = structlog.get_logger()

# ponytail: an in-process map shares one provider call among concurrent misses, which holds
# while the API runs one worker process, as DBOS and settlement already require. Several
# workers would need a lock in Postgres instead.
_inflight: dict[str, asyncio.Task] = {}


class PaidLimitError(Exception):
    """The cache does not hold the answer, and the caller may make no more paid calls."""


@dataclass(frozen=True)
class Answer:
    reply: dict | list  # a search's results, or a fetch's reply with its `content`
    cached: bool  # the provider was not asked for this call
    captured_at: str  # when the provider gave the answer, in UTC
    shared: bool = False  # another caller's call in flight gave it, and it may be unkept


def normalize_url(url: str) -> str:
    """Lowercase scheme and host, no utm_* parameters, the others sorted by key.

    The query is never decoded: a decode and re-encode turns every invalid byte into U+FFFD, so
    two legacy-encoded URLs for different pages would share one entry. The sort is stable, so a
    repeated key keeps its order. A fragment that is a route (`#/` or `#!`) names a page, so it
    stays."""
    parts = urlsplit(url.strip())
    pairs = [p for p in parts.query.split("&") if p and not p.lower().startswith("utm_")]
    pairs.sort(key=lambda p: p.split("=", 1)[0])
    userinfo, at, hostport = parts.netloc.rpartition("@")
    fragment = parts.fragment if parts.fragment.startswith(("/", "!")) else ""
    netloc = userinfo + at + hostport.lower()
    return urlunsplit((parts.scheme.lower(), netloc, parts.path, "&".join(pairs), fragment))


def normalize_query(query: str) -> str:
    return " ".join(query.split()).lower()


def store_text(s: Session, text: str) -> str:
    """Stores `text` unless it is stored already, and returns its sha256. The caller commits."""
    digest = hashlib.sha256(text.encode()).hexdigest()
    insert = postgresql.insert if s.get_bind().dialect.name == "postgresql" else sqlite.insert
    s.execute(insert(WebTextRow).values(sha256=digest, text=text).on_conflict_do_nothing())
    return digest


def count_call(
    model: type[RunRow] | type[SessionRow], row_id: str, column: str, limit: int
) -> int | None:
    """Adds one to a run's or a session's web-call counter while it is under `limit`, in one
    conditional update, so parallel calls cannot pass it. Returns the new count, or None once
    the limit is reached."""
    counter = getattr(model, column)
    with Session(get_engine()) as s:
        counted = s.execute(
            update(model)
            .where(model.id == row_id, counter < limit)
            .values({column: counter + 1})
            .returning(counter)
        ).scalar_one_or_none()
        s.commit()
    return counted


def _stamp(t: datetime) -> str:
    t = t if t.tzinfo else t.replace(tzinfo=UTC)  # SQLite drops the zone
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _page_lifetime(url: str, reply: dict | list, extract: bool) -> timedelta | None:
    """How long a live page is kept; None keeps it for good. Only a full paper at a versioned
    arXiv or DOI URL is: such a URL can also land on a bot challenge or a notice that the paper
    is missing, and nothing would ever evict that."""
    normalized = normalize_url(url)
    if not (_VERSIONED_ARXIV.match(normalized) or _DOI.match(normalized)):
        return PAGE_KEPT
    if not isinstance(reply, dict):
        return PAGE_KEPT
    complete = isinstance(reply.get("structured"), dict) if extract else reply.get("status") == "ok"
    text = reply.get("content")
    if complete and isinstance(text, str) and read_depth(text)[1] == "full":
        return None
    return PAGE_KEPT


def _hit(key: str) -> Answer | None:
    """The stored answer for `key`, unless there is none or it has expired."""
    fresh = or_(WebCacheRow.expires_at.is_(None), WebCacheRow.expires_at > now())
    with Session(get_engine()) as s:
        row = s.scalar(select(WebCacheRow).where(WebCacheRow.key == key, fresh))
        if row is None:
            return None
        reply = row.reply
        if row.text_sha256 is not None:
            reply = reply | {"content": s.get(WebTextRow, row.text_sha256).text}
        return Answer(reply, cached=True, captured_at=_stamp(row.captured_at))


def _keep(
    key: str, kind: str, reply: dict | list, captured_at: datetime, lifetime: timedelta | None
) -> None:
    """Stores the provider's answer under `key`, over an expired one. A page that came back
    without text, or with an error, is not kept, nor is an empty search: the next call may get
    more."""
    if not reply:
        return
    text = None
    if isinstance(reply, dict):
        text = reply.get("content")
        if reply.get("error") or not isinstance(text, str) or not text:
            return
        reply = {k: v for k, v in reply.items() if k != "content"}
    with Session(get_engine()) as s:
        s.merge(
            WebCacheRow(
                key=key,
                kind=kind,
                reply=reply,
                text_sha256=store_text(s, text) if text else None,
                captured_at=captured_at,
                expires_at=captured_at + lifetime if lifetime else None,
            )
        )
        s.commit()


async def _call_and_keep(
    key: str,
    kind: str,
    call: Callable[[], Awaitable[dict | list]],
    lifetime: Callable[[dict | list], timedelta | None],
) -> tuple[dict | list, str]:
    reply = await call()
    if isinstance(reply, dict) and isinstance(reply.get("content"), str):
        # Postgres text columns refuse NUL, which extracted PDF text can hold. Removed here,
        # once, so the reply, its logged hash and the stored text all agree.
        reply = reply | {"content": reply["content"].replace("\x00", "")}
    captured_at = now()
    # The provider answer is paid for: a failed store must not lose it. Logged, because a cache
    # that never stores makes every call a paid one.
    try:
        _keep(key, kind, reply, captured_at, lifetime(reply))
    except (SQLAlchemyError, ValueError):
        log.exception("web cache entry was not stored", kind=kind, key=key)
    return reply, _stamp(captured_at)


async def _answer(
    readable_key: str,
    kind: str,
    call: Callable[[], Awaitable[dict | list]],
    lifetime: Callable[[dict | list], timedelta | None],
    pay: Callable[[], bool],
) -> Answer:
    """The cached answer for the key, or the provider's through `call`. Concurrent misses on
    one key share one call, and only the caller that starts it pays. Raises PaidLimitError,
    before any provider call, when `pay` refuses."""
    key = hashlib.sha256(readable_key.encode()).hexdigest()
    hit = _hit(key)
    if hit:
        return hit
    task = _inflight.get(key)
    # A caller that joins another's miss reaches no provider, so its answer counts as cached.
    joined = task is not None
    if task is None:
        if not pay():
            raise PaidLimitError
        task = asyncio.create_task(_call_and_keep(key, kind, call, lifetime))
        _inflight[key] = task
        task.add_done_callback(lambda _: _inflight.pop(key, None))
    # Shielded: a caller that goes away must not cancel the call others are waiting on.
    reply, captured_at = await asyncio.shield(task)
    return Answer(reply, cached=joined, captured_at=captured_at, shared=joined)


async def search(query: str, n: int, as_of: str | None, *, pay: Callable[[], bool]) -> Answer:
    """Up to `n` results, live or as of a date. A live search is kept a day, a dated one for
    good."""
    key = f"search {n} {as_of or 'live'} {normalize_query(query)}"
    lifetime = (lambda _: None) if as_of else (lambda _: SEARCH_KEPT)
    return await _answer(
        key, "search", lambda: keenable.search(query, n, as_of=as_of), lifetime, pay
    )


async def fetch_page(url: str, as_of: str | None, *, pay: Callable[[], bool]) -> Answer:
    """A page's text, live or as of a date. A dated page is kept for good."""
    key = f"page {as_of or 'live'} {normalize_url(url)}"
    lifetime = (lambda _: None) if as_of else (lambda reply: _page_lifetime(url, reply, False))
    return await _answer(key, "page", lambda: keenable.fetch_page(url, as_of=as_of), lifetime, pay)


async def fetch(url: str, prompt: str, schema: dict, *, pay: Callable[[], bool]) -> Answer:
    """A live page with what the provider extracted from it, keyed also by what it was asked
    to extract."""
    asked = hashlib.sha256(json.dumps([prompt, schema], sort_keys=True).encode()).hexdigest()
    key = f"extract {asked} {normalize_url(url)}"
    return await _answer(
        key,
        "extract",
        lambda: keenable.fetch(url, prompt, schema),
        lambda reply: _page_lifetime(url, reply, True),
        pay,
    )
