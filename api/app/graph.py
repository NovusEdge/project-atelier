"""The graph view: a project as nodes and edges, with a summary for every training run (GPU job) and
every research sandbox (track). Built only from recorded data (plan, run events, findings, artifacts
on disk), never from an LLM, so every number in a summary was measured.

  project ─cites─ source        project ─asks─▶ hypothesis ─tested_by─▶ experiment
  project ─runs─▶ sandbox ─runs─▶ experiment ─ran─▶ job ─produced─▶ artifact

Today a run is one sandbox, "T1"; multi-track runs add one sandbox node per track.
"""

import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from app.schemas import (
    Artifact,
    Graph,
    GraphEdge,
    GraphNode,
    HypothesisVerdict,
    MetricSummary,
    Project,
    Provenance,
    Run,
    SandboxSummary,
    TrainingSummary,
)

TRACK = "T1"


def _aware(t: datetime | None) -> datetime | None:
    return t.replace(tzinfo=UTC) if t is not None and t.tzinfo is None else t


def _dur(seconds: float) -> str:
    s = int(round(seconds))
    return f"{s // 3600}h{s % 3600 // 60:02d}m" if s >= 3600 else f"{s // 60}m{s % 60:02d}s"


def _num(v: float) -> str:
    return f"{v:.4g}"


def _metric(exp: str, name: str, value: float, baseline, job_id) -> MetricSummary:
    delta = None
    if isinstance(baseline, int | float) and baseline != 0:
        delta = round((value - baseline) / abs(baseline) * 100, 2)
    return MetricSummary(
        experiment_id=exp, name=name, value=value, baseline=baseline, delta_pct=delta, job_id=job_id
    )


def _metric_text(m: MetricSummary) -> str:
    text = f"{m.name} {_num(m.value)}"
    if m.baseline is not None:
        text += f" vs baseline {_num(m.baseline)}"
        if m.delta_pct is not None:
            text += f" ({m.delta_pct:+.1f}%)"
    return text


def read_artifacts(root: str, run_id: str) -> list[Artifact]:
    out = []
    for meta in sorted(Path(root, run_id).glob("*/artifact.json")):
        try:
            m = json.loads(meta.read_text())
            out.append(
                Artifact(
                    experiment_id=m["name"],
                    size=int(m["size"]),
                    sha256=m["sha256"],
                    path=str(meta.parent / "artifact.tar"),
                )
            )
        except (OSError, ValueError, KeyError):
            continue
    return out


def _jobs_from_events(
    events: list[dict],
) -> tuple[dict[str, dict], dict[str, dict[str, MetricSummary]]]:
    """GPU jobs and their metrics as the live events report them, both keyed by job id."""
    jobs: dict[str, dict] = {}
    metrics: dict[str, dict[str, MetricSummary]] = {}
    for e in events:
        jid, exp = e.get("job_id"), e.get("experiment_id")
        if not (jid and exp):
            continue
        if e.get("type") == "metric" and isinstance(e.get("value"), int | float):
            m = _metric(exp, str(e.get("name", "")), float(e["value"]), e.get("baseline"), jid)
            metrics.setdefault(jid, {})[m.name] = m
            continue
        # ph emits experiment events for CPU jobs too ("J3 started: ...") but ends them with a
        # step event, so they would stay "running" here and count as GPU jobs.
        gpu_event = str(e.get("message", "")).startswith(f"{jid} GPU job ")
        if e.get("type") != "experiment" or not gpu_event:
            continue
        j = jobs.setdefault(jid, {"job_id": jid, "experiment_id": exp, "status": "running"})
        if e.get("status") == "running":
            j["started_at"] = e.get("ts")
            msg = str(e.get("message", ""))
            if "started: " in msg:
                j["command"] = msg.split("started: ", 1)[1]
        elif e.get("status") in ("done", "failed"):
            j["status"], j["ended_at"] = e["status"], e.get("ts")
            if e.get("gpu_seconds") is not None:
                j["gpu_seconds"] = float(e["gpu_seconds"])
    return jobs, metrics


def _overlay_provenance(
    jobs: dict[str, dict], metrics: dict[str, dict[str, MetricSummary]], prov: Provenance
) -> None:
    for pj in prov.jobs:
        if pj.kind != "gpu":
            continue
        j = jobs.setdefault(pj.job_id, {"job_id": pj.job_id, "experiment_id": pj.experiment_id})
        j.update(
            status="done" if pj.exit_code == 0 else "failed",
            exit_code=pj.exit_code,
            command=pj.command,
            started_at=pj.started_at,
            ended_at=pj.ended_at,
            gpu_seconds=pj.gpu_seconds,
            output_files=len(pj.outputs),
            output_bytes=sum(f.bytes for f in pj.outputs),
        )
    for pm in prov.metrics:
        if pm.job_id and pm.job_id in jobs:
            exp = (pm.id or "").split(":", 1)[0] or jobs[pm.job_id]["experiment_id"]
            m = _metric(exp, pm.name, pm.value, pm.baseline, pm.job_id)
            metrics.setdefault(pm.job_id, {})[m.name] = m


def _training_summary(job: dict, metrics: list[MetricSummary]) -> TrainingSummary:
    gpu = float(job.get("gpu_seconds", 0) or 0)
    status = job.get("status", "running")
    text = f"{job['job_id']} on {job['experiment_id']}: "
    if status == "running":
        text += "running"
    else:
        text += f"{status} after {_dur(gpu)} GPU"
        if job.get("exit_code") not in (None, 0):
            text += f" (exit {job['exit_code']})"
    if metrics:
        text += "; " + ", ".join(_metric_text(m) for m in metrics[:3])
    if job.get("output_files"):
        text += f"; wrote {job['output_files']} files, {job['output_bytes'] / 1e6:.1f} MB"
    return TrainingSummary(
        job_id=job["job_id"],
        experiment_id=job["experiment_id"],
        status=status,
        exit_code=job.get("exit_code"),
        command=(job.get("command") or None) and str(job["command"])[:300],
        started_at=job.get("started_at"),
        ended_at=job.get("ended_at"),
        gpu_seconds=gpu,
        metrics=metrics,
        output_files=job.get("output_files", 0),
        output_bytes=job.get("output_bytes", 0),
        summary=text,
    )


def _trainings(project: Project, events: list[dict]) -> list[TrainingSummary]:
    """GPU jobs from the live events, overlaid with jobs.jsonl (provenance) once the run is done."""
    jobs, metrics = _jobs_from_events(events)
    prov = project.findings.provenance if project.findings else None
    if prov is not None:
        _overlay_provenance(jobs, metrics, prov)
    return [_training_summary(j, list(metrics.get(jid, {}).values())) for jid, j in jobs.items()]


def _best(trainings: list[TrainingSummary]) -> list[MetricSummary]:
    """Per experiment, the metric that moved most against its baseline (or the latest one)."""
    by_exp: dict[str, MetricSummary] = {}
    for t in trainings:
        for m in t.metrics:
            cur = by_exp.get(m.experiment_id)
            if cur is None or abs(m.delta_pct or 0) >= abs(cur.delta_pct or 0):
                by_exp[m.experiment_id] = m
    return list(by_exp.values())


def _sandbox(
    run: Run,
    trainings: list[TrainingSummary],
    verdicts: list[HypothesisVerdict],
    best: list[MetricSummary],
    experiments_total: int,
    experiments_done: int,
    artifacts: int,
    web_calls: int,
) -> SandboxSummary:
    started, ended = _aware(run.started_at), _aware(run.ended_at)
    duration = ((ended or datetime.now(UTC)) - started).total_seconds()
    done = [t for t in trainings if t.status == "done"]
    failed = [t for t in trainings if t.status == "failed"]
    counts = dict(Counter(v.verdict for v in verdicts))
    text = (
        f"{TRACK} {run.status} after {_dur(duration)}: {len(trainings)} GPU jobs "
        f"({len(done)} ok, {len(failed)} failed), "
        f"{run.gpu_seconds / 60:.1f} of {run.gpu_budget_seconds / 60:.0f} GPU-min"
    )
    if counts:
        text += "; " + ", ".join(f"{n} {k}" for k, n in sorted(counts.items()))
    top = max(best, key=lambda m: abs(m.delta_pct or 0), default=None)
    if top is not None:
        text += f"; best {top.experiment_id} {_metric_text(top)}"
    if artifacts:
        text += f"; {artifacts} model(s) saved"
    return SandboxSummary(
        id=TRACK,
        status=run.status,
        started_at=started,
        ended_at=ended,
        duration_seconds=round(duration, 1),
        gpu_seconds=run.gpu_seconds,
        gpu_budget_seconds=run.gpu_budget_seconds,
        jobs_total=len(trainings),
        jobs_done=len(done),
        jobs_failed=len(failed),
        experiments_total=experiments_total,
        experiments_done=experiments_done,
        web_calls=web_calls,
        verdicts=counts,
        best=best,
        artifacts=artifacts,
        summary=text,
    )


def _job_node(t: TrainingSummary) -> GraphNode:
    return GraphNode(
        id=f"job:{t.job_id}",
        kind="job",
        label=t.job_id,
        status=t.status,
        summary=t.summary,
        stats={"gpu_seconds": t.gpu_seconds, "exit_code": t.exit_code}
        | {m.name: m.value for m in t.metrics},
    )


def build(
    project: Project, events: list[dict], artifacts: list[Artifact], web_calls: int = 0
) -> Graph:
    nodes: list[GraphNode] = []
    edges: list[GraphEdge] = []
    plan, run, findings = project.plan, project.run, project.findings
    trainings = _trainings(project, events)
    verdicts = {h.id: h for h in (findings.hypotheses if findings else [])}

    nodes.append(
        GraphNode(
            id="project",
            kind="project",
            label=project.question[:120],
            status=project.status,
            summary=f"{project.status}: {len(project.sources)} sources, "
            f"{len(plan.hypotheses) if plan else 0} hypotheses, "
            f"{len(plan.experiments) if plan else 0} experiments",
        )
    )
    for s in project.sources:
        nodes.append(GraphNode(id=s.id, kind="source", label=s.title[:120], summary=s.claim[:240]))
        edges.append(GraphEdge(source="project", target=s.id, kind="cites"))

    for h in plan.hypotheses if plan else []:
        v = verdicts.get(h.id)
        nodes.append(
            GraphNode(
                id=h.id,
                kind="hypothesis",
                label=h.text[:160],
                status=v.verdict if v else None,
                summary=f"{v.verdict}: {v.evidence[:240]}" if v else "not yet decided",
            )
        )
        edges.append(GraphEdge(source="project", target=h.id, kind="asks"))

    run_exps = {x.id: x for x in (run.experiments if run else [])}
    by_exp: dict[str, list[TrainingSummary]] = {}
    for t in trainings:
        by_exp.setdefault(t.experiment_id, []).append(t)
    best = {m.experiment_id: m for m in _best(trainings)}
    sandbox_id = f"sandbox:{TRACK}"
    planned = {e.id: e for e in (plan.experiments if plan else [])}
    for eid in list(planned) + [e for e in by_exp if e not in planned]:
        pe, rx, ts = planned.get(eid), run_exps.get(eid), by_exp.get(eid, [])
        status = rx.status if rx else ("pending" if not ts else ts[-1].status)
        gpu = rx.gpu_seconds if rx else sum(t.gpu_seconds for t in ts)
        text = f"{status}, {len(ts)} GPU job(s), {_dur(gpu)} GPU"
        if eid in best:
            text += "; " + _metric_text(best[eid])
        nodes.append(
            GraphNode(
                id=eid,
                kind="experiment",
                label=pe.title if pe else eid,
                status=status,
                summary=text,
                stats={
                    "gpu_seconds": gpu,
                    "jobs": len(ts),
                    "est_gpu_minutes": pe.est_gpu_minutes if pe else None,
                    "measures": pe.measures if pe else None,
                },
            )
        )
        if pe:
            edges.append(GraphEdge(source=pe.hypothesis_id, target=eid, kind="tested_by"))
        if run:
            edges.append(GraphEdge(source=sandbox_id, target=eid, kind="runs"))
        nodes += [_job_node(t) for t in ts]
        edges += [GraphEdge(source=eid, target=f"job:{t.job_id}", kind="ran") for t in ts]

    for a in artifacts:
        last_ok = [t for t in by_exp.get(a.experiment_id, []) if t.status == "done"]
        nodes.append(
            GraphNode(
                id=f"artifact:{a.experiment_id}",
                kind="artifact",
                label=f"{a.experiment_id} model",
                status="saved",
                summary=f"{a.size / 1e6:.1f} MB, sha256 {a.sha256[:12]}",
                stats={"size": a.size, "sha256": a.sha256},
            )
        )
        src = f"job:{last_ok[-1].job_id}" if last_ok else a.experiment_id
        edges.append(GraphEdge(source=src, target=f"artifact:{a.experiment_id}", kind="produced"))

    sandboxes = []
    if run:
        sandbox = _sandbox(
            run,
            trainings,
            list(verdicts.values()),
            list(best.values()),
            experiments_total=len(planned) or len(by_exp),
            experiments_done=sum(1 for x in run_exps.values() if x.status == "done"),
            artifacts=len(artifacts),
            web_calls=web_calls,
        )
        sandboxes.append(sandbox)
        nodes.insert(
            1,
            GraphNode(
                id=sandbox_id,
                kind="sandbox",
                label=f"Sandbox {TRACK}",
                status=run.status,
                summary=sandbox.summary,
                stats={
                    "gpu_seconds": run.gpu_seconds,
                    "gpu_budget_seconds": run.gpu_budget_seconds,
                    "jobs": len(trainings),
                    "web_calls": web_calls,
                },
            ),
        )
        edges.insert(0, GraphEdge(source="project", target=sandbox_id, kind="runs"))

    return Graph(
        project_id=project.id,
        question=project.question,
        status=project.status,
        generated_at=datetime.now(UTC),
        nodes=nodes,
        edges=edges,
        sandboxes=sandboxes,
        trainings=trainings,
    )
