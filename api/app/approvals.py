"""What waits for the owner: whatever the lead asks for beyond the approved plan or the run's
limits. The lead asks through its tools (compute.set_gpu_shares past the plan's total,
coordinate.answer_proposal accepting a new track, raise_limit); the owner approves or refuses on
the session page. An approval is carried out at once, and either answer opens a lead turn (the
owner's route, in routes.py, starts it).

This module stays a leaf: web_proxy and llm_gateway import it, and web_proxy is imported by
reading, which lead imports, so importing lead or routes here would make `import app.web_proxy`
fail on its own."""

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import compute, tracks
from app.config import get_settings
from app.db import get_engine
from app.llm import SHARES_PER_GPU
from app.models import DecisionRow, InboxRow, RequestRow, RunRow, TrackRow, TurnRow, now

KINDS = ("track", "gpu_shares", "gpu_seconds", "model_tokens", "web_calls")
# The most one request may add to a limit.
LIMITS = {"gpu_seconds": 3600, "model_tokens": 4_000_000, "web_calls": 120}


def ask(
    s: Session, run_id: str, kind: str, detail: dict, reason: str, turn_id: int = 0
) -> RequestRow:
    """Writes the request, or returns the same one still waiting: a restarted turn asks again.
    Within the lead's turn `turn_id`, the same request with the same reason counts in any status,
    so an owner's answer between the call and a restart does not leave a second one to approve.
    A replay repeats the recorded call's reason word for word; a new reason after a refusal is a
    new request."""
    turn = s.get(TurnRow, turn_id) if turn_id else None
    query = select(RequestRow).where(RequestRow.run_id == run_id, RequestRow.kind == kind)
    if turn is None:
        query = query.where(RequestRow.status == "waiting")
    else:
        query = query.where(
            (RequestRow.status == "waiting") | (RequestRow.asked_at >= turn.started_at)
        )
    same = next(
        (
            r
            for r in s.scalars(query)
            if r.detail == detail and (r.status == "waiting" or r.reason == reason)
        ),
        None,
    )
    if same is not None:
        return same
    row = RequestRow(run_id=run_id, kind=kind, detail=detail, reason=reason)
    s.add(row)
    s.flush()
    return row


def _approved(s: Session, run_id: str, kind: str) -> list[dict]:
    return list(
        s.scalars(
            select(RequestRow.detail).where(
                RequestRow.run_id == run_id,
                RequestRow.kind == kind,
                RequestRow.status == "approved",
            )
        )
    )


def raised_in(s: Session, run_id: str, kind: str) -> int:
    return sum(d["amount"] for d in _approved(s, run_id, kind))


def raised(run_id: str, kind: str) -> int:
    """How much the owner has added to one of the run's limits."""
    with Session(get_engine()) as s:
        return raised_in(s, run_id, kind)


def paid_limit(run_id: str) -> int:
    """The run's limit on paid web calls. An approved increase of the web-call limit raises it in
    proportion: a track that is out of reading has hit the paid limit first, so more calls that
    only the cache could answer would change nothing."""
    st = get_settings()
    more = raised(run_id, "web_calls")
    return st.run_paid_web_calls + more * st.run_paid_web_calls // st.run_web_calls


def approved_shares(s: Session, run: RunRow) -> int:
    """The most GPU shares the run's tracks may hold together: the plan's total, or more once the
    owner approved more."""
    planned = sum(t["gpu_shares"] for t in run.plan.get("tracks") or [])
    return max([planned, *(d["total"] for d in _approved(s, run.id, "gpu_shares"))])


def describe(r: RequestRow) -> str:
    d = r.detail
    if r.kind == "track":
        t, x = d["track"], d["experiment"]
        title = " ".join(t["title"].split())
        return (
            f"a new track {t['id']} '{title}' on {t['vm']}: {t['cpus']:g} CPUs, "
            f"{t['memory_gb']} GB, {t['gpu_shares']} GPU shares; it runs experiment "
            f"'{' '.join(x['title'].split())}' (measures {x['measures']}, "
            f"{x['est_gpu_minutes']} GPU minutes)"
        )
    if r.kind == "gpu_shares":
        return f"{d['track']} holding up to {d['shares']} GPU shares, {d['total']} for the run"
    if r.kind == "web_calls":
        st = get_settings()
        paid = d["amount"] * st.run_paid_web_calls // st.run_web_calls
        return f"{d['amount']} more web calls, {paid} of them paid"
    return f"{d['amount']} more {r.kind.replace('_', ' ')}"


def line(r: RequestRow) -> str:
    return f"R{r.id} ({r.status}): {describe(r)}. Reason: {r.reason}"


def raise_limit(session_id: str, kind: str, amount: int, reason: str, turn_id: int = 0) -> str:
    if kind not in LIMITS:
        return f"Refused: the limits are {', '.join(LIMITS)}."
    if not 0 < amount <= LIMITS[kind]:
        return f"Refused: one request adds 1 to {LIMITS[kind]} {kind}."
    with Session(get_engine()) as s:
        run = compute._gate(s, session_id, reason)
        if isinstance(run, str):
            return run
        r = ask(s, run.id, kind, {"amount": amount}, reason, turn_id)
        s.commit()
        return f"Waiting for the owner: R{r.id}, {describe(r)}. You get an event when they answer."


def _apply(s: Session, run: RunRow, r: RequestRow) -> str | None:
    """Carries out an approved request; returns why it cannot be, or None. Model tokens and web
    calls need nothing here: the gateway and the web proxy add the approved amounts."""
    d = r.detail
    if r.kind == "gpu_seconds":
        run.gpu_budget_seconds += d["amount"]
    elif r.kind == "gpu_shares":
        track = s.get(TrackRow, (run.id, d["track"]))
        if track.status == "ended":
            return f"{d['track']} has ended"
        held = tracks.held_shares(s, run.id, besides=d["track"])
        if held + d["shares"] > SHARES_PER_GPU:
            return (
                f"the box has {SHARES_PER_GPU} GPU shares at once, and the other tracks hold {held}"
            )
        track.gpu_shares = d["shares"]
    elif r.kind == "track":
        return tracks.add_track(s, run, d)
    return None


def _request(s: Session, run_id: str, request_id: int) -> tuple[RunRow, RequestRow]:
    run = s.get(RunRow, run_id, with_for_update=True)
    r = s.get(RequestRow, request_id)
    if run is None or r is None or r.run_id != run_id:
        raise HTTPException(404, f"no request R{request_id} in run {run_id}")
    if r.status != "waiting":
        raise HTTPException(409, f"R{r.id} is already {r.status}")
    if run.status not in ("starting", "running"):
        raise HTTPException(409, "the run has ended")
    if run.finish_reason is not None:
        # The workflow goes to settling from its next poll: a track added now could never start,
        # and shares or a limit raised now would never take effect.
        raise HTTPException(409, "the run is finishing")
    return run, r


def answer(run_id: str, request_id: int, approve: bool) -> str:
    """Approves (and carries out) or refuses a waiting request, records the owner's answer and
    tells the lead. Returns the session to wake."""
    with Session(get_engine()) as s:
        run, r = _request(s, run_id, request_id)
        why = _apply(s, run, r) if approve else None
        if why:
            raise HTTPException(
                409, f"R{r.id} cannot be carried out: {why}. Refuse it, or free room first"
            )
        r.status, r.answered_at = ("approved" if approve else "refused"), now()
        text = f"The owner {r.status} R{r.id}: {describe(r)}."
        if approve and r.kind == "track":
            text += f" Start {r.detail['track']['id']} with start_agent."
        detail = {"request": f"R{r.id}", "kind": r.kind, "approve": approve}
        s.add(DecisionRow(run_id=run_id, tool="owner", reason=f"{r.status} R{r.id}", detail=detail))
        s.add(InboxRow(session_id=run.session_id, kind="event", text=text))
        s.commit()
        return run.session_id


def expire(s: Session, run_id: str) -> None:
    """A request still waiting when its run settles can no longer be carried out."""
    waiting = s.scalars(
        select(RequestRow).where(RequestRow.run_id == run_id, RequestRow.status == "waiting")
    )
    for r in waiting:
        r.status, r.answered_at = "expired", now()


def expire_shares(s: Session, run_id: str, track_id: str) -> None:
    """A share request for a track that the lead has since set directly is stale: approving it
    later would undo the lead's change."""
    waiting = s.scalars(
        select(RequestRow).where(
            RequestRow.run_id == run_id,
            RequestRow.kind == "gpu_shares",
            RequestRow.status == "waiting",
        )
    )
    for r in waiting:
        if r.detail["track"] == track_id:
            r.status, r.answered_at = "expired", now()
