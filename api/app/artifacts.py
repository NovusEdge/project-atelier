"""Copies a finished run's model outputs from the GPU box to the artifact store on this host.

Each experiment whose last GPU job succeeded gets its `out/` (weights, metrics) copied with
infra/gpu/collect.py to `<ARTIFACTS_DIR>/<run_id>/<exp_id>/artifact.tar` plus `artifact.json`
{kind, run, name, size, sha256}.
"""

import importlib.util
import os
import re
import tempfile
from pathlib import Path

COLLECT = Path(__file__).resolve().parents[2] / "infra" / "gpu" / "collect.py"
# harness/ph's SAFE_ID. The id comes from the VM's jobs.jsonl and becomes a directory under
# ARTIFACTS_DIR, so anything else (`../../x`) could create directories outside it.
SAFE_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _collect_module():
    spec = importlib.util.spec_from_file_location("ph_collect", COLLECT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def finished_experiments(jobs: list[dict]) -> list[str]:
    """Experiments whose latest GPU job exited 0, in first-seen order."""
    last: dict[str, dict] = {}
    for job in jobs:
        if job.get("kind") == "gpu" and SAFE_ID.fullmatch(str(job.get("experiment_id", ""))):
            last[job["experiment_id"]] = job
    return [exp for exp, job in last.items() if job.get("exit_code") == 0]


def collect_run(
    host: str, private_key: str, run_id: str, jobs: list[dict], root: str
) -> list[dict]:
    """Copies every finished experiment's out/; returns one artifact.json per experiment copied."""
    exps = finished_experiments(jobs)
    if not exps or not host or not private_key:
        return []
    mod = _collect_module()
    target = host.split("@", 1)[-1]  # collect.py adds the ph@ itself
    out = []
    with tempfile.TemporaryDirectory() as tmp:
        key = Path(tmp) / "gpu"
        key.write_text(private_key.strip() + "\n")
        os.chmod(key, 0o600)
        for exp in exps:
            try:
                out.append(
                    mod.collect(target, str(key), "model", run_id, exp, Path(root) / run_id / exp)
                )
            except mod.CollectError as e:
                out.append({"kind": "model", "run": run_id, "name": exp, "error": str(e)[:300]})
    return out
