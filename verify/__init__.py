"""The evidence gate: what a run claims, checked against what it recorded.

    import verify
    problems = verify.check(run_dir)

The folder is a workspace (results.json, report.md and the records `atelier` wrote) or a run
bundle (bundle.json). A bundle holds less, so fewer checks apply to it: no paper text to check
quotes or reading against, and no output files to hash again.

Standard library only, and no syntax newer than Python 3.8: the same files run in a workspace.
"""

from __future__ import annotations

from pathlib import Path

from . import checks, evidence, numbers, verdicts  # noqa: F401 - verify.verdicts is used by callers

_ALL = (
    ("cited-sources", checks.cited_sources),
    ("metric-provenance", checks.metric_provenance),
    ("metric-tokens", checks.metric_tokens),
    ("stated-numbers", checks.stated_numbers),
    ("read-past-abstract", checks.read_past_abstract),
    ("quoted-passages", checks.quoted_passages),
    ("verdict-rules", checks.verdict_rules),
)
_NEEDS_PAPER_TEXT = ("read-past-abstract", "quoted-passages")
WORKSPACE_CHECKS = tuple(name for name, _ in _ALL)
BUNDLE_CHECKS = tuple(name for name, _ in _ALL if name not in _NEEDS_PAPER_TEXT)


def _failed(name: str, error: Exception) -> str:
    return f"{name}: the record could not be checked ({type(error).__name__}: {evidence.clip(error)})"


PROBLEM_MAX = 1000


def check(run_dir) -> list[str]:
    """Every problem with the run in run_dir, or an empty list when it passes. It never raises:
    the folder may be written by an agent that wants a false claim through, so a record that
    cannot be read or a check that fails is a problem too. No problem is longer than
    PROBLEM_MAX characters."""
    return [p if len(p) <= PROBLEM_MAX else p[: PROBLEM_MAX - 3] + "..." for p in _problems(run_dir)]


def _problems(run_dir) -> list[str]:
    try:
        record, problems = evidence.load(Path(run_dir))
    except Exception as e:  # noqa: BLE001 - the gate fails closed on anything
        return [_failed("load", e)]
    if record is None:
        return problems
    applied = BUNDLE_CHECKS if record.layout == "bundle" else WORKSPACE_CHECKS
    for name, run in _ALL:
        if name not in applied:
            continue
        try:
            problems += run(record)
        except Exception as e:  # noqa: BLE001
            problems.append(_failed(name, e))
    return problems
