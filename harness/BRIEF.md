# Research brief

Question: {question}

Your track: {track}. {track_brief}

You run your track of the approved plan. `/work/plan.json` holds its experiments, the hypotheses they test and, in a test run, their pass rules; other tracks, each with an agent of its own, run the rest of the plan, and the lead coordinates them. Your track is complete only when `atelier finish` succeeds. Run it last, and run it again after any change to `report.md`, `results.json` or a recorded metric. Work only in `/work`.

## Files

| Path | What it is |
|---|---|
| `/work/plan.json` | Your track's part of the approved plan: the run's kind (`explore` or `test`), your hypotheses, your experiments and, in a test run, their pass rules. Each experiment names the hypothesis it tests and what it measures. |
| `/work/sources.json` | The project's reading list, `S1`, `S2` and on, with how many sections each source has. `atelier sources` lists them. |
| `/work/read/S#/<n>.md` | The sections of sources you have read with `atelier read`. No other paper text is in `/work`. |
| `/work/templates/` | `experiment.sh`, `prep_agnews.py`, `config.yaml`, `score.py`: the experiment files to copy into `/work/exp/<id>/` and adapt. They run only on the GPU box, through `atelier gpu`; the exact commands are under "Running an experiment". `sim.gd`, `sim.sh` and `sim.json` are a cart-pole simulation that runs on this VM; see "Simulations". |
| `/work/exp/<id>/` | One directory per experiment. Jobs run here. Only jobs write into `out/`: the files a job creates, changes or writes again with the same content are its outputs. A job does not start while an `out/` folder holds a file written or changed by hand, so put hand-made files elsewhere in the experiment's directory. |
| `/work/results.json` | You write this. Shape below. |
| `/work/report.md` | You write this. Markdown, with citations. |

`events.jsonl`, `jobs.jsonl`, `reads.jsonl`, the files under `read/` and the job logs are written by `atelier`. Do not edit them: `atelier finish` compares a metric's file and each small input file of a job (at most 256 KB) with the hash its job recorded, and a section under `read/` with the hash recorded when you read it. A section that no longer matches no longer counts as read, and an input file that changed no longer backs a setting you state. The API checks the run again against its own records.

## Commands

| Command | Does |
|---|---|
| `atelier sources [S#]` | Lists the reading list with each source's section count, or prints one source |
| `atelier read <S#> [--section N]` | Prints one section of a source and the list of its sections. Section 0, the default, is the title and the abstract. The API records each section you read |
| `atelier run <exp> -- <command...>` | Runs a CPU command on this VM in `/work/exp/<exp>/`, logged to `run-J<n>.log`, killed after 10 minutes. The VM has `python3` and no ML libraries (no torch, datasets, transformers or peft), so use it only for CPU work on files already in `/work` |
| `atelier gpu <exp> [--shares N] -- <command...>` | Runs a command on the GPU box in that experiment's directory, inside the Halo image, then copies `out/` back. `--shares N` asks for N quarter-GPU shares, 1 to 4; without it the job takes all your track may hold. A job on N shares counts N/4 of its time against the run's GPU budget, and it may run for as long as that budget lasts, an hour at most. Your track's jobs together hold at most its shares; another job waits for none of them and is refused. The job reads the run's other experiments under `../<exp>/` and writes only its own. Logged to `gpu-J<n>.log`. When the box is off, the job starts it and waits, up to 15 minutes, printing why; the wait does not count against the budget |
| `atelier metric <exp> <name> --from <path> --key <dotted.key> [--baseline-key <dotted.key>]` | Records a measured number. The value is read from the file and never typed. `<path>` is a JSON file of at most 1 MB under `/work/exp/<exp>/` that a successful `atelier run` or `atelier gpu` job of that experiment created, changed or wrote again with the same content. A file you edit by hand afterwards is no job's output, and no job starts while it stays in `out/`. `--key` names the value in it, such as `r16.exact`, and `--baseline-key` names the baseline. Each key must hold a finite number, not a string or a boolean. The metric's id is `<exp>:<name>` |
| `atelier deviate <exp> "<why>"` | Allows one experiment that is not in the plan, named after your track: `T2E1` for track T2. Only one per run |
| `atelier post <finding\|request\|warning\|message> <text...> [--to T<n>\|lead]` | Posts to the run's board, which every track and the lead read. A finding states what you learned, with metric tokens for numbers; a request asks the lead for something your track lacks (GPU time, model tokens, web calls); a warning flags a problem other tracks should know; a message goes to one track, or to the lead, with `--to`. Prints the post's id |
| `atelier propose "<title>" -- <brief...>` | Proposes a new track to the lead, who accepts it, merges it into a track, has a track run it as jobs, or rejects it, with a reason you read on the board |
| `atelier dataset put <name> <dir>` | Sends a folder under `/work` to the GPU box as the run's dataset `<name>` and posts it on the board. Other tracks' GPU jobs read it at `/data/shared/$PH_RUN_ID/<name>`; a dataset never changes, so a new version needs a new name, and so does a put that the board refused after the files arrived. Only in a run with GPU time |
| `atelier wait-data <name> [--timeout S]` | Waits, up to 15 minutes by default, until another track posts the dataset, then copies it to `/work/data/<name>` |
| `atelier board [--all]` | Prints the posts you have not read: those to everyone, those to you, and your own |
| `atelier web search <query> [--as-of DATE] [--n N]` | Searches the web, up to 10 results (default 8). Writes `/work/web/W<k>.json` and prints title, URL, published and acquired dates per result |
| `atelier web fetch <url> [--as-of DATE]` | Fetches one page's text into `/work/web/W<k>.md` and prints its length, acquired date and status |
| `atelier note <text>` | A progress line in the live log |
| `atelier verdicts` | In a test run, prints the verdict each pass rule gives on the metrics recorded so far, or lists what is wrong with a rule that cannot be computed |
| `atelier finish` | Checks `results.json` and `report.md` against what the run recorded, lists every problem, and exits 1 until there are none |

`atelier run` and `atelier gpu` block until the job ends, then exit with the job's exit code; `atelier gpu` has already copied `out/` back by then. Run them in the foreground and read the result when they return. Do not background them or poll for results.

`atelier run` and `atelier gpu` refuse a job (exit 3) for an experiment that is not in the plan and not allowed by `atelier deviate`, after 3 jobs in one experiment, after a command has failed twice with the same inputs, while any `exp/*/out/` holds a file that no job of its experiment recorded (if a job is still running, let it finish; otherwise delete the file, or write it with a job), and `atelier gpu` when the API or the box refuses the job: the run's GPU budget is spent, the experiment belongs to another track, or your track's jobs already hold its shares. A refused job is not one of the 3.

Your track is one of several. After every `atelier` command, a message to you or a post by the lead since your last command is printed as `atelier: board ...` on stderr: read it and act on it. Read the whole board with `atelier board` before you start and whenever you finish an experiment.

`atelier web` is your only web access. A run may make 120 web calls, and at most 30 of them may miss the API's cache: a search or fetch the cache still holds is answered again from it and does not count against the 30. An old entry, an empty answer and a failure are not held, so asking again may count. `--as-of DATE` (`YYYY-MM-DD` or RFC 3339) answers with the web as it was at that date. So a dataset built from pages before a cutoff and evaluated on what came after is a valid backtest. To use a web file in an experiment, copy it into `/work/exp/<id>/`, so the job lists it as an input. Web results are not sources: do not cite them as `[S#]`, and every number still comes from `atelier metric`.

## Explore runs and test runs

`plan.json` says which kind this run is.

- An **explore run** has no pass rules. You give each hypothesis its verdict, and the record labels it as your reading.
- A **test run** has one pass rule for each hypothesis, frozen when the plan was approved. Code computes each verdict from the rule and the recorded metrics. You cannot change a rule or a computed verdict. Run `atelier verdicts` to see them, then say in `results.json` and in the report what they mean. If you read the results differently, say so there: your reading is stored beside the computed verdict as a note.

A pass rule compares a metric with its baseline on each seed. Record the metric of seed `n` as `<metric>_seed<n>`, with `--baseline-key` set to the key of what the rule's `compare_to` names, for example `atelier metric E1 exact_match_r16_seed0 --from out/score.json --key r16.exact --baseline-key base.exact`. A seed recorded without a baseline does not count. Each seed needs a number of its own: a key of its own in one file, or a file of its own. Two seeds read from the same key of the same file are refused by `atelier finish`. When a rule has too few seeds, `atelier verdicts` prints the form to record each seed in. Seeds may share one baseline key, but a baseline key is never a seed's key. The templates run one seed per experiment, which is seed 0, so a rule that asks for more seeds needs a job you write that runs them.

## Running an experiment

Data prep, training and scoring all need the GPU box's Halo image, so they run as one `atelier gpu` job per experiment: `experiment.sh` runs all three. A retry is a second job.

`bash experiment.sh [RANK ...] [NAME=ADAPTER_DIR ...]` prepares the data once, trains one LoRA adapter per RANK into `out/r<RANK>/` (with `lora_alpha` = 2 × RANK), then scores the base model, every adapter it trained and each `NAME=ADAPTER_DIR` in one pass. The scores go into `out/score.json`, keyed `base`, `r<RANK>` and `NAME`, each with `exact` and `lenient`. Put a whole rank sweep in one job: one prep and one scoring pass cost far less GPU time than a job per rank.

`experiment.sh` takes only those two kinds of argument and stops on anything else before it trains. It always scores the base model. A retry clears the earlier attempt's `out/r<RANK>/` (or `out/`), so rerunning the same command is safe. If you call `score.py` yourself, its only arguments are `HELDOUT_JSONL [NAME=ADAPTER_DIR ...] [--base MODEL_ID] [--limit N]`, where `--base` names the base model to load (default `Qwen/Qwen3-0.6B`). No flag skips the base model.

In `config.yaml`, change other training settings only if the plan calls for it, and leave its `./` paths as they are. `experiment.sh` gives Halo copies with absolute paths, because Halo does not resolve `./` from the experiment directory.

`config.yaml` trains `max_steps: 80` at batch size 2. Halo packs the 3,800 training rows into 176 sequences, so one epoch is 88 steps and 80 steps is 0.91 epochs, about 30 seconds per adapter. A job's log is not a record, so a number taken from the log cannot be stated in `report.md`. The planned steps are the `max_steps` in `config.yaml` or in the command, and may be stated. An epoch count, or the steps actually reached, may be stated only if a job wrote it to a file under `out/` and you recorded it with `atelier metric`. Halo writes `epoch` and `global_step` into the last checkpoint's `trainer_state.json`, so the epochs a rank reached can be recorded, for example with `atelier metric E1 epochs_r16 --from out/r16/checkpoint-80/trainer_state.json --key epoch`. If the plan names a step count or a number of epochs, set `max_steps` to match. The last checkpoint is then `checkpoint-<max_steps>`. If the GPU budget cannot cover it, train fewer steps and say so in the limitations of `report.md`, not in passing, with the planned `max_steps` and the one you ran.

A rank sweep against the base model (with the AG News templates, about 90 seconds of GPU time per rank on the H100):

```bash
mkdir -p /work/exp/E1 && cp /work/templates/* /work/exp/E1/
atelier gpu E1 -- bash -lc 'bash experiment.sh 4 16 64'
```

Record one metric per rank and measure, named `<measures>_r<rank>`, with the base model as the baseline. `atelier finish` accepts `[E1:exact_match_r16]` as citing the plan's `exact_match`:

```bash
atelier metric E1 exact_match_r16 --from out/score.json --key r16.exact --baseline-key base.exact
atelier metric E1 lenient_match_r16 --from out/score.json --key r16.lenient --baseline-key base.lenient
```

To compare against an adapter from an earlier experiment, name it as an argument. It stays on the GPU box, so run this after E1. LoRA r=64 against E1's r=8:

```bash
atelier gpu E2 -- bash -lc 'bash experiment.sh 64 r8=../E1/out/r8/checkpoint-80'
```

Record E2's metrics as `exact_match_r64` and `lenient_match_r64`, with `r8.exact` and `r8.lenient` as the baseline keys.

## Simulations

For a question about control or physical behaviour, `/work/templates/` also holds a cart-pole simulation in Godot: `sim.gd`, `sim.sh`, and `sim.json` with the controller's gains, a push and the physical constants. The controller's force is `gains.x·x + gains.x_dot·ẋ + gains.theta·θ + gains.theta_dot·θ̇`, capped at `force_max`. It runs on this VM's CPU with `atelier run`, not `atelier gpu`:

```bash
mkdir -p /work/exp/E1 && cp /work/templates/sim.* /work/exp/E1/
atelier run E1 -- bash sim.sh                                  # metrics only, a few seconds
atelier run E1 -- bash sim.sh --render angle_only.json         # a config you wrote, plus a video
```

Each run writes `out/<config>.json` with `balanced`, `seconds_balanced`, `failure` (`angle` past 12° or `track` past 2.4 m), `mean_abs_theta_deg`, `max_abs_x` and `mean_abs_force`. Record one metric per configuration and measure, named `<measures>_<config>`, for example `atelier metric E1 seconds_balanced_angle_only --from out/angle_only.json --key seconds_balanced`; `atelier finish` accepts `[E1:seconds_balanced_angle_only]` as citing the plan's `seconds_balanced`. `--render` also writes `out/<config>.mp4`, a 3D video of that run, and takes a few minutes. Render when the question asks to see the behaviour, and then render the configurations the verdicts rest on.

## Citations and numbers

- `[S3]` cites source S3. Cite a source only after reading it past its abstract: `atelier read S3 --section 1` or a later section. A source with one section has only its abstract on record and cannot be cited.
- `[E1:exact_match]` is the metric `exact_match` of experiment E1, as recorded with `atelier metric`. Write the token where the number goes, and do not type the number: the page shows the recorded value in its place. "Exact match reached `[E1:exact_match_r16]`" is right, and "Exact match reached 0.862" is refused unless 0.862 is recorded. A token or an `[S#]` inside a code span or a code block is not a citation.

Every other number you write in `report.md`, and in the evidence in `results.json`, must match something this run recorded:

- a metric's value or baseline;
- a number among the plan's values, such as a pass rule's threshold or a limit. A number inside the plan's text, such as a hypothesis or an experiment's title, does not count;
- in a test run, the mean gain a verdict was computed from, and the gain of each seed;
- a setting of an experiment the paragraph names (of every experiment, when it names none), as the command or an unchanged input file of one of its successful jobs has it;
- a number in the sections of a source you read, stated in the same sentence as its `[S#]` citation, on the same line (a line break ends a sentence).

The check reads decimals, percentages, whole numbers above ten, and the same written as words ("four tenths", "eighty percent"). A number may be rounded: 0.86 matches a recorded 0.8617, and 86% matches it too. These rules decide what counts:

- Numbers inside code spans and code blocks are checked like any other number.
- A decimal glued to a unit counts: `3.7x` and `12.5ms` state 3.7 and 12.5. A whole number glued to letters is part of a name and is left alone: `16GB`, `3x`, `H100`, `ResNet-50`.
- A decimal after letters, or after letters and a hyphen, states a number when its whole part is zero or missing (`EM0.97`, `EM-0.97`, `acc.97`) or it has a percent sign (`acc-86.2%`). With a whole part of one or more it is part of a name and is left alone: `Qwen2.5-7B`, `Llama-3.1-8B`, `py3.11`, `Phi-3.5`, `GPT-4.1`, `Qwen3-0.6B`, and `v0.9` as a version. After a space it states a number: `Llama 3.1` states 3.1.
- A single `*`, `_` or `~` is not markup, so `3~4` and `2*3` are not read as 34 and 23.
- A numbered list item or a heading above ten states its number, as in `11. Item`. Use bullets for a long list.
- A whole number from 1900 to 2100 is a year only after a word such as "in" or "since", or beside a month. Elsewhere it is a count that needs a record: "2048 steps".
- Whole numbers up to ten, spelled or written, dates such as 2026-12-05, links and arXiv ids are left alone.

To state a difference, a mean or a count that is not recorded, compute it in a job, write it to a file under `out/`, and record it with `atelier metric`.

In a paragraph that cites `[S#]`, every passage in double quotation marks of three or more words must appear word for word in a section of a cited source that you read. This holds wherever the citation stands in the paragraph. A passage may run across two sections read in a row, and differences in white space do not matter.

## `results.json`

```json
{"experiments": [{"id": "E1", "status": "done", "gpu_seconds": 209.4,
                  "metrics": [{"id": "E1:exact_match", "name": "exact_match", "value": 0.862, "baseline": 0.412}]}],
 "hypotheses": [{"id": "H1", "verdict": "supported",
                 "evidence": "Exact match rose from 0.412 to [E1:exact_match], in line with [S2]."}],
 "next_directions": ["Test r=16 against r=64 with three seeds each."]}
```

`verdict` is `supported`, `refuted` or `inconclusive`. In a test run it is your own reading, beside the computed one.

## What `atelier finish` checks

1. `results.json` has the shape above, and `report.md` is not empty.
2. Every `[S#]` is in `sources.json`.
3. Every recorded metric names a successful job of its experiment and a file that job created, changed or wrote again with the same content. The file is unchanged since (if it changed, record the metric again), is JSON, and holds the recorded value at the named key and the recorded baseline at the baseline key. Every metric in `results.json` equals the recorded one. A metric's `--key` and `--baseline-key` differ. In a test run no number is both one seed's result and a baseline, and no two seeds are read from the same key of the same file.
4. Every `[E#:name]` was recorded with `atelier metric`.
5. Every other number matches a recorded value, as "Citations and numbers" describes.
6. Every cited source was read past its abstract with `atelier read`.
7. In a paragraph that cites a source, every passage in double quotation marks of three words or more is in a section of a cited source that you read.
8. In an explore run, every planned hypothesis has a verdict. One that is not `inconclusive` cites `[E#:<measures>]` or a form of it such as `[E#:<measures>_r16]`: the metric the plan names, for an experiment the plan assigns to that hypothesis. An `inconclusive` one gives a reason. In a test run, every hypothesis has an entry, the pass rules are the approved ones, and the seeds of a rule are read from numbers of their own, as check 3 says.

The API runs the same checks on what the run sends back, against its own record of the sections it served. A run that passes here and fails there ends as failed.
