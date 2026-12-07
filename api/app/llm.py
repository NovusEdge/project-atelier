"""What a plan may hold, the checks it must pass, and the rules a plan is written by."""

import re

from pydantic import BaseModel, model_validator

from app import gate
from app.schemas import Hypothesis, PassRule, PlannedExperiment, PlannedTrack, PlannedVm, RunKind

MAX_PLAN_GPU_MINUTES = 10
# What score.py on the GPU box and the cart-pole template (harness/templates/sim.gd) report; a
# plan measuring anything else cannot be verdicted.
METRICS = (
    "exact_match",
    "lenient_match",
    "seconds_balanced",
    "mean_abs_theta_deg",
    "max_abs_x",
    "mean_abs_force",
)
# The measures of a LoRA experiment, which score on the GPU; the simulation measures run on the CPU.
GPU_METRICS = frozenset({"exact_match", "lenient_match"})
# The measures where a smaller value is the better one. A drafted pass rule takes its direction
# from here.
LOWER_IS_BETTER = frozenset({"mean_abs_theta_deg", "max_abs_x", "mean_abs_force"})
# Boat's sandbox types as vCPUs and GB. A VM keeps VM_RESERVED for Docker and itself; its
# workspaces share the rest.
VM_SIZES = {"small": (2, 4), "default": (4, 8), "large": (8, 16)}
VM_RESERVED = (0.5, 1)
MAX_VMS = 2
MAX_TRACKS = 6
MAX_LIVE_TRACKS = 4
SHARES_PER_GPU = 4
_BRACKET = re.compile(r"\[([^\]]*)\]")
_SID = re.compile(r"\bS\d+\b")


def workspace_capacity(size: str) -> tuple[float, int]:
    cpus, gb = VM_SIZES[size]
    return cpus - VM_RESERVED[0], gb - VM_RESERVED[1]


def _ownership_problems(tracks, experiments) -> list[str]:
    planned = {e.id: e for e in experiments}
    owner: dict[str, str] = {}
    problems = []
    for t in tracks:
        for e in t.experiments:
            if e not in planned:
                problems.append(f"{t.id} runs {e}, which is not an experiment of the plan")
                continue
            if t.gpu_shares == 0 and planned[e].measures in GPU_METRICS:
                problems.append(
                    f"{t.id} holds no GPU share but runs {e}, which is scored on the GPU"
                )
            if e in owner:
                problems.append(f"{e} is in both {owner[e]} and {t.id}")
            else:
                owner[e] = t.id
    problems += [f"no track runs {e}" for e in planned if e not in owner]
    tested: dict[str, list[str]] = {}
    for e, track in owner.items():
        holders = tested.setdefault(planned[e].hypothesis_id, [])
        if track not in holders:
            holders.append(track)
    problems += [
        f"{h} is tested in {' and '.join(ts)}: a hypothesis's experiments run in one track"
        for h, ts in tested.items()
        if len(ts) > 1
    ]
    return problems


def _fit_problems(vms, tracks) -> list[str]:
    problems = []
    for vm in vms:
        on = [t for t in tracks if t.vm == vm.id]
        if not on:
            problems.append(f"no track runs on {vm.id}")
        cpus, gb = workspace_capacity(vm.size)
        # Tenths of a CPU as integers: 1.1 + 1.1 + 1.1 + 0.2 is 3.5000000000000004 as floats.
        asked_tenths, asked_gb = sum(round(t.cpus * 10) for t in on), sum(t.memory_gb for t in on)
        if asked_tenths > round(cpus * 10):
            problems.append(
                f"the tracks on {vm.id} ask for {asked_tenths / 10:g} CPUs; "
                f"a {vm.size} VM gives its workspaces {cpus:g}"
            )
        if asked_gb > gb:
            problems.append(
                f"the tracks on {vm.id} ask for {asked_gb} GB; "
                f"a {vm.size} VM gives its workspaces {gb}"
            )
    held = sum(t.gpu_shares for t in tracks)
    if held > SHARES_PER_GPU:
        problems.append(f"the tracks hold {held} GPU shares at once; the box has {SHARES_PER_GPU}")
    return problems


def compute_problems(vms, tracks, experiments) -> list[str]:
    """What is wrong with a plan's VMs and tracks. A plan that names neither gets the default."""
    if bool(vms) != bool(tracks):
        return ["a plan names its VMs and its tracks together, or neither"]
    if not vms:
        return []
    problems = []
    vm_ids, track_ids = [v.id for v in vms], [t.id for t in tracks]
    if len(set(vm_ids)) < len(vm_ids):
        problems.append("two VMs share an id")
    if len(set(track_ids)) < len(track_ids):
        problems.append("two tracks share an id")
    if len(vms) > MAX_VMS:
        problems.append(f"a run opens at most {MAX_VMS} VMs")
    if len(tracks) > MAX_TRACKS:
        problems.append(f"a run has at most {MAX_TRACKS} tracks")
    problems += [
        f"{t.id} runs on {t.vm}, which the plan does not open" for t in tracks if t.vm not in vm_ids
    ]
    return problems + _ownership_problems(tracks, experiments) + _fit_problems(vms, tracks)


class PlanDraft(BaseModel):
    intent: str
    hypotheses: list[Hypothesis]
    experiments: list[PlannedExperiment]
    pass_rules: list[PassRule] = []
    vms: list[PlannedVm] = []
    tracks: list[PlannedTrack] = []

    @model_validator(mode="after")
    def _consistent(self):
        ids = {h.id for h in self.hypotheses}
        if not self.experiments or any(e.hypothesis_id not in ids for e in self.experiments):
            raise ValueError("every experiment must reference a hypothesis")
        unknown = {e.measures for e in self.experiments} - set(METRICS)
        if unknown:
            raise ValueError(f"experiments may measure only {', '.join(METRICS)}, not {unknown}")
        # Every experiment is scored on the GPU, so even one that only scores the base model
        # needs GPU time; the budget is derived from these estimates.
        if any(e.est_gpu_minutes < 1 for e in self.experiments):
            raise ValueError(
                "every experiment needs at least 1 GPU minute: scoring runs on the GPU"
            )
        if sum(e.est_gpu_minutes for e in self.experiments) > MAX_PLAN_GPU_MINUTES:
            raise ValueError(f"experiments may total at most {MAX_PLAN_GPU_MINUTES} GPU minutes")
        problems = compute_problems(self.vms, self.tracks, self.experiments)
        if problems:
            raise ValueError("; ".join(problems))
        return self


class PlanProposal(PlanDraft):
    """A plan as the lead proposes it and the owner edits it. Limits come from its estimates."""

    kind: RunKind = "explore"


def direction_problems(plan: dict) -> list[str]:
    """Pass rules whose `better` disagrees with the direction of the measure their experiment
    records, which would count a worse result as supported."""
    measures = {e["id"]: e["measures"] for e in plan.get("experiments") or []}
    problems = []
    for rule in plan.get("pass_rules") or []:
        measure = measures.get(rule.get("experiment"))
        if measure is None:
            continue
        want = "lower" if measure in LOWER_IS_BETTER else "higher"
        if rule.get("better") != want:
            problems.append(
                f"{rule.get('hypothesis')}: {measure} is better when {want}, "
                f"but the rule says better is {rule.get('better')}"
            )
    return problems


def check_draft(draft: PlanDraft, source_ids: set[str], kind: str = "explore") -> list[str]:
    """Problems a valid-looking plan can still have: citing sources the user never saw, and in a
    test run, pass rules that do not fit the plan."""
    problems = [
        f"{h.id} cites [{s}], which no lead of this project has read past its abstract"
        for h in draft.hypotheses
        for group in _BRACKET.findall(h.text)
        for s in _SID.findall(group)
        if s not in source_ids
    ]
    if kind == "test":
        plan = {"kind": "test", **draft.model_dump(mode="json")}
        problems += gate.rule_problems(plan) + direction_problems(plan)
    return problems


PLANNER_RULES = """You plan ML experiments that run on one H100 in at most 10 GPU-minutes in total.
Every experiment is a LoRA SFT run of Qwen/Qwen3-0.6B (Halo trainer), scored against the base model
on held-out rows by exact_match or lenient_match.
Measured on the H100 with the template (packing on, sequences of up to 2,048 tokens, batch 2):
4,000 short rows such as AG News headlines pack into about 176 sequences, so one epoch is about
88 steps and trains in about 33 s. One adapter trained for one epoch and scored on 500 rows costs
about 1 GPU-minute; two epochs about 1.5. Longer texts pack into more sequences and more steps.
State training length as epochs with their step count, and make epochs x adapters fit the budget.
A question about control or physical behaviour (balancing, stability, feedback gains, disturbances)
is planned on the cart-pole simulation instead of LoRA: Gym's cart-pole dynamics under a linear
controller with gains on x, x_dot, theta and theta_dot, its force capped at force_max, with a push,
the start angle and the masses as settings. It runs on the CPU in seconds, and on request renders
a 3D video of a run. Each simulation experiment compares one or more named configurations, and
measures seconds_balanced, mean_abs_theta_deg, max_abs_x or mean_abs_force. Give it
est_gpu_minutes 1; it uses none.
Write `intent` in at most two sentences: the question, and which measured result answers it.
Write 1-3 hypotheses of one or two sentences each, and 2-3 experiments.
Cite sources by id, one per bracket, e.g. [S1] [S2], and only sources you read past section 0.
`measures` is exactly exact_match or lenient_match for LoRA, or one of the four simulation measures.
est_gpu_minutes is an honest estimate.
Compute: list `vms` and `tracks`, or leave both out for one VM and one track that runs everything
on the whole GPU. A VM is small (2 CPUs, 4 GB), default (4 CPUs, 8 GB) or large (8 CPUs, 16 GB),
and its workspaces share all but half a CPU and 1 GB of it; a run opens at most 2. A track is one
agent in one workspace: an id T1 to T6, a title, a brief of what its agent does, the experiments it
runs (each experiment in one track, and all experiments of a hypothesis in the same track), its VM,
its cpus and memory_gb, and gpu_shares, the most quarter-GPUs its jobs hold at once (0 to 4); the
tracks' shares add up to at most 4, the one GPU. A track that runs a LoRA experiment (exact_match or
lenient_match) needs at least 1 share; only simulation tracks may hold 0. Make
several tracks only for lines of work that do not wait on each other; at most 4 run at once. Give
every VM and every track a reason. A track's agent is Claude Code (harness claude) unless you give
it pi (harness pi) on one of the session picker's Verda models (model, such as verda:glm-5-4),
which suits a track of simple, repeated jobs. Approving the plan approves exactly this compute."""

TEST_RULES = """
A test run also has `pass_rules`: exactly one for each hypothesis.
A rule names its `hypothesis`, one `experiment` that tests it, and `metric`, which is the name that
experiment measures or a form of it, such as exact_match_r16, never with a _seed suffix.
`compare_to` says in a word or two what the result is compared with, such as "base"; it is another
result than the one measured. `better` is "higher" or "lower". `seeds` is 1: the experiment
templates run one seed.
A gain is the metric minus its baseline, or the baseline minus the metric when lower is better.
`supported.mean_gain_min` is the smallest gain that would support the hypothesis,
`supported.every_seed_improves` is true, and `refuted.mean_gain_max` is the largest gain that would
refute it, below mean_gain_min. Take the thresholds from the sources' numbers where they give any."""
