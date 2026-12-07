"""Writes the example runs: four small bundles, each one a case the web app and the validator
must handle. Nothing in them was measured, and each says so: its origin is "example" and its
question starts with "Example:".

    python bundle/examples.py RUNS_DIR

The media in bundle/example_media/ are a test pattern, made once with:

    ffmpeg -f lavfi -i testsrc=duration=3:size=320x180:rate=10 -c:v libx264 -preset veryslow \
        -crf 32 -pix_fmt yuv420p -movflags +faststart -an -map_metadata -1 rollout.mp4
    ffmpeg -f lavfi -i testsrc=size=320x180:rate=10 -frames:v 1 -update 1 -map_metadata -1 first-frame.png
"""

import hashlib
import json
import shutil
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

MEDIA = Path(__file__).parent / "example_media"
LEAD = "example-lead-model"
AGENT = "example-agent-model"
LIMITS = {
    "gpu_budget_seconds": 600,
    "cpu_job_seconds": 600,
    "jobs_per_experiment": 3,
    "identical_failures": 2,
    "agent_turns": 60,
    "wall_clock_seconds": 1500,
    "no_progress_seconds": 480,
}
JOB_LABEL = {"gpu": "GPU", "cpu": "CPU", "sim": "simulation"}
PASSED = "results and report passed the provenance and citation checks"
# The rule in api/app/sources.py: a stored text longer than this counts as read in full.
FULL_TEXT_CHARS = 15000
# The record is built from these events, so only compute() sends them.
RECORD_KINDS = {"experiment", "heartbeat", "metric"}

EPISODES_PY = '''"""Example code listed by the example test run. It was never run."""
import argparse

parser = argparse.ArgumentParser()
parser.add_argument("--controller", default="tuned")
parser.add_argument("--episodes", type=int, default=25000)
parser.add_argument("--seed", type=int, default=0)
parser.add_argument("--measure", default="success")
print(parser.parse_args())
'''

# The contents of each example's code/ files, by their path in the bundle.
CODE = {"code/episodes.py": EPISODES_PY}


def sha(data: str | bytes) -> str:
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode()).hexdigest()


def file(path: str, content: str) -> dict:
    """A job's input or output, hashed from the content given here."""
    return {"path": path, "sha256": sha(content), "bytes": len(content.encode())}


def media_file(path: str, name: str) -> dict:
    """A file a job wrote, hashed from the committed media file of that name."""
    data = (MEDIA / name).read_bytes()
    return {"path": path, "sha256": sha(data), "bytes": len(data)}


def source(n: int, title: str, quote: str, *, chars: int, verified: bool = True) -> dict:
    """A source the run read. `chars` and `sha256` describe the text the run stored. For an
    example that text is the quote repeated to the given length, or filler when the quote was
    not found in it."""
    passage = quote if verified else "An example text that does not hold the quoted passage."
    text = ((passage + " ") * (chars // len(passage) + 1))[:chars]
    return {
        "id": f"S{n}",
        "url": f"https://example.org/sources/{n}",
        "title": title,
        "quote": quote,
        "quote_verified": verified,
        "chars": chars,
        "sha256": sha(text),
        "read_depth": "full" if chars > FULL_TEXT_CHARS else "abstract",
    }


def verdict(hypothesis: str, outcome: str, evidence: str, *, computed: bool = False, note: str | None = None) -> dict:
    return {"hypothesis_id": hypothesis, "verdict": outcome, "computed": computed, "evidence": evidence, "agent_note": note}


class Run:
    """One example run being put together. Its record is built from the same calls as its events,
    so the two cannot disagree. Calls go in the order things happen: an event keeps the place it
    was added at."""

    def __init__(self, run_id: str, started: datetime):
        self.id = run_id
        self.started = started
        self.events: list[dict] = []
        self.jobs: list[dict] = []
        self.metrics: list[dict] = []
        self.experiments: dict[str, dict] = {}

    def at(self, seconds: float) -> str:
        return (self.started + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _event(self, seconds: float, source: str, kind: str, message: str, track: str | None = "T1", **extra) -> None:
        ts = self.at(seconds)
        assert not self.events or ts >= self.events[-1]["ts"], f"{kind} at {ts} is before the event it follows"
        event = {"schema_version": 1, "seq": len(self.events) + 1, "ts": ts, "track": track}
        self.events.append({**event, "source": source, "type": kind, "message": message, **extra})

    def say(self, seconds: float, source: str, kind: str, message: str, track: str | None = "T1", **extra) -> None:
        """An event the record is not built from: agent text, a tool call, an error, the end."""
        assert kind not in RECORD_KINDS, f"{kind} events come from compute(), which also writes the record"
        self._event(seconds, source, kind, message, track, **extra)

    def _job(self, experiment: str, kind: str, command: str, begin: float, end: float, **fields) -> str:
        job_id = f"J{len(self.jobs) + 1}"
        job = {"id": job_id, "experiment_id": experiment, "track_id": "T1", "kind": kind, "command": command}
        job |= {"inputs": [], "outputs": [], "exit_code": 0, "gpu_seconds": 0.0}
        job |= {"started_at": self.at(begin), "ended_at": self.at(end), "log_tail": []}
        self.jobs.append(job | fields)
        return job_id

    def web(self, seconds: float, command: str, found: str) -> None:
        """A web call. It is stored as a job whose experiment is "web", which is no experiment."""
        job_id = self._job("web", "web", command, seconds, seconds + 1)
        self.say(seconds + 1, "web", "web", f"{job_id} {command}: {found}", job_id=job_id)

    def compute(
        self, experiment: str, kind: str, command: str, begin: float, end: float, *,
        gpu: float = 0.0, exit_code: int = 0, metrics: tuple = (), inputs: tuple = (), outputs: tuple = (), log: tuple = (),
    ) -> str:
        """A job from its start to its end: the job record, the events it sends and its metrics."""
        job_id = self._job(
            experiment, kind, command, begin, end,
            inputs=list(inputs), outputs=list(outputs), exit_code=exit_code, gpu_seconds=gpu, log_tail=list(log),
        )
        ids = {"experiment_id": experiment, "job_id": job_id}
        label = JOB_LABEL[kind]
        self._event(begin, "run", "experiment", f"{job_id} {label} job started: {command}", status="running", **ids)
        if kind == "gpu":
            for beat in range(30, int(end - begin), 30):
                self._event(begin + beat, "run", "heartbeat", "GPU job running", gpu_seconds=float(beat), **ids)
        status = "done" if exit_code == 0 else "failed"
        self._event(end, "run", "experiment", f"{job_id} {label} job {status} (exit {exit_code})", status=status, gpu_seconds=gpu, **ids)
        for name, value, baseline in metrics:
            versus = "" if baseline is None else f" vs {baseline}"
            self._event(end, "run", "metric", f"{name} {value}{versus}", name=name, value=value, **ids)
            metric = {"id": f"{experiment}:{name}", "experiment_id": experiment, "name": name}
            self.metrics.append(metric | {"value": value, "baseline": baseline, "job_id": job_id})
        record = self.experiments.setdefault(experiment, {"id": experiment, "track_id": "T1", "gpu_seconds": 0.0})
        record["status"] = status
        record["gpu_seconds"] = round(record["gpu_seconds"] + gpu, 1)
        return job_id

    def bundle(
        self, *, kind: str, question: str, ended: float, sources: list, hypotheses: list, experiments: list,
        intent: str, verdicts: list, report: str, tokens: tuple, rules: tuple = (), gpu_shares: int = 0,
        status: str = "done", failure: dict | None = None, agent_model: str | None = AGENT,
        next_directions: tuple = (), board: tuple = (), decisions: tuple = (), samples: tuple = (), media: tuple = (),
        code: tuple[str, ...] = (),
    ) -> dict:
        rules = list(rules)
        plan = {
            "version": 1,
            "approved_at": self.at(0),
            # The hash of the rules as approved. A rule changed later would not match it.
            "rules_sha256": sha(json.dumps(rules, sort_keys=True, separators=(",", ":"))) if rules else None,
            "intent": intent,
            "hypotheses": [{"id": h, "text": text} for h, text in hypotheses],
            "experiments": [
                {"id": e, "hypothesis_id": h, "title": title, "measures": measures, "est_gpu_minutes": minutes}
                for e, h, title, measures, minutes in experiments
            ],
            "pass_rules": rules,
            "compute": {"vms": [], "gpu_shares": gpu_shares},
            "limits": LIMITS,
        }
        track = {"id": "T1", "title": "Single agent", "status": status, "workspace": None}
        track["agent"] = {"harness": "example-harness", "model": agent_model}
        files = [
            {"experiment_id": experiment, "name": name} | media_file(f"media/{experiment}-{name}", name) | {"job_id": job_id}
            for experiment, name, job_id in media
        ]
        usage = {
            "gpu_seconds": round(sum(job["gpu_seconds"] for job in self.jobs), 1),
            "web_calls": sum(job["kind"] == "web" for job in self.jobs),
            "tokens_in": tokens[0],
            "tokens_out": tokens[1],
            "wall_seconds": float(ended),
        }
        return {
            "schema_version": 1,
            "id": self.id,
            "origin": "example",
            "kind": kind,
            "project": {"name": "Examples"},
            "question": question,
            "status": status,
            "created_at": self.at(-60),
            "started_at": self.at(0),
            "ended_at": self.at(ended),
            "failure": failure,
            "models": {"lead": LEAD, "agents": [agent_model] if agent_model else []},
            "harness_version": "atelier@example",
            "sources": sources,
            "plan": plan,
            "tracks": [track],
            "experiments": list(self.experiments.values()),
            "jobs": self.jobs,
            "metrics": self.metrics,
            "verdicts": verdicts,
            "report_md": report,
            "next_directions": list(next_directions),
            "board": list(board),
            "decisions": list(decisions),
            "samples": list(samples),
            "usage": usage,
            "media": files,
            "license": None,
            "node": None,
            "fork_of": None,
            "reproduces": None,
            "reproduction": None,
            "code": [file(path, CODE[path]) for path in code],
        }


EXPLORE_REPORT = """\
# Example: a wider hidden layer

This is an example run. Nothing in it was measured: the numbers were written by hand to show what a run's record holds.

## What was asked

Whether a wider hidden layer lowers the validation loss of a small classifier. One source says width helps up to a point [S1], and another says a third layer helps only when the training set is large [S2].

## What the run found

| Experiment | Change | Validation loss |
|---|---|---|
| E1, seed 0 | width 256 | [E1:val_loss_seed0] |
| E1, seed 1 | width 256 | [E1:val_loss_seed1] |
| E2 | a third layer | [E2:val_loss] |

Width helped on both seeds. The third layer did not: its loss is above the baseline of 0.53.

E3 rendered a clip and a still [E3:frames_rendered]. In this example both are a test pattern.

## Limits

Two seeds are few. A citation written as code, such as `atelier cite [S1]`, stays as text.
"""


def explore() -> tuple[dict, list[dict]]:
    """A full explore run: seeds, metrics with baselines, GPU jobs, media, a verdict of each kind."""
    run = Run("2026-12-01-example-explore", datetime(2026, 12, 1, 10, 1, tzinfo=UTC))
    wide = [file("E1/config.yaml", "hidden: 256\nlayers: 2\nepochs: 3\n")]
    deep = [file("E2/config.yaml", "hidden: 128\nlayers: 3\nepochs: 3\n")]
    # A bundle holds each job's command and not its config file, so the settings a report states
    # are written into the command.
    train = "python train.py --hidden 256 --layers 2 --seed"
    train_deep = "python train.py --hidden 128 --layers 3 --seed"

    run.say(0, "lead", "text", "The plan is approved. One agent on track T1 runs the three experiments.", track=None)
    run.say(2, "agent", "tool", '{"command": "cat plan.json; atelier sources"}', name="Bash")
    run.web(5, "atelier web search 'hidden layer width small classifier' --n 5", "5 results")
    run.say(8, "agent", "text", "Two sources bear on width. I start E1 on two seeds.")
    run.compute(
        "E1", "gpu", f"{train} 0", 10, 60, gpu=48.6, metrics=[("val_loss_seed0", 0.412, 0.53)], inputs=wide,
        outputs=[file("E1/out/seed0/metrics.json", '{"val_loss": 0.412}')], log=["epoch 3 val_loss 0.412"],
    )
    run.say(62, "agent", "text", "Seed 0 is under the baseline. Seed 1 next.")
    run.compute(
        "E1", "gpu", f"{train} 1", 64, 110, gpu=44.9, metrics=[("val_loss_seed1", 0.405, 0.527)], inputs=wide,
        outputs=[file("E1/out/seed1/metrics.json", '{"val_loss": 0.405}')], log=["epoch 3 val_loss 0.405"],
    )
    run.say(112, "agent", "tool", '{"command": "atelier gpu E2 -- python train.py --hidden 128 --layers 3 --seed 0"}', name="Bash")
    run.compute(
        "E2", "gpu", f"{train_deep} 0", 114, 176, gpu=61.5, metrics=[("val_loss", 0.598, 0.53)], inputs=deep,
        outputs=[file("E2/out/seed0/metrics.json", '{"val_loss": 0.598}')], log=["epoch 3 val_loss 0.598"],
    )
    render = run.compute(
        "E3", "cpu", "python render.py --frames 30 --out out", 180, 200, metrics=[("frames_rendered", 30, None)],
        outputs=[media_file("E3/out/rollout.mp4", "rollout.mp4"), media_file("E3/out/first-frame.png", "first-frame.png")],
        log=["wrote out/rollout.mp4", "wrote out/first-frame.png"],
    )
    run.say(205, "agent", "text", "All three experiments are done. I am writing the report.")
    run.say(230, "agent", "tool", "report.md", name="Write")
    run.say(240, "run", "finished", PASSED)
    run.say(245, "agent", "result", "agent finished")
    run.say(246, "run", "done", "agent exited")

    bundle = run.bundle(
        kind="explore",
        question="Example: does a wider hidden layer lower the validation loss of a small classifier?",
        ended=250,
        sources=[
            source(1, "Example source: width and validation loss",
                   "An example passage: widening the hidden layer lowered validation loss until the layer held 512 units.", chars=18400),
            source(2, "Example source: when a third layer helps",
                   "An example passage: a third layer helped only when the training set was large.", chars=16050),
            source(3, "Example source: a survey of small classifiers",
                   "An example passage that the run did not find in the text it read.", chars=2400, verified=False),
        ],
        intent="Find whether width or depth lowers validation loss more, by training each change against a baseline of width 128 and two layers.",
        hypotheses=[
            ("H1", "Doubling the hidden width lowers validation loss [S1]."),
            ("H2", "A third layer lowers validation loss further [S2]."),
            ("H3", "The wider model's predictions look smoother in a rendered clip."),
        ],
        experiments=[
            ("E1", "H1", "Width 256 against width 128, two seeds", "val_loss", 2),
            ("E2", "H2", "Three layers against two", "val_loss", 2),
            ("E3", "H3", "Render a clip and a still", "frames_rendered", 0),
        ],
        gpu_shares=1,
        verdicts=[
            verdict("H1", "supported", "Validation loss fell on both seeds: from 0.53 to [E1:val_loss_seed0] and from 0.527 to [E1:val_loss_seed1]."),
            verdict("H2", "refuted", "The third layer raised validation loss from 0.53 to [E2:val_loss]."),
            verdict("H3", "inconclusive", "The clip and the still were rendered [E3:frames_rendered], but looking at them is not a measurement."),
        ],
        report=EXPLORE_REPORT,
        next_directions=["Repeat E1 on five seeds.", "Try a width of 512, where the first source says the gain stops."],
        board=[{"id": "B1", "ts": run.at(111), "track_id": "T1", "kind": "finding", "text": "Width 256 beats width 128 on both seeds.", "to": None}],
        decisions=[{"ts": run.at(0), "tool": "start_agent", "reason": "Three small experiments fit one agent.", "detail": {"track": "T1"}}],
        samples=[{"prompt": "A point at (0.2, 0.8)", "answers": {"width 128": "class A", "width 256": "class B"}}],
        media=[("E3", "rollout.mp4", render), ("E3", "first-frame.png", render)],
        tokens=(48210, 6120),
    )
    return bundle, run.events


WEB_ONLY_REPORT = """\
# Example: a run that only read

This is an example run. Nothing in it was measured.

Both sources order their training data by difficulty and report a gain [S1] [S2]. Each used a dataset this run did not have, so neither planned experiment was started. The question stays open.
"""


def web_only() -> tuple[dict, list[dict]]:
    """A run with only web calls: no experiment record, and planned experiments that never started."""
    run = Run("2026-12-01-example-web-only", datetime(2026, 12, 1, 11, 1, tzinfo=UTC))
    run.say(0, "agent", "tool", '{"command": "cat plan.json"}', name="Bash")
    run.web(3, "atelier web search 'curriculum order small language models' --n 5", "5 results")
    # Each fetch reports the size its source records. Both texts are too short to count as read in full.
    sizes = {1: 4210, 2: 3870}
    run.web(7, "atelier web fetch https://example.org/sources/1", f"{sizes[1]:,} characters")
    run.web(11, "atelier web fetch https://example.org/sources/2", f"{sizes[2]:,} characters")
    run.say(16, "agent", "text", "Both sources train on a dataset this run does not have. I will not start E1 or E2.")
    run.say(24, "agent", "tool", "report.md", name="Write")
    run.say(26, "run", "finished", PASSED)
    run.say(28, "agent", "result", "agent finished")
    run.say(29, "run", "done", "agent exited")

    unrun = "No experiment ran, so nothing was measured."
    bundle = run.bundle(
        kind="explore",
        question="Example: does the order of training examples matter for a small language model?",
        ended=30,
        sources=[
            source(1, "Example source: easy examples first", "An example passage: training on short sentences first lowered the final loss.", chars=sizes[1]),
            source(2, "Example source: order by length", "An example passage: ordering by length helped only in the first epoch.", chars=sizes[2]),
        ],
        intent="Find whether ordering the training data by difficulty changes the final loss.",
        hypotheses=[
            ("H1", "Easy examples first lowers the final loss [S1]."),
            ("H2", "The gain is gone after the first epoch [S2]."),
        ],
        experiments=[
            ("E1", "H1", "Ordered against shuffled, one epoch", "val_loss", 3),
            ("E2", "H2", "Ordered against shuffled, three epochs", "val_loss", 6),
        ],
        verdicts=[verdict("H1", "inconclusive", unrun), verdict("H2", "inconclusive", unrun)],
        report=WEB_ONLY_REPORT,
        next_directions=["Run E1 once a dataset is at hand."],
        tokens=(21400, 1900),
    )
    return bundle, run.events


TEST_REPORT = """\
# Example: a test run with pass rules

This is an example run. Nothing in it was measured.

The pass rules were frozen when the plan was approved, and the verdicts below were computed from them.

- H1 is inconclusive. Of the 25000 episodes of each seed in E1, the tuned controller balanced the pole in a share of [E1:success_rate_seed0], [E1:success_rate_seed1] and [E1:success_rate_seed2]. The rule asks for a mean gain of 1.0 over a controller that never balances.
- H2 is supported. In E2 the mean force was [E2:mean_abs_force_seed0], [E2:mean_abs_force_seed1] and [E2:mean_abs_force_seed2], under the untuned controller's on every seed.

The method follows the one source [S1].
"""


def with_pass_rules() -> tuple[dict, list[dict]]:
    """A test run: pass rules, computed verdicts, and a metric just under the threshold of its rule."""
    run = Run("2026-12-01-example-test", datetime(2026, 12, 1, 12, 1, tzinfo=UTC))
    rules = [
        {
            "hypothesis": "H1", "experiment": "E1", "metric": "success_rate", "compare_to": "untuned", "better": "higher",
            "seeds": 3, "supported": {"mean_gain_min": 1.0, "every_seed_improves": True}, "refuted": {"mean_gain_max": 0.5},
        },
        {
            "hypothesis": "H2", "experiment": "E2", "metric": "mean_abs_force", "compare_to": "untuned", "better": "lower",
            "seeds": 3, "supported": {"mean_gain_min": 0.5, "every_seed_improves": True}, "refuted": {"mean_gain_max": 0.0},
        },
    ]
    episodes = "python episodes.py --controller tuned --episodes 25000 --seed"

    run.say(0, "lead", "approved", "The plan is approved and its pass rules are frozen.", track=None)
    run.say(2, "agent", "tool", '{"command": "cat plan.json"}', name="Bash")
    # 25,000, 24,999 and 24,998 of 25,000 episodes: the mean gain is 0.99996, just under the 1.0 of the rule.
    for seed, rate in enumerate((1.0, 0.99996, 0.99992)):
        begin = 5 + 21 * seed
        run.compute(
            "E1", "sim", f"{episodes} {seed}", begin, begin + 20,
            metrics=[(f"success_rate_seed{seed}", rate, 0.0)], inputs=[file("episodes.py", EPISODES_PY)],
            outputs=[file(f"E1/out/seed{seed}.json", json.dumps({"success_rate": rate, "untuned": 0.0}))],
        )
    run.say(72, "agent", "text", "A few episodes fell on two of the seeds. E2 next.")
    for seed, (force, untuned) in enumerate(((2.91, 4.2), (2.88, 4.18), (2.95, 4.22))):
        begin = 75 + 21 * seed
        run.compute(
            "E2", "sim", f"{episodes} {seed} --measure force", begin, begin + 20,
            metrics=[(f"mean_abs_force_seed{seed}", force, untuned)], inputs=[file("episodes.py", EPISODES_PY)],
            outputs=[file(f"E2/out/seed{seed}.json", json.dumps({"mean_abs_force": force, "untuned": untuned}))],
        )
    run.say(144, "agent", "tool", "report.md", name="Write")
    run.say(150, "run", "finished", PASSED)
    run.say(152, "agent", "result", "agent finished")
    run.say(153, "run", "done", "agent exited")

    bundle = run.bundle(
        kind="test",
        question="Example: does the tuned controller balance the pole in every episode?",
        ended=155,
        sources=[source(1, "Example source: tuning a balance controller", "An example passage: a derivative term removed the falls seen with a proportional term alone.", chars=17200)],
        intent="Test the tuned controller against the untuned one over 25,000 simulated episodes on each of three seeds.",
        hypotheses=[
            ("H1", "The tuned controller balances the pole in every episode, where the untuned one never does [S1]."),
            ("H2", "The tuned controller uses less force."),
        ],
        experiments=[
            ("E1", "H1", "Share of episodes balanced, three seeds", "success_rate", 0),
            ("E2", "H2", "Mean force, three seeds", "mean_abs_force", 0),
        ],
        rules=rules,
        verdicts=[
            # The evidence of a computed verdict is the verdict calculator's own sentence. The gate
            # fails this example if the two drift apart.
            verdict(
                "H1", "inconclusive",
                "Mean gain 0.99996 against untuned over 3 seeds ([E1:success_rate_seed0], [E1:success_rate_seed1], "
                "[E1:success_rate_seed2]): under the 1.0 that supported needs, over the 0.5 that refuted needs.",
                computed=True, note="A few episodes fell on two of the seeds. In practice the controller holds, but the rule asks for every episode.",
            ),
            verdict(
                "H2", "supported",
                "Mean gain 1.287 against untuned over 3 seeds ([E2:mean_abs_force_seed0], [E2:mean_abs_force_seed1], "
                "[E2:mean_abs_force_seed2]), and every seed improved: at or over the 0.5 that supported needs.",
                computed=True,
            ),
        ],
        report=TEST_REPORT,
        next_directions=["Look at the three episodes that fell."],
        tokens=(30550, 2480),
        code=("code/episodes.py",),
    )
    return bundle, run.events


def failed() -> tuple[dict, list[dict]]:
    """A failed run: a job that exits 1 twice, a run the harness stops, and no report."""
    run = Run("2026-12-01-example-failed", datetime(2026, 12, 1, 13, 1, tzinfo=UTC))
    command = "python train.py --smoothing 0.1 --batch 4096"
    memory = "RuntimeError: CUDA out of memory"
    stop = "stopped after 2 identical failures of E1"

    run.say(0, "agent", "tool", '{"command": "cat plan.json"}', name="Bash")
    first = run.compute("E1", "gpu", command, 4, 17, gpu=12.4, exit_code=1, log=[memory])
    run.say(17, "run", "error", f"{first} failed: {memory}", experiment_id="E1", job_id=first)
    run.say(20, "agent", "text", "Out of memory at batch 4096. I run it once more to see whether it repeats.")
    second = run.compute("E1", "gpu", command, 22, 34, gpu=11.9, exit_code=1, log=[memory])
    run.say(34, "run", "error", f"{second} failed: {memory}", experiment_id="E1", job_id=second)
    run.say(35, "run", "error", stop)
    run.say(36, "run", "done", "agent stopped")

    bundle = run.bundle(
        kind="explore",
        question="Example: does label smoothing help when the training set is tiny?",
        ended=37,
        status="failed",
        failure={"stage": "run", "service": "harness", "message": stop},
        sources=[],
        intent="Find whether label smoothing lowers validation loss on 500 training examples.",
        hypotheses=[("H1", "Label smoothing of 0.1 lowers validation loss."), ("H2", "The gain grows with more smoothing.")],
        experiments=[
            ("E1", "H1", "Smoothing 0.1 against none", "val_loss", 2),
            ("E2", "H2", "Smoothing 0.2 against 0.1", "val_loss", 2),
        ],
        gpu_shares=1,
        verdicts=[],
        report="",
        # The run was stopped before the agent reported what it used.
        agent_model=None,
        tokens=(None, None),
    )
    return bundle, run.events


def write(out_dir: Path) -> list[str]:
    """Writes every example run into out_dir, replacing any earlier copy, and returns their ids."""
    ids = []
    for bundle, events in (explore(), web_only(), with_pass_rules(), failed()):
        run_dir = out_dir / bundle["id"]
        if run_dir.exists():
            shutil.rmtree(run_dir)
        run_dir.mkdir(parents=True)
        (run_dir / "bundle.json").write_text(json.dumps(bundle, indent=1) + "\n")
        (run_dir / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
        for item in bundle["media"]:
            (run_dir / "media").mkdir(exist_ok=True)
            shutil.copyfile(MEDIA / item["name"], run_dir / item["path"])
        for item in bundle["code"]:
            (run_dir / item["path"]).parent.mkdir(parents=True, exist_ok=True)
            (run_dir / item["path"]).write_text(CODE[item["path"]])
        ids.append(bundle["id"])
    return ids


if __name__ == "__main__":
    for run_id in write(Path(sys.argv[1])):
        print(run_id)
