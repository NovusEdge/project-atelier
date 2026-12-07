import json

import pytest

TS = "2026-12-04T10:00:00.000000Z"


@pytest.fixture
def bundle_dict() -> dict:
    return {
        "schema_version": 1,
        "id": "2026-12-04-does-rank-matter-ab12",
        "origin": "atelier",
        "kind": "explore",
        "project": {"name": "LoRA"},
        "question": "Does rank matter?",
        "status": "done",
        "created_at": TS,
        "started_at": TS,
        "ended_at": TS,
        "failure": None,
        "models": {"lead": None, "agents": []},
        "harness_version": "test",
        "sources": [],
        "plan": {
            "version": 1,
            "approved_at": None,
            "rules_sha256": None,
            "intent": "",
            "hypotheses": [{"id": "H1", "text": "Rank matters."}],
            "experiments": [{"id": "E1", "hypothesis_id": "H1", "title": "Sweep", "measures": "exact_match"}],
            "pass_rules": [],
            "compute": {"vms": [], "gpu_shares": 0},
            "limits": {"gpu_budget_seconds": 300},
        },
        "tracks": [],
        "experiments": [{"id": "E1", "track_id": None, "status": "done", "gpu_seconds": 0.0}],
        "jobs": [],
        "metrics": [],
        "verdicts": [
            {"hypothesis_id": "H1", "verdict": "inconclusive", "computed": False, "evidence": "", "agent_note": None}
        ],
        "report_md": "",
        "next_directions": [],
        "board": [],
        "decisions": [],
        "samples": [],
        "usage": {"gpu_seconds": 0.0, "web_calls": None, "tokens_in": None, "tokens_out": None, "wall_seconds": None},
        "media": [],
        "license": None,
        "node": None,
        "fork_of": None,
        "reproduces": None,
        "reproduction": None,
        "code": [],
    }


def event(seq: int, **over) -> dict:
    base = {"schema_version": 1, "seq": seq, "ts": TS, "track": "T1", "source": "run", "type": "step", "message": "ok"}
    base.update(over)
    return base


@pytest.fixture
def write_run(tmp_path):
    def _write(bundle: dict, events: list[dict] | None = None, raw_events: str | None = None):
        run_dir = tmp_path / bundle["id"]
        run_dir.mkdir()
        (run_dir / "bundle.json").write_text(json.dumps(bundle))
        text = raw_events if raw_events is not None else "".join(json.dumps(e) + "\n" for e in (events or [event(1)]))
        (run_dir / "events.jsonl").write_text(text)
        return run_dir

    return _write
