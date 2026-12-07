import hashlib
import json

import pytest
from conftest import add_run, add_source
from sqlalchemy.orm import Session

from app import gate, media, runlog, supervise, tracks, workspaces
from app.db import Base, get_engine
from app.models import ReadRow, RunRow, TrackRow
from app.schemas import Findings, Gate
from app.sources import sections
from app.workspaces import Workspace


def sha(data: str) -> str:
    return hashlib.sha256(data.encode()).hexdigest()


CONFIG = "lora_r: 16\nmax_steps: 80\n"
SCORE = '{"base": {"exact": 0.412}, "r16": {"exact": 0.862}}'
PAPER = (
    "# On rank\n\n## Abstract\n\n"
    + "We study rank. " * 40
    + "\n\n## Introduction\n\n"
    + "Rank matters in several ways. " * 30
    + "\n\n## Method\n\n"
    + "We train adapters of several ranks. " * 250
)
PLAN = {
    "kind": "explore",
    "intent": "Find whether a higher rank raises exact match.",
    "hypotheses": [{"id": "H1", "text": "A higher rank raises exact match [S1]."}],
    "experiments": [
        {
            "id": "E1",
            "hypothesis_id": "H1",
            "title": "Rank 16",
            "measures": "exact_match",
            "est_gpu_minutes": 2,
        }
    ],
    "pass_rules": [],
    "rules_sha256": None,
    "limits": {"gpu_budget_seconds": 204},
    "vms": [{"id": "V1", "size": "default", "reason": "One VM."}],
    "tracks": [
        {
            "id": "T1",
            "title": "Rank",
            "brief": "Run E1.",
            "experiments": ["E1"],
            "vm": "V1",
            "cpus": 3,
            "memory_gb": 6,
            "gpu_shares": 4,
            "harness": "claude",
            "reason": "One track.",
        }
    ],
}
JOB = {
    "job_id": "J1",
    "experiment_id": "E1",
    "kind": "gpu",
    "command": "bash experiment.sh 16",
    "inputs": [{"path": "config.yaml", "sha256": sha(CONFIG), "bytes": len(CONFIG)}],
    "outputs": [{"path": "out/score.json", "sha256": sha(SCORE), "bytes": len(SCORE)}],
    "started_at": "2026-12-05T10:00:00+00:00",
    "ended_at": "2026-12-05T10:01:00+00:00",
    "exit_code": 0,
    "gpu_seconds": 30.0,
    "log_path": "exp/E1/gpu-J1.log",
}
WS = Workspace("bx_V1", "T1")


def _t1() -> TrackRow:
    with Session(get_engine(), expire_on_commit=False) as s:
        return s.get(TrackRow, ("r1", "T1"))


def metric(name: str) -> dict:
    return {
        "type": "metric",
        "id": f"E1:{name}",
        "experiment_id": "E1",
        "name": name,
        "value": 0.862,
        "baseline": 0.412,
        "job_id": "J1",
        "artifact": {
            "path": "out/score.json",
            "sha256": sha(SCORE),
            "key": "r16.exact",
            "baseline_key": "base.exact",
        },
    }


def results(name: str, verdict: str, evidence: str) -> dict:
    claimed = {"id": f"E1:{name}", "name": name, "value": 0.862, "baseline": 0.412}
    return {
        "experiments": [{"id": "E1", "status": "done", "gpu_seconds": 30.0, "metrics": [claimed]}],
        "hypotheses": [{"id": "H1", "verdict": verdict, "evidence": evidence}],
        "next_directions": [],
    }


METRIC = metric("exact_match_r16")
RESULTS = results(
    "exact_match_r16", "supported", "Exact match rose to [E1:exact_match_r16] from 0.412."
)
REPORT = "# Report\n\nExact match reached [E1:exact_match_r16] with rank 16, as [S1] expects.\n"
FILES = {"exp/E1/out/score.json": SCORE.encode(), "exp/E1/config.yaml": CONFIG.encode()}


def record(**over) -> dict:
    parts = sections(PAPER)
    base = {
        "plan": PLAN,
        "sources": [{"id": "S1", "sections": len(parts)}],
        "served": [("S1", 1, parts[1]["text"])],
        "events": [METRIC],
        "jobs": [JOB],
        "results": json.dumps(RESULTS).encode(),
        "report": REPORT,
        "files": FILES,
    }
    return {**base, **over}


def test_a_consistent_run_passes_the_apis_gate():
    assert gate.check_run(**record()) == []


def test_the_reading_the_gate_trusts_is_the_apis_own():
    (problem,) = gate.check_run(**record(served=[]))
    assert "[S1] is cited but was not read past its abstract" in problem


def test_a_file_the_vm_did_not_send_back_fails_the_metric_that_names_it():
    problems = gate.check_run(**record(files={}))
    assert any("out/score.json is no longer in exp/E1/" in p for p in problems)


def test_a_file_that_came_back_changed_fails_too():
    changed = {**FILES, "exp/E1/out/score.json": b'{"r16": {"exact": 0.99}}'}
    problems = gate.check_run(**record(files=changed))
    assert any("out/score.json changed after job J1 wrote it" in p for p in problems)


def test_the_files_read_back_are_each_metrics_output_and_the_small_inputs():
    events = [
        METRIC,
        {"type": "metric", "experiment_id": "E1", "artifact": {"path": "../../etc/passwd"}},
        {"type": "step", "message": "no file"},
    ]
    data = {"path": "data.jsonl", "sha256": "ab", "bytes": 5_000_000}
    unhashed = {"path": "notes.txt", "sha256": None, "bytes": 3}
    outside = {"path": "../../../etc/hosts", "sha256": "cd", "bytes": 10}
    jobs = [JOB, JOB, {"experiment_id": "E2", "inputs": [data, unhashed, outside]}]
    assert gate.wanted_files(events, jobs) == ["exp/E1/out/score.json", "exp/E1/config.yaml"]


def test_only_recorded_inputs_kept():
    other = {"path": "a.py", "sha256": sha("a = 1\n"), "bytes": 6}
    jobs = [JOB, {"experiment_id": "E2", "inputs": [other]}]
    files = {
        "exp/E1/config.yaml": CONFIG.encode(),  # J1's input, as J1 read it
        "exp/E1/out/score.json": SCORE.encode(),  # a metric's output, no job's input
        "exp/E2/a.py": b"a = 2\n",  # changed after its job ran
    }
    assert gate.job_inputs(jobs, files) == {"exp/E1/config.yaml": CONFIG.encode()}


@pytest.fixture
def vm(database, monkeypatch):
    """A run in the database, and a VM that sends back the files in `sent`."""
    Base.metadata.create_all(get_engine())
    sent = {
        "/work/results.json": json.dumps(RESULTS).encode(),
        "/work/report.md": REPORT.encode(),
        "/work/jobs.jsonl": (json.dumps(JOB) + "\n").encode(),
    }

    async def read_all(ws, path):
        return sent.get(path, b"")

    async def read_bytes(ws, rel, limit=0):
        return FILES.get(rel, b"")

    monkeypatch.setattr(workspaces, "read_all", read_all)
    monkeypatch.setattr(media, "read_bytes", read_bytes)
    add_run(plan=PLAN)
    add_source("p1", "S1", PAPER)
    with Session(get_engine()) as s:
        s.add(
            ReadRow(
                run_id="r1",
                track_id="T1",
                source_id="S1",
                section=1,
                chars=1,
                sha256=sha(sections(PAPER)[1]["text"]),
            )
        )
        s.commit()
    return sent


async def test_settle_checks_an_explore_run_and_keeps_the_agents_verdicts(vm):
    findings, jobs, _ = await supervise._read_claims(WS, "r1", _t1(), [METRIC])
    assert findings.gate == Gate(
        passed=True, checks=list(gate.verify.WORKSPACE_CHECKS), problems=[]
    )
    assert [(h.id, h.verdict, h.computed, h.agent_note) for h in findings.hypotheses] == [
        ("H1", "supported", False, None)
    ]
    assert jobs[0]["job_id"] == "J1"
    assert runlog.outcome(findings, None, None) == (True, None)


async def test_claims_carry_inputs(vm):
    *_, kept = await supervise._read_claims(WS, "r1", _t1(), [METRIC])
    assert kept == {"exp/E1/config.yaml": CONFIG.encode()}


async def test_a_run_that_cites_a_paper_the_api_never_served_settles_as_failed(vm):
    with Session(get_engine()) as s:
        s.query(ReadRow).delete()
        s.commit()
    findings, *_ = await supervise._read_claims(WS, "r1", _t1(), [METRIC])
    assert findings.gate.passed is False
    finished, failure = runlog.outcome(findings, None, None)
    assert finished is False and failure["stage"] == "gate" and failure["service"] == "verify"
    assert "[S1] is cited but was not read past its abstract" in failure["message"]


async def test_a_test_runs_verdicts_are_the_apis_computation_with_the_agents_note(vm):
    rule = {
        "hypothesis": "H1",
        "experiment": "E1",
        "metric": "exact_match_r16",
        "compare_to": "base",
        "better": "higher",
        "seeds": 1,
        "supported": {"mean_gain_min": 0.05, "every_seed_improves": True},
        "refuted": {"mean_gain_max": 0.01},
    }
    plan = {
        **PLAN,
        "kind": "test",
        "pass_rules": [rule],
        "rules_sha256": gate.verify.verdicts.rules_hash([rule]),
    }
    with Session(get_engine()) as s:
        s.get(RunRow, "r1").plan = plan
        s.get(TrackRow, ("r1", "T1")).plan = tracks.plan_slice(plan, plan["tracks"][0])
        s.commit()
    seed = "exact_match_r16_seed0"
    vm["/work/results.json"] = json.dumps(results(seed, "refuted", "I expected more.")).encode()
    vm["/work/report.md"] = f"# Report\n\nExact match reached [E1:{seed}] with rank 16.\n".encode()

    findings, *_ = await supervise._read_claims(WS, "r1", _t1(), [metric(seed)])
    assert findings.gate.problems == []
    (verdict,) = findings.hypotheses
    assert (verdict.verdict, verdict.computed, verdict.agent_note) == (
        "supported",
        True,
        "I expected more.",
    )
    assert verdict.evidence.startswith(
        "Mean gain 0.45 against base over 1 seed ([E1:exact_match_r16_seed0])"
    )


async def test_results_that_cannot_be_read_are_not_findings(vm):
    vm["/work/results.json"] = b"{not json"
    with pytest.raises(ValueError):
        await supervise._read_claims(WS, "r1", _t1(), [METRIC])


async def test_a_run_whose_record_cannot_be_checked_still_settles_as_failed(vm, monkeypatch):
    async def broken(ws, run_id, track, recorded):
        raise TypeError("float() argument must be a string")

    monkeypatch.setattr(supervise, "_read_claims", broken)
    findings, _, _, unreadable = await supervise._read_back(WS, "r1", _t1())
    assert findings is None
    finished, failure = runlog.outcome(findings, None, unreadable)
    assert finished is False
    assert (failure["stage"], failure["service"]) == ("run", "api")
    assert "TypeError" in failure["message"]


def test_a_run_finishes_only_when_nothing_stopped_it_and_the_gate_passed():
    empty = {"hypotheses": [], "experiments": [], "report_md": "", "next_directions": []}
    passed = Findings(**empty, gate=Gate(passed=True, checks=[], problems=[]))
    refused = Findings(**empty, gate=Gate(passed=False, checks=[], problems=["first", "second"]))
    unreadable = {"stage": "run", "service": "harness", "message": "invalid results.json: x"}
    stopped = "stopped at the 25-minute wall-clock limit"

    assert runlog.outcome(passed, None, None) == (True, None)
    assert runlog.outcome(None, None, unreadable) == (False, unreadable)
    gate_failure = {"stage": "gate", "service": "verify", "message": "first (and 1 more)"}
    assert runlog.outcome(refused, None, None) == (False, gate_failure)
    never_ran = {"stage": "gate", "service": "verify", "message": "the evidence gate did not run"}
    assert runlog.outcome(Findings(**empty), None, None) == (False, never_ran)
    # A run the API stopped is reported as stopped, whatever its results say.
    harness = {"stage": "run", "service": "harness", "message": stopped}
    assert runlog.outcome(passed, stopped, None) == (False, harness)
    assert runlog.outcome(refused, stopped, None) == (False, harness)


def test_a_run_that_cannot_be_settled_is_failed_by_the_api(database):
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session

    from app.db import get_engine
    from app.main import app
    from app.models import RunRow

    with TestClient(app):
        add_run()
        supervise.fail_run("r1", "the run could not be settled: DataError")
    with Session(get_engine()) as s:
        run = s.get(RunRow, "r1")
        assert run.status == "failed"
        assert run.ended_at is not None
        assert run.failure == {
            "stage": "run",
            "service": "api",
            "message": "the run could not be settled: DataError",
        }
