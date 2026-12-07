import pytest

from app import gate, llm
from app.llm import LOWER_IS_BETTER, PlanDraft, check_draft
from app.plans import to_plan

RULE = {
    "hypothesis": "H1",
    "experiment": "E1",
    "metric": "exact_match",
    "compare_to": "base",
    "better": "higher",
    "seeds": 1,
    "supported": {"mean_gain_min": 0.05, "every_seed_improves": True},
    "refuted": {"mean_gain_max": 0.01},
}
DRAFT = {
    "intent": "Find whether fine-tuning beats the base model, by exact match.",
    "hypotheses": [{"id": "H1", "text": "Fine-tuning beats base [S2]"}],
    "experiments": [
        {
            "id": "E1",
            "hypothesis_id": "H1",
            "title": "rank 16",
            "measures": "exact_match",
            "est_gpu_minutes": 3,
        }
    ],
}


def plan(kind="explore", rules=()) -> dict:
    return to_plan(PlanDraft.model_validate({**DRAFT, "pass_rules": list(rules)}), kind).model_dump(
        mode="json"
    )


def test_a_test_plan_keeps_its_rules_and_an_explore_plan_has_none():
    assert plan("test", [RULE])["pass_rules"] == [RULE]
    assert plan("test", [RULE])["kind"] == "test"
    assert plan("explore", [RULE])["pass_rules"] == []


def test_a_draft_for_a_test_run_is_sent_back_when_its_rules_do_not_hold():
    good = PlanDraft.model_validate({**DRAFT, "pass_rules": [RULE]})
    assert check_draft(good, {"S2"}, "test") == []
    none = PlanDraft.model_validate(DRAFT)
    assert check_draft(none, {"S2"}, "test") == [
        "H1 has no pass rule; a test run needs one for every hypothesis"
    ]
    assert check_draft(none, {"S2"}, "explore") == []
    wrong = PlanDraft.model_validate({**DRAFT, "pass_rules": [{**RULE, "metric": "lenient_match"}]})
    assert "the metric must be exact_match" in check_draft(wrong, {"S2"}, "test")[0]


def test_a_rule_with_an_unknown_threshold_is_not_a_rule():
    with pytest.raises(ValueError):
        PlanDraft.model_validate(
            {**DRAFT, "pass_rules": [{**RULE, "supported": {"mean_gain_min": 0.05, "p": 0.01}}]}
        )


def test_drafted_rules_follow_the_direction_of_the_metric_and_skip_what_was_not_measured():
    force = {
        "hypotheses": [{"id": "H1", "text": "x"}, {"id": "H2", "text": "y"}],
        "experiments": [
            {"id": "E1", "hypothesis_id": "H1", "measures": "mean_abs_force"},
            {"id": "E2", "hypothesis_id": "H2", "measures": "seconds_balanced"},
        ],
    }
    metrics = [
        {"id": "E1:mean_abs_force_seed0", "value": 2.9, "baseline": 4.2},
        {"id": "E2:seconds_balanced", "value": 10.0, "baseline": None},
    ]
    (rule,) = gate.draft_rules(force, metrics, LOWER_IS_BETTER)
    assert (rule["hypothesis"], rule["metric"], rule["better"]) == ("H1", "mean_abs_force", "lower")
    assert llm.direction_problems({**force, "pass_rules": [rule]}) == []
    assert rule["supported"]["mean_gain_min"] == 0.65
    # A measured loss still drafts a rule, with the smallest threshold above "refuted".
    worse = [{"id": "E1:mean_abs_force", "value": 4.2, "baseline": 4.2}]
    assert gate.draft_rules(force, worse, LOWER_IS_BETTER)[0]["supported"]["mean_gain_min"] == 0.01
