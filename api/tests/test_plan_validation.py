import pytest
from pydantic import ValidationError

from app.llm import PlanDraft, check_draft
from app.workflows import to_plan

DRAFT = {
    "intent": "Find whether training order changes accuracy; answered by exact match per order.",
    "hypotheses": [{"id": "H1", "text": "Fine-tuning beats base [S2]"}],
    "experiments": [
        {
            "id": "E1",
            "hypothesis_id": "H1",
            "title": "shuffled",
            "measures": "exact_match",
            "est_gpu_minutes": 3,
        },
        {
            "id": "E2",
            "hypothesis_id": "H1",
            "title": "length-sorted",
            "measures": "exact_match",
            "est_gpu_minutes": 4,
        },
    ],
}


def test_plan_limits_come_from_the_estimates():
    plan = to_plan(PlanDraft.model_validate(DRAFT))
    # 7 estimated GPU minutes: 1.2 * 420 s, plus the minute every run gets.
    assert plan.limits.gpu_budget_seconds == 564
    assert plan.intent.startswith("Find whether")
    assert set(plan.model_dump()) == {"intent", "hypotheses", "experiments", "limits"}


def test_a_simulation_measure_passes_and_an_unknown_one_fails():
    sim_experiments = [{**e, "measures": "seconds_balanced"} for e in DRAFT["experiments"]]
    sim = {**DRAFT, "experiments": sim_experiments}
    assert {e.measures for e in PlanDraft.model_validate(sim).experiments} == {"seconds_balanced"}
    bad = {**DRAFT, "experiments": [{**DRAFT["experiments"][0], "measures": "reward"}]}
    with pytest.raises(ValidationError, match="may measure only"):
        PlanDraft.model_validate(bad)


def test_experiment_must_reference_a_hypothesis():
    bad = {**DRAFT, "experiments": [{**DRAFT["experiments"][0], "hypothesis_id": "H9"}]}
    with pytest.raises(ValidationError):
        PlanDraft.model_validate(bad)


def test_gpu_minutes_capped_at_ten():
    bad = {**DRAFT, "experiments": [{**e, "est_gpu_minutes": 6} for e in DRAFT["experiments"]]}
    with pytest.raises(ValidationError):
        PlanDraft.model_validate(bad)


def test_every_experiment_estimates_at_least_one_gpu_minute():
    # Scoring alone runs on the GPU; a 0 estimate once left a three-experiment run 60 s of GPU.
    bad = {**DRAFT, "experiments": [{**DRAFT["experiments"][0], "est_gpu_minutes": 0}]}
    with pytest.raises(ValidationError, match="at least 1 GPU minute"):
        PlanDraft.model_validate(bad)


def test_draft_may_cite_only_sources_in_the_map():
    draft = PlanDraft.model_validate(
        {**DRAFT, "hypotheses": [{"id": "H1", "text": "see [S2] and [S9]"}]}
    )
    assert check_draft(draft, {"S1", "S2"}) == ["H1 cites [S9], which is not in the map"]
    assert check_draft(PlanDraft.model_validate(DRAFT), {"S2"}) == []


def test_grouped_citations_are_checked_too():
    draft = PlanDraft.model_validate({**DRAFT, "hypotheses": [{"id": "H1", "text": "x [S1, S9]"}]})
    assert check_draft(draft, {"S1"}) == ["H1 cites [S9], which is not in the map"]


def test_experiments_measure_only_metrics_the_gpu_box_reports():
    bad = {**DRAFT, "experiments": [{**DRAFT["experiments"][0], "measures": "effective_rank"}]}
    with pytest.raises(ValidationError):
        PlanDraft.model_validate(bad)
