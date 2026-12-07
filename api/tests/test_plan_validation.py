import pytest
from pydantic import ValidationError

from app import plans
from app.llm import PlanDraft, PlanProposal, check_draft, compute_problems
from app.schemas import PlannedExperiment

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


def test_grouped_citations_are_checked_too():
    draft = PlanDraft.model_validate({**DRAFT, "hypotheses": [{"id": "H1", "text": "x [S1, S9]"}]})
    assert check_draft(draft, {"S1"}) == [
        "H1 cites [S9], which no lead of this project has read past its abstract"
    ]


VM = {"id": "V1", "size": "default", "reason": "Both lines fit one VM."}
TRACKS = [
    {"id": "T1", "title": "Shuffled", "brief": "Train on shuffled rows.", "experiments": ["E1"],
     "vm": "V1", "cpus": 1.5, "memory_gb": 3, "gpu_shares": 2, "reason": "One line."},
    {"id": "T2", "title": "Sorted", "brief": "Train on length-sorted rows.", "experiments": ["E2"],
     "vm": "V1", "cpus": 1.5, "memory_gb": 3, "gpu_shares": 2, "reason": "The other line."},
]  # fmt: skip
# DRAFT tests one hypothesis with both experiments; SPLIT gives E2 a hypothesis of its own, so the
# two experiments may run in two tracks.
SPLIT = {
    **DRAFT,
    "hypotheses": [*DRAFT["hypotheses"], {"id": "H2", "text": "Order matters."}],
    "experiments": [DRAFT["experiments"][0], {**DRAFT["experiments"][1], "hypothesis_id": "H2"}],
}


def _problems(draft: dict) -> list[str]:
    d = PlanProposal.model_validate({**DRAFT, "vms": [], "tracks": []})
    return compute_problems(
        [plans.PlannedVm.model_validate(v) for v in draft.get("vms", [])],
        [plans.PlannedTrack.model_validate(t) for t in draft.get("tracks", [])],
        d.experiments,
    )


def test_a_plan_without_compute_gets_one_vm_and_one_track_on_the_whole_gpu():
    plan = plans.to_plan(PlanProposal.model_validate(DRAFT))
    assert [(v.id, v.size) for v in plan.vms] == [("V1", "default")]
    (track,) = plan.tracks
    assert (track.vm, track.experiments, track.gpu_shares) == ("V1", ["E1", "E2"], 4)
    assert track.reason and plan.vms[0].reason
    assert plans.needs_gpu(plan.model_dump(mode="json"))


def test_a_plan_with_compute_keeps_it():
    plan = plans.to_plan(PlanProposal.model_validate({**SPLIT, "vms": [VM], "tracks": TRACKS}))
    assert [t.id for t in plan.tracks] == ["T1", "T2"] and plan.tracks[1].brief.startswith("Train")


def test_every_experiment_runs_in_exactly_one_track():
    t1 = {**TRACKS[0], "experiments": ["E1", "E2"]}
    assert _problems({"vms": [VM], "tracks": [t1, TRACKS[1]]}) == ["E2 is in both T1 and T2"]
    assert _problems({"vms": [VM], "tracks": [TRACKS[0]]}) == ["no track runs E2"]
    t9 = {**TRACKS[1], "experiments": ["E9"]}
    assert "T2 runs E9, which is not an experiment of the plan" in _problems(
        {"vms": [VM], "tracks": [TRACKS[0], t9]}
    )


def test_a_hypothesis_is_tested_in_one_track():
    # Each track is gated on its own slice of the plan, so a hypothesis split across two tracks
    # would be answered twice and its pass rule would sit in only one of them.
    problems = _problems({"vms": [VM], "tracks": TRACKS})
    assert problems == ["H1 is tested in T1 and T2: a hypothesis's experiments run in one track"]


def test_the_tracks_on_a_vm_must_fit_it():
    big = [{**t, "cpus": 2, "memory_gb": 4} for t in TRACKS]
    d = PlanProposal.model_validate({**SPLIT, "vms": [], "tracks": []})
    problems = compute_problems(
        [plans.PlannedVm.model_validate(VM)],
        [plans.PlannedTrack.model_validate(t) for t in big],
        d.experiments,
    )
    assert problems == [
        "the tracks on V1 ask for 4 CPUs; a default VM gives its workspaces 3.5",
        "the tracks on V1 ask for 8 GB; a default VM gives its workspaces 7",
    ]


def test_vms_and_tracks_come_together_and_name_each_other():
    with pytest.raises(ValidationError, match="names its VMs and its tracks together"):
        PlanProposal.model_validate({**DRAFT, "vms": [VM]})
    orphan = {**TRACKS[0], "vm": "V2", "experiments": ["E1", "E2"]}
    with pytest.raises(ValidationError, match="T1 runs on V2, which the plan does not open"):
        PlanProposal.model_validate({**DRAFT, "vms": [VM], "tracks": [orphan]})


def test_needs_gpu_follows_the_tracks_shares():
    sim = {
        **DRAFT,
        "experiments": [{**e, "measures": "seconds_balanced"} for e in DRAFT["experiments"]],
    }
    no_shares = [{**TRACKS[0], "experiments": ["E1", "E2"], "gpu_shares": 0}]
    plan = plans.to_plan(PlanProposal.model_validate({**sim, "vms": [VM], "tracks": no_shares}))
    assert not plans.needs_gpu(plan.model_dump(mode="json"))


def test_a_track_without_a_gpu_share_may_not_run_a_lora_experiment():
    no_shares = [{**TRACKS[0], "experiments": ["E1", "E2"], "gpu_shares": 0}]
    with pytest.raises(ValidationError, match="T1 holds no GPU share but runs E1"):
        PlanProposal.model_validate({**DRAFT, "vms": [VM], "tracks": no_shares})


def test_cpu_asks_are_summed_without_float_error():
    four = [
        {**TRACKS[0], "id": f"T{i}", "cpus": c, "memory_gb": 1, "gpu_shares": 1}
        | {"experiments": [f"E{i}"]}
        for i, c in enumerate([1.1, 1.1, 1.1, 0.2], start=1)
    ]
    experiments = [
        PlannedExperiment(
            id=f"E{i}", hypothesis_id=f"H{i}", title="x", measures="exact_match", est_gpu_minutes=1
        )
        for i in range(1, 5)
    ]
    problems = compute_problems(
        [plans.PlannedVm.model_validate(VM)],
        [plans.PlannedTrack.model_validate(t) for t in four],
        experiments,
    )
    assert problems == []


def test_the_tracks_may_not_hold_more_shares_than_the_gpu_has():
    more = [{**t, "gpu_shares": 3} for t in TRACKS]
    d = PlanProposal.model_validate({**SPLIT, "vms": [], "tracks": []})
    problems = compute_problems(
        [plans.PlannedVm.model_validate(VM)],
        [plans.PlannedTrack.model_validate(t) for t in more],
        d.experiments,
    )
    assert problems == ["the tracks hold 6 GPU shares at once; the box has 4"]
