"""The lead's coordination tools: read and post to the run's board, message a track, answer a
track's proposal with a reason, and wait for events inside a turn. Each acts on the session's run
in progress; an answer is recorded as a decision, and a new track waits for the owner."""

import asyncio
import time
from typing import Literal

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import approvals, board, compute, llm, tracks
from app.db import get_engine
from app.models import BoardRow, DecisionRow, InboxRow, RequestRow, RunRow, TrackRow, TurnRow, VmRow
from app.schemas import Hypothesis, NewTrack, PlannedExperiment, PlannedTrack

SHOWN_POSTS = 50
READ_CHARS = 20_000  # a tool result stays in the session's history for every later turn
SHOWN_PROPOSALS = 10
PROPOSAL_CHARS = 300
WAIT_MAX_S = 120
WAIT_POLL_S = 5
Answer = Literal["accept", "merge", "jobs", "reject"]


def read_board(session_id: str, after: int = 0) -> str:
    with Session(get_engine()) as s:
        run = compute.run_in_progress(s, session_id, lock=False)
        if run is None:
            return compute.NO_RUN
        posts = board.visible(s, run.id, None, after)
    if not posts:
        return "Nothing on the board" + (f" after B{after}." if after else ".")
    shown, size = [], 0
    for p in posts[:SHOWN_POSTS]:
        size += len(board.line(p))
        if shown and size > READ_CHARS:
            break
        shown.append(p)
    lines = [board.line(p) for p in shown]
    if len(posts) > len(shown):
        more = len(posts) - len(shown)
        lines.append(f"({more} later posts not shown: read_board(after={shown[-1].id}))")
    return "\n".join(lines)


def post(session_id: str, kind: str, text: str, to: str | None = None, turn_id: int = 0) -> str:
    if kind not in ("finding", "warning", "message"):
        return "Refused: the lead posts a finding, a warning, or a message to one track."
    try:
        body = board.PostIn(kind=kind, text=text, to=to)
    except ValidationError as e:
        return f"Refused: {e.errors()[0]['msg']}."
    with Session(get_engine()) as s:
        run = compute.run_in_progress(s, session_id)
        if run is None:
            return compute.NO_RUN
        if run.finish_reason is not None:
            return "Refused: the run is finishing; only stop_agent still acts."
        if to is not None and s.get(TrackRow, (run.id, to)) is None:
            return f"Refused: {to} is not a track of this run."
        # A restarted turn repeats all its tool calls, so the same post anywhere in this turn is
        # the same post. Without a turn, only the lead's newest post can be a repeat.
        text = body.text.strip()
        turn = s.get(TurnRow, turn_id) if turn_id else None
        earlier = select(BoardRow).where(BoardRow.run_id == run.id, BoardRow.track.is_(None))
        if turn is not None:
            earlier = earlier.where(BoardRow.at >= turn.started_at)
        else:
            earlier = earlier.order_by(BoardRow.id.desc()).limit(1)
        same = next(
            (p for p in s.scalars(earlier) if (p.kind, p.to, p.text) == (kind, to, text)),
            None,
        )
        if same is not None:
            return f"Posted B{same.id}."
        try:
            row = board.add(s, run.id, None, body)
        except ValueError as e:
            return f"Refused: {e}."
        s.commit()
        return f"Posted B{row.id}."


def _message(s: Session, run_id: str, to: str, text: str) -> None:
    board.add(s, run_id, None, board.PostIn(kind="message", text=text[:4000], to=to))


def _plan_problem(s: Session, run: RunRow, new: NewTrack, ids: dict[str, str]) -> str | None:
    """Why a plan would refuse this track, so the owner is never asked to approve one that
    cannot run."""
    if int(ids["T"][1:]) > llm.MAX_TRACKS:
        return f"the run has its {llm.MAX_TRACKS} tracks, counting those waiting for the owner"
    if new.measures not in llm.METRICS:
        known = ", ".join(llm.METRICS)
        return f"{new.measures} is not one of the metrics a run can verdict: {known}"
    if new.gpu_shares == 0 and new.measures in llm.GPU_METRICS:
        return f"{new.measures} is scored on the GPU, and the track holds no GPU share"
    vm = s.get(VmRow, (run.id, new.vm))
    if vm is None:
        return f"the run has no {new.vm}"
    if vm.state in ("failed", "closing", "closed"):
        return f"{new.vm} is {vm.state} and takes no new track"
    held = tracks.held_shares(s, run.id)
    if held + new.gpu_shares > llm.SHARES_PER_GPU:
        return f"the box has {llm.SHARES_PER_GPU} GPU shares at once, and the tracks hold {held}"
    return None


def _accept(
    s: Session, run: RunRow, row: BoardRow, reason: str, new: NewTrack | None, detail: dict
) -> str:
    if run.plan.get("kind") == "test":
        return (
            "Refused: a test run's hypotheses and pass rules are frozen. Merge the proposal into "
            "a track, have one run it as jobs, or reject it."
        )
    if new is None:
        return "Refused: accepting a proposal needs the new track (new)."
    ids = tracks.next_ids(s, run)
    why = _plan_problem(s, run, new, ids)
    if why:
        return f"Refused: {why}."
    planned = {
        "id": ids["T"], "title": new.title, "brief": new.brief, "experiments": [ids["E"]],
        "vm": new.vm, "cpus": new.cpus, "memory_gb": new.memory_gb,
        "gpu_shares": new.gpu_shares, "harness": "claude",
        "reason": reason[:500],  # the plan's own cap on a track's reason
    }  # fmt: skip
    # The plan's own models: a value they refuse must never reach run.plan, which the run's page
    # validates on every read.
    try:
        PlannedTrack(**planned)
        hypothesis = Hypothesis(id=ids["H"], text=new.hypothesis).model_dump()
        experiment = PlannedExperiment(
            id=ids["E"], hypothesis_id=ids["H"], title=new.experiment,
            measures=new.measures, est_gpu_minutes=new.est_gpu_minutes,
        ).model_dump()  # fmt: skip
    except ValidationError as e:
        return f"Refused: {e.errors()[0]['loc']} {e.errors()[0]['msg']}."
    asked = {"post": row.id, "track": planned, "hypothesis": hypothesis, "experiment": experiment}
    r = approvals.ask(s, run.id, "track", asked, reason)
    row.answer = "accepted"
    detail.update(track=ids["T"], request=f"R{r.id}")  # the decision is about the new track
    _message(
        s, run.id, row.track,
        f"Your proposal B{row.id} is accepted as track {ids['T']}; "
        "it starts once the owner approves it.",
    )  # fmt: skip
    return (
        f"Accepted as {ids['T']}, waiting for the owner: R{r.id}. "
        "You get an event when they answer."
    )


def _hand_over(
    s: Session, run: RunRow, row: BoardRow, reason: str, answer: str, to: str | None
) -> str:
    target = s.get(TrackRow, (run.id, to)) if to else None
    if target is None or target.status not in ("starting", "running"):
        return "Refused: name a track of this run that is starting or running (track)."
    asks = {
        "merge": f"Take on proposal B{row.id} from {row.track}: {row.text}",
        "jobs": (
            f"Run proposal B{row.id} from {row.track} as more jobs in your track, within your 3 "
            f"jobs per experiment and your one unplanned experiment: {row.text}"
        ),
    }
    # The reason goes first: `_message` cuts at 4,000 characters, and a proposal fills them alone.
    _message(s, run.id, to, f"The lead's reason: {reason.rstrip('.')}. {asks[answer]}")
    if row.track != to:
        _message(s, run.id, row.track, f"Your proposal B{row.id} goes to {to} ({answer}): {reason}")
    row.answer = "merged" if answer == "merge" else "jobs"
    return f"B{row.id} goes to {to} ({answer})."


def _reject(s: Session, run: RunRow, row: BoardRow, reason: str) -> str:
    _message(s, run.id, row.track, f"Your proposal B{row.id} is rejected: {reason}")
    row.answer = "rejected"
    return f"B{row.id} is rejected."


def _proposal(s: Session, run_id: str, post_id: str) -> BoardRow | None:
    n = post_id.removeprefix("B")
    row = s.get(BoardRow, int(n)) if n.isdigit() else None
    return row if row is not None and row.run_id == run_id and row.kind == "proposal" else None


def answer_proposal(
    session_id: str,
    post_id: str,
    answer: Answer,
    reason: str,
    track: str | None = None,
    new: NewTrack | None = None,
) -> str:
    with Session(get_engine()) as s:
        run = compute._gate(s, session_id, reason)
        if isinstance(run, str):
            return run
        row = _proposal(s, run.id, post_id)
        if row is None:
            return f"Refused: {post_id} is not a proposal on this run's board."
        if row.answer:
            return f"{post_id} is already answered: {row.answer}."
        detail = {"post": f"B{row.id}", "answer": answer, "track": track or row.track}
        if answer == "accept":
            said = _accept(s, run, row, reason, new, detail)
        elif answer == "reject":
            said = _reject(s, run, row, reason)
        else:
            said = _hand_over(s, run, row, reason, answer, track)
        if said.startswith("Refused"):
            return said
        s.add(DecisionRow(run_id=run.id, tool="answer_proposal", reason=reason, detail=detail))
        s.commit()
        return said


def shown(r: InboxRow) -> str:
    """An inbox row as the lead reads it: the owner's words and a board line as they are, the
    rest marked as Atelier's events."""
    return r.text if r.kind in ("owner", "board") else f"[event] {r.text}"


def _take(session_id: str, turn_id: int) -> list[str]:
    """What arrived in the session's inbox, taken into this turn so that it opens no other."""
    with Session(get_engine()) as s:
        rows = list(
            s.scalars(
                select(InboxRow)
                .where(InboxRow.session_id == session_id, InboxRow.turn_id.is_(None))
                .order_by(InboxRow.id)
                .with_for_update()
            )
        )
        for r in rows:
            r.turn_id = turn_id
        s.commit()
        return [shown(r) for r in rows]


async def wait_for_events(session_id: str, turn_id: int, seconds: int) -> str:
    """Known limits: if the turn's workflow restarts, `lead.begin` replays from its checkpoint, so
    rows `_take` already marked with this turn never reach the model again, and every wait in the
    replayed part runs again for its full time. Both are slow or lossy, never wrong."""
    seconds = max(0, min(seconds, WAIT_MAX_S))
    deadline = time.monotonic() + seconds
    while True:
        lines = _take(session_id, turn_id)
        if lines or time.monotonic() >= deadline:
            return "\n".join(lines) or f"Nothing new in {seconds} seconds."
        await asyncio.sleep(max(0, min(WAIT_POLL_S, deadline - time.monotonic())))


def summary(s: Session, run: RunRow) -> list[str]:
    """The board and the owner's queue as the lead reads them at the start of a turn."""
    posts = s.scalar(select(func.count()).select_from(BoardRow).where(BoardRow.run_id == run.id))
    open_proposals = s.scalars(
        select(BoardRow)
        .where(BoardRow.run_id == run.id, BoardRow.kind == "proposal", BoardRow.answer.is_(None))
        .order_by(BoardRow.id)
    )
    waiting = s.scalars(
        select(RequestRow)
        .where(RequestRow.run_id == run.id, RequestRow.status == "waiting")
        .order_by(RequestRow.id)
    )
    lines = [f"  Board: {posts} posts; read them with read_board."]
    open_posts = list(open_proposals)
    for p in open_posts[:SHOWN_PROPOSALS]:
        text = board.line(p)
        head = text if len(text) <= PROPOSAL_CHARS else text[:PROPOSAL_CHARS] + "..."
        lines.append(f"  Open proposal {head}")
    if len(open_posts) > SHOWN_PROPOSALS:
        lines.append(f"  and {len(open_posts) - SHOWN_PROPOSALS} more open proposals: read_board")
    lines += [f"  Waiting for the owner: {approvals.line(r)}" for r in waiting]
    return lines
