"""Writes a finished run of this node as a bundle folder, from what the node stored: the run's
rows, the files its tracks' jobs read (run_files) and its videos. Each object is built from a
list of fields and never from a row copied whole: the schema leaves some objects open
(tracks[].workspace, decisions[].detail, plan.compute.vms), and a copied row would carry a
sandbox id, an error or a token there.

A file that cannot be a bundle file, and a board post the bundle gate would refuse, is left out;
write() returns what it left out, for the publish page to show."""

import hashlib
import json
import re
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import gate, supervise, tracks
from app.config import get_settings
from app.db import get_engine
from app.models import (
    BoardRow,
    DecisionRow,
    EventRow,
    LlmCallRow,
    MediaRow,
    ProjectRow,
    ReadRow,
    RunFileRow,
    RunRow,
    SessionRow,
    SourceRow,
    TrackRow,
    VmRow,
    aware,
)
from app.net import bundles
from app.schemas import Limits

ORIGIN = "atelier"
SLUG_MAX = 60
EVENT_KEYS = ("name", "experiment_id", "job_id", "status", "value", "gpu_seconds")
NUMBER_KEYS = ("value", "gpu_seconds")
# The lines web/src/bundle/reduce.ts builds a run's experiments and metrics from.
RECORD_TYPES = ("experiment", "heartbeat", "metric")
Scrub = Callable[[str], str]
QUOTE_MAX = 2000
MAX_FILES = 256  # a run record's files (the run lexicon's files.maxLength)
ENTRY_BYTES = 512  # the most one listed file adds to bundle.json
REDACTED = "[redacted]"
MEDIA_NAME = re.compile(r"[^A-Za-z0-9._-]")
RULE_KEYS = ("hypothesis", "experiment", "metric", "compare_to", "better", "seeds", "supported",
             "refuted")  # fmt: skip
FILE_KEYS = ("path", "sha256", "bytes")
SOURCE_KEYS = ("fetched_url", "published_at", "claim", "method", "key_numbers", "sections_found",
               "relevance")  # fmt: skip
DETAIL_KEYS = ("track", "vm", "size", "cpus", "memory_gb", "gpu_shares", "before", "shares",
               "total", "post", "answer", "request", "kind", "approve")  # fmt: skip
BOARD_CHECKS = (
    gate.verify.checks.cited_sources,
    gate.verify.checks.metric_tokens,
    gate.verify.checks.stated_numbers,
)


def bundle_id(run: RunRow) -> str:
    """The run's bundle id: its start date, its question as a slug, and the head of its id. The
    question and the start date never change, so neither does the id, which the publication
    row keys on."""
    slug = re.sub(r"[^a-z0-9]+", "-", run.question.lower()).strip("-")[:SLUG_MAX].strip("-")
    return f"{aware(run.started_at):%Y-%m-%d}-{slug or 'run'}-{run.id[:4]}"


def _iso(t: datetime | None) -> str | None:
    return t.astimezone(UTC).isoformat() if t else None


def _when(row: EventRow) -> datetime:
    """When the line was written: the workspace's own time in it, else the row's. An ingested
    row's time is when the API read a batch of lines, seconds after they were written."""
    stamp = row.payload.get("ts")
    if isinstance(stamp, str):
        try:
            # astimezone overflows near year 1 or 9999, so it sits inside the try.
            return aware(datetime.fromisoformat(stamp)).astimezone(UTC)
        except (ValueError, OverflowError):
            pass
    return aware(row.ts)


def _kept(row: EventRow, owner: dict[str, str], metric_ids: set[str]) -> bool:
    """Whether a line belongs in the bundle. The record's experiments and metrics are what the
    lines rebuild, so an experiment's lines come only from the track that owns it, and a
    metric's only when the bundle holds that metric."""
    p = row.payload
    kind, experiment = p.get("type"), p.get("experiment_id")
    if kind not in RECORD_TYPES or experiment is None:
        return True
    if not isinstance(experiment, str) or row.track is None:
        return False
    if owner.get(experiment) != row.track:
        return False
    return kind != "metric" or f"{experiment}:{p.get('name')}" in metric_ids


def _fits(key: str, value) -> bool:
    if key in NUMBER_KEYS:
        return gate.verify.evidence.finite(value)
    return isinstance(value, str)


def _head(ts: datetime, track: str | None, source: str, kind: str, message: str) -> dict:
    """The keys every line has. seq is numbered once the lines are in order."""
    return {
        "schema_version": 1,
        "seq": 0,
        "ts": _iso(ts),
        "track": track,
        "source": source,
        "type": kind,
        "message": message,
    }


def _line(row: EventRow, ts: datetime, scrub: Scrub) -> dict:
    """One events.jsonl line. Its track and source are the row's: the payload was written inside
    the workspace, and a key of the same name there must not win."""
    p = row.payload
    kind = scrub(str(p.get("type") or "note")) or "note"
    message = scrub(str(p.get("message") or ""))
    if kind == "done" and row.track is not None:
        # The reducer ends a replay at the first done line, and every track writes its own.
        kind, message = "track", f"{row.track}: {message}"
    line = _head(ts, row.track, row.source, kind, message)
    kept = {key: p[key] for key in EVENT_KEYS if _fits(key, p.get(key))}
    # atelier event lets an agent put any text in these fields, a key's line or a token included.
    return line | {k: scrub(v) if isinstance(v, str) else v for k, v in kept.items()}


def timeline(
    rows: list[EventRow],
    *,
    owner: dict[str, str],
    metric_ids: set[str],
    ended_at: datetime,
    scrub: Scrub,
) -> list[dict]:
    """The bundle's events.jsonl lines from the node's three streams (agent, run, web), each
    numbered on its own: the lines kept, in time order, then one done line at the later of the
    run's end and the last line, all numbered from 1. `rows` come in the order they were
    stored, which keeps the lines of one moment in that order."""
    kept = [(_when(r), r) for r in rows if _kept(r, owner, metric_ids)]
    kept.sort(key=lambda pair: pair[0])
    lines = [_line(r, ts, scrub) for ts, r in kept]
    end = max([aware(ended_at), *(ts for ts, _ in kept)])
    lines.append(_head(end, None, "run", "done", "The run ended."))
    for n, line in enumerate(lines, 1):
        line["seq"] = n
    return lines


def experiments_of(lines: list[dict], owner: dict[str, str]) -> list[dict]:
    """The record's experiments, rebuilt from the bundle's own lines by the rules of
    web/src/bundle/reduce.ts, so that a replay ends where the record does. A line with a status
    sets it, a first line without one means running, and only an experiment line's
    gpu_seconds add up (a job's last line carries that job's total)."""
    state: dict[str, dict] = {}
    for e in lines:
        experiment = e.get("experiment_id")
        if experiment is None:
            continue
        if e["type"] == "heartbeat" and "gpu_seconds" in e:
            state.setdefault(experiment, {"status": "running", "gpu_seconds": 0.0})
        elif e["type"] == "experiment":
            was = state.setdefault(experiment, {"status": "running", "gpu_seconds": 0.0})
            was["status"] = e.get("status", was["status"])
            was["gpu_seconds"] += e.get("gpu_seconds", 0)
    return [
        {"id": x, "track_id": owner.get(x), "status": s["status"], "gpu_seconds": s["gpu_seconds"]}
        for x, s in state.items()
    ]


@dataclass
class _Rows:
    run: RunRow
    project: str
    lead_model: str
    tracks: list[TrackRow]
    vm_sizes: dict[str, str]
    events: list[EventRow]
    board: list[BoardRow]
    decisions: list[DecisionRow]
    sources: list[SourceRow]
    read: set[str]
    tokens: tuple[int, int]
    files: list[RunFileRow]
    media: list[MediaRow]
    harness: str


def offered(s: Session) -> list[RunRow]:
    """Runs a bundle can be written of: done, with every VM that got a sandbox closed. Teardown,
    which closes them, is the run workflow's last step, after the collect step that can still
    set a failure. A failed run is never offered: the bundle gate refuses every one."""
    running = select(VmRow.run_id).where(VmRow.sandbox_id.is_not(None), VmRow.state != "closed")
    query = select(RunRow).where(RunRow.status == "done", RunRow.id.not_in(running))
    return list(s.scalars(query.order_by(RunRow.started_at)))


def find(s: Session, wanted: str) -> RunRow | None:
    return next((r for r in offered(s) if bundle_id(r) == wanted), None)


def _of_run(s: Session, model, run_id: str, order) -> list:
    return list(s.scalars(select(model).where(model.run_id == run_id).order_by(order)))


def _tokens(s: Session, run_id: str) -> tuple[int, int]:
    """The model tokens the run's agents spent through the gateway, cached ones included."""
    spent = s.execute(
        select(
            func.coalesce(func.sum(LlmCallRow.input_tokens + LlmCallRow.cache_read_tokens
                                   + LlmCallRow.cache_write_tokens), 0),
            func.coalesce(func.sum(LlmCallRow.output_tokens), 0),
        ).where(LlmCallRow.run_id == run_id)
    ).one()  # fmt: skip
    return int(spent[0]), int(spent[1])


def _gather(s: Session, run_id: str) -> _Rows:
    """The run's rows. Of the reads table only the source ids of the run's own rows are asked."""
    run = s.get(RunRow, run_id)
    approved = s.scalar(
        select(EventRow.payload).where(
            EventRow.run_id == run_id, EventRow.source == "run", EventRow.seq == 0
        )
    )
    sources = select(SourceRow).where(SourceRow.project_id == run.project_id)
    return _Rows(
        run=run,
        project=s.get(ProjectRow, run.project_id).name,
        lead_model=s.get(SessionRow, run.session_id).model,
        tracks=_of_run(s, TrackRow, run_id, TrackRow.id),
        vm_sizes={v.id: v.size for v in _of_run(s, VmRow, run_id, VmRow.id)},
        events=_of_run(s, EventRow, run_id, EventRow.id),
        board=_of_run(s, BoardRow, run_id, BoardRow.id),
        decisions=_of_run(s, DecisionRow, run_id, DecisionRow.id),
        sources=list(s.scalars(sources.order_by(SourceRow.added_at))),
        read=set(s.scalars(select(ReadRow.source_id).where(ReadRow.run_id == run_id))),
        tokens=_tokens(s, run_id),
        files=_of_run(s, RunFileRow, run_id, RunFileRow.path),
        media=_of_run(s, MediaRow, run_id, MediaRow.id),
        harness=(approved or {}).get("harness_version") or "unrecorded",
    )


def _secrets(rows: _Rows) -> list[str]:
    """What no bundle may hold, taken literally: the run's track tokens, 48 hex characters no key
    pattern sees, and the GPU box's key, whole and line by line, since an agent can print one
    line of it. Longest first, so the whole key goes before a line of it."""
    key = get_settings().gpu_ssh_private_key.get_secret_value().strip()
    lines = {ln for ln in key.splitlines() if len(ln) >= 16 and not ln.startswith("-----")}
    found = {t.token for t in rows.tracks} | lines | ({key} if key else set())
    return sorted(found, key=len, reverse=True)


def _scrubber(secrets: list[str]) -> Scrub:
    def scrub(text: str) -> str:
        for secret in secrets:
            text = text.replace(secret, REDACTED)
        return bundles.validate.REDACT.sub(REDACTED, text)

    return scrub


def _owner(rows: _Rows) -> dict[str, str]:
    """Each experiment the bundle carries, with its track: those owned by the tracks whose
    findings the run's findings include. In a done run those are the tracks whose gate passed
    (supervise.combine)."""
    owner: dict[str, str] = {}
    for t in rows.tracks:
        if supervise.gated(t) is None:
            continue
        recorded = [
            e.payload
            for e in rows.events
            if e.source == "run" and e.track == t.id and e.payload.get("type") != "track"
        ]
        owner |= dict.fromkeys(tracks.owned_experiments(t, recorded), t.id)
    return owner


def _metrics(findings: dict, owner: dict[str, str]) -> list[dict]:
    """The run's recorded metrics of the carried experiments, without the artifact the
    workspace's gate read: the bundle has no place for it."""
    found = (findings.get("provenance") or {}).get("metrics") or []
    return [
        {"id": m["id"], "experiment_id": m["id"].split(":")[0], "name": m["name"],
         "value": m["value"], "baseline": m.get("baseline"), "job_id": m.get("job_id")}
        for m in found
        if m.get("id") and m["id"].split(":")[0] in owner
    ]  # fmt: skip


def _jobs(findings: dict, owner: dict[str, str], scrub: Scrub) -> list[dict]:
    """The validated jobs in the run's findings: those of the carried experiments, and the web
    calls of the tracks the findings include. A job's log is a workspace file, so log_tail is
    empty."""
    found = (findings.get("provenance") or {}).get("jobs") or []
    return [_job(j, scrub) for j in found if j["experiment_id"] in owner or j["kind"] == "web"]


def _job(j: dict, scrub: Scrub) -> dict:
    files = {
        k: [{f: item.get(f) for f in FILE_KEYS} for item in j[k]] for k in ("inputs", "outputs")
    }
    return {
        "id": j["job_id"], "experiment_id": j["experiment_id"], "track_id": j.get("track"),
        "kind": j["kind"], "command": scrub(j["command"]), **files, "exit_code": j["exit_code"],
        "gpu_seconds": j["gpu_seconds"], "started_at": j["started_at"],
        "ended_at": j["ended_at"], "log_tail": [],
    }  # fmt: skip


def _verdicts(findings: dict, plan: dict, metrics: list[dict], scrub: Scrub) -> list[dict]:
    """The run's verdicts. In a test run, a hypothesis no track answered gets the calculator's
    own verdict for the seeds the bundle holds, computed, with why it has no answer as the note:
    the bundle gate wants every test-run verdict to be the computed one."""
    rules = {r["hypothesis"]: r for r in plan.get("pass_rules") or []}
    by_id = {m["id"]: m for m in metrics}
    out = []
    for h in findings.get("hypotheses") or []:
        verdict = {
            "hypothesis_id": h["id"], "verdict": h["verdict"], "computed": bool(h.get("computed")),
            "evidence": scrub(h["evidence"]),
            "agent_note": scrub(h["agent_note"]) if h.get("agent_note") else None,
        }  # fmt: skip
        rule = rules.get(h["id"]) if plan.get("kind") == "test" else None
        if rule is not None and not verdict["computed"]:
            calc = gate.verify.verdicts.compute(rule, by_id)
            verdict |= {
                "verdict": calc["verdict"],
                "computed": True,
                "evidence": calc["evidence"],
                "agent_note": verdict["evidence"],
            }
        out.append(verdict)
    return out


def _source(row: SourceRow) -> dict:
    info = row.info
    depth = info.get("read_depth")
    return {
        "id": row.id, "url": row.url, "title": str(info.get("title") or ""),
        "quote": str(info.get("quote") or "")[:QUOTE_MAX],
        "quote_verified": bool(info.get("quote_verified")), "chars": int(info.get("chars") or 0),
        "sha256": row.text_sha256,
        "read_depth": depth if depth in ("full", "abstract") else "abstract",
        **{k: info.get(k) for k in SOURCE_KEYS},
    }  # fmt: skip


def _cited(bundle: dict) -> set[str]:
    """The source ids the bundle's own prose cites: the report, the plan's intent and
    hypotheses, the board posts it holds, and the verdicts' evidence and notes. A cited id
    missing from sources fails the bundle gate's cited-sources check, whether or not the run
    has a read of it on record."""
    plan, verdicts = bundle["plan"], bundle["verdicts"]
    texts = [bundle["report_md"], plan["intent"], *(h["text"] for h in plan["hypotheses"])]
    texts += [p["text"] for p in bundle["board"]]
    texts += [v["evidence"] for v in verdicts] + [v["agent_note"] or "" for v in verdicts]
    return {s for text in texts for s in gate.verify.numbers.sources(text)}


def _sources(rows: _Rows, bundle: dict) -> list[dict]:
    """The reading list, as far as the bundle cites it or the run was served it (the source ids
    of its own reads rows; no text comes from that table)."""
    return [_source(r) for r in rows.sources if r.id in _cited(bundle) | rows.read]


def _plan(plan: dict) -> dict:
    """The frozen plan. Its VMs move under compute with the approved GPU shares, the track briefs
    stay out, and the pass rules keep the fields the rules' hash was taken over."""
    experiment_keys = ("id", "hypothesis_id", "title", "measures", "est_gpu_minutes")
    return {
        "version": plan.get("version", 1), "approved_at": plan.get("approved_at"),
        "rules_sha256": plan.get("rules_sha256"), "intent": plan["intent"],
        "hypotheses": [{"id": h["id"], "text": h["text"]} for h in plan["hypotheses"]],
        "experiments": [{k: e[k] for k in experiment_keys if e.get(k) is not None}
                        for e in plan["experiments"]],
        "pass_rules": [{k: r[k] for k in RULE_KEYS} for r in plan.get("pass_rules") or []],
        "compute": {
            "vms": [{k: v[k] for k in ("id", "size", "reason")} for v in plan.get("vms") or []],
            "gpu_shares": sum(t["gpu_shares"] for t in plan.get("tracks") or []),
        },
        "limits": Limits.model_validate(plan["limits"]).model_dump(),
    }  # fmt: skip


def _track(t: TrackRow, sizes: dict[str, str]) -> dict:
    workspace = {"vm": t.vm, "size": sizes.get(t.vm), "cpus": t.cpus, "memory_gb": t.memory_gb,
                 "gpu_shares": t.gpu_shares}  # fmt: skip
    return {"id": t.id, "title": t.title, "status": t.outcome or t.status,
            "agent": {"harness": t.harness, "model": t.model}, "workspace": workspace}  # fmt: skip


def _post(p: BoardRow, scrub: Scrub) -> dict:
    """A board post under the id its tracks and its lead saw and cited, B<row id>."""
    return {"id": f"B{p.id}", "ts": _iso(aware(p.at)), "track_id": p.track, "kind": p.kind,
            "text": scrub(p.text), "to": p.to}  # fmt: skip


def _decision(d: DecisionRow, scrub: Scrub) -> dict:
    detail = {k: d.detail[k] for k in DETAIL_KEYS if k in d.detail}
    return {"ts": _iso(aware(d.at)), "tool": d.tool, "reason": scrub(d.reason), "detail": detail}


def _failure(failure: dict | None, scrub: Scrub) -> dict | None:
    if not failure:
        return None
    return {"stage": failure["stage"], "service": failure["service"],
            "message": scrub(failure["message"])}  # fmt: skip


def _usage(rows: _Rows, experiments: list[dict], started: datetime | None) -> dict:
    ended = aware(rows.run.ended_at)
    return {
        "gpu_seconds": sum(x["gpu_seconds"] for x in experiments),
        "web_calls": rows.run.web_calls,
        "tokens_in": rows.tokens[0],
        "tokens_out": rows.tokens[1],
        "wall_seconds": (ended - started).total_seconds() if started and ended else None,
    }


def _record(
    rows: _Rows, owner: dict[str, str], lines: list[dict], metrics: list[dict], scrub: Scrub
) -> dict:
    """The bundle's fields between its id and its licence. Sources are filled in last, from the
    others (_sources)."""
    run, findings = rows.run, rows.run.findings or {}
    started = min((aware(t.started_at) for t in rows.tracks if t.started_at), default=None)
    experiments = experiments_of(lines, owner)
    record = {
        "kind": run.plan.get("kind", "explore"),
        "project": {"name": rows.project},
        "question": run.question,
        "status": run.status,
        "created_at": _iso(aware(run.started_at)),
        "started_at": _iso(started),
        "ended_at": _iso(aware(run.ended_at)),
        "failure": _failure(run.failure, scrub),
        "models": {
            "lead": rows.lead_model,
            "agents": list(dict.fromkeys(t.model for t in rows.tracks if t.model)),
        },
        "harness_version": rows.harness,
        "sources": [],
        "plan": _plan(run.plan),
        "tracks": [_track(t, rows.vm_sizes) for t in rows.tracks],
        "experiments": experiments,
        "jobs": _jobs(findings, owner, scrub),
        "metrics": metrics,
        "verdicts": _verdicts(findings, run.plan, metrics, scrub),
        "report_md": scrub(findings.get("report_md") or ""),
        "next_directions": [scrub(d) for d in findings.get("next_directions") or []],
        "board": [_post(p, scrub) for p in rows.board],
        "decisions": [_decision(d, scrub) for d in rows.decisions],
        "samples": [],
        "usage": _usage(rows, experiments, started),
    }
    record["sources"] = _sources(rows, record)
    return record


def _code_problem(path: str, data: bytes, secrets: list[str]) -> str | None:
    if bundles.mime_type(path) is None:
        return "a bundle cannot hold a file at this path"
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return "it is not UTF-8 text"
    if any(secret in text for secret in secrets) or bundles.validate.SECRETS.search(text):
        return "it holds a key or a track's token"
    return None


def _room_problem(kept: dict[str, bytes], data: bytes) -> str | None:
    if sum(map(len, kept.values())) + len(data) > bundles.validate.CODE_MAX:
        return "it would take code/ past 5 MiB"
    if len(kept) + 3 > MAX_FILES:  # with bundle.json and events.jsonl
        return "it would take the run record past its 256 files"
    return None


def _code(rows: _Rows, owner: dict[str, str], secrets: list[str]) -> tuple[dict, list[str]]:
    """code/<experiment>/<path> for each kept input of a carried experiment's own track. A file
    is left out, never rewritten: a changed file no longer matches its job's hash, and the gate
    would then find nothing behind a setting the report states from it."""
    kept: dict[str, bytes] = {}
    left_out: list[str] = []
    for f in rows.files:
        experiment = f.path.removeprefix("exp/").split("/")[0]
        if owner.get(experiment) != f.track:
            continue
        path = "code/" + f.path.removeprefix("exp/")
        why = _code_problem(path, f.content, secrets) or _room_problem(kept, f.content)
        if why:
            left_out.append(f"{path}: {why}")
        else:
            kept[path] = f.content
    return kept, left_out


def _video_problem(path: str, size: int, taken: dict, room: int, count: int) -> str | None:
    if bundles.mime_type(path) is None or path in taken:
        return "a bundle cannot hold a video of this name"
    if size + ENTRY_BYTES > room:
        return "it would take the bundle past 20 MiB"
    if count + 1 > MAX_FILES:
        return "it would take the run record past its 256 files"
    return None


def _videos(
    rows: _Rows, owner: dict[str, str], room: int, count: int, job_ids: set[str]
) -> tuple[list[dict], dict[str, bytes], list[str]]:
    """The run's stored videos of carried experiments, renamed to the media path pattern, while
    they fit the bundle's 20 MiB (`room` bytes are left) and the record's files (`count` are
    taken)."""
    listed: list[dict] = []
    data: dict[str, bytes] = {}
    left_out: list[str] = []
    for m in rows.media:
        if m.experiment_id not in owner:
            continue
        name = MEDIA_NAME.sub("-", m.name)
        path = f"media/{m.experiment_id}-{name}"
        why = _video_problem(path, len(m.content), data, room, count)
        if why:
            left_out.append(f"{path}: {why}")
            continue
        data[path] = m.content
        room, count = room - len(m.content) - ENTRY_BYTES, count + 1
        listed.append({"experiment_id": m.experiment_id, "name": name, "path": path,
                       "sha256": m.sha256, "bytes": len(m.content),
                       "job_id": m.job_id if m.job_id in job_ids else None})  # fmt: skip
    return listed, data, left_out


def _json(bundle: dict) -> str:
    return json.dumps(bundle, indent=1) + "\n"


def _without_post(problem: str, post_id: str) -> str:
    """A post's problem without the post's name, which stated-numbers puts first: "board post
    B4: " or, in a post of several paragraphs, "board post B4, paragraph 2: "."""
    rest = problem.removeprefix(f"board post {post_id}")
    if rest == problem:
        return problem
    return rest.removeprefix(": ").removeprefix(", ")


def _refused_posts(folder: Path, board: list[dict]) -> dict[str, str]:
    """The board posts the bundle gate refuses on their own, with the first reason. A post is
    coordination text the workspace gate never read, and the bundle gate would refuse the whole
    run for one number in one post."""
    ev, _ = gate.verify.evidence.from_bundle(folder)
    refused: dict[str, str] = {}
    for post in board if ev is not None else []:
        ev.texts = [(f"board post {post['id']}", post["text"])]
        problems = [p for check in BOARD_CHECKS for p in check(ev)]
        if problems:
            refused[post["id"]] = _without_post(problems[0], post["id"])
    return refused


def _leaked_file(folder: Path, secrets: list[str]) -> str | None:
    """The first file under folder whose bytes hold a secret. Job paths, metric names and video
    names are copied unscrubbed, and a track token matches no key pattern."""
    needles = [s.encode() for s in secrets]
    for path in sorted(folder.rglob("*")):
        if path.is_file():
            data = path.read_bytes()
            if any(n in data for n in needles):
                return str(path.relative_to(folder))
    return None


def _swap(tmp: Path, run_dir: Path) -> None:
    """Puts tmp in run_dir's place. If another write of the run put its folder there between the
    removal and the rename, that write won: ours is dropped, and the folder holds one whole
    bundle, never a mix. The rename is atomic, the removal before it is not."""
    if run_dir.exists():
        shutil.rmtree(run_dir)
    try:
        tmp.rename(run_dir)
    except OSError:
        if not run_dir.is_dir():
            raise
        shutil.rmtree(tmp)


def _lay_out(
    run_dir: Path,
    rows: _Rows,
    bundle: dict,
    events: str,
    files: dict[str, bytes],
    secrets: list[str],
) -> list[str]:
    """Writes the folder beside run_dir, drops the board posts the gate refuses there, refuses
    the write if a secret is in any file, then puts it in run_dir's place. Returns the posts
    left out."""
    run_dir.parent.mkdir(parents=True, exist_ok=True)
    # A folder of its own for each call, so two writes of one run never share one.
    tmp = Path(tempfile.mkdtemp(dir=run_dir.parent, prefix=f".{run_dir.name}-"))
    try:
        refused = _fill(tmp, rows, bundle, events, files)
        leaked = _leaked_file(tmp, secrets)
        if leaked is not None:
            raise ValueError(f"{leaked} holds a track token or a key; the bundle was not written")
        _swap(tmp, run_dir)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return [f"board post {post}: {why}" for post, why in refused.items()]


def _fill(
    tmp: Path, rows: _Rows, bundle: dict, events: str, files: dict[str, bytes]
) -> dict[str, str]:
    """Writes the bundle into tmp and returns the board posts it left out."""
    (tmp / "events.jsonl").write_text(events)
    for path, data in files.items():
        (tmp / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp / path).write_bytes(data)
    # Sources still hold every post's citations here, so a post is never refused for citing a
    # source on the reading list.
    (tmp / "bundle.json").write_text(_json(bundle))
    refused = _refused_posts(tmp, bundle["board"])
    if refused:
        bundle["board"] = [p for p in bundle["board"] if p["id"] not in refused]
        bundle["sources"] = _sources(rows, bundle)  # without what only a dropped post cited
        (tmp / "bundle.json").write_text(_json(bundle))
    return refused


def write(
    run_id: str,
    run_dir: Path,
    *,
    license: str | None = None,
    node: str | None = None,
    origin: str = ORIGIN,
) -> list[str]:
    """Writes the run's bundle into run_dir, whose name is the bundle's id, replacing a folder
    already there. Returns what it left out: files that cannot be bundle files, and board posts
    the bundle gate refuses on their own. The licence and the node are null on a first write;
    a rebuild carries the folder's."""
    with Session(get_engine(), expire_on_commit=False) as s:
        rows = _gather(s, run_id)
    secrets = _secrets(rows)
    scrub = _scrubber(secrets)
    owner = _owner(rows)
    metrics = _metrics(rows.run.findings or {}, owner)
    lines = timeline(
        rows.events, owner=owner, metric_ids={m["id"] for m in metrics},
        ended_at=aware(rows.run.ended_at), scrub=scrub,
    )  # fmt: skip
    bundle = {
        "schema_version": 1, "id": run_dir.name, "origin": origin,
        **_record(rows, owner, lines, metrics, scrub),
        "license": license, "node": node, "fork_of": None, "reproduces": None, "reproduction": None,
    }  # fmt: skip
    code, left_out = _code(rows, owner, secrets)
    bundle["code"] = [
        {"path": p, "sha256": hashlib.sha256(d).hexdigest(), "bytes": len(d)}
        for p, d in code.items()
    ]
    events = "".join(json.dumps(line) + "\n" for line in lines)
    room = (
        bundles.validate.MAX_BYTES - len(_json(bundle)) - len(events) - sum(map(len, code.values()))
    )
    job_ids = {j["id"] for j in bundle["jobs"]}
    bundle["media"], videos, more = _videos(rows, owner, room, 2 + len(code), job_ids)
    return left_out + more + _lay_out(run_dir, rows, bundle, events, code | videos, secrets)
