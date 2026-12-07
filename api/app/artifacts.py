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
# harness/atelier's SAFE_ID. The id comes from a workspace's jobs.jsonl and becomes a directory
# under ARTIFACTS_DIR, so anything else (`../../x`) could create directories outside it.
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
    host: str,
    private_key: str,
    run_id: str,
    jobs: list[dict],
    root: str,
    known_host: str = "",
    tokens: dict[str, str] | None = None,
) -> list[dict]:
    """Copies every finished experiment's out/ with its fetch token; returns one artifact.json per
    experiment copied, or an error entry for one that could not be, such as when the GPU box is
    already deleted."""
    exps = finished_experiments(jobs)
    if exps and not (host and private_key and tokens):
        why = "not collected: the GPU box was off, or no key or job secret reaches it"
        return [{"kind": "model", "run": run_id, "name": exp, "error": why} for exp in exps]
    if not exps:
        return []
    mod = _collect_module()
    target = host.split("@", 1)[-1]  # collect.py adds the ph@ itself
    out = []
    try:
        Path(root).mkdir(parents=True, exist_ok=True)
    except OSError as e:
        why = f"the artifact store {root} cannot be created: {e.strerror}"
        return [{"kind": "model", "run": run_id, "name": exp, "error": why} for exp in exps]
    with tempfile.TemporaryDirectory() as tmp:
        key = Path(tmp) / "gpu"
        key.write_text(private_key.strip() + "\n")
        os.chmod(key, 0o600)
        known = None
        if known_host:
            known = Path(tmp) / "known_hosts"
            known.write_text(known_host + "\n")
        for exp in exps:
            try:
                out.append(
                    mod.collect(
                        target,
                        str(key),
                        "model",
                        run_id,
                        exp,
                        Path(root) / run_id / exp,
                        known_hosts=str(known) if known else None,
                        token=tokens.get(exp, ""),
                    )
                )
            except mod.CollectError as e:
                out.append({"kind": "model", "run": run_id, "name": exp, "error": str(e)[:300]})
    return out
