"""Statistics for eval suites of tens to hundreds of cases. Standard library only."""

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from math import comb, sqrt
from statistics import NormalDist, fmean


def wilson(passed: int, total: int, confidence: float = 0.95) -> tuple[float, float]:
    """Wilson score interval for a pass rate.

    The normal approximation under-covers below a few hundred cases and has zero
    width at 0% and 100%, so it is not used here.
    """
    if total == 0:
        return (0.0, 1.0)
    z = NormalDist().inv_cdf(1 - (1 - confidence) / 2)
    rate = passed / total
    denominator = 1 + z**2 / total
    centre = (rate + z**2 / (2 * total)) / denominator
    half = z * sqrt(rate * (1 - rate) / total + z**2 / (4 * total**2)) / denominator
    return (max(0.0, centre - half), min(1.0, centre + half))


def _mean_over_cases(
    outcomes: Iterable[tuple[int, int]], k: int, ways: Callable[[int, int], int]
) -> float:
    shares = []
    for passed, total in outcomes:
        if total < k:
            raise ValueError(f"k={k} needs at least {k} trials per case, got {total}")
        shares.append(ways(passed, total) / comb(total, k))
    return fmean(shares)


def pass_hat_k(outcomes: Iterable[tuple[int, int]], k: int) -> float:
    """Chance that k trials of a case all pass, averaged over cases (tau-bench pass^k).

    `outcomes` holds (passed trials, total trials) per case.
    """
    return _mean_over_cases(outcomes, k, lambda passed, _total: comb(passed, k))


def pass_at_k(outcomes: Iterable[tuple[int, int]], k: int) -> float:
    """Chance that at least one of k trials of a case passes, averaged over cases."""
    return 1 - _mean_over_cases(outcomes, k, lambda passed, total: comb(total - passed, k))


@dataclass(frozen=True)
class Paired:
    """Two runs compared on the cases both contain."""

    fixed: list[str]
    broken: list[str]
    both_pass: int
    both_fail: int


def compare_paired(baseline: Mapping[str, bool], candidate: Mapping[str, bool]) -> Paired:
    shared = sorted(baseline.keys() & candidate.keys())
    return Paired(
        fixed=[case for case in shared if not baseline[case] and candidate[case]],
        broken=[case for case in shared if baseline[case] and not candidate[case]],
        both_pass=sum(baseline[case] and candidate[case] for case in shared),
        both_fail=sum(not baseline[case] and not candidate[case] for case in shared),
    )


def mcnemar_exact(fixed: int, broken: int) -> float:
    """Two-sided p-value that fixed and broken counts differ only by chance."""
    discordant = fixed + broken
    tail = sum(comb(discordant, i) for i in range(min(fixed, broken) + 1)) / 2**discordant
    return min(1.0, 2 * tail)


@dataclass(frozen=True)
class JudgeRates:
    """A judge's verdicts counted against human labels, where True means pass."""

    both_pass: int
    both_fail: int
    judge_pass_human_fail: int
    judge_fail_human_pass: int

    @property
    def pass_recall(self) -> float | None:
        """Share of outputs a human passed that the judge also passed."""
        total = self.both_pass + self.judge_fail_human_pass
        return self.both_pass / total if total else None

    @property
    def fail_recall(self) -> float | None:
        """Share of outputs a human failed that the judge also failed."""
        total = self.both_fail + self.judge_pass_human_fail
        return self.both_fail / total if total else None


def judge_rates(human: Sequence[bool], judge: Sequence[bool]) -> JudgeRates:
    pairs = list(zip(human, judge, strict=True))
    return JudgeRates(
        both_pass=sum(h and j for h, j in pairs),
        both_fail=sum(not h and not j for h, j in pairs),
        judge_pass_human_fail=sum(j and not h for h, j in pairs),
        judge_fail_human_pass=sum(h and not j for h, j in pairs),
    )


def corrected_pass_rate(observed: float, pass_recall: float, fail_recall: float) -> float | None:
    """Rogan-Gladen estimate of the true pass rate behind a judge's observed one.

    None when the two recalls sum to 1 or less: such a judge carries no signal
    and the estimate is undefined.
    """
    signal = pass_recall + fail_recall - 1
    if signal <= 0:
        return None
    return min(1.0, max(0.0, (observed + fail_recall - 1) / signal))
