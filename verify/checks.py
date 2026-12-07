"""The checks of the evidence gate. Each takes a run's record and returns its problems.

Standard library only, and no syntax newer than Python 3.8: this file also runs in a workspace.
"""

from __future__ import annotations

import json
import posixpath
import re
import unicodedata
from collections import Counter

from . import numbers, verdicts
from .evidence import ARTIFACT_MAX_BYTES, MISSING, Evidence, clip, finite, inside, sha256, value_at


def _same(a, b) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return abs(float(a) - float(b)) <= 1e-9


def _norm(text: str) -> str:
    # NFKC folds the ligatures and wide forms that text taken from a PDF carries.
    return " ".join(unicodedata.normalize("NFKC", text).split())


def cited_sources(ev: Evidence) -> list[str]:
    """Check 2: every cited source is in the reading list."""
    cited = {s for _, text in ev.texts for s in numbers.sources(text)}
    return [f"[{clip(s)}] is not a source in the reading list" for s in sorted(cited - set(ev.source_sections))]


def metric_tokens(ev: Evidence) -> list[str]:
    """Check 4: every metric token names a recorded metric."""
    cited = {t for _, text in ev.texts for t in numbers.tokens(text)}
    return [f"[{clip(t)}] is not a recorded metric (use atelier metric)" for t in sorted(cited - set(ev.metrics))]


def _source(metric: dict, key_field: str):
    """Which number a metric's value (key) or baseline (baseline_key) is: a key of a file. The
    file's hash is no part of it, since two files with equal bytes hold two numbers. None when
    the record names no such pair."""
    artifact = metric.get("artifact") or {}
    path, key = artifact.get("path"), artifact.get(key_field)
    return (posixpath.normpath(path), key) if isinstance(path, str) and isinstance(key, str) else None


def _key_problems(metric_id: str, path: str, data, metric: dict) -> list[str]:
    """The value and the baseline are what the file holds at the keys the metric names."""
    artifact = metric["artifact"]
    problems = []
    if isinstance(artifact.get("key"), str) and artifact.get("key") == artifact.get("baseline_key"):
        problems.append(f"metric {clip(metric_id)}: its key and baseline_key are both {clip(artifact['key'])} in {clip(path)}; "
                        "the baseline must be a different number than the value")
    for field, key_field in (("value", "key"), ("baseline", "baseline_key")):
        value, key = metric.get(field), artifact.get(key_field)
        if value is None and key is None:
            continue
        start = f"metric {clip(metric_id)}:"
        if key is None:
            problems.append(f"{start} its {field} {clip(value)} names no {key_field} in {clip(path)}")
        elif value is None:
            problems.append(f"{start} its {key_field} {clip(key)} in {clip(path)} has no {field} recorded")
        elif not isinstance(key, str):
            problems.append(f"{start} its {key_field} in {clip(path)} must be text")
        else:
            problems += _value_problem(start, field, value, key, path, value_at(data, key))
    return problems


def _value_problem(start: str, field: str, value: float, key: str, path: str, found) -> list[str]:
    if found is MISSING:
        return [f"{start} {clip(path)} has no key {clip(key)}"]
    if not finite(found):
        return [f"{start} the value at {clip(key)} in {clip(path)} is not a number"]
    if abs(found - value) > 1e-9 * max(1.0, abs(value)):
        return [f"{start} its {field} {clip(value)} is not the {clip(found)} at {clip(key)} in {clip(path)}"]
    return []


def _artifact_problems(ev: Evidence, metric_id: str, metric: dict, job: dict) -> list[str]:
    artifact = metric.get("artifact") or {}
    path, digest = str(artifact.get("path", "")), artifact.get("sha256")
    if not digest or not any(o.get("path") == path and o.get("sha256") == digest for o in job["outputs"]):
        return [f"metric {clip(metric_id)} names {clip(path) if path else 'no file'}, which job {clip(job['id'])} did not write"]
    file = inside(ev.root, "exp", job["experiment_id"], path)
    if file is None:
        return [f"metric {clip(metric_id)}: {clip(path)} is no longer in exp/{job['experiment_id']}/"]
    if file.stat().st_size > ARTIFACT_MAX_BYTES:
        return [f"metric {clip(metric_id)}: {clip(path)} is over {ARTIFACT_MAX_BYTES} bytes; record a metric from a small file"]
    data = file.read_bytes()
    if sha256(data) != digest:
        return [f"metric {clip(metric_id)}: {clip(path)} changed after job {clip(job['id'])} wrote it; record it again with atelier metric"]
    try:
        parsed = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):
        return [f"metric {clip(metric_id)}: {clip(path)} is not JSON; a metric is read from a JSON file"]
    return _key_problems(metric_id, path, parsed, {**metric, "artifact": artifact})


def _claim_problems(ev: Evidence) -> list[str]:
    problems = []
    for x in ev.claimed:
        for m in x["metrics"]:
            metric_id = m.get("id") or f"{x['id']}:{m['name']}"
            recorded = ev.metrics.get(metric_id)
            if (recorded is None or not _same(recorded.get("value"), m["value"])
                    or not _same(recorded.get("baseline"), m.get("baseline"))):
                problems.append(f"metric {clip(metric_id)} = {clip(m['value'])} (baseline {clip(m.get('baseline'))}) in results.json "
                                "does not match a metric recorded with atelier metric")
    return problems


def _job_problems(job: dict) -> list[str]:
    problems = []
    if not job["command"]:
        problems.append(f"job {clip(job['id'])} recorded no command")
    unhashed = [str(i.get("path")) for i in job["inputs"] if not i.get("sha256")]
    if unhashed:
        problems.append(f"job {clip(job['id'])} read {clip(', '.join(unhashed))} without recording a hash")
    return problems


def metric_provenance(ev: Evidence) -> list[str]:
    """Check 3: every metric traces to a job, and that job to its command, its input hashes and
    the hash of a file it wrote. In a workspace the file itself is read: it must be unchanged and
    hold the value."""
    problems = _claim_problems(ev)
    described: set[str] = set()  # a job's own problems are said once however many metrics name it
    for metric_id, metric in sorted(ev.metrics.items()):
        job = ev.jobs.get(metric.get("job_id") or "")
        if job is None:
            problems.append(f"metric {clip(metric_id)} names no job that ran")
        elif job["exit_code"] != 0 or job["experiment_id"] != metric.get("experiment_id"):
            problems.append(f"metric {clip(metric_id)} names job {clip(job['id'])}, which failed or belongs to another experiment")
        else:
            if job["id"] not in described:
                described.add(job["id"])
                problems += _job_problems(job)
            if ev.layout == "workspace":
                problems += _artifact_problems(ev, metric_id, metric, job)
            elif not any(o.get("sha256") for o in job["outputs"]):
                problems.append(f"metric {clip(metric_id)}: job {clip(job['id'])} recorded no output file with a hash")
    return problems


def _leaves(value) -> list[float]:
    if isinstance(value, bool):
        return []
    if isinstance(value, (int, float)):
        return [float(value)]
    if isinstance(value, dict):
        return [n for v in value.values() for n in _leaves(v)]
    if isinstance(value, list):
        return [n for v in value for n in _leaves(v)]
    return []


def _recorded_everywhere(ev: Evidence) -> list[float]:
    """Values any paragraph may state: every metric and baseline, the plan's own numbers, and in
    a test run the gains its verdicts were computed from."""
    values = [float(m[k]) for m in ev.metrics.values() for k in ("value", "baseline") if m.get(k) is not None]
    values += _leaves(ev.plan)
    if ev.kind == "test" and not verdicts.rule_problems(ev.plan):
        for verdict in verdicts.compute_all(ev.plan, ev.metrics):
            values += verdict["gains"] + ([verdict["mean_gain"]] if verdict["mean_gain"] is not None else [])
    return values


class _Recorded:
    """The values recorded text can back a number with, as pools that are built once and shared.
    A config that many jobs list, and a source that many paragraphs cite, is read once."""

    def __init__(self, ev: Evidence):
        self.everywhere = numbers.pool(_recorded_everywhere(ev))
        self._configs: dict[str, list[float]] = {}
        self._sources: dict[str, list[float]] = {}
        self._ev = ev
        commands: dict[str, list[float]] = {}
        hashes: dict[str, dict[str, None]] = {}
        for job in ev.jobs.values():
            commands.setdefault(job["experiment_id"], [])
            hashes.setdefault(job["experiment_id"], {})
            if job["exit_code"] != 0:
                continue  # a command that failed set nothing
            commands[job["experiment_id"]] += numbers.recorded(job["command"])
            for item in job["inputs"]:
                hashes[job["experiment_id"]][item.get("sha256") or ""] = None
        self.experiments = {
            e: [numbers.pool(commands[e])] + [self.config(h) for h in hashes[e]] for e in commands
        }
        every = [v for e in commands for v in commands[e]]
        every += [v for h in {h for e in hashes for h in hashes[e]} for v in self.config(h)]
        self.all_experiments = [numbers.pool(every)] if self.experiments else []

    def config(self, digest: str) -> list[float]:
        if digest not in self._configs:
            self._configs[digest] = numbers.pool(numbers.recorded(self._ev.configs.get(digest, "")))
        return self._configs[digest]

    def source(self, source: str) -> list[float]:
        if source not in self._sources:
            sections = (self._ev.reads or {}).get(source, {}).values()
            self._sources[source] = numbers.pool(v for text in sections for v in numbers.recorded(text))
        return self._sources[source]


def _named(experiment: str, paragraph: str) -> bool:
    return re.search(rf"(?<![A-Za-z0-9_]){re.escape(experiment)}(?![A-Za-z0-9_])", paragraph) is not None


_WORD = re.compile(r"[A-Za-z0-9_]+")


def _named_in(experiments, paragraph: str) -> list[str]:
    """The experiments a paragraph names. An id of plain word characters is named when it is one of
    the paragraph's words, which a set answers at once."""
    words = set(_WORD.findall(paragraph))
    return [e for e in experiments if (e in words if _WORD.fullmatch(e) else _named(e, paragraph))]


def _stated_in(ev: Evidence, paragraph: str) -> list[numbers.Stated]:
    """The numbers a paragraph states that need a record. A bundle holds no paper text to look a
    number up in, so there a sentence that cites a source states none: a citation in the next
    sentence does not count."""
    if ev.reads is not None:
        return numbers.stated(paragraph)
    return [n for sentence in numbers.sentences(paragraph) if not numbers.sources(sentence) for n in numbers.stated(sentence)]


def stated_numbers(ev: Evidence) -> list[str]:
    """Checks 5 and 10: a number in the report, in a verdict's prose or in a board post matches a
    recorded value. A paragraph that names experiments may state their settings, and one that
    cites a source may state a number from the parts of that source the run read."""
    recorded = _Recorded(ev)
    problems = []
    for where, text in ev.texts:
        parts = numbers.paragraphs(text)
        for n, paragraph in enumerate(parts, 1):
            found = _stated_in(ev, paragraph)
            if not found:
                continue
            named = _named_in(recorded.experiments, paragraph)
            pools = [recorded.everywhere]
            pools += [p for e in named for p in recorded.experiments[e]] if named else recorded.all_experiments
            pools += [recorded.source(s) for s in dict.fromkeys(numbers.sources(paragraph))]
            pools = [pool for pool in pools if pool]
            place = f"{where}, paragraph {n}" if len(parts) > 1 else where
            problems += [
                f"{place}: {clip(number.text)} matches nothing this run recorded. Write a result as its metric token, such as "
                "[E1:exact_match], and a setting as its command or config has it"
                for number in found if not any(numbers.backed(number, pool) for pool in pools)
            ]
    return problems


def read_past_abstract(ev: Evidence) -> list[str]:
    """Check 6: every cited source was read past its abstract. Section 0 is the abstract."""
    problems = []
    for source in sorted({s for _, text in ev.texts for s in numbers.sources(text)} & set(ev.source_sections)):
        if any(section >= 1 for section in ev.reads.get(source, {})):
            continue
        sections = ev.source_sections[source]
        if sections is not None and sections <= 1:
            problems.append(f"[{clip(source)}] has only its abstract on record, so it cannot be cited")
        else:
            problems.append(f"[{clip(source)}] is cited but was not read past its abstract: run atelier read {clip(source)} --section 1")
    return problems


def _consecutive(sections: dict[int, str]) -> list[str]:
    """The text of each unbroken run of sections, so a quote may cross from one section into the next."""
    runs: list[str] = []
    last = None
    for n in sorted(sections):
        if last is not None and n == last + 1:
            runs[-1] += "\n" + sections[n]
        else:
            runs.append(sections[n])
        last = n
    return runs


def quoted_passages(ev: Evidence) -> list[str]:
    """Check 7: in a paragraph that cites sources, every quoted passage of three words or more
    lies inside text this run read of one of them."""
    problems = []
    runs: dict[str, list[str]] = {}  # each source's text, normalised once however many paragraphs cite it
    for _, text in ev.texts:
        for paragraph in numbers.paragraphs(text):
            cited = list(dict.fromkeys(numbers.sources(paragraph)))
            for source in cited:
                if source not in runs:
                    runs[source] = [_norm(run) for run in _consecutive(ev.reads.get(source, {}))]
            read = [run for source in cited for run in runs[source]]
            for passage in numbers.passages(paragraph) if cited else []:
                if len(passage.split()) >= 3 and not any(_norm(passage) in run for run in read):
                    problems.append(f"\"{clip(_norm(passage))}\" is not in the sections of {clip(', '.join(cited))} this run read: quote it "
                                    f"exactly, read its section with atelier read, or drop the quotation marks")
    return problems


def _explore_problems(ev: Evidence, stated: dict[str, dict]) -> list[str]:
    problems = []
    measured: dict[str, set] = {}
    for e in ev.plan.get("experiments", []):
        if e.get("measures"):
            measured.setdefault(e.get("hypothesis_id"), set()).add(f"{e['id']}:{e['measures']}")
    for planned in ev.plan.get("hypotheses", []):
        hid = planned["id"]
        h = stated.get(hid)
        if h is None:
            problems.append(f"hypothesis {clip(hid)} has no verdict")
            continue
        if h.get("computed"):
            problems.append(f"hypothesis {clip(hid)} is marked computed, but an explore run has no pass rules to compute from")
        if h["verdict"] == "inconclusive":
            if not h["evidence"].strip():
                problems.append(f"hypothesis {clip(hid)} is inconclusive but gives no reason")
            continue
        cited = set(numbers.tokens(h["evidence"]))
        # A sweep records one metric per rank as <measures>_r<rank>, a simulation one per config,
        # and a seeded run one per seed, so the name may carry a "_" suffix.
        wanted = measured.get(hid, set())
        if not cited:
            problems.append(f"hypothesis {clip(hid)} is {clip(h['verdict'])} but its evidence cites no [E#:metric]")
        elif wanted and not any(c == w or c.startswith(w + "_") for c in cited for w in wanted):
            problems.append(f"hypothesis {clip(hid)} must cite {' or '.join(f'[{clip(w)}]' for w in sorted(wanted))}, "
                            "the metric its plan names, or a form of it such as [E1:exact_match_r16]")
    return problems


def _numbers_of_a_rule(ev: Evidence) -> list[str]:
    """In one rule no number is the value of two seeds, and none is the baseline of one seed and
    the value of another. Seeds may share one baseline."""
    problems = []
    for rule in ev.plan["pass_rules"]:
        seeds = verdicts.seeds_of(rule, ev.metrics)
        results: dict[tuple, str] = {}
        for _, metric_id, metric in seeds:
            source = _source(metric, "key")
            owner = results.setdefault(source, metric_id) if source is not None else metric_id
            if owner != metric_id:
                problems.append(f"hypothesis {clip(rule['hypothesis'])}: {clip(owner)} and {clip(metric_id)} were read from the same number "
                                f"({clip(metric['artifact'].get('path'))}, key {clip(source[1])}); read each seed from a key or a file of its own")
        for _, metric_id, metric in seeds:
            source = _source(metric, "baseline_key")
            owner = results.get(source)
            if owner is not None and owner != metric_id:
                problems.append(f"hypothesis {clip(rule['hypothesis'])}: the baseline of {clip(metric_id)} and the value of {clip(owner)} are the same number "
                                f"({clip(metric['artifact'].get('path'))}, key {clip(source[1])}); a number is a seed's result or the baseline, not both")
    return problems


def _test_problems(ev: Evidence, stated: dict[str, dict]) -> list[str]:
    problems = verdicts.rule_problems(ev.plan)
    if problems:
        return problems
    if ev.plan.get("rules_sha256") != verdicts.rules_hash(ev.plan["pass_rules"]):
        return ["the pass rules are not the ones that were approved: their hash differs from the plan's rules_sha256"]
    if ev.layout == "workspace":
        problems += _numbers_of_a_rule(ev)
    for verdict in verdicts.compute_all(ev.plan, ev.metrics):
        hid = verdict["hypothesis_id"]
        h = stated.get(hid)
        if h is None:
            problems.append(f"hypothesis {clip(hid)} has no entry: its computed verdict is {verdict['verdict']}, "
                            "and the run says in its own words what that means")
        elif ev.layout == "bundle" and not (h.get("computed") is True and h["verdict"] == verdict["verdict"]
                                            and h["evidence"] == verdict["evidence"]):
            problems.append(f"the verdict of {clip(hid)} is not the one its pass rule gives, which is {verdict['verdict']}: "
                            f"{verdict['evidence']}")
    return problems


def verdict_rules(ev: Evidence) -> list[str]:
    """Check 8: a test run's verdicts are the ones its pass rules give. An explore run's each cite
    the metric the plan names, or are inconclusive with a reason."""
    if not ev.finished:
        return []
    ids = [h["id"] for h in ev.stated]
    counts = Counter(ids)
    problems = [f"hypothesis {clip(h)} has {counts[h]} entries; give it one" for h in sorted(counts) if counts[h] > 1]
    stated = {h["id"]: h for h in ev.stated}
    return problems + (_test_problems(ev, stated) if ev.kind == "test" else _explore_problems(ev, stated))
