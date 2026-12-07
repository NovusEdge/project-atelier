"""A run's board: a typed feed its tracks and its lead read and post to. A track reaches it with
its token (atelier post, atelier board, atelier propose); the lead through its tools
(coordinate.py). A proposal, a request, a warning or a message to the lead goes into the lead's
inbox and opens a turn; findings and datasets wait until the lead reads the board."""

from typing import Literal

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app import lead, web_proxy
from app.db import get_engine
from app.models import BoardRow, InboxRow, RunRow

router = APIRouter(prefix="/api/runs", include_in_schema=False)

KINDS = ("finding", "dataset", "request", "warning", "proposal", "message")
WAKES = ("request", "warning", "proposal")
MAX_POSTS_PER_TRACK = 200


class PostIn(BaseModel):
    kind: Literal["finding", "dataset", "request", "warning", "proposal", "message"]
    text: str = Field(min_length=1, max_length=4000)
    to: str | None = Field(None, pattern=r"^(T[1-6]|lead)$")
    name: str | None = Field(None, pattern=r"^[A-Za-z0-9_-]{1,64}$")


def wakes(body: PostIn) -> bool:
    return body.kind in WAKES or body.to == "lead"


def line(p: BoardRow) -> str:
    """A post as the lead and the agents read it, on one line: a track's newline must not start a
    line that reads as another post or as Atelier's own words."""
    head = f"B{p.id} {p.track or 'lead'}" + (f" to {p.to}" if p.to else "")
    tag = p.kind + (f" {p.name}" if p.name else "") + (f", {p.answer}" if p.answer else "")
    return f"{head} [{tag}]: {' '.join(p.text.split())}"


def out(p: BoardRow) -> dict:
    return {
        "id": f"B{p.id}",
        "n": p.id,
        "at": p.at.isoformat(),
        "track": p.track,
        "kind": p.kind,
        "text": p.text,
        "to": p.to,
        "name": p.name,
        "answer": p.answer,
    }


def named(s: Session, run_id: str, name: str) -> BoardRow | None:
    query = select(BoardRow).where(
        BoardRow.run_id == run_id, BoardRow.kind == "dataset", BoardRow.name == name
    )
    return s.scalars(query.limit(1)).first()


def _form_problem(body: PostIn) -> str | None:
    if body.kind == "message" and not body.to:
        return "a message names the one track it is for, or the lead"
    if body.kind != "message" and body.to:
        return "only a message is addressed; post the rest to everyone"
    if (body.kind == "dataset") != (body.name is not None):
        return "a dataset post, and only a dataset post, names its dataset"
    return None


def _room_problem(s: Session, run_id: str, author: str | None, body: PostIn) -> str | None:
    if body.kind == "dataset" and named(s, run_id, body.name) is not None:
        return f"the dataset {body.name} is already on the board; a dataset does not change"
    if author is None:
        return None
    posted = s.scalar(
        select(func.count())
        .select_from(BoardRow)
        .where(BoardRow.run_id == run_id, BoardRow.track == author)
    )
    if posted >= MAX_POSTS_PER_TRACK:
        return f"track {author} has made its {MAX_POSTS_PER_TRACK} posts"
    return None


def add(s: Session, run_id: str, author: str | None, body: PostIn) -> BoardRow:
    """Puts a post on the board and, when the lead must see it, in the lead's inbox. Raises
    ValueError with the reason a post is refused. The caller commits, then starts the lead's
    turn when `wakes(body)`."""
    why = _form_problem(body) or _room_problem(s, run_id, author, body)
    if why:
        raise ValueError(why)
    row = BoardRow(
        run_id=run_id,
        track=author,
        kind=body.kind,
        text=body.text.strip(),
        to=body.to,
        name=body.name,
    )
    s.add(row)
    s.flush()
    if author is not None and wakes(body):
        session_id = s.get(RunRow, run_id).session_id
        # One line: the lead's prompt joins inbox rows with blank lines, so a newline in a track's
        # words could start a paragraph that reads as the owner's.
        flat = " ".join(row.text.split())
        s.add(
            InboxRow(
                session_id=session_id,
                kind="board",
                text=f"[board B{row.id} {author} {row.kind}] {flat}",
            )
        )
    return row


def visible(s: Session, run_id: str, track_id: str | None, after: int = 0) -> list[BoardRow]:
    """What a track reads: posts to everyone, posts to it, and its own. The lead (None) reads
    them all."""
    query = select(BoardRow).where(BoardRow.run_id == run_id, BoardRow.id > after)
    if track_id is not None:
        query = query.where(
            or_(BoardRow.to.is_(None), BoardRow.to == track_id, BoardRow.track == track_id)
        )
    return list(s.scalars(query.order_by(BoardRow.id)))


def _bearer(authorization: str | None) -> str:
    return (authorization or "").removeprefix("Bearer ").strip()


@router.post("/{run_id}/board", status_code=201)
async def post(run_id: str, body: PostIn, authorization: str | None = Header(None)) -> dict:
    with Session(get_engine()) as s:
        track = web_proxy.check_token(s, run_id, _bearer(authorization))
        if body.kind == "dataset":
            # The data route posts a dataset once its files are on the box; a post made here
            # would take the name without any files behind it.
            raise HTTPException(422, "a dataset is posted by atelier dataset put")
        try:
            row = add(s, run_id, track.id, body)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        session_id = s.get(RunRow, run_id).session_id
        s.commit()
        posted = out(row)
    if wakes(body):
        await lead.start(session_id)
    return posted


@router.get("/{run_id}/board")
def read(run_id: str, after: int = 0, authorization: str | None = Header(None)) -> dict:
    with Session(get_engine()) as s:
        track = web_proxy.check_token(s, run_id, _bearer(authorization))
        return {"posts": [out(p) for p in visible(s, run_id, track.id, after)]}
