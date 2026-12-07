"""A finished two-track test run, written straight into a node's database with fixed ids and
times: the rows a real run leaves once its workflow has ended. The writer's tests start from it,
and `just examples` writes its bundle into fixtures/runs, where the web app's tests replay it.
Nothing in it was measured, and its question says so.

    cd api && DATABASE_URL=sqlite:///<a new file> uv run python -m tests.golden ../fixtures/runs
"""

import hashlib
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy.orm import Session

from app import gate, runlog, supervise, tracks
from app.db import Base, get_engine
from app.models import (
    BoardRow,
    DecisionRow,
    EventRow,
    LlmCallRow,
    ProjectRow,
    ReadRow,
    RunFileRow,
    RunRow,
    SessionRow,
    SourceRow,
    TrackRow,
    VmRow,
)
from app.net import writer
from app.schemas import (
    Gate,
    Hypothesis,
    HypothesisVerdict,
    Limits,
    Plan,
    PlannedExperiment,
    PlannedTrack,
    PlannedVm,
    Source,
)
from app.webcache import store_text

RUN = "c0ffee000001"
BUNDLE_ID = "2026-12-02-example-written-by-the-bundle-writer-does-a-derivative-term-c0ff"
QUESTION = "Example: written by the bundle writer, does a derivative term keep the pole up longer?"
START = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
TOKENS = {"T1": "a1" * 24, "T2": "b2" * 24}
AGENT_MODEL = "claude-sonnet-5-5"
SIM_SH = '#!/bin/sh\n# An example script, never run.\necho "$@"\n'
# Each experiment: its track, its config file, the metric its pass rule reads, its kind of job,
# its first job number (T2's jobs start at tracks.JOB_SEQ_STEP + 1), when its first job starts,
# and each seed's value and baseline.
EXPERIMENTS = {
    "E1": {"track": "T1", "config": ("pd.json", '{"kp": 40, "kd": 6.5}\n'),
           "metric": "seconds_balanced", "kind": "cpu", "first_job": 1, "start": 60,
           "seeds": [(9.5, 2.25), (9.75, 2.5)]},
    "E2": {"track": "T2", "config": ("cart.json", '{"kp": 40, "kd": 6.5, "kx": 1.5}\n'),
           "metric": "max_abs_x", "kind": "gpu", "first_job": 1001, "start": 70,
           "seeds": [(0.8, 1.9), (0.9, 1.7)]},
}  # fmt: skip
REPORTS = {
    "T1": (
        "E1 ran the controller in pd.json, with a derivative gain of 6.5, on two seeds. The pole "
        "stayed up for [E1:seconds_balanced_seed0] and [E1:seconds_balanced_seed1], against 2.25 "
        "and 2.5 with the proportional term alone.\n\nA derivative term damps the swing [S1]."
    ),
    "T2": (
        "E2 added feedback on the cart's position, with a gain of 1.5 from cart.json. The cart "
        "stayed within [E2:max_abs_x_seed0] and [E2:max_abs_x_seed1] of the centre, against 1.9 "
        "and 1.7 without it."
    ),
}
PAPER = (
    "# Example: damping a cart-pole\n\n## Abstract\n\nAn example text, never published. "
    + "A derivative term damps the swing of the pole. " * 20
    + "\n\n## Method\n\n"
    + "The controller adds a term in the pole's angular velocity. " * 40
)
OTHER = "# Example: a survey nobody cited\n\n## Abstract\n\nAn example text, never published."


def at(seconds: float) -> datetime:
    return START + timedelta(seconds=seconds)


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def listed(path: str, text: str) -> dict:
    """A job's input or output as atelier lists it."""
    return {"path": path, "sha256": sha(text), "bytes": len(text.encode())}


def ingested(source: str, track: str, seconds: float, **payload) -> tuple:
    """A line a workspace wrote, as the API stores it: the VM's time in the line, and the row's
    time two seconds later, when the API polled."""
    return source, track, at(seconds + 2), {"ts": at(seconds).isoformat(), **payload}


def noted(track: str, seconds: float, message: str) -> tuple:
    """A line the API writes about a track itself, with only the row's time."""
    return "run", track, at(seconds), {"type": "track", "message": message}


def rule(hypothesis: str, experiment: str, metric: str, against: str, better: str, gain: float):
    return {
        "hypothesis": hypothesis, "experiment": experiment, "metric": metric,
        "compare_to": against, "better": better, "seeds": 2,
        "supported": {"mean_gain_min": gain, "every_seed_improves": True},
        "refuted": {"mean_gain_max": 0.0},
    }  # fmt: skip


def plan() -> dict:
    """The approved plan as the run row holds it, frozen at START with its rules' hash."""
    draft = Plan(
        kind="test",
        intent=QUESTION,
        hypotheses=[
            Hypothesis(id="H1", text="A derivative term keeps the pole up longer [S1]."),
            Hypothesis(id="H2", text="Feedback on the cart's position keeps it nearer the centre."),
        ],
        experiments=[
            PlannedExperiment(id="E1", hypothesis_id="H1", title="PD against P alone, two seeds",
                              measures="seconds_balanced", est_gpu_minutes=0),
            PlannedExperiment(id="E2", hypothesis_id="H2", title="Cart feedback against none",
                              measures="max_abs_x", est_gpu_minutes=1),
        ],
        pass_rules=[
            rule("H1", "E1", "seconds_balanced", "p_only", "higher", 1.0),
            rule("H2", "E2", "max_abs_x", "no_cart_feedback", "lower", 0.1),
        ],
        vms=[PlannedVm(id="V1", reason="Both tracks fit one VM.")],
        tracks=[
            PlannedTrack(id="T1", title="Derivative term", brief="Run E1.", experiments=["E1"],
                         vm="V1", cpus=1.5, memory_gb=3, reason="E1 needs a CPU only."),
            PlannedTrack(id="T2", title="Cart feedback", brief="Run E2.", experiments=["E2"],
                         vm="V1", cpus=1.5, memory_gb=3, gpu_shares=1,
                         reason="E2 runs on the GPU."),
        ],
        limits=Limits(gpu_budget_seconds=132),
    )  # fmt: skip
    return gate.freeze(draft.model_dump(mode="json"), START)


def _seed(experiment: str, seed: int) -> tuple[dict, list[tuple]]:
    """One seed's job as jobs.jsonl holds it, and the lines atelier wrote for it. Each job ends
    with an experiment line; a GPU job's carries its GPU seconds, after a heartbeat."""
    x = EXPERIMENTS[experiment]
    track, (name, config) = x["track"], x["config"]
    value, baseline = x["seeds"][seed]
    job_id, begin = f"J{x['first_job'] + seed}", x["start"] + 35 * seed
    command, out = f"bash sim.sh {name} --seed {seed}", f"out/seed{seed}.json"
    written = json.dumps({x["metric"]: value, "baseline": baseline})
    gpu = 30.0 if x["kind"] == "gpu" else 0.0
    job = {
        "job_id": job_id, "experiment_id": experiment, "kind": x["kind"], "command": command,
        "inputs": [listed(name, config), listed("sim.sh", SIM_SH)],
        "started_at": at(begin).isoformat(), "ended_at": at(begin + 30).isoformat(),
        "exit_code": 0, "gpu_seconds": gpu, "log_path": f"exp/{experiment}/run-{job_id}.log",
        "outputs": [listed(out, written)],
    }  # fmt: skip
    ids = {"experiment_id": experiment, "job_id": job_id}
    started = f"{job_id} started: {command}"
    lines = [ingested("run", track, begin, type="experiment", status="running", message=started,
                      **ids)]  # fmt: skip
    if x["kind"] == "gpu":
        lines += [
            ingested("run", track, begin + 15, type="heartbeat", message="GPU job running",
                     gpu_seconds=15.0, **ids),
            ingested("run", track, begin + 30, type="experiment", status="done",
                     message=f"{job_id} GPU job done (exit 0)", gpu_seconds=gpu, **ids),
        ]  # fmt: skip
    else:
        lines.append(ingested("run", track, begin + 30, type="experiment", status="done",
                              message=f"{job_id} done (exit 0)", **ids))  # fmt: skip
    metric = f"{x['metric']}_seed{seed}"
    artifact = {"path": out, "sha256": sha(written), "key": x["metric"], "baseline_key": "baseline"}
    lines.append(
        ingested("run", track, begin + 31, type="metric", message=f"{metric} {value} vs {baseline}",
                 id=f"{experiment}:{metric}", name=metric, value=value, baseline=baseline,
                 artifact=artifact, **ids)
    )  # fmt: skip
    return job, lines


def _findings(track: TrackRow, jobs: list[dict], recorded: list[dict]) -> dict:
    """What settle stores for a track whose gate passed (supervise._read_claims), from the
    results.json and report.md its agent wrote."""
    experiment = track.plan["experiments"][0]["id"]
    claimed = [
        {k: e[k] for k in ("id", "name", "value", "baseline")}
        for e in recorded
        if e["type"] == "metric"
    ]
    stated = [
        {"id": h["id"], "verdict": "supported", "evidence": "Both seeds improved."}
        for h in track.plan["hypotheses"]
    ]
    results = {
        "experiments": [{"id": experiment, "metrics": claimed}],
        "hypotheses": stated,
        "next_directions": [f"Repeat {experiment} on five seeds."],
    }
    findings = runlog.findings_from(results, REPORTS[track.id], jobs, recorded)
    findings.hypotheses = [
        HypothesisVerdict.model_validate({**v, "id": v["hypothesis_id"]})
        for v in gate.verdicts(track.plan, recorded, stated)
    ]
    findings.gate = Gate(passed=True, checks=list(gate.verify.WORKSPACE_CHECKS), problems=[])
    for job in findings.provenance.jobs:
        job.track = track.id
    return findings.model_dump(mode="json")


def _track(s: Session, frozen: dict, planned: dict) -> tuple[TrackRow, list[tuple]]:
    """A settled track: its row with the findings settle stores, its kept files, its lines."""
    track_id, experiment = planned["id"], planned["experiments"][0]
    begin = EXPERIMENTS[experiment]["start"]
    end = begin + 70
    seeds = [_seed(experiment, n) for n in range(2)]
    jobs = [job for job, _ in seeds]
    run_lines = [line for _, lines in seeds for line in lines] + [
        ingested("run", track_id, end, type="finished",
                 message="results and report passed the provenance and citation checks"),
        ingested("run", track_id, end + 2, type="done", message="agent exited"),
    ]  # fmt: skip
    command = json.dumps({"command": f"atelier run {experiment} -- bash sim.sh"})
    agent_lines = [
        ingested("agent", track_id, begin - 10, type="text",
                 message=f"I run {experiment} on two seeds."),
        ingested("agent", track_id, begin - 5, type="tool", name="Bash", message=command),
        ingested("agent", track_id, end + 1, type="result", message="agent finished"),
    ]  # fmt: skip
    row = TrackRow(
        run_id=RUN, id=track_id, title=planned["title"], vm="V1", cpus=planned["cpus"],
        memory_gb=planned["memory_gb"], gpu_shares=planned["gpu_shares"], harness="claude",
        model=AGENT_MODEL, plan=tracks.plan_slice(frozen, planned), token=TOKENS[track_id],
        status="ended", outcome="done", started_at=at(begin - 20), ended_at=at(end + 5),
        jobs=jobs,
    )  # fmt: skip
    row.findings = _findings(row, jobs, [payload for *_, payload in run_lines])
    s.add(row)
    name, config = EXPERIMENTS[experiment]["config"]
    for path, text in ((name, config), ("sim.sh", SIM_SH)):
        s.add(RunFileRow(run_id=RUN, track=track_id, path=f"exp/{experiment}/{path}",
                         sha256=sha(text), content=text.encode()))  # fmt: skip
    notes = [
        noted(track_id, begin - 20, f"{track_id} started on V1"),
        noted(track_id, end + 5, f"{track_id} ended: done"),
    ]
    return row, agent_lines + run_lines + notes


def _source(n: int, title: str, text: str) -> SourceRow:
    info = Source(
        id=f"S{n}", url=f"https://example.org/sources/{n}", title=title,
        claim="An example claim.", method="An example method.", key_numbers="",
        quote="A derivative term damps the swing of the pole.", chars=len(text),
        sections_found=["Abstract", "Method"], read_depth="full", quote_verified=True,
        relevance=8,
    )  # fmt: skip
    return SourceRow(project_id="golden", id=f"S{n}", url=info.url,
                     info=info.model_dump(mode="json"), text_sha256=sha(text),
                     session_id="golden", added_at=at(-600 + n))  # fmt: skip


def _shared(s: Session, frozen: dict) -> list[tuple]:
    """The rows of the run that no workspace wrote. Returns the web call's line."""
    approved = {
        "type": "approved", "message": "The plan is approved and its pass rules are frozen.",
        "approved_at": frozen["approved_at"], "rules_sha256": frozen["rules_sha256"],
        "harness_version": "atelier@example",
    }  # fmt: skip
    s.add(EventRow(run_id=RUN, source="run", seq=0, ts=START, payload=approved))
    for text in (PAPER, OTHER):
        store_text(s, text)
    s.add_all([
        _source(1, "Example source: damping a cart-pole", PAPER),
        _source(2, "Example source: a survey nobody cited", OTHER),
        ReadRow(run_id=RUN, track_id="T1", source_id="S1", section=1, chars=len(PAPER),
                sha256=sha(PAPER), at=at(56)),
        BoardRow(id=1, run_id=RUN, at=at(92), track="T1", kind="finding",
                 text="E1 seed 0 kept the pole up for [E1:seconds_balanced_seed0]."),
        BoardRow(id=2, run_id=RUN, at=at(100), track=None, kind="message", to="T2",
                 text="Record max_abs_x on both seeds, as the rule asks."),
        BoardRow(id=3, run_id=RUN, at=at(138), track="T2", kind="finding",
                 text="E2 is done: both seeds kept the cart nearer the centre."),
        DecisionRow(run_id=RUN, at=at(30), tool="open_vm", reason="Both tracks fit one VM.",
                    detail={"vm": "V1", "size": "default"}),
        DecisionRow(run_id=RUN, at=at(38), tool="start_agent", reason="E1 needs a CPU only.",
                    detail={"track": "T1", "vm": "V1", "cpus": 1.5, "memory_gb": 3,
                            "gpu_shares": 0, "brief": "Run E1."}),
        DecisionRow(run_id=RUN, at=at(39), tool="start_agent", reason="E2 runs on the GPU.",
                    detail={"track": "T2", "vm": "V1", "cpus": 1.5, "memory_gb": 3,
                            "gpu_shares": 1, "brief": "Run E2."}),
        LlmCallRow(run_id=RUN, track_id="T1", ts=at(70), model=AGENT_MODEL, status=200,
                   input_tokens=12000, output_tokens=900, cache_read_tokens=30000,
                   cache_write_tokens=4000),
        LlmCallRow(run_id=RUN, track_id="T1", ts=at(120), model=AGENT_MODEL, status=200,
                   input_tokens=8000, output_tokens=600),
        LlmCallRow(run_id=RUN, track_id="T2", ts=at(110), model=AGENT_MODEL, status=200,
                   input_tokens=15000, output_tokens=1100, cache_read_tokens=20000,
                   cache_write_tokens=3000),
    ])  # fmt: skip
    found = {"type": "web", "message": "W1 search 'derivative term cart-pole': 5 results",
             "query": "derivative term cart-pole", "cached": False}  # fmt: skip
    return [("web", "T1", at(52), found)]


def _add_lines(s: Session, lines: list[tuple]) -> None:
    """Numbers each source's lines on its own, as the node does (agent_seq, events_seq, the
    web call's number)."""
    seq = dict.fromkeys(("agent", "run", "web"), 0)
    for source, track, ts, payload in lines:
        seq[source] += 1
        s.add(EventRow(run_id=RUN, source=source, seq=seq[source], track=track, ts=ts,
                       payload=payload))  # fmt: skip


def build(s: Session) -> str:
    """Adds the run's rows to the session's database and commits. Returns the run's id."""
    frozen = plan()
    s.add(ProjectRow(id="golden", name="Examples"))
    s.add(SessionRow(id="golden", project_id="golden", title="Example", model="verda:glm-5-4"))
    s.flush()
    s.add(RunRow(id=RUN, project_id="golden", session_id="golden", question=QUESTION,
                 plan=frozen, status="done",
                 gpu_budget_seconds=frozen["limits"]["gpu_budget_seconds"],
                 started_at=START, ended_at=at(150), web_calls=1))  # fmt: skip
    s.add(
        VmRow(
            run_id=RUN,
            id="V1",
            size="default",
            reason="Both tracks fit one VM.",
            state="closed",
            sandbox_id="bx_golden",
            opened_at=at(30),
            closed_at=at(160),
        )
    )
    s.flush()
    settled = [_track(s, frozen, planned) for planned in frozen["tracks"]]
    lines = _shared(s, frozen)
    for _, track_lines in settled:
        lines += track_lines
    _add_lines(s, lines)
    findings, _ = supervise.combine(frozen, [row for row, _ in settled], None)
    s.get(RunRow, RUN).findings = findings.model_dump(mode="json")
    s.commit()
    return RUN


def main(out_dir: Path) -> Path:
    """Builds the run in the database DATABASE_URL names, which must hold no other, and writes
    its bundle into out_dir. Returns the bundle's folder."""
    Base.metadata.create_all(get_engine())
    with Session(get_engine()) as s:
        build(s)
    folder = out_dir / BUNDLE_ID
    writer.write(RUN, folder, origin="example")
    return folder


if __name__ == "__main__":
    print(main(Path(sys.argv[1])))
