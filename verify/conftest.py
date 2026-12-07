import hashlib
import json
from pathlib import Path

import pytest

from verify import verdicts

ABSTRACT = "Abstract. We study how the rank of a LoRA adapter changes accuracy."
METHOD = "Method. We train adapters of several ranks. In our runs low ranks suffice, and rank 16 reaches 0.91 on the task."


def sha(data) -> str:
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode()).hexdigest()


def listed(path: str, content: str) -> dict:
    return {"path": path, "sha256": sha(content), "bytes": len(content.encode())}


class Workspace:
    """A workspace folder that passes the gate. A test changes one thing and looks for the problem."""

    def __init__(self, root: Path):
        self.root = root
        self.plan = {
            "version": 1, "kind": "explore", "approved_at": "2026-12-05T10:00:00Z", "rules_sha256": None,
            "intent": "Find whether rank changes accuracy.",
            "hypotheses": [{"id": "H1", "text": "A higher rank raises exact match [S1]."}],
            "experiments": [{"id": "E1", "hypothesis_id": "H1", "title": "Rank 16", "measures": "exact_match", "est_gpu_minutes": 2}],
            "pass_rules": [], "limits": {"gpu_budget_seconds": 204},
        }
        self.sources = [{"id": "S1", "title": "On rank", "sections": 2}, {"id": "S2", "title": "A short note", "sections": 1}]
        self.files = {"exp/E1/config.yaml": "lora_r: 16\nmax_steps: 80\n", "exp/E1/out/score.json": '{"base": {"exact": 0.412}, "r16": {"exact": 0.862}}'}
        self.jobs = [self.job("J1", "E1", "bash experiment.sh 16", ["config.yaml"], ["out/score.json"])]
        self.events = [self.metric("E1", "exact_match_r16", 0.862, 0.412, "J1", "out/score.json", "r16.exact", "base.exact")]
        self.reads = {("S1", 0): ABSTRACT, ("S1", 1): METHOD}
        self.results = {
            "experiments": [{"id": "E1", "status": "done", "metrics": [{"id": "E1:exact_match_r16", "name": "exact_match_r16", "value": 0.862, "baseline": 0.412}]}],
            "hypotheses": [{"id": "H1", "verdict": "supported", "evidence": "Exact match rose to [E1:exact_match_r16] from 0.412 at rank 16."}],
            "next_directions": ["Try three seeds."],
        }
        self.report = (
            "# Report\n\nExact match reached [E1:exact_match_r16] against a base of 0.412, with rank 16 and 80 steps.\n\n"
            'The paper says "low ranks suffice" [S1], and reports 0.91 on its own task [S1].\n'
        )

    def job(self, job_id, experiment, command, inputs, outputs, exit_code=0) -> dict:
        at = lambda p: listed(p, self.files[f"exp/{experiment}/{p}"])  # noqa: E731
        return {"job_id": job_id, "experiment_id": experiment, "kind": "gpu", "command": command, "exit_code": exit_code,
                "inputs": [at(p) for p in inputs], "outputs": [at(p) for p in outputs]}

    def metric(self, experiment, name, value, baseline, job_id, path, key, baseline_key=None) -> dict:
        artifact = {"path": path, "sha256": sha(self.files[f"exp/{experiment}/{path}"]), "key": key, "baseline_key": baseline_key}
        return {"type": "metric", "id": f"{experiment}:{name}", "experiment_id": experiment, "name": name, "value": value,
                "baseline": baseline, "job_id": job_id, "artifact": artifact}

    def as_test_run(self):
        """Three seeds of E1 against the base model, and one pass rule over them."""
        rule = {"hypothesis": "H1", "experiment": "E1", "metric": "exact_match", "compare_to": "base", "better": "higher",
                "seeds": 3, "supported": {"mean_gain_min": 0.05, "every_seed_improves": True}, "refuted": {"mean_gain_max": 0.01}}
        self.plan.update(kind="test", pass_rules=[rule], rules_sha256=verdicts.rules_hash([rule]))
        self.files["exp/E1/out/seeds.json"] = '{"base": 0.8, "seed0": 0.9, "seed1": 0.91, "seed2": 0.92}'
        self.jobs = [self.job("J1", "E1", "bash seeds.sh 3", ["config.yaml"], ["out/seeds.json"])]
        self.events = [self.metric("E1", f"exact_match_seed{i}", v, 0.8, "J1", "out/seeds.json", f"seed{i}", "base") for i, v in enumerate((0.9, 0.91, 0.92))]
        self.results["experiments"] = []
        self.results["hypotheses"] = [{"id": "H1", "verdict": "supported", "evidence": "Every seed rose over the base model."}]
        self.report = "# Report\n\nThe three seeds reached [E1:exact_match_seed0], [E1:exact_match_seed1] and [E1:exact_match_seed2].\n"
        return self

    def write(self) -> Path:
        r = self.root
        r.mkdir(parents=True, exist_ok=True)
        (r / "plan.json").write_text(json.dumps(self.plan))
        (r / "sources.json").write_text(json.dumps(self.sources))
        (r / "results.json").write_text(json.dumps(self.results))
        (r / "report.md").write_text(self.report)
        (r / "jobs.jsonl").write_text("".join(json.dumps(j) + "\n" for j in self.jobs))
        (r / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in self.events))
        for path, content in self.files.items():
            (r / path).parent.mkdir(parents=True, exist_ok=True)
            (r / path).write_text(content)
        lines = []
        for (source, section), text in self.reads.items():
            (r / "read" / source).mkdir(parents=True, exist_ok=True)
            (r / "read" / source / f"{section}.md").write_text(text)
            lines.append({"source": source, "section": section, "sha256": sha(text), "chars": len(text)})
        (r / "reads.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))
        return r


@pytest.fixture
def workspace(tmp_path) -> Workspace:
    return Workspace(tmp_path / "work")


TS = "2026-12-04T10:00:00Z"


def bundle_dict() -> dict:
    """A finished explore run as a bundle, which passes the gate."""
    config = "hidden: 256\nepochs: 3\n"
    return {
        "schema_version": 1, "id": "2026-12-04-does-width-matter", "origin": "atelier", "kind": "explore",
        "project": {"name": "Width"}, "question": "Does width matter?", "status": "done",
        "created_at": TS, "started_at": TS, "ended_at": TS, "failure": None,
        "models": {"lead": None, "agents": []}, "harness_version": "test",
        "sources": [{"id": "S1", "url": "https://example.org/1", "title": "On width", "quote": "", "quote_verified": False,
                     "chars": 20000, "sha256": "0" * 64, "read_depth": "full"}],
        "plan": {"version": 1, "approved_at": TS, "rules_sha256": None, "intent": "",
                 "hypotheses": [{"id": "H1", "text": "Width lowers loss [S1]."}],
                 "experiments": [{"id": "E1", "hypothesis_id": "H1", "title": "Width 256", "measures": "val_loss"}],
                 "pass_rules": [], "compute": {"vms": [], "gpu_shares": 1}, "limits": {"gpu_budget_seconds": 300}},
        "tracks": [], "experiments": [{"id": "E1", "track_id": None, "status": "done", "gpu_seconds": 48.6}],
        "jobs": [{"id": "J1", "experiment_id": "E1", "track_id": None, "kind": "gpu", "command": "python train.py --seed 0",
                  "inputs": [listed("config.yaml", config)], "outputs": [listed("out/metrics.json", '{"val_loss": 0.412}')],
                  "exit_code": 0, "gpu_seconds": 48.6, "started_at": TS, "ended_at": TS, "log_tail": []}],
        "metrics": [{"id": "E1:val_loss", "experiment_id": "E1", "name": "val_loss", "value": 0.412, "baseline": 0.53, "job_id": "J1"}],
        "verdicts": [{"hypothesis_id": "H1", "verdict": "supported", "computed": False,
                      "evidence": "Loss fell to [E1:val_loss] from 0.53.", "agent_note": None}],
        "report_md": "Width 256 reached [E1:val_loss] against 0.53 after 3 epochs, as [S1] expects.",
        "next_directions": [], "board": [{"id": "B1", "ts": TS, "track_id": None, "kind": "finding", "text": "Width 256 reached [E1:val_loss].", "to": None}],
        "decisions": [], "samples": [],
        "usage": {"gpu_seconds": 48.6, "web_calls": None, "tokens_in": None, "tokens_out": None, "wall_seconds": None},
        "media": [], "code": [listed("code/config.yaml", config)],
    }


@pytest.fixture
def write_bundle(tmp_path):
    def _write(bundle: dict) -> Path:
        run_dir = tmp_path / bundle["id"]
        (run_dir / "code").mkdir(parents=True, exist_ok=True)
        (run_dir / "bundle.json").write_text(json.dumps(bundle))
        (run_dir / "code" / "config.yaml").write_text("hidden: 256\nepochs: 3\n")
        return run_dir

    return _write
