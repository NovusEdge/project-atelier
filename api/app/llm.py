"""Model calls on Verda Inference. Every output is validated before it is stored."""

import re

from pydantic import BaseModel, model_validator
from pydantic_ai import Agent
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

from app.config import get_settings
from app.schemas import Hypothesis, PlannedExperiment, Source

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
_BRACKET = re.compile(r"\[([^\]]*)\]")
_SID = re.compile(r"\bS\d+\b")


class PlanDraft(BaseModel):
    intent: str
    hypotheses: list[Hypothesis]
    experiments: list[PlannedExperiment]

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
        return self


def check_draft(draft: PlanDraft, source_ids: set[str]) -> list[str]:
    """Problems a valid-looking plan can still have: citing sources the user never saw."""
    return [
        f"{h.id} cites [{s}], which is not in the map"
        for h in draft.hypotheses
        for group in _BRACKET.findall(h.text)
        for s in _SID.findall(group)
        if s not in source_ids
    ]


class Relevance(BaseModel):
    scores: list[int]  # one 0-10 score per source, in the order given


def _model(name: str) -> OpenAIChatModel:
    st = get_settings()
    provider = OpenAIProvider(
        base_url=st.verda_inference_base_url, api_key=st.verda_inference_key.get_secret_value()
    )
    return OpenAIChatModel(name, provider=provider)


_LOW = {"openai_reasoning_effort": "low", "max_tokens": 4000, "timeout": 90}
# Reasoning tokens count against max_tokens: a ranks-by-seeds question spent all 4,000 thinking.
_PLAN = {**_LOW, "max_tokens": 16000, "timeout": 180}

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
Cite sources by id, one per bracket, e.g. [S1] [S2], and only ids given.
`measures` is exactly exact_match or lenient_match for LoRA, or one of the four simulation measures.
est_gpu_minutes is an honest estimate."""


async def write_queries(question: str) -> list[str]:
    agent = Agent(
        _model(get_settings().cheap_model),
        output_type=list[str],
        instructions="Write exactly 3 web search queries that find research papers relevant to the question.",
    )
    out = (await agent.run(question, model_settings={**_LOW, "max_tokens": 2000})).output
    return [q for q in out if q.strip()][:3] or [question]


async def make_plan(question: str, sources: list[Source]) -> PlanDraft:
    # PlanDraft's validator sends each rejected draft back with the reason. With pydantic-ai's
    # default single retry, a cart-pole question failed planning on the deployed site, though
    # the same call passed first time locally.
    agent = Agent(
        _model(get_settings().planner_model),
        output_type=PlanDraft,
        instructions=PLANNER_RULES,
        retries=3,
    )
    context = "\n".join(
        f"[{s.id}] {s.title} ({s.read_depth} text): {s.claim} Method: {s.method} Numbers: {s.key_numbers}"
        for s in sources
    )
    prompt = f"Question: {question}\n\nSources:\n{context}"
    draft = (await agent.run(prompt, model_settings=_PLAN)).output
    problems = check_draft(draft, {s.id for s in sources})
    if problems:
        retry = f"{prompt}\n\nYour previous plan had these problems; fix them:\n" + "\n".join(
            problems
        )
        draft = (await agent.run(retry, model_settings=_PLAN)).output
        if check_draft(draft, {s.id for s in sources}):
            raise ValueError("plan cites sources that are not in the map")
    return draft


async def score_relevance(question: str, sources: list[Source]) -> list[int]:
    agent = Agent(
        _model(get_settings().cheap_model),
        output_type=Relevance,
        instructions="Score how directly each source helps answer the question, 0 (unrelated) to 10 (directly answers).",
    )
    listing = "\n".join(f"{i + 1}. {s.title}: {s.claim}" for i, s in enumerate(sources))
    out = (
        await agent.run(
            # Reasoning tokens count against max_tokens: 300 failed before any output.
            f"Question: {question}\n\n{listing}",
            model_settings={**_LOW, "max_tokens": 2000},
        )
    ).output
    return (out.scores + [5] * len(sources))[: len(sources)]
