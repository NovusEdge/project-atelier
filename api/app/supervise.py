"""What a run's workflow does: it opens and closes the run's VMs, starts and stops each track's
agent, reads each track's files, settles a track when its agent ends, and settles the run from its
tracks. The lead's tools only write what they want (compute.py); everything that calls Boat
happens here, inside the workflow's steps.

Each change is stored before the next starts, so a step repeated after a restart picks up where
the last attempt stopped: a VM's sandbox id is stored the moment Boat answers, and a started agent
is never started again (workspaces.start).
"""

import asyncio
import hashlib
import json
import time
from datetime import UTC, datetime

import structlog
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import approvals, gate, lead, media, reading, runlog, tracks, workspaces
from app.config import get_settings
from app.db import get_engine
from app.models import (
    EventRow,
    InboxRow,
    RequestRow,
    RunFileRow,
    RunRow,
    SessionRow,
    TrackRow,
    TurnRow,
    VmRow,
    aware,
)
from app.schemas import Findings, Gate, HypothesisVerdict, Provenance
from app.workspaces import Workspace

log = structlog.get_logger()

POLL_WINDOW_S = 30
POLL_SLEEP_S = 3
NO_PROGRESS_S = 8 * 60
NO_START_S = 10 * 60
PROGRESS = ("experiment", "metric", "heartbeat")


def _now() -> datetime:
    return datetime.now(UTC)


def _tracks(run_id: str, *statuses: str) -> list[TrackRow]:
    with Session(get_engine(), expire_on_commit=False) as s:
        query = select(TrackRow).where(TrackRow.run_id == run_id).order_by(TrackRow.id)
        if statuses:
            query = query.where(TrackRow.status.in_(statuses))
        return list(s.scalars(query))


def _vms(run_id: str, *states: str) -> list[VmRow]:
    with Session(get_engine(), expire_on_commit=False) as s:
        query = select(VmRow).where(VmRow.run_id == run_id).order_by(VmRow.id)
        if states:
            query = query.where(VmRow.state.in_(states))
        return list(s.scalars(query))


def _update(model, key, **values) -> None:
    with Session(get_engine()) as s:
        row = s.get(model, key)
        for name, value in values.items():
            setattr(row, name, value)
        s.commit()


def _workspace(run_id: str, track: TrackRow) -> Workspace:
    with Session(get_engine()) as s:
        return Workspace(s.get(VmRow, (run_id, track.vm)).sandbox_id, track.id)


def _lock(s: Session, run_id: str, track_id: str | None = None) -> TrackRow | None:
    """Locks the run's row, then the track's. The lead's tools (compute.py) take the locks in this
    order, so a path that locked the track first could deadlock with them on Postgres."""
    s.get(RunRow, run_id, with_for_update=True)
    return s.get(TrackRow, (run_id, track_id), with_for_update=True) if track_id else None


def _move_vm(run_id: str, vm_id: str, **values) -> None:
    """Moves a wanted VM on, unless the lead has changed it meanwhile: a close that landed while
    Boat made the VM stays `closing`, and reconcile closes what was made."""
    with Session(get_engine()) as s:
        _lock(s, run_id)
        vm = s.get(VmRow, (run_id, vm_id), with_for_update=True)
        if vm.state == "wanted":
            for name, value in values.items():
                setattr(vm, name, value)
        s.commit()


def _note(s: Session, run_id: str, track: str, message: str) -> None:
    """A line of the run's own timeline about a track, numbered with the run's other lines."""
    run = s.get(RunRow, run_id, with_for_update=True)
    run.events_seq += 1
    payload = {"type": "track", "message": message}
    s.add(
        EventRow(
            run_id=run_id, source="run", seq=run.events_seq, track=track, ts=_now(), payload=payload
        )
    )


def _tell_lead(run_id: str, text: str) -> list[int]:
    """Writes an event to the run's session; returns the turn it opened, if none was running."""
    with Session(get_engine()) as s:
        session_id = s.get(RunRow, run_id).session_id
        s.add(InboxRow(session_id=session_id, kind="event", text=text))
        s.commit()
    return _claim(session_id)


def _claim(session_id: str) -> list[int]:
    turn = lead.claim(session_id)
    return [turn] if turn is not None else []


def _end(
    run_id: str,
    track_id: str,
    outcome: str,
    failure: dict | None = None,
    findings: dict | None = None,
    *,
    jobs: list[dict] | None = None,
    files: dict[str, bytes] | None = None,
    tell: bool = True,
) -> list[int]:
    """Commits the track's end, its findings, its jobs, the job inputs kept for the run's bundle
    and the lead's event together: a crash leaves either all of it or none, and a re-run of the
    settle writes it once."""
    with Session(get_engine()) as s:
        row = _lock(s, run_id, track_id)
        row.status, row.outcome, row.ended_at = "ended", outcome, _now()
        row.failure, row.findings, row.jobs = failure, findings, jobs or []
        _keep_files(s, run_id, track_id, files or {})
        _note(s, run_id, track_id, f"{track_id} ended: {outcome}")
        session_id = s.get(RunRow, run_id).session_id
        if tell:
            text = f"Track {track_id} ({row.title}) ended: {outcome}."
            if failure:
                text += f" {failure['stage']}: {failure['message']}"
            verdicts = (findings or {}).get("hypotheses", [])
            text += "".join("\n" + lead.verdict_line(v) for v in verdicts)
            s.add(InboxRow(session_id=session_id, kind="event", text=text))
        s.commit()
    return _claim(session_id) if tell else []


def _keep_files(s: Session, run_id: str, track_id: str, files: dict[str, bytes]) -> None:
    stored = set(
        s.scalars(
            select(RunFileRow.path).where(RunFileRow.run_id == run_id, RunFileRow.track == track_id)
        )
    )
    for path, data in files.items():
        if path not in stored:
            digest = hashlib.sha256(data).hexdigest()
            s.add(RunFileRow(run_id=run_id, track=track_id, path=path, sha256=digest, content=data))


async def _open(run_id: str, vm: VmRow) -> list[int]:
    try:
        sandbox = vm.sandbox_id
        if sandbox is None:
            sandbox = await workspaces.create_vm(run_id, vm.id, vm.size)
            _update(VmRow, (run_id, vm.id), sandbox_id=sandbox)
        await workspaces.bring_up_vm(sandbox)
    except Exception as e:  # noqa: BLE001 - the lead hears why, and the VM is still deleted at the end
        message = f"{type(e).__name__}: {str(e)[:300]}"
        _move_vm(run_id, vm.id, state="failed", error=message)
        return _tell_lead(run_id, f"VM {vm.id} did not open: {message}")
    _move_vm(run_id, vm.id, state="open", opened_at=_now())
    return []


def _start_failure(message: str) -> dict:
    return {"stage": "start", "service": "boat", "message": message[:500]}


async def _start(run_id: str, track: TrackRow) -> list[int]:
    with Session(get_engine()) as s:
        vm = s.get(VmRow, (run_id, track.vm))
        state, sandbox, error = vm.state, vm.sandbox_id, vm.error
    if state in ("failed", "closing", "closed"):
        why = f"its VM {track.vm} is {state}" + (f": {error}" if error else "")
        return _end(run_id, track.id, "failed", _start_failure(why))
    if state != "open":
        return []  # its VM is still opening
    if not _begin(run_id, track):
        return []  # the lead stopped it, or finished the run, before it started
    ws = Workspace(sandbox, track.id)
    try:
        with Session(get_engine()) as s:
            run = s.get(RunRow, run_id)
            row = s.get(TrackRow, (run_id, track.id))
            sources = reading.reading_list(s, run.project_id)
            data = tracks.bundle(run, row, sources, reading.papers(s, run.project_id))
        await workspaces.start(ws, data, cpus=track.cpus, memory_gb=track.memory_gb)
    except Exception as e:  # noqa: BLE001 - the lead hears why and can start another track
        turns = _end(run_id, track.id, "failed", _start_failure(f"{type(e).__name__}: {e}"))
        await _free(ws)  # a start that timed out may have left the container running
        return turns
    _mark_running(run_id, track.id)
    return []


def _begin(run_id: str, track: TrackRow) -> bool:
    """Marks a wanted track starting before its agent starts. The agent's first request carries its
    token, which check_token accepts for a starting or running track, and workspaces.start
    returns once run.sh is launched, not once it has made that request. A track left starting by
    a crash is started again by the next reconcile (workspaces.start starts an agent once), and
    _begin answers True for it. False when the track is no longer wanted: stop_agent and
    finish_run end a wanted track, and that must not be undone."""
    with Session(get_engine()) as s:
        row = _lock(s, run_id, track.id)
        if row.status == "starting":
            return True
        if row.status != "wanted":
            return False
        row.status, row.started_at, row.last_event_at = "starting", _now(), _now()
        s.get(RunRow, run_id).status = "running"
        _note(s, run_id, track.id, f"{track.id} started on {track.vm}")
        s.commit()
    return True


def _mark_running(run_id: str, track_id: str) -> None:
    """Marks a started track running, unless the lead stopped it while its agent started."""
    with Session(get_engine()) as s:
        row = _lock(s, run_id, track_id)
        if row.status == "starting":
            row.status = "running"
            s.commit()


async def _close(run_id: str, vm: VmRow) -> None:
    key = (run_id, vm.id)
    try:
        if vm.sandbox_id:
            await workspaces.close_vm(vm.sandbox_id)
    except Exception as e:  # noqa: BLE001 - one Boat error must not fail the run
        # Closed all the same: teardown's sweep by label deletes the sandbox, and `failed` means
        # only that the VM did not open.
        _update(
            VmRow,
            key,
            state="closed",
            closed_at=_now(),
            error=f"closing it failed: {type(e).__name__}",
        )
        return
    _update(VmRow, key, state="closed", closed_at=_now())


async def reconcile(run_id: str) -> list[int]:
    """Moves the run's VMs and tracks toward what the lead asked for. Returns the lead turns its
    events opened, for the workflow to start."""
    turns: list[int] = []
    for vm in _vms(run_id, "wanted"):
        turns += await _open(run_id, vm)
    for track in _tracks(run_id, "wanted", "starting"):
        turns += await _start(run_id, track)
    for track in _tracks(run_id, "stopping"):
        turns += await settle_track(run_id, track.id, stopped=True, read=False)
    for vm in _vms(run_id, "closing"):
        await _close(run_id, vm)
    return turns


async def _ingest(ws: Workspace, run_id: str, track_id: str, name: str, source: str) -> list[dict]:
    with Session(get_engine()) as s:
        row = s.get(TrackRow, (run_id, track_id))
        offset = row.agent_offset if source == "agent" else row.events_offset
    chunk = await workspaces.read_file(ws, f"/work/{name}", offset)
    lines, used = runlog.split_complete_lines(chunk)
    if not used:
        return []
    events = runlog.parse(lines)
    at = _now()
    with Session(get_engine()) as s:
        run = s.get(RunRow, run_id, with_for_update=True)
        row = s.get(TrackRow, (run_id, track_id))
        seq = run.agent_seq if source == "agent" else run.events_seq
        for e in events:
            seq += 1
            s.add(EventRow(run_id=run_id, source=source, seq=seq, track=track_id, ts=at, payload=e))
        if source == "agent":
            run.agent_seq, row.agent_offset = seq, offset + used
        else:
            run.events_seq, row.events_offset = seq, offset + used
        if events:
            run.last_event_at = row.last_event_at = at
        s.commit()
    return events


async def _poll_track(run_id: str, track: TrackRow) -> list[int]:
    """Reads a track's new lines; settles it when its agent wrote the done line. A read that fails
    is logged and tried again at the next poll: one Boat error must not end the run."""
    try:
        ws = _workspace(run_id, track)
        await _ingest(ws, run_id, track.id, "agent.jsonl", "agent")
        await _ingest(ws, run_id, track.id, "events.jsonl", "run")
    except Exception:  # noqa: BLE001 - see above; a track that never answers stops the run idle
        log.warning("reading a track failed", track=track.id, exc_info=True)
        return []
    # The stored record decides, not the lines just read: a settle that crashed after the done
    # line was stored finds it again at the next poll.
    if any(p.get("type") == "done" for p in _recorded(run_id, track.id)):
        return await settle_track(run_id, track.id)
    return []


def _lead_asked(run_id: str) -> bool:
    """Whether the lead has asked for something reconcile does, or to finish the run."""
    with Session(get_engine()) as s:
        finishing = s.get(RunRow, run_id).finish_reason is not None
    return finishing or bool(
        _vms(run_id, "wanted", "closing") or _tracks(run_id, "wanted", "starting", "stopping")
    )


async def poll(run_id: str) -> dict:
    """Reads every running track's new lines for up to POLL_WINDOW_S, settling a track whose agent
    ended; ends early when the lead has asked for something reconcile does. Returns what the
    workflow decides on, so the workflow itself reads no clock."""
    turns: list[int] = []
    deadline = time.monotonic() + POLL_WINDOW_S
    while time.monotonic() < deadline and not _lead_asked(run_id):
        for track in _tracks(run_id, "running"):
            turns += await _poll_track(run_id, track)
        await asyncio.sleep(POLL_SLEEP_S)
    with Session(get_engine()) as s:
        session_id = s.get(RunRow, run_id).session_id
    # Only a track's end event, which this workflow wrote, is claimed here, and not after a turn
    # that failed: lead._turn leaves that turn's rows for the next message, and a failing begin
    # would otherwise repeat at every poll.
    if _track_end_waits(session_id):
        turns += _claim(session_id)
    return _state(run_id, turns)


def _track_end_waits(session_id: str) -> bool:
    with Session(get_engine()) as s:
        last = s.scalar(
            select(TurnRow.status)
            .where(TurnRow.session_id == session_id)
            .order_by(TurnRow.id.desc())
            .limit(1)
        )
        if last == "failed":
            return False
        return (
            s.scalar(
                select(func.count())
                .select_from(InboxRow)
                .where(
                    InboxRow.session_id == session_id,
                    InboxRow.turn_id.is_(None),
                    InboxRow.kind == "event",
                    InboxRow.text.like("Track % ended:%"),
                )
            )
            > 0
        )


def _lead_idle(s: Session, session_id: str) -> bool:
    waiting = s.scalar(
        select(func.count())
        .select_from(InboxRow)
        .where(InboxRow.session_id == session_id, InboxRow.turn_id.is_(None))
    )
    return s.get(SessionRow, session_id).working_turn is None and not waiting


def _fold(run: RunRow, rows: list[TrackRow], events: list) -> None:
    experiments = []
    for t in rows:
        mine = [p for track, p, _ in events if track == t.id]
        owned = tracks.owned_experiments(t, mine)
        for x in runlog.fold(mine):
            if x.id in owned:
                x.track = t.id
                experiments.append(x)
    run.experiments = [x.model_dump(mode="json") for x in experiments]
    run.gpu_seconds = sum(x.gpu_seconds for x in experiments)


def _state(run_id: str, turns: list[int]) -> dict:
    with Session(get_engine()) as s:
        run = s.get(RunRow, run_id)
        rows = list(s.scalars(select(TrackRow).where(TrackRow.run_id == run_id)))
        events = s.execute(
            select(EventRow.track, EventRow.payload, EventRow.ts)
            .where(EventRow.run_id == run_id, EventRow.source == "run")
            .order_by(EventRow.id)
        ).all()
        _fold(run, rows, events)
        started = [aware(t.started_at) for t in rows if t.started_at]
        progress = [aware(ts) for _, p, ts in events if p.get("type") in PROGRESS]
        # The owner's answer counts as progress: a run parked on a request has idled the whole
        # wait, and must not be stopped for it the moment the owner approves or refuses.
        answers = [
            aware(ts)
            for ts in s.scalars(
                select(RequestRow.answered_at).where(
                    RequestRow.run_id == run_id, RequestRow.status.in_(("approved", "refused"))
                )
            )
            if ts
        ]
        since = max([aware(run.started_at), *started, *progress, *answers])
        live = any(t.status in tracks.LIVE for t in rows)
        ended = any(t.status == "ended" for t in rows)
        finishing = run.finish_reason is not None
        waiting = s.scalar(
            select(func.count())
            .select_from(RequestRow)
            .where(RequestRow.run_id == run_id, RequestRow.status == "waiting")
        )
        elapsed = (_now() - aware(run.started_at)).total_seconds()
        # Every track ended and only the owner's answer is awaited: nothing can make progress, so
        # only the wall clock ends the wait. `idle` counts jobs, metrics and heartbeats and would
        # fire its stop on a run that is only waiting.
        parked = bool(waiting) and ended and not live
        past_cap = parked and elapsed > get_settings().run_cap_seconds
        # finish_run makes the run over at once, even before any track has ended: settle stops
        # what still runs and reads it back.
        over = finishing or (
            not live and ended and (past_cap or (not waiting and _lead_idle(s, run.session_id)))
        )
        s.commit()
    idle = 0.0 if parked else (_now() - since).total_seconds()
    return {
        "over": over, "elapsed": elapsed, "idle": idle, "parked": parked,
        "started": len(started), "turns": turns,
    }  # fmt: skip


def stop_reason(state: dict, cap: int) -> str | None:
    """Why the workflow stops a run that has not ended by itself, or None."""
    if state["elapsed"] > cap:
        if state.get("parked"):
            return None  # a natural end: the owner never answered
        return f"stopped at the {cap // 60}-minute wall-clock limit"
    if not state["started"] and state["elapsed"] > NO_START_S:
        return f"the lead started no track within {NO_START_S // 60} minutes of the approval"
    if state["started"] and state["idle"] > NO_PROGRESS_S:
        return f"stopped after {NO_PROGRESS_S // 60} minutes without a job or metric"
    return None


def _recorded(run_id: str, track_id: str) -> list[dict]:
    """The track's own events.jsonl lines, as the API stored them, without its timeline notes."""
    with Session(get_engine()) as s:
        rows = s.scalars(
            select(EventRow.payload)
            .where(EventRow.run_id == run_id, EventRow.source == "run", EventRow.track == track_id)
            .order_by(EventRow.id)
        )
        return [p for p in rows if p.get("type") != "track"]


async def _read_files(ws: Workspace, events: list[dict], jobs: list[dict]) -> dict[str, bytes]:
    """The workspace files the gate opens (gate.wanted_files), by their path under /work."""
    files = {}
    for path in gate.wanted_files(events, jobs):
        try:
            data = await media.read_bytes(ws, path, gate.verify.evidence.ARTIFACT_MAX_BYTES)
        except ValueError:
            continue  # not base64: the workspace answered with something else; the gate says so
        if data:
            files[path] = data
    return files


async def _gate_problems(
    run_id: str,
    track: TrackRow,
    events: list[dict],
    jobs: list[dict],
    results: bytes,
    report: str,
    files: dict[str, bytes],
) -> list[str]:
    """The evidence gate on what the workspace sent back, against the track's slice of the plan,
    the reading list and the record of the sections the API served this track."""
    with Session(get_engine()) as s:
        project_id = s.get(RunRow, run_id).project_id
        papers = reading.papers(s, project_id)
        sources = tracks.listed_sources(reading.reading_list(s, project_id), papers)
        served = reading.served(s, run_id, papers, track_id=track.id)
    return await asyncio.to_thread(
        gate.check_run,
        plan=track.plan,
        sources=sources,
        served=served,
        events=events,
        jobs=jobs,
        results=results,
        report=report,
        files=files,
    )


async def _read_claims(ws: Workspace, run_id: str, track: TrackRow, recorded: list[dict]):
    """A track's claims read back and checked, and the files its jobs read that still hold the
    bytes they read (gate.job_inputs), kept for the run's bundle. Raises ValueError when
    results.json cannot be read as results."""
    raw = await workspaces.read_all(ws, "/work/results.json")
    report = (await workspaces.read_all(ws, "/work/report.md")).decode(errors="replace")
    jobs_raw = await workspaces.read_all(ws, "/work/jobs.jsonl")
    jobs = runlog.parse(runlog.split_complete_lines(jobs_raw)[0])
    results = json.loads(raw)
    findings = runlog.findings_from(results, report, jobs, recorded)
    files = await _read_files(ws, recorded, jobs)
    problems = await _gate_problems(run_id, track, recorded, jobs, raw, report, files)
    stated = results.get("hypotheses", [])
    mine = {h["id"] for h in track.plan["hypotheses"]}
    verdicts = gate.verdicts(track.plan, recorded, stated)
    for v in verdicts:
        if v["hypothesis_id"] not in mine:
            _warn(
                run_id,
                track.id,
                f"{track.id} stated a verdict for {v['hypothesis_id']}, not its own",
            )
    findings.hypotheses = [
        HypothesisVerdict.model_validate({**v, "id": v["hypothesis_id"]})
        for v in verdicts
        if v["hypothesis_id"] in mine
    ]
    findings.gate = Gate(
        passed=not problems, checks=list(gate.verify.WORKSPACE_CHECKS), problems=problems
    )
    _keep_owned(run_id, track, findings, recorded)
    for job in findings.provenance.jobs:
        job.track = track.id
    return findings, jobs, gate.job_inputs(jobs, files)


def _keep_owned(run_id: str, track: TrackRow, findings, recorded: list[dict]) -> None:
    """Drops the experiments and metrics of an id another track owns, with a note."""
    owned = tracks.owned_experiments(track, recorded)
    foreign = [x for x in findings.experiments if x.id not in owned]
    from_foreign = {id(m) for x in foreign for m in x.metrics}  # metrics that carry no id
    gone = {x.id for x in foreign}
    kept = []
    for m in findings.provenance.metrics:
        exp = m.id.split(":")[0] if m.id and ":" in m.id else None
        if id(m) in from_foreign or (exp is not None and exp not in owned):
            gone.add(exp or "a metric")
        else:
            kept.append(m)
    for exp in sorted(gone):
        _warn(run_id, track.id, f"{track.id} reported {exp}, not its own; left out")
    findings.experiments = [x for x in findings.experiments if x.id in owned]
    findings.provenance.metrics = kept


async def _read_back(ws: Workspace, run_id: str, track: TrackRow):
    """The track's findings, its jobs and the job inputs to keep, or the failure to show when
    they cannot be had."""
    try:
        findings, jobs, inputs = await _read_claims(ws, run_id, track, _recorded(run_id, track.id))
        return findings, jobs, inputs, None
    except (ValueError, KeyError) as e:
        message = f"invalid results.json: {str(e)[:200]}"
        failure = {"stage": "run", "service": "harness", "message": message}
    # Everything read back from a workspace is untrusted, and a track that does not settle holds
    # its slice of the VM for good, so no failure here may escape. That includes a container that
    # is stopped or gone (WorkspaceError): the track's outcome records it.
    except Exception as e:  # noqa: BLE001
        message = f"the track's record could not be checked: {type(e).__name__}: {str(e)[:200]}"
        failure = {"stage": "run", "service": "api", "message": message}
    return None, [], {}, failure


def _warn(run_id: str, track_id: str, message: str) -> None:
    with Session(get_engine()) as s:
        _note(s, run_id, track_id, message)
        s.commit()


async def _videos(ws: Workspace, run_id: str, findings, jobs: list[dict], track: TrackRow) -> None:
    """Copies the videos of the experiments the track owns: those planned in its slice and the
    unplanned one it proposed. A video of another experiment would overwrite that track's own."""
    try:
        videos = await media.collect(ws, jobs)
    except Exception as e:  # noqa: BLE001 - a video that cannot be copied never fails a track
        log.warning("videos not copied", run_id=run_id, error=repr(e))
        return
    owned = tracks.owned_experiments(track, _recorded(run_id, track.id))
    for v in videos:
        if v.experiment_id not in owned:
            _warn(run_id, track.id, f"{track.id} left a video in {v.experiment_id}, not its own")
    videos = [v for v in videos if v.experiment_id in owned]
    with Session(get_engine()) as s:
        findings.media = media.store(s, s.get(RunRow, run_id).project_id, run_id, videos)
        s.commit()


async def _free(ws: Workspace) -> None:
    try:
        await workspaces.remove(ws)
    except Exception:  # noqa: BLE001 - the VM's deletion removes it anyway
        log.warning("removing a workspace failed", track=ws.track, exc_info=True)


async def _read_jobs(ws: Workspace) -> list[dict]:
    """The track's jobs.jsonl, for a track whose results could not be read: the collector still
    copies the outputs of the experiments it finished from the GPU box."""
    try:
        raw = await workspaces.read_all(ws, "/work/jobs.jsonl")
    except Exception:  # noqa: BLE001 - the track settles without them
        log.warning("reading a track's jobs failed", track=ws.track, exc_info=True)
        return []
    return runlog.parse(runlog.split_complete_lines(raw)[0])


def _stop_failure(track: TrackRow, why: str | None) -> dict:
    """What a stopped track records: the lead's reason when the lead stopped it, else the run's."""
    message = why or "stopped when the run ended"
    return track.failure or {"stage": "run", "service": "harness", "message": message}


async def settle_track(
    run_id: str,
    track_id: str,
    *,
    stopped: bool = False,
    read: bool = True,
    why: str | None = None,
    tell: bool = True,
) -> list[int]:
    """Ends a track and removes its container, which frees its slice of the VM. `stopped` ends
    the agent first, and the outcome is "stopped" with the lead's reason or `why`, the run's. The
    lead's own stop passes read=False and reads no findings back, but still stores the jobs. Every
    other track is read back and gated on its slice of the plan, a stopped one included: a run
    that hits a cap settles with what its tracks have. Returns the lead turn its event opened.

    The track's end, findings and jobs commit together (_end), and the container is removed only
    after that commit, so a settle that crashed is repeated from the container's files."""
    track = next(t for t in _tracks(run_id) if t.id == track_id)
    ws = _workspace(run_id, track)
    if stopped:
        try:
            await workspaces.stop_agent(ws)
        except Exception:  # noqa: BLE001 - the container is removed next either way
            log.warning("stopping an agent failed", track=track_id, exc_info=True)
        if read:
            await _drain(ws, run_id, track_id)
    findings, jobs, inputs, unreadable = None, [], {}, None
    if read:
        findings, jobs, inputs, unreadable = await _read_back(ws, run_id, track)
    if findings is not None:
        await _videos(ws, run_id, findings, jobs, track)
    else:
        jobs = await _read_jobs(ws)
    dumped = findings.model_dump(mode="json") if findings else None
    if stopped:
        outcome, failure = "stopped", _stop_failure(track, why)
    else:
        finished, failure = runlog.outcome(findings, None, unreadable)
        outcome = "done" if finished else "failed"
    turns = _end(run_id, track_id, outcome, failure, dumped, jobs=jobs, files=inputs, tell=tell)
    await _free(ws)
    return turns


async def _drain(ws: Workspace, run_id: str, track_id: str) -> None:
    """Stores what the agent wrote since the last poll, before its track is read back: a metric
    written in the stop's grace period would otherwise be missing from the gate's record."""
    try:
        await _ingest(ws, run_id, track_id, "agent.jsonl", "agent")
        await _ingest(ws, run_id, track_id, "events.jsonl", "run")
    except Exception:  # noqa: BLE001 - the track is read back with what was stored
        log.warning("reading a track's last lines failed", track=track_id, exc_info=True)


def gated(track: TrackRow) -> Findings | None:
    """The track's findings when its evidence gate passed: the only ones whose verdicts count."""
    findings = Findings.model_validate(track.findings) if track.findings else None
    return findings if findings and findings.gate and findings.gate.passed else None


def _why_unanswered(track: TrackRow | None) -> str:
    """Why a hypothesis has no verdict: its track and what became of it. The failure's own text
    stays in the track's failure. It can hold numbers, hosts and quoted agent text, and this
    sentence is checked as prose when the run is published."""
    if track is None:
        return "No track answered it."
    if ((track.findings or {}).get("gate") or {}).get("problems"):
        return f"Its track {track.id} did not pass the evidence gate."
    said = {"stopped": "was stopped", "failed": "failed"}.get(track.outcome or "", "ended")
    return f"Its track {track.id} {said}."


def _run_failure(rows: list[TrackRow], stop_reason: str | None) -> dict | None:
    failed = [t for t in rows if t.outcome == "failed"]
    if stop_reason:
        return {"stage": "run", "service": "harness", "message": stop_reason}
    if failed:
        first = failed[0].failure or {"stage": "run", "service": "api", "message": "failed"}
        return {**first, "message": f"{failed[0].id}: {first['message']}"}
    if not any(gated(t) for t in rows):
        return {"stage": "run", "service": "api", "message": "no track passed the evidence gate"}
    return None


def _merge(
    plan: dict,
    rows: list[TrackRow],
    parts: list[tuple[TrackRow, Findings]],
    passed: list[tuple[TrackRow, Findings]],
) -> Findings:
    given = {h.id for _, f in passed for h in f.hypotheses}
    owner = {e: t["id"] for t in plan.get("tracks") or [] for e in t["experiments"]}
    tested_in = {e["hypothesis_id"]: owner.get(e["id"]) for e in plan["experiments"]}
    by_id = {t.id: t for t in rows}
    missing = [
        HypothesisVerdict(
            id=h["id"],
            verdict="inconclusive",
            evidence=_why_unanswered(by_id.get(tested_in.get(h["id"]))),
        )
        for h in plan["hypotheses"]
        if h["id"] not in given
    ]
    several = len(parts) > 1
    # A track's title is free text, which a published run's gate reads as report prose; the
    # bundle's tracks list holds it.
    reports = [f"## {t.id}\n\n{f.report_md}" if several else f.report_md for t, f in parts]
    gates = [(t, f.gate) for t, f in parts]
    return Findings(
        hypotheses=[h for _, f in passed for h in f.hypotheses] + missing,
        experiments=[x for _, f in parts for x in f.experiments],
        report_md="\n\n".join(reports),
        next_directions=[d for _, f in parts for d in f.next_directions],
        provenance=Provenance(
            jobs=[j for _, f in parts for j in (f.provenance.jobs if f.provenance else [])],
            metrics=[m for _, f in parts for m in (f.provenance.metrics if f.provenance else [])],
        ),
        media=[m for _, f in parts for m in f.media],
        gate=Gate(
            passed=all(g is not None and g.passed for _, g in gates),
            checks=next((g.checks for _, g in gates if g is not None), []),
            problems=[f"{t.id}: {p}" for t, g in gates for p in (g.problems if g else [])],
        ),
    )


def combine(
    plan: dict, rows: list[TrackRow], stop_reason: str | None
) -> tuple[Findings | None, dict | None]:
    """The run's findings from its tracks', and its failure: none when no cap stopped it, no track
    failed, and at least one track's evidence gate passed. Only a track whose gate passed gives
    verdicts; a hypothesis no such track answered is inconclusive, with what became of its track.
    A run that fails also shows the reports of tracks whose gate failed, with that gate's
    problems; a done run shows only tracks that passed, so its gate has passed."""
    failure = _run_failure(rows, stop_reason)
    read_back = [(t, Findings.model_validate(t.findings)) for t in rows if t.findings]
    passed = [(t, f) for t, f in read_back if gated(t)]
    shown = read_back if failure else passed
    return (_merge(plan, rows, shown, passed) if shown else None), failure


def _finishing(run_id: str, stop_reason: str | None) -> None:
    with Session(get_engine()) as s:
        run = s.scalars(select(RunRow).where(RunRow.id == run_id).with_for_update()).one()
        if run.finish_reason is None:
            run.finish_reason = stop_reason or "the run is settling"
        s.commit()


async def settle(run_id: str, stop_reason: str | None) -> None:
    """Stops what still runs, without an event per track (the run's report tells the lead), and
    settles the run from its tracks. A running track is read back as a finished one is, so a cap
    or finish_run keeps what it found; a track the lead had already stopped keeps the lead's
    reason and reads nothing.

    The run is marked finishing first, so the lead's tools refuse from then on: a start_agent
    that landed after the pass below read the tracks would leave a wanted track on a finished
    run. The row lock the tools take orders their commit against this one."""
    _finishing(run_id, stop_reason)
    for track in (t for t in _tracks(run_id) if t.status != "ended"):
        if track.status in ("planned", "wanted"):
            _end(run_id, track.id, "stopped", _stop_failure(track, stop_reason), tell=False)
        else:
            await settle_track(
                run_id,
                track.id,
                stopped=True,
                read=track.status in ("starting", "running"),
                why=stop_reason,
                tell=False,
            )
    with Session(get_engine()) as s:
        run = s.get(RunRow, run_id)
        rows = list(
            s.scalars(select(TrackRow).where(TrackRow.run_id == run_id).order_by(TrackRow.id))
        )
        findings, failure = combine(run.plan, rows, stop_reason)
        run.status = "failed" if failure else "done"
        run.failure = failure
        run.findings = findings.model_dump(mode="json") if findings else None
        run.ended_at = _now()
        approvals.expire(s, run_id)
        s.commit()


def fail_run(run_id: str, message: str) -> None:
    """Settles a run as failed, in a session of its own: the one that failed holds nothing."""
    _update(
        RunRow,
        run_id,
        status="failed",
        ended_at=_now(),
        failure={"stage": "run", "service": "api", "message": message},
    )
    with Session(get_engine()) as s:
        approvals.expire(s, run_id)
        s.commit()


def run_jobs(run_id: str) -> list[dict]:
    """Every track's jobs.jsonl records, as stored when the track settled."""
    return [job for t in _tracks(run_id) for job in t.jobs]


async def teardown(run_id: str) -> None:
    """Deletes every VM of the run, one no row recorded included. Never raises: the run is settled
    and reported already."""
    for vm in _vms(run_id):
        if vm.sandbox_id and vm.state != "closed":
            try:
                await workspaces.close_vm(vm.sandbox_id)
                _update(VmRow, (run_id, vm.id), state="closed", closed_at=_now())
            except Exception:  # noqa: BLE001 - the sweep below tries it again
                log.warning("closing a VM failed", vm=vm.id, exc_info=True)
    try:
        await workspaces.sweep(run_id)
    except Exception:  # noqa: BLE001 - Boat's TTL deletes it within the hour
        log.exception("sweeping the run's VMs failed")
