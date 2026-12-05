"""One project per state, served when SERVE_FIXTURES is on, so the web lane builds before the API is real.

Every value here is placeholder content; titles say so.
"""

from datetime import UTC, datetime, timedelta

from app.schemas import (
    Event,
    ExperimentResult,
    Failure,
    Findings,
    Hypothesis,
    HypothesisVerdict,
    Job,
    JobFile,
    Limits,
    Metric,
    Plan,
    PlannedExperiment,
    Project,
    Provenance,
    Run,
    RunExperiment,
    Source,
)

T0 = datetime(2026, 12, 3, 14, 0, tzinfo=UTC)
QUESTION = (
    "Does sorting training examples from short to long, instead of shuffling them, change how "
    "well a small language model learns to convert units in recipes?"
)

SOURCES = [
    Source(
        id=f"S{i}",
        url=f"https://arxiv.org/abs/2600.{10000 + i}",
        title=f"[fixture] {title}",
        published_at=T0 - timedelta(days=30 * i),
        claim=claim,
        method=method,
        key_numbers=numbers,
        quote=f"[fixture] {claim}",
        fetched_url=f"https://arxiv.org/html/2600.{10000 + i}",
        chars=0 if i == 6 else 41000 + 1000 * i,
        sha256=f"{i:02d}" + "ab" * 31,
        sections_found=["Abstract"]
        if i == 6
        else ["Abstract", "Introduction", "Method", "Results"],
        read_depth="abstract" if i == 6 else "full",
        quote_verified=i != 6,
        relevance=10 - i,
    )
    for i, (title, claim, method, numbers) in enumerate(
        [
            (
                "Ordering training data from easy to hard",
                "Easy-first ordering converges sooner on small tasks.",
                "Two-stage curriculum",
                "20% fewer steps to the target loss",
            ),
            (
                "Does example order matter for fine-tuning?",
                "Gains from ordering fade after one full epoch.",
                "Order sweep on 10 tasks",
                "+0.3 points after one epoch",
            ),
            (
                "Length as a proxy for difficulty",
                "Sequence length predicts difficulty poorly on structured tasks.",
                "Correlation study on 12 tasks",
                "rho = 0.21",
            ),
            (
                "Small models and data order",
                "Sub-1B models are more sensitive to example order.",
                "Qwen and Llama under 1B",
                "1.8-point spread across orders",
            ),
            (
                "Unit conversion as a test of numeric reasoning",
                "Fine-tuned small models reach 90% on cups-to-grams.",
                "Fine-tuning on synthetic recipes",
                "90.3% exact match",
            ),
            (
                "How much data a structured-output task needs",
                "4k examples saturate simple structured-output tasks.",
                "Data scaling 500 to 64k",
                "plateau at 4k",
            ),
            (
                "Chat models as zero-shot converters",
                "Base chat models answer off-format often.",
                "Zero-shot on 8 datasets",
                "41% exact match, 78% lenient",
            ),
            (
                "Learning rates for short fine-tuning runs",
                "A constant 2e-4 stays stable below 1k steps.",
                "Learning-rate sweep",
                "stable at 2e-4",
            ),
        ],
        start=1,
    )
]

PLAN = Plan(
    intent=(
        "Find whether sorting training rows by length changes Qwen3-0.6B's accuracy at "
        "converting recipe units; answered by exact match on 500 held-out rows for the base "
        "model, shuffled order and length-sorted order."
    ),
    limits=Limits(gpu_budget_seconds=564),
    hypotheses=[
        Hypothesis(id="H1", text="Fine-tuning beats the base model on exact match [S7]."),
        Hypothesis(
            id="H2",
            text="Length-sorted order beats shuffled order by more than 2 points [S1] [S4].",
        ),
    ],
    experiments=[
        PlannedExperiment(
            id="E1",
            hypothesis_id="H1",
            title="Shuffled fine-tuning vs base",
            measures="exact match on 500 held-out rows",
            est_gpu_minutes=3,
        ),
        PlannedExperiment(
            id="E2",
            hypothesis_id="H2",
            title="Length-sorted vs shuffled",
            measures="exact match on 500 held-out rows",
            est_gpu_minutes=4,
        ),
    ],
)

E1_METRIC = Metric(
    id="E1:exact_match", name="exact_match", value=0.862, baseline=0.412, job_id="J2"
)
E2_METRIC = Metric(
    id="E2:exact_match", name="exact_match", value=0.874, baseline=0.862, job_id="J4"
)

REPORT = """# Training order on Qwen3-0.6B, recipe unit conversion

The base model answers in the expected format only 41.2% of the time [E1:exact_match], close to what [S7] reports for chat models used zero-shot.

Fine-tuning on 4,000 shuffled rows lifts exact match to 86.2% [E1:exact_match], so H1 is supported.

Sorting the same rows from short to long reaches 87.4% [E2:exact_match], 1.2 points above shuffled order. That is below the 2-point bar in H2, which matches [S2]'s finding that ordering gains fade after a full epoch.

[S4] found sub-1B models more sensitive to order; with one seed per condition this run cannot rule that out.

Next: three seeds per order, and a long-to-short order.
"""

JOBS = [
    Job(
        job_id="J2",
        experiment_id="E1",
        kind="gpu",
        command="halo launch sft config.yaml && python score.py",
        inputs=[
            JobFile(path="config.yaml", sha256="9f2c" + "0" * 60, bytes=1204),
            JobFile(path="data/train.jsonl", sha256=None, bytes=1893340),
        ],
        started_at=T0 + timedelta(minutes=2),
        ended_at=T0 + timedelta(minutes=5, seconds=29),
        exit_code=0,
        gpu_seconds=209.4,
        log_path="exp/E1/gpu-J2.log",
        outputs=[JobFile(path="out/score.json", sha256="41aa" + "0" * 60, bytes=512)],
        log_tail=["{'loss': '0.0412', 'step': 80}", "exact 0.862 lenient 0.901"],
    ),
    Job(
        job_id="J4",
        experiment_id="E2",
        kind="gpu",
        command="halo launch sft config.yaml && python score.py",
        inputs=[
            JobFile(path="config.yaml", sha256="7b1e" + "0" * 60, bytes=1204),
            JobFile(path="data/train.jsonl", sha256=None, bytes=1893340),
        ],
        started_at=T0 + timedelta(minutes=6),
        ended_at=T0 + timedelta(minutes=10, seconds=2),
        exit_code=0,
        gpu_seconds=242.0,
        log_path="exp/E2/gpu-J4.log",
        outputs=[JobFile(path="out/score.json", sha256="c03d" + "0" * 60, bytes=512)],
        log_tail=["{'loss': '0.0388', 'step': 80}", "exact 0.874 lenient 0.905"],
    ),
]

FINDINGS = Findings(
    hypotheses=[
        HypothesisVerdict(
            id="H1",
            verdict="supported",
            evidence="Exact match rose from 0.412 to 0.862 [E1:exact_match], as [S7] predicts.",
        ),
        HypothesisVerdict(
            id="H2",
            verdict="refuted",
            evidence="Length-sorted order gained 1.2 points [E2:exact_match], under the 2-point bar; consistent with [S2].",
        ),
    ],
    experiments=[
        ExperimentResult(id="E1", metrics=[E1_METRIC]),
        ExperimentResult(id="E2", metrics=[E2_METRIC]),
    ],
    report_md=REPORT,
    next_directions=["Three seeds per order.", "Add a long-to-short order."],
    provenance=Provenance(jobs=JOBS, metrics=[E1_METRIC, E2_METRIC]),
)

RUN_RUNNING = Run(
    status="running",
    started_at=T0,
    last_event_at=T0 + timedelta(minutes=7),
    gpu_seconds=290.0,
    gpu_budget_seconds=564,
    experiments=[
        RunExperiment(id="E1", status="done", gpu_seconds=209.4, metrics=[E1_METRIC]),
        RunExperiment(id="E2", status="running", gpu_seconds=80.6),
    ],
)

RUN_DONE = Run(
    status="done",
    started_at=T0,
    ended_at=T0 + timedelta(minutes=11),
    last_event_at=T0 + timedelta(minutes=11),
    gpu_seconds=451.4,
    gpu_budget_seconds=564,
    experiments=[
        RunExperiment(id="E1", status="done", gpu_seconds=209.4, metrics=[E1_METRIC]),
        RunExperiment(id="E2", status="done", gpu_seconds=242.0, metrics=[E2_METRIC]),
    ],
)


def _project(pid: str, status, **extra) -> Project:
    return Project(
        id=pid, question=QUESTION, status=status, created_at=T0 - timedelta(minutes=3), **extra
    )


PROJECTS = {
    p.id: p
    for p in [
        _project("fx-mapping", "mapping", sources=SOURCES[:3]),
        _project("fx-planning", "planning", sources=SOURCES),
        _project("fx-planned", "planned", sources=SOURCES, plan=PLAN),
        _project("fx-running", "running", sources=SOURCES, plan=PLAN, run=RUN_RUNNING),
        _project(
            "fx-done",
            "done",
            sources=SOURCES,
            plan=PLAN,
            run=RUN_DONE,
            findings=FINDINGS,
        ),
        _project(
            "fx-failed",
            "failed",
            sources=[],
            failure=Failure(stage="map", service="keenable", message="fetch timed out after 20 s"),
        ),
    ]
}

_AGENT_LINES = [
    ("text", "Reading the plan: two experiments, E1 (shuffled) and E2 (length-sorted)."),
    ("tool", 'Bash {"command": "ph sources S7"}'),
    ("tool", 'Bash {"command": "mkdir -p exp/E1 && cp templates/* exp/E1/"}'),
    (
        "tool",
        'Edit {"file_path": "exp/E1/config.yaml", "old": "shuffle: false", "new": "shuffle: true"}',
    ),
    (
        "tool",
        'Bash {"command": "ph gpu E1 -- bash -lc \\"python prep_recipes.py data 4000 500 && halo launch sft config.yaml\\""}',
    ),
    ("text", "E1 finished. Recording exact match from out/score.json."),
    (
        "tool",
        'Bash {"command": "ph metric E1 exact_match 0.862 --from out/score.json --baseline 0.412"}',
    ),
    (
        "tool",
        'Bash {"command": "cp -r exp/E1/data exp/E2/ && python sort_by_length.py exp/E2/data/train.jsonl"}',
    ),
]
_RUN_LINES = [
    ("experiment", "J2 started", "E1", "running", None),
    ("heartbeat", "GPU job running", "E1", None, 30.0),
    ("heartbeat", "GPU job running", "E1", None, 60.0),
    ("experiment", "GPU job done (exit 0)", "E1", "done", 209.4),
    ("metric", "exact_match 0.862 vs 0.412", "E1", None, None),
    ("experiment", "J4 started", "E2", "running", None),
    ("heartbeat", "GPU job running", "E2", None, 30.0),
    ("heartbeat", "GPU job running", "E2", None, 60.0),
]


def _events() -> list[Event]:
    events: list[Event] = []
    for i in range(30):
        ts = T0 + timedelta(seconds=15 * i)
        if i % 2 == 0:
            kind, msg = _AGENT_LINES[(i // 2) % len(_AGENT_LINES)]
            events.append(Event(seq=i + 1, ts=ts, source="agent", type=kind, message=msg))
        else:
            kind, msg, exp, status, gpu = _RUN_LINES[(i // 2) % len(_RUN_LINES)]
            metric = kind == "metric"
            events.append(
                Event(
                    seq=i + 1,
                    ts=ts,
                    source="run",
                    type=kind,
                    message=msg,
                    experiment_id=exp,
                    status=status,
                    gpu_seconds=gpu,
                    name="exact_match" if metric else None,
                    value=0.862 if metric else None,
                )
            )
    return events


EVENTS = _events()
