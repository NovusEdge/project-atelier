"""atelier read's side of the API: one section of a source, and the record that a track read it.

A workspace holds no paper text. An agent asks for a section here, and the row written here is
what the evidence gate later checks citations and quotes against. Outside basic auth in Caddy,
like the web proxy: a track's token is the credential.
"""

import hashlib

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_engine
from app.models import ReadRow, RunRow, SourceRow, WebTextRow
from app.sources import sections
from app.web_proxy import check_token

router = APIRouter(prefix="/api/runs", include_in_schema=False)


class ReadIn(BaseModel):
    source: str = Field(pattern=r"^S\d+$")
    section: int = Field(0, ge=0)


def papers(s: Session, project_id: str, source: str | None = None) -> dict[str, str]:
    """The text of every source on the project's reading list, or of `source` alone, by id."""
    query = (
        select(SourceRow.id, WebTextRow.text)
        .join(WebTextRow, WebTextRow.sha256 == SourceRow.text_sha256)
        .where(SourceRow.project_id == project_id)
    )
    if source is not None:
        query = query.where(SourceRow.id == source)
    return dict(s.execute(query).all())


def reading_list(s: Session, project_id: str) -> list[dict]:
    """The project's sources as schemas.Source dicts, in the order they were added."""
    rows = s.scalars(
        select(SourceRow.info)
        .where(SourceRow.project_id == project_id)
        .order_by(SourceRow.added_at)
    )
    return list(rows)


def serve(
    s: Session,
    papers: dict[str, str],
    source: str,
    section: int,
    *,
    run_id: str | None = None,
    track_id: str | None = None,
    session_id: str | None = None,
) -> dict:
    """One section of a source, as the reply the reader gets, and the row that records the
    read, unless the reader already has one for this section: a run's agent, or a session's
    lead. The caller commits. Raises a 404 for a source or a section that is not there, and then
    writes no row."""
    text = papers.get(source)
    if text is None:
        raise HTTPException(404, f"no source {source} in this run")
    parts = sections(text)
    if not 0 <= section < len(parts):
        raise HTTPException(404, f"{source} has sections 0 to {len(parts) - 1}")
    part = parts[section]["text"]
    # `run_id == None` would match every lead's rows in every project, so key on one reader.
    if run_id:
        reader = (ReadRow.run_id == run_id) & (ReadRow.track_id == track_id)
    else:
        reader = ReadRow.session_id == session_id
    seen = select(ReadRow.id).where(reader, ReadRow.source_id == source, ReadRow.section == section)
    if s.scalar(seen.limit(1)) is None:
        s.add(
            ReadRow(
                run_id=run_id,
                track_id=track_id,
                session_id=session_id,
                source_id=source,
                section=section,
                chars=len(part),
                sha256=hashlib.sha256(part.encode()).hexdigest(),
            )
        )
    outline = [
        {"section": i, "heading": p["heading"], "chars": len(p["text"])}
        for i, p in enumerate(parts)
    ]
    return {
        "source": source,
        "section": section,
        "sections": len(parts),
        "outline": outline,
        "text": part,
    }


@router.post("/{run_id}/read")
def read_section(run_id: str, body: ReadIn, authorization: str | None = Header(None)) -> dict:
    token = (authorization or "").removeprefix("Bearer ").strip()
    with Session(get_engine()) as s:
        track = check_token(s, run_id, token)
        run = s.get(RunRow, run_id)
        reply = serve(
            s,
            papers(s, run.project_id, body.source),
            body.source,
            body.section,
            run_id=run_id,
            track_id=track.id,
        )
        s.commit()
    return reply


def served(
    s: Session, run_id: str, papers: dict[str, str], track_id: str | None = None
) -> list[tuple[str, int, str]]:
    """Every section this run was served, as (source, section, text). The text is cut again from
    the stored paper, and a section counts only while that text still hashes to what was
    recorded when it was served."""
    query = select(ReadRow.source_id, ReadRow.section, ReadRow.sha256).where(
        ReadRow.run_id == run_id
    )
    if track_id is not None:
        query = query.where(ReadRow.track_id == track_id)
    rows = s.execute(query.distinct()).all()
    out = []
    for source, section, digest in rows:
        parts = sections(papers.get(source, ""))
        if section >= len(parts):
            continue
        text = parts[section]["text"]
        if hashlib.sha256(text.encode()).hexdigest() == digest:
            out.append((source, section, text))
    return out
