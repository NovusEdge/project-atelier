"""The lead's compute tools: open a VM, start an agent, set a track's GPU shares, stop an agent,
close a VM, finish the run. A tool only records what the lead wants, and the run's workflow
carries it out (supervise.reconcile). Each acts on the session's run in progress, only within the
compute its approved plan lists, and records the lead's reason with every change. A call that
changes nothing, as when a restarted turn makes it again, records nothing. A track the lead stops
reads nothing back; finish_run ends the tracks not yet started and has the workflow stop and read
back the running ones. Once finish_run is called only stop_agent still acts, and every tool
refuses a blank reason. Known limit: a turn that sets one track's shares twice replays as two
decisions, since set_gpu_shares sets a value rather than moving between states.
"""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import approvals, tracks
from app.db import get_engine
from app.llm import MAX_LIVE_TRACKS, SHARES_PER_GPU
from app.models import DecisionRow, RequestRow, RunRow, TrackRow, VmRow, now
from app.tracks import LIVE

NO_RUN = "Refused: no run of this session is in progress. Propose a plan; the owner approves it."


def run_in_progress(s: Session, session_id: str, *, lock: bool = True) -> RunRow | None:
    """A tool locks the run so its decision and the workflow's writes are ordered; a read that
    only describes the run passes lock=False, which would otherwise serialize with every poll."""
    query = select(RunRow).where(
        RunRow.session_id == session_id, RunRow.status.in_(("starting", "running"))
    )
    return s.scalars(query.limit(1).with_for_update() if lock else query.limit(1)).first()


def _gate(s: Session, session_id: str, reason: str, *, finishing_ok: bool = False) -> RunRow | str:
    """The run a tool acts on, or the refusal to return. Once finish_run has been called only
    stop_agent (and finish_run's own repeat) still acts: the workflow goes from its next poll to
    settling, so a VM opened or shares set now would never take effect."""
    if not reason.strip():
        return "Refused: give a reason; the run's record keeps it."
    run = run_in_progress(s, session_id)
    if run is None:
        return NO_RUN
    if run.finish_reason is not None and not finishing_ok:
        return "Refused: the run is finishing; only stop_agent still acts."
    return run


def _decide(s: Session, run_id: str, tool: str, reason: str, **detail) -> None:
    s.add(DecisionRow(run_id=run_id, tool=tool, reason=reason, detail=detail))


def _ids(s: Session, model, run_id: str) -> str:
    return ", ".join(s.scalars(select(model.id).where(model.run_id == run_id).order_by(model.id)))


def _live(s: Session, run_id: str) -> int:
    query = select(func.count()).select_from(TrackRow)
    return s.scalar(query.where(TrackRow.run_id == run_id, TrackRow.status.in_(LIVE)))


def open_vm(session_id: str, vm_id: str, reason: str) -> str:
    with Session(get_engine()) as s:
        run = _gate(s, session_id, reason)
        if isinstance(run, str):
            return run
        vm = s.get(VmRow, (run.id, vm_id), with_for_update=True)
        if vm is None:
            return f"Refused: the plan opens no {vm_id}; its VMs are {_ids(s, VmRow, run.id)}."
        if vm.state not in ("planned", "failed"):
            return f"{vm_id} is already {vm.state}."
        vm.state, vm.error = "wanted", None  # a failed VM is tried again once
        _decide(s, run.id, "open_vm", reason, vm=vm_id, size=vm.size)
        s.commit()
        return f"{vm_id} ({vm.size}) is opening. Start its tracks now; each starts once it is up."


def start_agent(session_id: str, track_id: str, reason: str) -> str:
    with Session(get_engine()) as s:
        run = _gate(s, session_id, reason)
        if isinstance(run, str):
            return run
        track = s.get(TrackRow, (run.id, track_id), with_for_update=True)
        if track is None:
            known = _ids(s, TrackRow, run.id)
            return f"Refused: the plan has no track {track_id}; its tracks are {known}."
        if track.status != "planned":
            return f"{track_id} is already {track.status}."
        vm = s.get(VmRow, (run.id, track.vm))
        if vm.state not in ("wanted", "open"):
            now_what = {
                "planned": "Open it with open_vm first.",
                "failed": f"Call open_vm on {vm.id} to try it again.",
            }.get(vm.state, f"It does not reopen, so {track_id} cannot start.")
            return f"Refused: {track_id} runs on {vm.id}, which is {vm.state}. {now_what}"
        live = _live(s, run.id)
        if live >= MAX_LIVE_TRACKS:
            return (
                f"Refused: {live} tracks are live, the most at once; "
                "stop one or wait for one to end."
            )
        track.status = "wanted"
        _decide(s, run.id, "start_agent", reason, track=track_id, vm=track.vm, cpus=track.cpus,
                memory_gb=track.memory_gb, gpu_shares=track.gpu_shares,
                brief=track.plan["tracks"][0]["brief"])  # fmt: skip
        s.commit()
        return (
            f"{track_id} starts on {vm.id} with {track.cpus:g} CPUs, {track.memory_gb} GB and up "
            f"to {track.gpu_shares} GPU shares. You get an event when it ends."
        )


def set_gpu_shares(
    session_id: str, track_id: str, shares: int, reason: str, turn_id: int = 0
) -> str:
    if not 0 <= shares <= SHARES_PER_GPU:
        return f"Refused: a track holds 0 to {SHARES_PER_GPU} shares, one GPU at most."
    with Session(get_engine()) as s:
        run = _gate(s, session_id, reason)
        if isinstance(run, str):
            return run
        track = s.get(TrackRow, (run.id, track_id), with_for_update=True)
        if track is None or track.status == "ended":
            return f"Refused: {track_id} is not a track of this run that can still run."
        if track.gpu_shares == shares:
            return f"{track_id} already holds up to {shares} shares."
        approved = approvals.approved_shares(s, run)
        others = tracks.held_shares(s, run.id, besides=track_id)
        if others + shares > SHARES_PER_GPU:
            return (
                f"Refused: the box has {SHARES_PER_GPU} GPU shares at once, and the run's other "
                f"tracks hold {others}."
            )
        if others + shares > approved:
            detail = {"track": track_id, "shares": shares, "total": others + shares}
            r = approvals.ask(s, run.id, "gpu_shares", detail, reason, turn_id)
            s.commit()
            return (
                f"Waiting for the owner: R{r.id}, {approvals.describe(r)}, past the {approved} "
                "the plan approved. You get an event when they answer."
            )
        _decide(s, run.id, "set_gpu_shares", reason, track=track_id, before=track.gpu_shares,
                shares=shares)  # fmt: skip
        approvals.expire_shares(s, run.id, track_id)
        track.gpu_shares = shares
        s.commit()
        return f"{track_id} may hold up to {shares} GPU shares at once, from its next job on."


def _stop(track: TrackRow, message: str) -> None:
    """A running track is stopped by the workflow, which settles it; one that never started ends
    here. Either way its failure is the lead's reason, which its hypotheses' verdicts show."""
    track.failure = {"stage": "run", "service": "lead", "message": message}
    if track.status in ("starting", "running"):
        track.status = "stopping"
    else:
        track.status, track.outcome, track.ended_at = "ended", "stopped", now()


def stop_agent(session_id: str, track_id: str, reason: str) -> str:
    with Session(get_engine()) as s:
        run = _gate(s, session_id, reason, finishing_ok=True)
        if isinstance(run, str):
            return run
        track = s.get(TrackRow, (run.id, track_id), with_for_update=True)
        if track is None:
            return f"Refused: the plan has no track {track_id}."
        if track.status not in ("planned", "wanted", "starting", "running"):
            return f"{track_id} is already {track.outcome or track.status}."
        running = track.status in ("starting", "running")
        _stop(track, reason)
        _decide(s, run.id, "stop_agent", reason, track=track_id)
        s.commit()
        if running:
            return f"{track_id} is stopping; its hypotheses will be inconclusive, with your reason."
        return f"{track_id} is stopped before it started."


def close_vm(session_id: str, vm_id: str, reason: str) -> str:
    with Session(get_engine()) as s:
        run = _gate(s, session_id, reason)
        if isinstance(run, str):
            return run
        vm = s.get(VmRow, (run.id, vm_id), with_for_update=True)
        if vm is None:
            return f"Refused: the plan opens no {vm_id}."
        if vm.state not in ("wanted", "open"):
            return f"{vm_id} is already {vm.state}."
        rows = s.execute(
            select(TrackRow.id, TrackRow.status).where(
                TrackRow.run_id == run.id,
                TrackRow.vm == vm_id,
                TrackRow.status.in_(("planned", *LIVE)),
            )
        ).all()
        busy = [t for t, status in rows if status != "planned"]
        if busy:
            verb = "still runs" if len(busy) == 1 else "still run"
            return f"Refused: {', '.join(busy)} {verb} on {vm_id}; stop them first."
        if rows:
            ids = ", ".join(t for t, _ in rows)
            return (
                f"Refused: {ids} would be stranded, planned on {vm_id}; start or stop them first."
            )
        asked = s.scalars(
            select(RequestRow).where(
                RequestRow.run_id == run.id,
                RequestRow.kind == "track",
                RequestRow.status == "waiting",
            )
        )
        if any(r.detail["track"]["vm"] == vm_id for r in asked):
            return f"Refused: a new track waits for the owner's approval to run on {vm_id}."
        vm.state = "closing"
        _decide(s, run.id, "close_vm", reason, vm=vm_id)
        s.commit()
        return f"{vm_id} is closing."


def finish_run(session_id: str, reason: str) -> str:
    with Session(get_engine()) as s:
        run = _gate(s, session_id, reason, finishing_ok=True)
        if isinstance(run, str):
            return run
        if run.finish_reason is not None:
            return "The run is already finishing."
        run.finish_reason = reason
        # A track that has not started ends here. A running one is left to the workflow: the run
        # is over at its next poll, and settle stops the agent and reads it back.
        unstarted = s.scalars(
            select(TrackRow).where(
                TrackRow.run_id == run.id, TrackRow.status.in_(("planned", "wanted"))
            )
        )
        for track in unstarted:
            _stop(track, f"The lead finished the run: {reason}")
        _decide(s, run.id, "finish_run", reason)
        s.commit()
        return (
            "The run finishes once its running tracks have stopped and been read back. "
            "You get its verdicts then."
        )


def summary(s: Session, run: RunRow) -> list[str]:
    """The run's VMs and tracks as the lead reads them at the start of a turn."""
    head = f"Run {run.id} is {run.status}"
    lines = [head + (f", finishing: {run.finish_reason}." if run.finish_reason else ".")]
    for vm in s.scalars(select(VmRow).where(VmRow.run_id == run.id).order_by(VmRow.id)):
        lines.append(
            f"  {vm.id}: {vm.size} VM, {vm.state}" + (f" ({vm.error})" if vm.error else "")
        )
    for t in s.scalars(select(TrackRow).where(TrackRow.run_id == run.id).order_by(TrackRow.id)):
        experiments = ", ".join(e["id"] for e in t.plan["experiments"])
        lines.append(
            f"  {t.id} {t.title!r} on {t.vm}: {t.outcome or t.status}; {t.cpus:g} CPUs, "
            f"{t.memory_gb} GB, {t.gpu_shares} GPU shares; experiments {experiments}"
        )
    return lines
