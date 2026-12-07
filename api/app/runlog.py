import json

from app.schemas import ExperimentResult, Findings, Job, Metric, Provenance, RunExperiment


def split_complete_lines(chunk: bytes) -> tuple[list[bytes], int]:
    end = chunk.rfind(b"\n")
    if end < 0:
        return [], 0
    return [ln for ln in chunk[:end].split(b"\n") if ln.strip()], end + 1


def parse(lines: list[bytes]) -> list[dict]:
    out = []
    for ln in lines:
        try:
            obj = json.loads(ln)
        except ValueError:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


def _artifact(event: dict) -> dict | None:
    artifact = event.get("artifact")
    return artifact if isinstance(artifact, dict) else None


def fold(events: list[dict]) -> list[RunExperiment]:
    """An experiment's GPU time is the sum of its ended jobs plus the running job's share.

    A job-end event carries that job's seconds. atelier's heartbeat carries the run's cumulative
    seconds (ended jobs plus the running one), so the running share is the heartbeat minus
    every ended job so far.
    """
    exps: dict[str, RunExperiment] = {}
    ended: dict[str, float] = {}
    running: dict[str, float] = {}
    ended_total = 0.0
    for e in events:
        eid = e.get("experiment_id")
        if not eid:
            continue
        x = exps.setdefault(eid, RunExperiment(id=eid, status="pending"))
        if e.get("type") == "experiment" and e.get("status") in ("running", "done", "failed"):
            x.status = e["status"]
            if e["status"] != "running" and e.get("gpu_seconds") is not None:
                ended[eid] = ended.get(eid, 0.0) + float(e["gpu_seconds"])
                ended_total += float(e["gpu_seconds"])
                running.pop(eid, None)
        if e.get("type") == "heartbeat" and e.get("gpu_seconds") is not None:
            running[eid] = max(0.0, float(e["gpu_seconds"]) - ended_total)
        x.gpu_seconds = round(ended.get(eid, 0.0) + running.get(eid, 0.0), 1)
        if e.get("type") == "metric" and e.get("name") and e.get("value") is not None:
            x.metrics = [m for m in x.metrics if m.name != e["name"]] + [
                Metric(
                    id=e.get("id"),
                    name=e["name"],
                    value=float(e["value"]),
                    baseline=e.get("baseline"),
                    job_id=e.get("job_id"),
                    artifact=_artifact(e),
                )
            ]
    return list(exps.values())


def findings_from(
    results: dict, report_md: str, jobs: list[dict], recorded: list[dict] | None = None
) -> Findings:
    """Raises ValueError (pydantic's ValidationError is one) when results.json is malformed.

    `recorded` are the run's metric events. atelier metric wrote them with the producing job, so
    provenance comes from them; the agent's results.json is the claim, not the record.
    """
    experiments = [ExperimentResult.model_validate(x) for x in results.get("experiments", [])]
    valid_jobs = []
    for j in jobs:
        try:
            valid_jobs.append(Job.model_validate(j))
        except ValueError:
            continue  # atelier writes jobs.jsonl; a torn last line is not worth failing the run
    by_id: dict[str, Metric] = {}
    for e in recorded or []:
        if e.get("type") == "metric" and e.get("id") and e.get("value") is not None:
            by_id[e["id"]] = Metric(
                id=e["id"],
                name=e.get("name", ""),
                value=float(e["value"]),
                baseline=e.get("baseline"),
                job_id=e.get("job_id"),
                artifact=_artifact(e),
            )
    for x in experiments:
        for m in x.metrics:
            if m.id in by_id and m.job_id is None:
                m.job_id = by_id[m.id].job_id
    metrics = list(by_id.values()) or [m for x in experiments for m in x.metrics]
    return Findings(
        hypotheses=results.get("hypotheses", []),
        experiments=experiments,
        report_md=report_md,
        next_directions=results.get("next_directions", []),
        provenance=Provenance(jobs=valid_jobs, metrics=metrics),
    )


def outcome(
    findings: Findings | None, stop_reason: str | None, unreadable: dict | None
) -> tuple[bool, dict | None]:
    """Whether a run finished, and the failure to show when it did not. A run finishes only when
    nothing stopped it, its results could be read, and the API's own evidence gate passed."""
    if stop_reason:
        return False, {"stage": "run", "service": "harness", "message": stop_reason}
    if findings is None:
        return False, unreadable
    if findings.gate is None:
        return False, {
            "stage": "gate",
            "service": "verify",
            "message": "the evidence gate did not run",
        }
    if not findings.gate.passed:
        problems = findings.gate.problems
        more = f" (and {len(problems) - 1} more)" if len(problems) > 1 else ""
        return False, {"stage": "gate", "service": "verify", "message": problems[0][:300] + more}
    return True, None
