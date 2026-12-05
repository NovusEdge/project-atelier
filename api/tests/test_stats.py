import pytest

from app import stats


@pytest.mark.parametrize(
    ("passed", "total", "low", "high"),
    [
        (16, 20, 0.58, 0.92),
        (40, 50, 0.67, 0.89),
        (20, 20, 0.84, 1.00),
        (0, 20, 0.00, 0.16),
    ],
)
def test_wilson_interval_matches_published_values(passed, total, low, high):
    assert stats.wilson(passed, total) == pytest.approx((low, high), abs=0.005)


def test_wilson_interval_with_no_cases_spans_everything():
    assert stats.wilson(0, 0) == (0.0, 1.0)


def test_pass_hat_k_is_the_chance_that_k_trials_all_pass():
    # One case with 3 of 4 trials passing: C(3,2)/C(4,2) = 0.5. One case always passing: 1.
    assert stats.pass_hat_k([(3, 4), (4, 4)], k=2) == pytest.approx(0.75)


def test_pass_at_k_is_the_chance_that_any_of_k_trials_passes():
    # 1 of 4 passing: 1 - C(3,2)/C(4,2) = 0.5. 0 of 4 passing: 0.
    assert stats.pass_at_k([(1, 4), (0, 4)], k=2) == pytest.approx(0.25)


def test_pass_hat_k_needs_at_least_k_trials_per_case():
    with pytest.raises(ValueError, match="at least 3 trials"):
        stats.pass_hat_k([(2, 2)], k=3)


def test_paired_comparison_counts_fixed_and_broken_on_shared_cases_only():
    baseline = {"a": False, "b": True, "c": True, "d": False, "only_old": True}
    candidate = {"a": True, "b": False, "c": True, "d": False, "only_new": True}

    paired = stats.compare_paired(baseline, candidate)

    assert (paired.fixed, paired.broken) == (["a"], ["b"])
    assert (paired.both_pass, paired.both_fail) == (1, 1)


def test_mcnemar_exact_p_value_for_nine_fixed_two_broken():
    # Two-sided binomial on 11 discordant pairs: 2 * (1 + 11 + 55) / 2**11.
    assert stats.mcnemar_exact(9, 2) == pytest.approx(0.0654, abs=0.0005)


def test_mcnemar_exact_with_no_discordant_pairs_is_one():
    assert stats.mcnemar_exact(0, 0) == 1.0


def test_judge_rates_report_agreement_on_passes_and_on_failures_separately():
    human = [True, True, True, True, False, False]
    judge = [True, True, True, False, False, True]

    rates = stats.judge_rates(human, judge)

    assert rates.pass_recall == pytest.approx(0.75)
    assert rates.fail_recall == pytest.approx(0.5)


def test_judge_rates_are_undefined_without_examples_of_a_class():
    rates = stats.judge_rates([True, True], [True, False])

    assert rates.fail_recall is None


def test_corrected_pass_rate_recovers_the_true_rate_from_a_biased_judge():
    # True rate 0.6, judge passes 90% of good and 30% of bad outputs: it reports 0.66.
    assert stats.corrected_pass_rate(0.66, pass_recall=0.9, fail_recall=0.7) == pytest.approx(0.6)


def test_corrected_pass_rate_is_undefined_for_a_judge_no_better_than_chance():
    assert stats.corrected_pass_rate(0.5, pass_recall=0.5, fail_recall=0.5) is None
