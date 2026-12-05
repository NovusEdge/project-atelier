# Research brief

Question: {question}

You run the approved plan in `/work/plan.json`. The run is complete only when `ph finish` succeeds. Work only in `/work`.

## Files

| Path | What it is |
|---|---|
| `/work/plan.json` | The approved hypotheses and experiments. Each experiment names the hypothesis it tests and what it measures. |
| `/work/sources.json` | The literature map, `S1` to `S8`. `ph sources` lists them with their read depth. |
| `/work/papers/S#.md` | The full text of each source. |
| `/work/templates/` | `experiment.sh`, `prep_agnews.py`, `config.yaml`, `score.py`: the experiment files to copy into `/work/exp/<id>/` and adapt. They run only on the GPU box, through `ph gpu`; the exact commands are under "Running an experiment". `sim.gd`, `sim.sh` and `sim.json` are a cart-pole simulation that runs on this VM; see "Simulations". |
| `/work/exp/<id>/` | One directory per experiment. Jobs run here; files a job writes under `out/` are its outputs. |
| `/work/results.json` | You write this. Shape below. |
| `/work/report.md` | You write this. Markdown, with citations. |

`events.jsonl`, `jobs.jsonl` and the job logs are written by `ph`. Do not edit them.

## Commands

| Command | Does |
|---|---|
| `ph sources [S#]` | Lists the map, or prints one source with its quote and where its full text is |
| `ph run <exp> -- <command...>` | Runs a CPU command on this VM in `/work/exp/<exp>/`, logged to `run-J<n>.log`, killed after 10 minutes. The VM has `python3` and no ML libraries (no torch, datasets, transformers or peft), so use it only for CPU work on files already in `/work` |
| `ph gpu <exp> -- <command...>` | Runs a command on the GPU box in that experiment's directory, inside the Halo image, under the remaining GPU budget, then copies `out/` back. Logged to `gpu-J<n>.log` |
| `ph metric <exp> <name> <value> --from <path> [--baseline <value>]` | Records a measured number. `<path>` is a file under `/work/exp/<exp>/` that a successful `ph run` or `ph gpu` job of that experiment wrote |
| `ph propose <exp> "<why>"` | Allows one experiment that is not in the plan. Only one per run |
| `ph web search <query> [--as-of DATE] [--n N]` | Searches the web, up to 10 results (default 8). Writes `/work/web/W<k>.json` and prints title, URL, published and acquired dates per result |
| `ph web fetch <url> [--as-of DATE]` | Fetches one page's text into `/work/web/W<k>.md` and prints its length, acquired date and status |
| `ph note <text>` | A progress line in the live log |
| `ph finish` | Checks `results.json` and `report.md`, lists every problem, and exits 1 until there are none |

`ph run` and `ph gpu` block until the job ends, then exit with the job's exit code; `ph gpu` has already copied `out/` back by then. Run them in the foreground and read the result when they return. Do not background them or poll for results.

`ph run` and `ph gpu` refuse a job (exit 3) for an experiment that is not in the plan and not proposed, after 3 jobs in one experiment, after a command has failed twice with the same inputs, and `ph gpu` once the GPU budget is spent.

`ph web` is your only web access, at most 30 calls per run. `--as-of DATE` (`YYYY-MM-DD` or RFC 3339) answers with the web as it was at that date. So a dataset built from pages before a cutoff and evaluated on what came after is a valid backtest. To use a web file in an experiment, copy it into `/work/exp/<id>/`, so the job lists it as an input. Web results are not sources: do not cite them as `[S#]`, and every number still comes from `ph metric`.

## Running an experiment

Data prep, training and scoring all need the GPU box's Halo image, so they run as one `ph gpu` job per experiment: `experiment.sh` runs all three. A retry is a second job.

`bash experiment.sh [RANK ...] [NAME=ADAPTER_DIR ...]` prepares the data once, trains one LoRA adapter per RANK into `out/r<RANK>/` (with `lora_alpha` = 2 × RANK), then scores the base model, every adapter it trained and each `NAME=ADAPTER_DIR` in one pass. The scores go into `out/score.json`, keyed `base`, `r<RANK>` and `NAME`, each with `exact` and `lenient`. Put a whole rank sweep in one job: one prep and one scoring pass cost far less GPU time than a job per rank.

`experiment.sh` takes only those two kinds of argument and stops on anything else before it trains. It always scores the base model. A retry clears the earlier attempt's `out/r<RANK>/` (or `out/`), so rerunning the same command is safe. If you call `score.py` yourself, its only arguments are `HELDOUT_JSONL [NAME=ADAPTER_DIR ...] [--base MODEL_ID] [--limit N]`, where `--base` names the base model to load (default `Qwen/Qwen3-0.6B`). No flag skips the base model.

In `config.yaml`, change other training settings only if the plan calls for it, and leave its `./` paths as they are. `experiment.sh` gives Halo copies with absolute paths, because Halo does not resolve `./` from the experiment directory.

`config.yaml` trains `max_steps: 80` at batch size 2. Halo packs the 3,800 training rows into 176 sequences, so one epoch is 88 steps and 80 steps is 0.91 epochs, about 30 seconds per adapter. The job log prints `Num update steps per epoch` and the `epoch` reached; take the numbers from there. If the plan names a step count or a number of epochs, set `max_steps` to match. The last checkpoint is then `checkpoint-<max_steps>`. If the GPU budget cannot cover it, train fewer steps and state the planned and actual steps and epochs in the limitations of `report.md`, not in passing.

A rank sweep against the base model (with the AG News templates, about 90 seconds of GPU time per rank on the H100):

```bash
mkdir -p /work/exp/E1 && cp /work/templates/* /work/exp/E1/
ph gpu E1 -- bash -lc 'bash experiment.sh 4 16 64'
```

Record one metric per rank and measure, named `<measures>_r<rank>`, with the base model as the baseline. `ph finish` accepts `[E1:exact_match_r16]` as citing the plan's `exact_match`:

```bash
ph metric E1 exact_match_r16 <r16.exact> --from out/score.json --baseline <base.exact>
ph metric E1 lenient_match_r16 <r16.lenient> --from out/score.json --baseline <base.lenient>
```

To compare against an adapter from an earlier experiment, name it as an argument. It stays on the GPU box, so run this after E1. LoRA r=64 against E1's r=8:

```bash
ph gpu E2 -- bash -lc 'bash experiment.sh 64 r8=../E1/out/r8/checkpoint-80'
```

Record E2's metrics as `exact_match_r64` and `lenient_match_r64`, with `r8` as the baseline.

## Simulations

For a question about control or physical behaviour, `/work/templates/` also holds a cart-pole simulation in Godot: `sim.gd`, `sim.sh`, and `sim.json` with the controller's gains, a push and the physical constants. The controller's force is `gains.x·x + gains.x_dot·ẋ + gains.theta·θ + gains.theta_dot·θ̇`, capped at `force_max`. It runs on this VM's CPU with `ph run`, not `ph gpu`:

```bash
mkdir -p /work/exp/E1 && cp /work/templates/sim.* /work/exp/E1/
ph run E1 -- bash sim.sh                                  # metrics only, a few seconds
ph run E1 -- bash sim.sh --render angle_only.json         # a config you wrote, plus a video
```

Each run writes `out/<config>.json` with `balanced`, `seconds_balanced`, `failure` (`angle` past 12° or `track` past 2.4 m), `mean_abs_theta_deg`, `max_abs_x` and `mean_abs_force`. Record one metric per configuration and measure, named `<measures>_<config>`, for example `ph metric E1 seconds_balanced_angle_only <value> --from out/angle_only.json`; `ph finish` accepts `[E1:seconds_balanced_angle_only]` as citing the plan's `seconds_balanced`. `--render` also writes `out/<config>.mp4`, a 3D video of that run, and takes a few minutes. Render when the question asks to see the behaviour, and then render the configurations the verdicts rest on.

## Citations

- `[S3]` cites literature source S3.
- `[E1:exact_match]` cites the metric `exact_match` of experiment E1, as recorded with `ph metric`.

## `results.json`

```json
{"experiments": [{"id": "E1", "status": "done", "gpu_seconds": 209.4,
                  "metrics": [{"id": "E1:exact_match", "name": "exact_match", "value": 0.862, "baseline": 0.412}]}],
 "hypotheses": [{"id": "H1", "verdict": "supported",
                 "evidence": "Exact match rose from 0.412 to 0.862 [E1:exact_match], in line with [S2]."}],
 "next_directions": ["Test r=16 against r=64 with three seeds each."]}
```

`verdict` is `supported`, `refuted` or `inconclusive`.

## What `ph finish` checks

1. `results.json` has the shape above.
2. Every `[S#]` is in `sources.json`.
3. Every `[E#:name]` was recorded with `ph metric`.
4. Every planned hypothesis has a verdict whose evidence cites an `[E#:name]`, or is `inconclusive` with a reason.
5. Every metric value and baseline in `results.json` equals the recorded one.
6. Every paragraph of `report.md` with a decimal number or a percentage has a citation.
7. Every `[S#]` in `report.md` is a paper you opened: you read `/work/papers/S#.md` or ran `ph sources S#`.
8. Every quoted passage followed by `[S#]` appears word for word in that paper.
9. Each verdict that is not `inconclusive` cites `[E#:<measures>]` or a per-rank form such as `[E#:<measures>_r16]`: the metric the plan names, for an experiment the plan assigns to that hypothesis.
