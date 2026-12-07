"""Pass rules, and the verdicts computed from them.

Standard library only, and no syntax newer than Python 3.8: this file also runs in a workspace.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter
from decimal import Context, Decimal

from .numbers import clip

VERDICTS = ("supported", "refuted", "inconclusive")
_KEYS = {"hypothesis", "experiment", "metric", "compare_to", "better", "seeds", "supported", "refuted"}
MOST_DIGITS = 17  # the most digits a float's repr gives


def rules_hash(rules: list) -> str:
    """The hash an approval freezes. A rule changed afterwards no longer matches it."""
    return hashlib.sha256(json.dumps(rules, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _number(value) -> bool:
    """A finite number. A NaN threshold would fail every comparison, and an infinite one never be met."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _threshold_problems(name: str, rule: dict) -> list[str]:
    supported, refuted = rule["supported"], rule["refuted"]
    if not (isinstance(supported, dict) and _number(supported.get("mean_gain_min"))
            and set(supported) <= {"mean_gain_min", "every_seed_improves"}
            and isinstance(supported.get("every_seed_improves", False), bool)):
        return [f"{name}: supported needs a numeric mean_gain_min, and may set every_seed_improves to true or false"]
    if not (isinstance(refuted, dict) and _number(refuted.get("mean_gain_max")) and set(refuted) == {"mean_gain_max"}):
        return [f"{name}: refuted needs a numeric mean_gain_max and nothing else"]
    if supported["mean_gain_min"] <= refuted["mean_gain_max"]:
        return [f"{name}: mean_gain_min must be above mean_gain_max, or one result would be both supported and refuted"]
    return []


def _rule_problems(name: str, rule, hypotheses: set, experiments: dict[str, dict]) -> list[str]:
    if not isinstance(rule, dict) or set(rule) != _KEYS:
        return [f"{name}: a rule holds exactly {', '.join(sorted(_KEYS))}"]
    problems = []
    if not (isinstance(rule["hypothesis"], str) and isinstance(rule["experiment"], str)):
        return [f"{name}: hypothesis and experiment are the text ids of the plan"]
    if rule["hypothesis"] not in hypotheses:
        problems.append(f"{name}: {clip(rule['hypothesis'])!r} is not a hypothesis of the plan")
    planned = experiments.get(rule["experiment"])
    if planned is None:
        problems.append(f"{name}: {clip(rule['experiment'])!r} is not an experiment of the plan")
    elif planned.get("hypothesis_id") != rule["hypothesis"]:
        problems.append(f"{name}: {clip(rule['experiment'])} tests {clip(planned.get('hypothesis_id'))}, not {clip(rule['hypothesis'])}")
    else:
        measures, metric = str(planned.get("measures")), rule["metric"]
        if not (isinstance(metric, str) and (metric == measures or metric.startswith(measures + "_"))):
            problems.append(f"{name}: the metric must be {clip(measures)}, which {clip(rule['experiment'])} measures, or a form of it such as {clip(measures)}_r16")
        elif "_seed" in metric:
            problems.append(f"{name}: name the metric without its seed; each seed is recorded as {clip(metric.split('_seed')[0])}_seed<n>")
    if rule["better"] not in ("higher", "lower"):
        problems.append(f"{name}: better is 'higher' or 'lower'")
    if not (isinstance(rule["compare_to"], str) and rule["compare_to"].strip()):
        problems.append(f"{name}: compare_to names what each seed's baseline is")
    if not (isinstance(rule["seeds"], int) and not isinstance(rule["seeds"], bool) and rule["seeds"] >= 1):
        problems.append(f"{name}: seeds is a whole number of at least 1")
    return problems + _threshold_problems(name, rule)


def rule_problems(plan: dict) -> list[str]:
    """Why a plan's pass rules cannot be approved. A test run has exactly one rule for each
    hypothesis, and an explore run has none."""
    rules = plan.get("pass_rules") or []
    if plan.get("kind", "explore") != "test":
        return ["an explore run has no pass rules; make it a test run to add them"] if rules else []
    hypotheses = {h["id"] for h in plan.get("hypotheses", [])}
    experiments = {e["id"]: e for e in plan.get("experiments", [])}
    problems = []
    for i, rule in enumerate(rules):
        problems += _rule_problems(f"pass rule {i + 1}", rule, hypotheses, experiments)
    if problems:
        return problems
    ruled = [r["hypothesis"] for r in rules]
    counts = Counter(ruled)
    problems += [f"{clip(h)} has {counts[h]} pass rules; a hypothesis has one" for h in sorted(counts) if counts[h] > 1]
    problems += [f"{clip(h)} has no pass rule; a test run needs one for every hypothesis" for h in sorted(hypotheses - set(ruled))]
    return problems


def _decimal(value) -> Decimal:
    # Through repr, so 0.862 - 0.812 is 0.05 and not the 0.04999999999999993 of binary floats.
    return Decimal(repr(float(value)))


def show(value: Decimal) -> str:
    """Four significant digits, or more when four would print a rounder number than the value is:
    a mean of 0.99996 beside a threshold of 1.0 must not read as 1."""
    digits = 4
    rounded = Context(prec=digits).plus(value)
    while digits < MOST_DIGITS and rounded != value and len(rounded.normalize().as_tuple().digits) < 4:
        digits += 1
        rounded = Context(prec=digits).plus(value)
    return format(rounded.normalize(), "f")


_SEED = re.compile(r"0|[1-9][0-9]*")


def seeds_of(rule: dict, metrics: dict[str, dict]) -> list[tuple]:
    """The rule's metric on each seed that has a baseline, as (seed, metric id, metric), in seed order."""
    prefix = f"{rule['experiment']}:{rule['metric']}_seed"
    found = []
    for metric_id, metric in metrics.items():
        seed = metric_id[len(prefix):]
        if metric_id.startswith(prefix) and _SEED.fullmatch(seed) and metric.get("baseline") is not None:
            found.append((int(seed), metric_id, metric))
    return sorted(found)


def compute(rule: dict, metrics: dict[str, dict]) -> dict:
    """One hypothesis's verdict from its rule and the recorded metrics. A seed's gain is its value
    over its baseline, or under it when lower is better."""
    seeds = seeds_of(rule, metrics)
    cited = ", ".join(f"[{clip(metric_id)}]" for _, metric_id, _ in seeds)
    out = {"hypothesis_id": rule["hypothesis"], "computed": True, "verdict": "inconclusive", "mean_gain": None, "gains": []}
    if len(seeds) < rule["seeds"]:
        have = f" ({cited})" if cited else ""
        out["evidence"] = (f"Inconclusive, too few seeds: {len(seeds)} of the {rule['seeds']} seeds the rule asks for "
                           f"were recorded with a baseline{have}.")
        return out
    sign = 1 if rule["better"] == "higher" else -1
    gains = [sign * (_decimal(m["value"]) - _decimal(m["baseline"])) for _, _, m in seeds]
    mean = sum(gains) / len(gains)
    need, limit = rule["supported"]["mean_gain_min"], rule["refuted"]["mean_gain_max"]
    every = rule["supported"].get("every_seed_improves", False)
    worse = [str(seeds[i][0]) for i, gain in enumerate(gains) if gain <= 0]
    count = f"{len(seeds)} seed{'' if len(seeds) == 1 else 's'}"
    start = f"Mean gain {show(mean)} against {clip(rule['compare_to'])} over {count} ({cited})"
    if mean >= _decimal(need) and not (every and worse):
        out["verdict"] = "supported"
        improved = ", and every seed improved" if every else ""
        out["evidence"] = f"{start}{improved}: at or over the {need} that supported needs."
    elif mean >= _decimal(need):
        out["evidence"] = f"{start}: at or over the {need} that supported needs, but seed {', '.join(worse)} did not improve."
    elif mean <= _decimal(limit):
        out["verdict"] = "refuted"
        out["evidence"] = f"{start}: at or under the {limit} that refuted needs."
    else:
        out["evidence"] = f"{start}: under the {need} that supported needs, over the {limit} that refuted needs."
    out["mean_gain"], out["gains"] = float(mean), [float(g) for g in gains]
    return out


def compute_all(plan: dict, metrics: dict[str, dict]) -> list[dict]:
    return [compute(rule, metrics) for rule in plan.get("pass_rules") or []]


def final(plan: dict, metrics: dict[str, dict], stated: list[dict]) -> list[dict]:
    """The run's verdicts as its record holds them. In a test run they are computed, and the agent's
    own reading is kept as a note where it differs. In an explore run they are the agent's."""
    if plan.get("kind", "explore") != "test":
        return [{"hypothesis_id": h["id"], "verdict": h["verdict"], "computed": False, "evidence": h["evidence"], "agent_note": None}
                for h in stated]
    said = {h["id"]: h for h in stated}
    out = []
    for verdict in compute_all(plan, metrics):
        agent = said.get(verdict["hypothesis_id"])
        differs = agent is not None and agent.get("verdict") != verdict["verdict"]
        out.append({"hypothesis_id": verdict["hypothesis_id"], "verdict": verdict["verdict"], "computed": True,
                    "evidence": verdict["evidence"], "agent_note": agent["evidence"] if differs else None})
    return out
