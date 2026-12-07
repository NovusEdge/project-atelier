"""What a run recorded, read from a workspace folder or from a bundle folder.

Standard library only, and no syntax newer than Python 3.8: this file also runs in a workspace.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from pathlib import Path

from . import verdicts
from .numbers import clip  # noqa: F401 - checks reads it from here

# A config or script a job read is small. A larger input is data, and its numbers are not settings.
CONFIG_MAX_BYTES = 262144
# `atelier metric` takes a value only from a file this small, so the file can be read back and checked.
ARTIFACT_MAX_BYTES = 1048576

# These two become path components, so nothing else may reach a path.
_EXPERIMENT_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_SOURCE_ID = re.compile(r"S[0-9]+")
_INDEX = re.compile(r"0|[1-9][0-9]*")
MISSING = object()  # what value_at returns for a key that is not there


class Evidence:
    """One run's record, in the same form whichever folder it came from."""

    def __init__(self, layout: str, root: Path):
        self.layout = layout  # "workspace" or "bundle"
        self.root = root
        self.finished = True
        self.plan: dict = {}
        self.source_sections: dict[str, int | None] = {}  # source id -> sections on record, when known
        self.metrics: dict[str, dict] = {}
        self.jobs: dict[str, dict] = {}
        self.stated: list[dict] = []  # each hypothesis's verdict as the run states it
        self.claimed: list[dict] = []  # a workspace's results.json experiments
        self.texts: list[tuple[str, str]] = []  # prose an agent wrote, with where it is
        self.configs: dict[str, str] = {}  # sha256 -> text of a small file a job read
        self.reads: dict[str, dict[int, str]] | None = None  # source id -> section -> text; None when not on record

    @property
    def kind(self) -> str:
        return self.plan.get("kind", "explore")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json_lines(text: str | None) -> list[dict]:
    out = []
    for raw in (text or "").splitlines():
        try:
            value = json.loads(raw)
        except ValueError:
            continue  # a line cut off mid-write
        if isinstance(value, dict):
            out.append(value)
    return out


def inside(run_root, *parts: str) -> Path | None:
    """The regular file at these path parts under the run folder, or None. None also when the path
    leaves the folder, when any part of it below the folder is a symlink, and when the system
    cannot say: a missing file and a forbidden one are told apart by nothing."""
    try:
        base = Path(run_root).resolve()
        if any(".." in re.split(r"[\\/]", part) for part in parts):
            return None
        want = Path(os.path.normpath(base.joinpath(*parts)))
        if base not in want.parents:
            return None
        walked = base
        for name in want.relative_to(base).parts:
            walked = walked / name
            if walked.is_symlink():
                return None
        return want if want.is_file() else None
    except (OSError, ValueError, RuntimeError):
        return None


def _file_text(root: Path, name: str, problems: list[str]) -> str | None:
    """A top-level file of the run, or None when it is not there. A file that is there but is not a
    plain file of the run is a problem."""
    if not os.path.lexists(root / name):
        return None
    path = inside(root, name)
    try:
        if path is not None:
            return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        pass
    problems.append(f"{name} is not a plain file inside the run folder; replace it with one")
    return None


def finite(value) -> bool:
    """A real number that is not NaN or infinite. A bool is not a number here."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def value_at(data, key: str):
    """The value at a dotted key of a parsed JSON value, or MISSING. Each part is a key of an
    object or a whole-number index of a list."""
    for part in key.split("."):
        if isinstance(data, dict) and part in data:
            data = data[part]
        elif isinstance(data, list) and _INDEX.fullmatch(part) and int(part) < len(data):
            data = data[int(part)]
        else:
            return MISSING
    return data


def _shown(value) -> str:
    return repr(clip(value))


def _metric_problem(m) -> str | None:
    """Why a metric record cannot be used, or None."""
    if not isinstance(m, dict):
        return "is not an object"
    ident, experiment, name = m.get("id"), m.get("experiment_id"), m.get("name")
    if not all(isinstance(x, str) for x in (ident, experiment, name)):
        return "needs an id, an experiment_id and a name that are text"
    if not _EXPERIMENT_ID.fullmatch(experiment):
        return f"names the experiment {_shown(experiment)}, which is not a plain id"
    if ident != f"{experiment}:{name}":
        return f"has the id {clip(ident)}, which must be <experiment_id>:<name>, here {experiment}:{clip(name)}"
    if not finite(m.get("value")):
        return "has a value that is not a finite number"
    if m.get("baseline") is not None and not finite(m["baseline"]):
        return "has a baseline that is neither null nor a finite number"
    if not isinstance(m.get("job_id") or "", str):
        return "has a job_id that is not text"
    if m.get("artifact") is not None and not isinstance(m["artifact"], dict):
        return "has an artifact that is not an object"
    return None


def _keep_metrics(raw: list, where: str) -> tuple[dict[str, dict], list[str]]:
    kept: dict[str, dict] = {}
    problems = []
    for m in raw:
        why = _metric_problem(m)
        if why is None:
            kept[m["id"]] = m
        else:
            named = m.get("id") if isinstance(m, dict) else None
            problems.append(f"{where}: metric {clip(named)} {why}")
    return kept, problems


def _whole(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _files_listed(items) -> bool:
    return isinstance(items, list) and all(
        isinstance(i, dict) and isinstance(i.get("path"), str) and isinstance(i.get("sha256"), (str, type(None)))
        and (i.get("bytes") is None or _whole(i["bytes"]))
        for i in items
    )


def _job(raw, id_key: str) -> tuple[dict | None, str | None]:
    """A job record in the one form the checks use, or why it cannot be used."""
    if not (isinstance(raw, dict) and isinstance(raw.get(id_key), str)):
        return None, "a job has no id that is text"
    job_id, experiment = raw[id_key], raw.get("experiment_id")
    if not (isinstance(experiment, str) and _EXPERIMENT_ID.fullmatch(experiment)):
        return None, f"job {clip(job_id)} names the experiment {_shown(experiment)}, which is not a plain id"
    command = raw.get("command") or ""
    inputs, outputs = raw.get("inputs") or [], raw.get("outputs") or []
    if not (isinstance(command, str) and _files_listed(inputs) and _files_listed(outputs)):
        return None, f"job {clip(job_id)} needs a text command and inputs and outputs that list a path, a sha256 and a whole-number bytes"
    return {"id": job_id, "experiment_id": experiment, "command": command, "exit_code": raw.get("exit_code"),
            "inputs": inputs, "outputs": outputs}, None


def _keep_jobs(raw: list, id_key: str, where: str) -> tuple[dict[str, dict], list[str]]:
    kept: dict[str, dict] = {}
    problems = []
    for item in raw:
        job, why = _job(item, id_key)
        if job is None:
            problems.append(f"{where}: {why}")
        else:
            kept[job["id"]] = job
    return kept, problems


def _num(v) -> bool:
    return finite(v)


def _experiment_shape(i: int, x) -> list[str]:
    if not (isinstance(x, dict) and isinstance(x.get("id"), str) and isinstance(x.get("status"), str)
            and isinstance(x.get("metrics"), list)):
        return [f"experiments[{i}] needs an id, a status and a metrics list"]
    return [f"experiments[{i}].metrics[{j}] needs a name, a numeric value and a numeric or null baseline"
            for j, m in enumerate(x["metrics"])
            if not (isinstance(m, dict) and isinstance(m.get("name"), str) and _num(m.get("value"))
                    and (m.get("baseline") is None or _num(m["baseline"])))]


def shape_problems(results) -> list[str]:
    """What is wrong with the shape of a workspace's results.json."""
    if not isinstance(results, dict):
        return ["results.json must be a JSON object"]
    p = [f"results.json needs a list under {k!r}" for k in ("experiments", "hypotheses", "next_directions")
         if not isinstance(results.get(k), list)]
    if p:
        return p
    for i, x in enumerate(results["experiments"]):
        p += _experiment_shape(i, x)
    for i, h in enumerate(results["hypotheses"]):
        if not (isinstance(h, dict) and isinstance(h.get("id"), str) and isinstance(h.get("evidence"), str)):
            p.append(f"hypotheses[{i}] needs an id and an evidence string")
        elif h.get("verdict") not in verdicts.VERDICTS:
            p.append(f"hypothesis {clip(h['id'])} has verdict {_shown(h.get('verdict'))}; use supported, refuted or inconclusive")
    if not all(isinstance(d, str) for d in results["next_directions"]):
        p.append("next_directions must be a list of strings")
    return p


def _plan_problem(plan) -> str | None:
    if not isinstance(plan, dict):
        return "plan.json must be a JSON object"
    for key in ("hypotheses", "experiments"):
        items = plan.get(key, [])
        if not (isinstance(items, list) and all(isinstance(i, dict) and isinstance(i.get("id"), str) for i in items)):
            return f"plan.json needs {key} as a list of objects that each have a text id"
    if not isinstance(plan.get("pass_rules") or [], list):
        return "plan.json needs pass_rules as a list"
    return None


def _small_file(path: Path | None) -> bytes | None:
    """The bytes of a file, when it is small enough to hold settings. The size is the real one."""
    if path is None or path.stat().st_size > CONFIG_MAX_BYTES:
        return None
    return path.read_bytes()


def _workspace_configs(work: Path, jobs: dict[str, dict]) -> dict[str, str]:
    """The small files jobs read, by hash. A file changed since its job ran is left out: it is no
    longer what the job read."""
    found: dict[str, str] = {}
    for job in jobs.values():
        for item in job["inputs"]:
            wanted = item.get("sha256")
            if not wanted or wanted in found:
                continue
            data = _small_file(inside(work, "exp", job["experiment_id"], item["path"]))
            if data is not None and sha256(data) == wanted:
                found[wanted] = data.decode("utf-8", errors="replace")
    return found


def _workspace_reads(work: Path, lines: list[dict], problems: list[str]) -> dict[str, dict[int, str]]:
    reads: dict[str, dict[int, str]] = {}
    for line in lines:
        source, section = line.get("source"), line.get("section")
        if not (isinstance(source, str) and _SOURCE_ID.fullmatch(source)):
            problems.append(f"reads.jsonl: a read names the source {_shown(source)}, which is not a plain id")
        elif not (isinstance(section, int) and not isinstance(section, bool) and section >= 0):
            problems.append(f"reads.jsonl: a read of {clip(source)} names the section {_shown(section)}, which is not a whole number")
        else:
            path = inside(work, "read", source, f"{section}.md")
            data = path.read_bytes() if path is not None else None
            if data is not None and sha256(data) == line.get("sha256"):
                reads.setdefault(source, {})[section] = data.decode("utf-8", errors="replace")
    return reads


def _json_or(text: str | None, default, name: str, problems: list[str]):
    if text is None:
        return default
    try:
        return json.loads(text)
    except ValueError:
        problems.append(f"{name} is not JSON; write it again as the harness does")
        return default


def _workspace_plan(work: Path, problems: list[str]) -> tuple[dict, dict[str, int | None]]:
    plan = _json_or(_file_text(work, "plan.json", problems), {}, "plan.json", problems)
    why = _plan_problem(plan)
    if why:
        problems.append(why)
        plan = {}
    listed = _json_or(_file_text(work, "sources.json", problems), [], "sources.json", problems)
    if not isinstance(listed, list):
        problems.append("sources.json must be a list of sources")
        listed = []
    sections = {s["id"]: s["sections"] if _whole(s.get("sections")) else None
                for s in listed if isinstance(s, dict) and isinstance(s.get("id"), str)}
    return plan, sections


def from_workspace(work: Path) -> tuple[Evidence | None, list[str]]:
    problems: list[str] = []
    text = _file_text(work, "results.json", problems)
    if text is None:
        return None, problems or ["results.json is missing or not JSON"]
    try:
        results = json.loads(text)
    except ValueError as e:
        return None, [f"results.json is missing or not JSON: {e}"]
    shape = shape_problems(results)
    if shape:
        return None, problems + shape
    ev = Evidence("workspace", work)
    ev.plan, ev.source_sections = _workspace_plan(work, problems)
    events = [e for e in _json_lines(_file_text(work, "events.jsonl", problems)) if e.get("type") == "metric"]
    ev.metrics, found = _keep_metrics(events, "events.jsonl")
    ev.jobs, more = _keep_jobs(_json_lines(_file_text(work, "jobs.jsonl", problems)), "job_id", "jobs.jsonl")
    problems += found + more
    ev.stated = results["hypotheses"]
    ev.claimed = results["experiments"]
    report = _file_text(work, "report.md", problems) or ""
    if not report.strip():
        problems.append("report.md is missing or empty")
    ev.texts = [("report.md", report)] + [(f"the evidence of {clip(h['id'])}", h["evidence"]) for h in ev.stated]
    ev.configs = _workspace_configs(work, ev.jobs)
    ev.reads = _workspace_reads(work, _json_lines(_file_text(work, "reads.jsonl", problems)), problems)
    return ev, problems


def _bundle_code(run_dir: Path, items: list) -> dict[str, str]:
    configs: dict[str, str] = {}
    for item in items:
        data = _small_file(inside(run_dir, item["path"]))
        if data is not None:
            configs[sha256(data)] = data.decode("utf-8", errors="replace")
    return configs


def from_bundle(run_dir: Path) -> tuple[Evidence | None, list[str]]:
    """The record a bundle holds. It has no paper text, so `reads` stays None, and the files its
    jobs wrote are not in it."""
    problems: list[str] = []
    text = _file_text(run_dir, "bundle.json", problems)
    if text is None:
        return None, problems or ["bundle.json is missing or not JSON"]
    try:
        b = json.loads(text)
        ev = Evidence("bundle", run_dir)
        ev.finished = b["status"] == "done"
        ev.plan = dict(b["plan"], kind=b["kind"])
        ev.source_sections = {s["id"]: None for s in b["sources"]}
        ev.metrics, found = _keep_metrics(b["metrics"], "bundle.json")
        ev.jobs, more = _keep_jobs(b["jobs"], "id", "bundle.json")
        problems += found + more
        ev.stated = [{"id": v["hypothesis_id"], **v} for v in b["verdicts"]]
        computed = ev.kind == "test"
        ev.texts = [("the report", b["report_md"])]
        for v in b["verdicts"]:
            # A test run's evidence is written by the verdict calculator, and is compared with it.
            prose = v["agent_note"] if computed else v["evidence"]
            if prose:
                ev.texts.append((f"the {'note' if computed else 'evidence'} of {clip(v['hypothesis_id'])}", prose))
        ev.texts += [(f"board post {clip(post['id'])}", post["text"]) for post in b["board"]]
        ev.configs = _bundle_code(run_dir, b.get("code", []))
    except ValueError as e:
        return None, [f"bundle.json is missing or not JSON: {e}"]
    except (KeyError, TypeError, AttributeError) as e:
        return None, [f"bundle.json does not have the shape of a bundle ({clip(repr(e))}); run the bundle validator first"]
    return ev, problems


def load(run_dir: Path) -> tuple[Evidence | None, list[str]]:
    """The run's record, and the problems that stop it being read at all."""
    if (run_dir / "bundle.json").exists():
        return from_bundle(run_dir)
    return from_workspace(run_dir)
