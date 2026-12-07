import copy

import pytest

from verify import verdicts

RULE = {
    "hypothesis": "H1", "experiment": "E1", "metric": "exact_match", "compare_to": "base", "better": "higher",
    "seeds": 3, "supported": {"mean_gain_min": 0.05, "every_seed_improves": True}, "refuted": {"mean_gain_max": 0.01},
}
PLAN = {
    "kind": "test",
    "hypotheses": [{"id": "H1", "text": "Fine-tuning beats the base model."}],
    "experiments": [{"id": "E1", "hypothesis_id": "H1", "title": "Three seeds", "measures": "exact_match"}],
    "pass_rules": [RULE],
}


def seeds(*pairs, experiment="E1", metric="exact_match"):
    return {f"{experiment}:{metric}_seed{i}": {"value": v, "baseline": b} for i, (v, b) in enumerate(pairs)}


@pytest.mark.parametrize(
    ("metrics", "verdict", "ending"),
    [
        # Each seed gains 0.05 exactly: 0.862 - 0.812 is under 0.05 as binary floats.
        (seeds((0.862, 0.812), (0.87, 0.82), (0.9, 0.85)), "supported",
         "and every seed improved: at or over the 0.05 that supported needs."),
        (seeds((0.9, 0.8), (0.9, 0.8), (0.79, 0.8)), "inconclusive",
         "at or over the 0.05 that supported needs, but seed 2 did not improve."),
        (seeds((0.83, 0.8), (0.83, 0.8), (0.83, 0.8)), "inconclusive",
         "under the 0.05 that supported needs, over the 0.01 that refuted needs."),
        (seeds((0.81, 0.8), (0.81, 0.8), (0.81, 0.8)), "refuted", "at or under the 0.01 that refuted needs."),
        (seeds((0.7, 0.8), (0.9, 0.8), (0.75, 0.8)), "refuted", "at or under the 0.01 that refuted needs."),
        (seeds((0.9, 0.8), (0.9, 0.8)), "inconclusive",
         "Inconclusive, too few seeds: 2 of the 3 seeds the rule asks for were recorded with a baseline "
         "([E1:exact_match_seed0], [E1:exact_match_seed1])."),
        ({}, "inconclusive", "Inconclusive, too few seeds: 0 of the 3 seeds the rule asks for were recorded with a baseline."),
        # A seed with no baseline cannot give a gain, so it does not count.
        ({**seeds((0.9, 0.8), (0.9, 0.8)), "E1:exact_match_seed2": {"value": 0.9, "baseline": None}}, "inconclusive",
         "([E1:exact_match_seed0], [E1:exact_match_seed1])."),
    ],
)
def test_the_verdict_table(metrics, verdict, ending):
    out = verdicts.compute(RULE, metrics)
    assert out["verdict"] == verdict
    assert out["evidence"].endswith(ending), out["evidence"]


def test_lower_is_better_turns_the_gain_around():
    rule = {**RULE, "metric": "mean_abs_force", "better": "lower", "compare_to": "untuned",
            "supported": {"mean_gain_min": 0.5, "every_seed_improves": True}, "refuted": {"mean_gain_max": 0.0}}
    out = verdicts.compute(rule, seeds((2.91, 4.2), (2.88, 4.18), (2.95, 4.22), metric="mean_abs_force"))
    assert out["verdict"] == "supported"
    assert out["evidence"] == (
        "Mean gain 1.287 against untuned over 3 seeds ([E1:mean_abs_force_seed0], [E1:mean_abs_force_seed1], "
        "[E1:mean_abs_force_seed2]), and every seed improved: at or over the 0.5 that supported needs."
    )
    assert out["gains"] == pytest.approx([1.29, 1.3, 1.27])


def test_a_mean_just_under_the_threshold_is_not_shown_as_the_threshold():
    rule = {**RULE, "metric": "success_rate", "compare_to": "untuned",
            "supported": {"mean_gain_min": 1.0, "every_seed_improves": True}, "refuted": {"mean_gain_max": 0.5}}
    out = verdicts.compute(rule, seeds((1.0, 0.0), (0.99996, 0.0), (0.99992, 0.0), metric="success_rate"))
    assert out["verdict"] == "inconclusive"
    assert out["evidence"].startswith("Mean gain 0.99996 against untuned over 3 seeds (")
    assert out["evidence"].endswith("under the 1.0 that supported needs, over the 0.5 that refuted needs.")


def test_more_seeds_than_the_rule_asks_for_all_count():
    # Three seeds gain 0.1 and the fourth loses 0.3, so the mean gain is 0.
    out = verdicts.compute(RULE, seeds((0.9, 0.8), (0.9, 0.8), (0.9, 0.8), (0.5, 0.8)))
    assert out["verdict"] == "refuted" and len(out["gains"]) == 4


def test_one_seed_is_a_seed():
    out = verdicts.compute({**RULE, "seeds": 1}, seeds((0.9, 0.8)))
    assert out["evidence"].startswith("Mean gain 0.1 against base over 1 seed ([E1:exact_match_seed0])")


def test_seeds_come_in_number_order():
    metrics = {f"E1:exact_match_seed{i}": {"value": 0.9, "baseline": 0.8} for i in (10, 2, 0)}
    assert [seed for seed, _, _ in verdicts.seeds_of(RULE, metrics)] == [0, 2, 10]


def test_a_seed_suffix_is_one_plain_whole_number():
    metrics = {f"E1:exact_match_seed{i}": {"value": 0.9, "baseline": 0.8} for i in ("0", "00", "000", "01", "\u00b2", "\u0663", "1")}
    assert [seed for seed, _, _ in verdicts.seeds_of(RULE, metrics)] == [0, 1]


def test_the_hash_does_not_depend_on_key_order():
    shuffled = dict(reversed(list(RULE.items())))
    assert verdicts.rules_hash([RULE]) == verdicts.rules_hash([shuffled])
    assert verdicts.rules_hash([RULE]) != verdicts.rules_hash([{**RULE, "seeds": 4}])
    assert len(verdicts.rules_hash([])) == 64


def changed(**over):
    plan = copy.deepcopy(PLAN)
    plan["pass_rules"][0].update(over)
    return plan


@pytest.mark.parametrize(
    ("plan", "problem"),
    [
        (PLAN, None),
        (changed(metric="exact_match_r16"), None),
        (changed(metric="lenient_match"), "the metric must be exact_match, which E1 measures"),
        (changed(metric="exact_match_seed0"), "name the metric without its seed"),
        (changed(hypothesis="H9"), "'H9' is not a hypothesis of the plan"),
        (changed(experiment="E9"), "'E9' is not an experiment of the plan"),
        (changed(better="more"), "better is 'higher' or 'lower'"),
        (changed(seeds=0), "seeds is a whole number of at least 1"),
        (changed(seeds=True), "seeds is a whole number of at least 1"),
        (changed(compare_to=" "), "compare_to names what each seed's baseline is"),
        (changed(supported={"mean_gain_min": "big"}), "supported needs a numeric mean_gain_min"),
        (changed(supported={"mean_gain_min": 0.05, "p_value": 0.01}), "supported needs a numeric mean_gain_min"),
        (changed(refuted={}), "refuted needs a numeric mean_gain_max"),
        (changed(supported={"mean_gain_min": 0.01}), "mean_gain_min must be above mean_gain_max"),
        ({**PLAN, "pass_rules": [RULE, RULE]}, "H1 has 2 pass rules"),
        ({**PLAN, "pass_rules": []}, "H1 has no pass rule"),
        ({**PLAN, "pass_rules": [{"hypothesis": "H1"}]}, "a rule holds exactly"),
        ({**PLAN, "pass_rules": ["H1"]}, "a rule holds exactly"),
        ({**PLAN, "kind": "explore"}, "an explore run has no pass rules"),
        ({**PLAN, "kind": "explore", "pass_rules": []}, None),
    ],
)
def test_rule_problems(plan, problem):
    found = verdicts.rule_problems(plan)
    if problem is None:
        assert found == []
    else:
        assert any(problem in p for p in found), found


def test_a_test_runs_verdicts_are_computed_and_keep_the_agents_note_where_it_differs():
    metrics = seeds((0.83, 0.8), (0.83, 0.8), (0.83, 0.8))
    stated = [{"id": "H1", "verdict": "supported", "evidence": "It rose on every seed."}]
    (verdict,) = verdicts.final(PLAN, metrics, stated)
    assert verdict["verdict"] == "inconclusive" and verdict["computed"] is True
    assert verdict["agent_note"] == "It rose on every seed."
    agrees = [{"id": "H1", "verdict": "inconclusive", "evidence": "Too small to call."}]
    assert verdicts.final(PLAN, metrics, agrees)[0]["agent_note"] is None
    assert verdicts.final(PLAN, metrics, [])[0]["agent_note"] is None


def test_an_explore_runs_verdicts_are_the_agents_own():
    plan = {**PLAN, "kind": "explore", "pass_rules": []}
    stated = [{"id": "H1", "verdict": "supported", "evidence": "It rose [E1:exact_match]."}]
    assert verdicts.final(plan, {}, stated) == [
        {"hypothesis_id": "H1", "verdict": "supported", "computed": False, "evidence": "It rose [E1:exact_match].", "agent_note": None}
    ]


@pytest.mark.parametrize(("value", "shown"), [("0.99996", "0.99996"), ("1.2866666666666667", "1.287"), ("1", "1"),
                                              ("0.05", "0.05"), ("-0.02", "-0.02"), ("1234.5678", "1235"), ("0.849999999999", "0.849999999999"),
                                              ("0.9999999999999999999996", "1")])
def test_show(value, shown):
    from decimal import Decimal

    assert verdicts.show(Decimal(value)) == shown
