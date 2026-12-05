"""Durable workflows (DBOS). Workflow bodies hold no I/O; every call to the outside is a step,
and every step is safe to re-run after a restart."""

import asyncio
import base64
import hashlib
import io
import json
import tarfile
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

from dbos import DBOS
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import artifacts, media, runlog
from app.clients import boat, keenable
from app.config import get_settings
from app.db import get_engine
from app.llm import PlanDraft, make_plan, score_relevance, write_queries
from app.models import EventRow, ProjectRow, RunRow
from app.schemas import Limits, Plan, Source
from app.sources import fulltext_urls, quote_in, read_depth

MAX_SOURCES = 8
MIN_SOURCES = 3
MIN_RELEVANCE = 4
PER_HOST = 2

EXTRACT_PROMPT = (
    "From the paper's body, not its abstract: its main claim, its method, its key numbers "
    "from the results, and one sentence quoted verbatim from the results or method section."
)
EXTRACT_SCHEMA = {
    "type": "object",
    "properties": {k: {"type": "string"} for k in ("claim", "method", "key_numbers", "quote")},
    "required": ["claim", "method", "key_numbers", "quote"],
}


# A run may use 20% more GPU time than its plan estimates, plus one minute. The estimate is the
# planner's guess, and the minute is a floor: scoring alone runs on the GPU.
GPU_HEADROOM = 1.2
GPU_SLACK_SECONDS = 60


def to_plan(draft: PlanDraft) -> Plan:
    seconds = 60 * sum(e.est_gpu_minutes for e in draft.experiments)
    return Plan(
        intent=draft.intent,
        hypotheses=draft.hypotheses,
        experiments=draft.experiments,
        limits=Limits(gpu_budget_seconds=round(GPU_HEADROOM * seconds) + GPU_SLACK_SECONDS),
    )


def _update(project_id: str, **fields) -> None:
    with Session(get_engine()) as s:
        row = s.get(ProjectRow, project_id)
        for k, v in fields.items():
            setattr(row, k, v)
        s.commit()


def _pick_urls(hits: list[dict]) -> list[dict]:
    """Rank order, unique URLs, at most PER_HOST per host (the spike got 3 pages of one repo)."""
    seen, per_host, out = set(), {}, []
    for h in hits:
        url, host = h["url"], urlparse(h["url"]).netloc
        if url in seen or per_host.get(host, 0) >= PER_HOST:
            continue
        seen.add(url)
        per_host[host] = per_host.get(host, 0) + 1
        out.append(h)
    return out[: MAX_SOURCES + 4]  # spares, for pages that fail to fetch


async def _read(hit: dict) -> tuple[dict, str] | None:
    """Fetch the full text, trying each candidate URL until one reads as a full paper."""
    best: tuple[dict, str, str] | None = None
    for url in fulltext_urls(hit["url"]):
        try:
            r = await keenable.fetch(url, EXTRACT_PROMPT, EXTRACT_SCHEMA)
        except Exception:  # noqa: BLE001 - a failed candidate falls through to the next
            continue
        text = r.get("content") if isinstance(r.get("content"), str) else ""
        if r.get("error") or not text:
            continue
        if best is None or len(text) > len(best[1]):
            best = (r, text, url)
        if read_depth(text)[1] == "full":
            break
    if best is None:
        return None
    r, text, url = best
    extracted = r.get("structured") if isinstance(r.get("structured"), dict) else {}
    sections, depth = read_depth(text)
    quote = str(extracted.get("quote", ""))
    source = {
        "url": hit["url"],
        "title": r.get("title") or hit.get("title") or hit["url"],
        "published_at": hit.get("published_at"),
        "claim": str(extracted.get("claim", "")),
        "method": str(extracted.get("method", "")),
        "key_numbers": str(extracted.get("key_numbers", "")),
        "quote": quote,
        "fetched_url": url,
        "chars": len(text),
        "sha256": hashlib.sha256(text.encode()).hexdigest(),
        "sections_found": sections,
        "read_depth": depth,
        "quote_verified": quote_in(quote, text),
    }
    return source, text


@DBOS.step()
async def map_step(project_id: str, question: str) -> list[dict]:
    queries = await write_queries(question)
    results = await asyncio.gather(*(keenable.search(q, 8) for q in queries))
    hits = _pick_urls([h for rs in results for h in rs])
    read = [x for x in await asyncio.gather(*(_read(h) for h in hits)) if x][:MAX_SOURCES]
    if len(read) < MIN_SOURCES:
        raise RuntimeError(f"only {len(read)} sources could be read; at least {MIN_SOURCES} needed")
    drafts = [Source(id=f"S{i}", **src) for i, (src, _) in enumerate(read, start=1)]
    scores = await score_relevance(question, drafts)
    ranked = sorted(zip(scores, read, strict=True), key=lambda x: -x[0])
    kept = [x for x in ranked if x[0] >= MIN_RELEVANCE] or ranked[:MIN_SOURCES]
    if len(kept) < MIN_SOURCES:
        kept = ranked[:MIN_SOURCES]
    sources, papers = [], {}
    for i, (score, (src, text)) in enumerate(kept, start=1):
        sid = f"S{i}"
        sources.append(Source(id=sid, relevance=score, **src).model_dump(mode="json"))
        papers[sid] = text
    _update(project_id, sources=sources, papers=papers, status="planning")
    return sources


@DBOS.step()
async def plan_step(project_id: str, question: str, sources: list[dict]) -> dict:
    draft = await make_plan(question, [Source.model_validate(s) for s in sources])
    plan = to_plan(draft).model_dump(mode="json")
    _update(project_id, plan=plan, status="planned")
    return plan


@DBOS.step()
async def fail_step(project_id: str, stage: str, service: str, message: str) -> None:
    _update(
        project_id,
        status="failed",
        failure={"stage": stage, "service": service, "message": message},
    )


@DBOS.workflow()
async def prepare_project(project_id: str, question: str) -> None:
    try:
        sources = await map_step(project_id, question)
    except Exception as e:  # noqa: BLE001 - every failure is shown on the page
        await fail_step(project_id, "map", type(e).__name__, str(e)[:300])
        return
    try:
        await plan_step(project_id, question, sources)
    except Exception as e:  # noqa: BLE001
        await fail_step(project_id, "plan", type(e).__name__, str(e)[:300])


# The run. The API owns the clock: the wall-clock cap and the no-progress kill are decided here,
# outside the VM, so the agent cannot talk past them.

HARNESS = Path(__file__).resolve().parents[2] / "harness"
POLL_WINDOW_S = 30
NO_PROGRESS_S = 8 * 60


def _run(s: Session, run_id: str) -> RunRow:
    return s.get(RunRow, run_id)


def _bundle(project: ProjectRow, gpu_key: str) -> bytes:
    """One gzip tar: the harness under harness/, the run's files under work/."""
    files: dict[str, bytes] = {}
    for name in ("ph", "run.sh", "bootstrap.sh", "guard", "settings.json"):
        files[f"harness/{name}"] = (HARNESS / name).read_bytes()
    brief = (HARNESS / "BRIEF.md").read_text().replace("{question}", project.question)
    files["work/BRIEF.md"] = brief.encode()
    files["work/plan.json"] = json.dumps(project.plan, indent=1).encode()
    files["work/sources.json"] = json.dumps(project.sources, indent=1).encode()
    for sid, text in (project.papers or {}).items():
        files[f"work/papers/{sid}.md"] = text.encode()
    for f in (HARNESS / "templates").iterdir():
        files[f"work/templates/{f.name}"] = f.read_bytes()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755 if name.startswith("harness/") else 0o644
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def gpu_key_file(key: str) -> str:
    """The key as OpenSSH reads it. .env loaders strip the final newline, and without it ssh
    fails with 'Load key ...: error in libcrypto' (found by the end-to-end check on 3 Dec)."""
    return key.strip() + "\n"


@DBOS.step()
async def launch_step(run_id: str) -> str:
    st = get_settings()
    with Session(get_engine()) as s:
        run = _run(s, run_id)
        sid = run.sandbox_id
        if sid is None:
            # Stored before anything else, so a re-run of this step reuses the VM.
            sid = await boat.create({"atelier-run": run_id})
            run.sandbox_id = sid
            s.commit()
        project = s.get(ProjectRow, run.project_id)
        bundle = _bundle(project, st.gpu_ssh_private_key.get_secret_value())
        budget = run.gpu_budget_seconds
        web_token = run.web_token or ""
    code, _ = await boat.exec(sid, "test -e /work/agent.jsonl", timeout=10)
    if code == 0:
        return sid  # already started by an earlier attempt
    await boat.upload(sid, "/tmp/ph.tgz", bundle)
    key_b64 = base64.b64encode(
        gpu_key_file(st.gpu_ssh_private_key.get_secret_value()).encode()
    ).decode()
    code, out = await boat.exec(
        sid,
        "set -e; rm -rf /tmp/ph && mkdir -p /tmp/ph && tar -xzf /tmp/ph.tgz -C /tmp/ph"
        " && cd /tmp/ph/harness && bash bootstrap.sh"
        " && cp -r /tmp/ph/work/. /work/ && chown -R ph:ph /work",
        env={"PH_GPU_KEY_B64": key_b64},
        timeout=180,
    )
    if code != 0:
        raise RuntimeError(f"bootstrap failed ({code}): {out[-300:]}")
    await boat.start_detached(
        sid,
        "/opt/ph/run.sh",
        user="ph",
        env={
            "PH_RUN_ID": run_id,
            "PH_GPU_HOST": st.gpu_host,
            "PH_GPU_KEY": "/home/ph/.ssh/gpu",
            "PH_GPU_BUDGET_S": str(budget),
            "PH_MODEL": st.agent_model,
            "PH_MAX_TURNS": str(st.agent_max_turns),
            "ANTHROPIC_API_KEY": st.anthropic_api_key.get_secret_value(),
            "PH_API_URL": st.public_base_url,
            "PH_RUN_TOKEN": web_token,
        },
    )
    with Session(get_engine()) as s:
        run = _run(s, run_id)
        run.status = "running"
        run.last_event_at = datetime.now(UTC)
        s.commit()
    return sid


async def _ingest(sid: str, run_id: str, name: str, source: str) -> list[dict]:
    with Session(get_engine()) as s:
        run = _run(s, run_id)
        offset = run.agent_offset if source == "agent" else run.events_offset
    chunk = await boat.read_file(sid, f"/work/{name}", offset)
    lines, used = runlog.split_complete_lines(chunk)
    if not used:
        return []
    events = runlog.parse(lines)
    now = datetime.now(UTC)
    with Session(get_engine()) as s:
        run = _run(s, run_id)
        seq = run.agent_seq if source == "agent" else run.events_seq
        for e in events:
            seq += 1
            s.add(EventRow(run_id=run_id, source=source, seq=seq, ts=now, payload=e))
        if source == "agent":
            run.agent_offset, run.agent_seq = offset + used, seq
        else:
            run.events_offset, run.events_seq = offset + used, seq
        if events:
            run.last_event_at = now
        s.commit()
    return events


@DBOS.step()
async def poll_step(run_id: str) -> dict:
    """Reads new lines for up to POLL_WINDOW_S. Returns done, and the seconds since start and
    since the last job or metric, so the workflow can apply the caps without reading a clock."""
    with Session(get_engine()) as s:
        sid = _run(s, run_id).sandbox_id
    done = False
    deadline = time.monotonic() + POLL_WINDOW_S
    while time.monotonic() < deadline and not done:
        await _ingest(sid, run_id, "agent.jsonl", "agent")
        new = await _ingest(sid, run_id, "events.jsonl", "run")
        done = any(e.get("type") == "done" for e in new)
        if not done:
            await asyncio.sleep(3)
    with Session(get_engine()) as s:
        run = _run(s, run_id)
        rows = s.scalars(
            select(EventRow.payload).where(EventRow.run_id == run_id, EventRow.source == "run")
        ).all()
        exps = runlog.fold(list(rows))
        run.experiments = [x.model_dump(mode="json") for x in exps]
        run.gpu_seconds = sum(x.gpu_seconds for x in exps)
        progress = [
            r
            for r in s.scalars(
                select(EventRow).where(EventRow.run_id == run_id, EventRow.source == "run")
            ).all()
            if r.payload.get("type") in ("experiment", "metric", "heartbeat")
        ]
        last = max((r.ts for r in progress), default=run.started_at)
        s.commit()
        now = datetime.now(UTC)
        return {
            "done": done,
            "elapsed": (now - _aware(run.started_at)).total_seconds(),
            "idle": (now - _aware(last)).total_seconds(),
        }


def _aware(t: datetime) -> datetime:
    return t if t.tzinfo else t.replace(tzinfo=UTC)  # SQLite drops the zone


async def _read_all(sid: str, path: str) -> bytes:
    out, offset = b"", 0
    while True:
        chunk = await boat.read_file(sid, path, offset)
        out += chunk
        offset += len(chunk)
        if len(chunk) < 262144:
            return out


@DBOS.step()
async def finish_step(run_id: str, stop_reason: str | None) -> None:
    with Session(get_engine()) as s:
        run = _run(s, run_id)
        sid, project_id = run.sandbox_id, run.project_id
        recorded = list(
            s.scalars(
                select(EventRow.payload)
                .where(EventRow.run_id == run_id, EventRow.source == "run")
                .order_by(EventRow.id)
            )
        )
    findings, failure = None, None
    try:
        raw_results = await _read_all(sid, "/work/results.json")
        report = (await _read_all(sid, "/work/report.md")).decode(errors="replace")
        jobs = runlog.parse(
            runlog.split_complete_lines(await _read_all(sid, "/work/jobs.jsonl"))[0]
        )
        findings = runlog.findings_from(json.loads(raw_results), report, jobs, recorded)
    except (ValueError, KeyError) as e:
        failure = {
            "stage": "run",
            "service": "harness",
            "message": f"invalid results.json: {str(e)[:200]}",
        }
    videos: list[media.Video] = []
    if findings is not None:
        try:
            videos = await media.collect(sid, jobs)
        except Exception as e:  # noqa: BLE001 - a video that cannot be copied never fails a run
            DBOS.logger.warning(f"run {run_id}: videos not copied: {e!r}")
    if stop_reason:
        failure = {"stage": "run", "service": "harness", "message": stop_reason}
    finished = findings is not None and not stop_reason
    with Session(get_engine()) as s:
        run = _run(s, run_id)
        project = s.get(ProjectRow, project_id)
        run.status = "done" if finished else "failed"
        run.ended_at = datetime.now(UTC)
        project.status = "done" if finished else "failed"
        project.failure = failure
        if findings is not None:
            findings.media = media.store(s, project_id, run_id, videos)
            project.findings = findings.model_dump(mode="json")
        s.commit()


@DBOS.step()
async def collect_step(run_id: str) -> list[dict]:
    """Copies the run's finished experiments' out/ (weights, metrics) from the GPU box to
    ARTIFACTS_DIR. Reads jobs.jsonl from the VM, so it runs before stop_step."""
    st = get_settings()
    with Session(get_engine()) as s:
        sid = _run(s, run_id).sandbox_id
    jobs = runlog.parse(runlog.split_complete_lines(await _read_all(sid, "/work/jobs.jsonl"))[0])
    return await asyncio.to_thread(
        artifacts.collect_run,
        st.gpu_host,
        st.gpu_ssh_private_key.get_secret_value(),
        run_id,
        jobs,
        st.artifacts_dir,
    )


@DBOS.step()
async def stop_step(run_id: str) -> None:
    with Session(get_engine()) as s:
        sid = _run(s, run_id).sandbox_id
    if sid:
        await boat.stop(sid)


@DBOS.workflow()
async def run_project(run_id: str) -> None:
    cap = get_settings().run_cap_seconds
    stop_reason = None
    try:
        await launch_step(run_id)
        while True:
            state = await poll_step(run_id)
            if state["done"]:
                break
            if state["elapsed"] > cap:
                stop_reason = f"stopped at the {cap // 60}-minute wall-clock limit"
                break
            if state["idle"] > NO_PROGRESS_S:
                stop_reason = f"stopped after {NO_PROGRESS_S // 60} minutes without a job or metric"
                break
    except Exception as e:  # noqa: BLE001 - the run still settles and the VM still stops
        stop_reason = f"run failed: {type(e).__name__}: {str(e)[:200]}"
    await finish_step(run_id, stop_reason)
    try:
        collected = await collect_step(run_id)
        DBOS.logger.info(f"collected {len(collected)} artifacts for {run_id}")
    except Exception:  # noqa: BLE001 - a failed copy must not fail a finished run or keep the VM up
        DBOS.logger.exception("collecting artifacts failed")
    await stop_step(run_id)
