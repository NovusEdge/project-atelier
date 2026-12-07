import re
from datetime import UTC, datetime

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import approvals, lead, plans
from app.clients import boat
from app.config import get_settings
from app.db import get_engine
from app.models import (
    BoardRow,
    DecisionRow,
    EventRow,
    MediaRow,
    RequestRow,
    RunRow,
    TrackRow,
    VmRow,
    aware,
)
from app.schemas import (
    DecisionOut,
    DesktopOut,
    Event,
    PostOut,
    RequestAnswer,
    RequestOut,
    RunDetail,
    RunExperiment,
    RunSummary,
    SessionOut,
    TrackOut,
    VmOut,
)

router = APIRouter(prefix="/api")


def _run(s: Session, run_id: str) -> RunRow:
    run = s.get(RunRow, run_id)
    if run is None:
        raise HTTPException(404, f"no run {run_id}")
    return run


def _compute(s: Session, run_id: str) -> dict:
    vms = s.scalars(select(VmRow).where(VmRow.run_id == run_id).order_by(VmRow.id))
    rows = s.scalars(select(TrackRow).where(TrackRow.run_id == run_id).order_by(TrackRow.id))
    decisions = s.scalars(
        select(DecisionRow).where(DecisionRow.run_id == run_id).order_by(DecisionRow.id)
    )
    return {
        "vms": [VmOut.model_validate(v, from_attributes=True) for v in vms],
        "tracks": [TrackOut.model_validate(t, from_attributes=True) for t in rows],
        "decisions": [
            DecisionOut(
                id=d.id,
                at=d.at,
                tool=d.tool,
                reason=d.reason,
                track=d.detail.get("track"),
                vm=d.detail.get("vm"),
                gpu_shares=d.detail.get("shares"),
            )
            for d in decisions
        ],
        "board": [
            PostOut(
                id=f"B{p.id}",
                at=p.at,
                track=p.track,
                kind=p.kind,
                text=p.text,
                to=p.to,
                name=p.name,
                answer=p.answer,
            )
            for p in s.scalars(
                select(BoardRow).where(BoardRow.run_id == run_id).order_by(BoardRow.id)
            )
        ],
        "requests": [
            RequestOut(
                id=r.id,
                asked_at=r.asked_at,
                kind=r.kind,
                what=approvals.describe(r),
                reason=r.reason,
                status=r.status,
            )
            for r in s.scalars(
                select(RequestRow).where(RequestRow.run_id == run_id).order_by(RequestRow.id)
            )
        ],
    }


def run_detail(s: Session, run: RunRow) -> RunDetail:
    last = aware(run.last_event_at or run.started_at)
    return RunDetail(
        id=run.id,
        project_id=run.project_id,
        session_id=run.session_id,
        question=run.question,
        plan=run.plan,
        failure=run.failure,
        findings=run.findings,
        status=run.status,
        started_at=run.started_at,
        ended_at=run.ended_at,
        last_event_at=run.last_event_at,
        stalled=run.status == "running"
        and (datetime.now(UTC) - last).total_seconds() > get_settings().stall_seconds,
        gpu_seconds=run.gpu_seconds,
        gpu_budget_seconds=run.gpu_budget_seconds,
        experiments=[RunExperiment.model_validate(x) for x in (run.experiments or [])],
        **_compute(s, run.id),
    )


def run_summary(run: RunRow) -> RunSummary:
    return RunSummary(
        id=run.id,
        session_id=run.session_id,
        question=run.question,
        kind=run.plan.get("kind", "explore"),
        status=run.status,
        started_at=run.started_at,
        ended_at=run.ended_at,
    )


@router.get("/runs/{run_id}")
def get_run(run_id: str) -> RunDetail:
    with Session(get_engine()) as s:
        return run_detail(s, _run(s, run_id))


@router.get(
    "/runs/{run_id}/media/{experiment_id}/{name}",
    response_class=Response,
    responses={200: {"content": {"video/mp4": {}}}, 206: {"content": {"video/mp4": {}}}},
)
def get_media(
    run_id: str, experiment_id: str, name: str, range: str | None = Header(None)
) -> Response:
    """A video the run rendered. Answers byte ranges, which browsers use to seek in <video>."""
    with Session(get_engine()) as s:
        data = s.scalar(
            select(MediaRow.content).where(
                MediaRow.run_id == run_id,
                MediaRow.experiment_id == experiment_id,
                MediaRow.name == name,
            )
        )
    if data is None:
        raise HTTPException(404, f"no video {experiment_id}/{name} in run {run_id}")
    headers = {"Accept-Ranges": "bytes", "Cache-Control": "private, max-age=3600"}
    m = re.fullmatch(r"bytes=(\d*)-(\d*)", range or "")
    if not m or not (m[1] or m[2]):
        return Response(data, media_type="video/mp4", headers=headers)
    size = len(data)
    start = int(m[1]) if m[1] else max(0, size - int(m[2]))
    end = min(int(m[2]), size - 1) if m[1] and m[2] else size - 1
    if start >= size or start > end:
        return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
    headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    return Response(data[start : end + 1], 206, media_type="video/mp4", headers=headers)


@router.get("/runs/{run_id}/events")
def list_events(run_id: str, after: int = 0) -> list[Event]:
    with Session(get_engine()) as s:
        _run(s, run_id)
        rows = s.scalars(
            select(EventRow)
            .where(EventRow.run_id == run_id, EventRow.id > after)
            .order_by(EventRow.id)
            .limit(500)
        )
        out = []
        for r in rows:
            p = r.payload
            out.append(
                Event(
                    seq=r.id,
                    ts=r.ts,
                    source=r.source,
                    track=r.track,
                    type=str(p.get("type", "")),
                    message=str(p.get("message") or p.get("text") or p.get("type", "")),
                    experiment_id=p.get("experiment_id"),
                    status=p.get("status"),
                    name=p.get("name"),
                    value=p.get("value") if isinstance(p.get("value"), int | float) else None,
                    gpu_seconds=p.get("gpu_seconds"),
                )
            )
        return out


@router.get("/runs/{run_id}/desktop")
async def get_desktop(run_id: str) -> DesktopOut:
    with Session(get_engine()) as s:
        run = _run(s, run_id)
        sid = None
        if run.status in ("starting", "running"):
            sid = s.scalar(
                select(VmRow.sandbox_id)
                .where(VmRow.run_id == run_id, VmRow.state == "open")
                .order_by(VmRow.id)
                .limit(1)
            )
    url = await boat.desktop_url(sid) if sid else None
    if not url:
        raise HTTPException(404, "no live desktop for this run")
    return DesktopOut(url=url)


@router.post("/runs/{run_id}/test", status_code=201)
async def start_test(run_id: str) -> SessionOut:
    """A test plan in the run's session, drafted from what this explore run measured. It waits
    for approval like any plan."""
    from app.projects import add_event, open_session, session_out  # projects imports routes

    with Session(get_engine()) as s:
        run = _run(s, run_id)
        session = open_session(s, run.session_id)
        session_id = session.id
        try:
            row = plans.test_from(s, run)
        except plans.PlanProblems as e:
            raise HTTPException(409, str(e)) from e
        add_event(
            s,
            session.id,
            f"The owner asked for a test run of run {run_id}. Plan version {row.version} has "
            "pass rules drafted from its metrics. Check them against the reading list and propose "
            "a better version if they need one.",
        )
        s.commit()
    await lead.start(session_id)
    with Session(get_engine()) as s:
        return session_out(s, open_session(s, session_id))


@router.post("/runs/{run_id}/requests/{request_id}")
async def answer_request(run_id: str, request_id: int, body: RequestAnswer) -> RunDetail:
    """The owner's answer to something the lead asked for beyond the approved plan or the run's
    limits."""
    session_id = approvals.answer(run_id, request_id, body.approve)
    await lead.start(session_id)
    with Session(get_engine()) as s:
        return run_detail(s, s.get(RunRow, run_id))
