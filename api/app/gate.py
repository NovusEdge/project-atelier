"""The API's use of the evidence gate. verify/ is plain Python that a workspace and CI also run,
so the API loads it from beside itself and does not install it."""

import hashlib
import importlib.util
import json
import re
import sys
import tempfile
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path, PurePosixPath

VERIFY_DIR = Path(__file__).resolve().parents[2] / "verify"
# The experiment templates run one seed: a second run overwrites the first one's output file.
DRAFT_SEEDS = 1
_SEED = re.compile(r"_seed\d+$")


def _load():
    spec = importlib.util.spec_from_file_location(
        "verify", VERIFY_DIR / "__init__.py", submodule_search_locations=[str(VERIFY_DIR)]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["verify"] = module  # its files import each other through this name
    spec.loader.exec_module(module)
    return module


verify = _load()


def rule_problems(plan: dict) -> list[str]:
    return verify.verdicts.rule_problems(plan)


def freeze(plan: dict, at: datetime) -> dict:
    """The plan as approval leaves it: the time, and the hash of its pass rules. An explore run
    has no rules and so no hash."""
    rules = plan.get("pass_rules") or []
    return {
        **plan,
        "approved_at": at.isoformat(),
        "rules_sha256": verify.verdicts.rules_hash(rules) if rules else None,
    }


def _measured(
    plan: dict, hypothesis: str, metrics: list[dict], lower_is_better: frozenset[str]
) -> Iterator[tuple]:
    """Each metric an explore run recorded against a baseline for this hypothesis, as
    (gain, experiment, metric name without its seed, lower is better)."""
    for experiment in plan["experiments"]:
        if experiment["hypothesis_id"] != hypothesis:
            continue
        measures = experiment["measures"]
        lower = measures in lower_is_better
        for metric in metrics:
            experiment_id, _, name = str(metric.get("id") or "").partition(":")
            named = name == measures or name.startswith(measures + "_")
            if experiment_id != experiment["id"] or not named or metric.get("baseline") is None:
                continue
            gain = metric["value"] - metric["baseline"]
            yield (-gain if lower else gain), experiment_id, _SEED.sub("", name), lower


def _half(gain: float) -> float:
    """Half the gain to two significant digits, never at or under the refuted threshold of 0."""
    half = float(f"{gain / 2:.2g}")
    return half if half > 0 else 0.01


def draft_rules(plan: dict, metrics: list[dict], lower_is_better: frozenset[str]) -> list[dict]:
    """Pass rules for a test run that follows an explore run, drafted from what that run measured.

    Each hypothesis gets a rule on the form of its planned measure that moved most: supported at
    half the gain the explore run saw, refuted at no gain. A hypothesis with nothing measured
    against a baseline gets no rule, and the plan cannot be approved until its owner writes one.
    """
    rules = []
    for hypothesis in plan["hypotheses"]:
        measured = sorted(_measured(plan, hypothesis["id"], metrics, lower_is_better), reverse=True)
        if not measured:
            continue
        gain, experiment_id, metric, lower = measured[0]
        rules.append(
            {
                "hypothesis": hypothesis["id"],
                "experiment": experiment_id,
                "metric": metric,
                "compare_to": "baseline",
                "better": "lower" if lower else "higher",
                "seeds": DRAFT_SEEDS,
                "supported": {"mean_gain_min": _half(gain), "every_seed_improves": True},
                "refuted": {"mean_gain_max": 0.0},
            }
        )
    return rules


# A run that names more files than this is not read back whole: the list, metric files first, is
# cut at the cap. A file left out fails the metric that names it, so the run then fails.
MAX_FILES_READ_BACK = 200


def _inside_run(path: str) -> bool:
    return not path.startswith("/") and ".." not in PurePosixPath(path).parts


def _exp_path(record: dict, path: str | None) -> str:
    """A file an event or a job names in its experiment's folder, as a path under /work. The
    files read back must be keyed exactly as wanted_files names them, or job_inputs finds none."""
    return f"exp/{record.get('experiment_id')}/{path}"


def wanted_files(events: list[dict], jobs: list[dict]) -> list[str]:
    """The workspace files the gate opens, as paths under /work: the output file each metric
    names, then the small files jobs read. The paths come from the run, so one that points
    outside the run's folder is dropped here, before anything is read or written."""
    wanted: list[str] = []
    for event in events:
        path = (event.get("artifact") or {}).get("path")
        if event.get("type") == "metric" and path:
            wanted.append(_exp_path(event, path))
    for job in jobs:
        for item in job.get("inputs") or []:
            small = (item.get("bytes") or 0) <= verify.evidence.CONFIG_MAX_BYTES
            if item.get("sha256") and small:
                wanted.append(_exp_path(job, item.get("path")))
    return [p for p in dict.fromkeys(wanted) if _inside_run(p)][:MAX_FILES_READ_BACK]


def job_inputs(jobs: list[dict], files: dict[str, bytes]) -> dict[str, bytes]:
    """The files read back that some job listed as an input, each only while its bytes still
    hash to what that job recorded: a file changed after its job ran is no job's input, and a
    bundle must not publish it as one. A metric's output file is no input either."""
    recorded = {
        (_exp_path(job, item.get("path")), item.get("sha256"))
        for job in jobs
        for item in job.get("inputs") or []
    }
    input_paths = {path for path, _ in recorded}
    return {
        p: d
        for p, d in files.items()
        if p in input_paths and (p, hashlib.sha256(d).hexdigest()) in recorded
    }


def write_run_dir(
    root: Path,
    *,
    plan: dict,
    sources: list[dict],
    served: list[tuple[str, int, str]],
    events: list[dict],
    jobs: list[dict],
    results: bytes,
    report: str,
    files: dict[str, bytes],
) -> None:
    """Lays a run out as a workspace is laid out, so verify.check reads it the same way. The
    plan, the reading list and the sections come from the API's own records. The rest is what
    the VM sent back, and the gate checks those files against the hashes in the job records."""
    (root / "plan.json").write_text(json.dumps(plan))
    (root / "sources.json").write_text(json.dumps(sources))
    (root / "results.json").write_bytes(results)
    (root / "report.md").write_text(report)
    (root / "events.jsonl").write_text("".join(json.dumps(e, default=str) + "\n" for e in events))
    (root / "jobs.jsonl").write_text("".join(json.dumps(j) + "\n" for j in jobs))
    reads = []
    for source, section, text in served:
        path = root / "read" / source / f"{section}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())
        digest = hashlib.sha256(text.encode()).hexdigest()
        reads.append({"source": source, "section": section, "chars": len(text), "sha256": digest})
    (root / "reads.jsonl").write_text("".join(json.dumps(r) + "\n" for r in reads))
    for path, data in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


def check_run(**record) -> list[str]:
    """The evidence gate's problems with a run, given what write_run_dir takes."""
    with tempfile.TemporaryDirectory() as tmp:
        write_run_dir(Path(tmp), **record)
        return verify.check(Path(tmp))


def verdicts(plan: dict, events: list[dict], stated: list[dict]) -> list[dict]:
    """The run's verdicts: computed from the pass rules in a test run, the agent's own in an
    explore run. `stated` is the hypotheses list of results.json."""
    metrics = {e["id"]: e for e in events if e.get("type") == "metric" and e.get("id")}
    return verify.verdicts.final(plan, metrics, stated)
