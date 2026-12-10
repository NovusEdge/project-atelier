# The workspace harness

These are the files [the API](../api/README.md) sends to every workspace, the container on a sandbox VM where one track's agent works. The agent is Claude Code or pi. It has a shell there, and `atelier` is the one command through which a job, a metric, a web call or a read of a paper becomes part of the run's record.

[The main README](../README.md) shows where a workspace sits, and [the design](https://atelier.tngl.sh/docs/design/) describes tracks, the board and the limits on a run.

## Files

| File | What it is |
|---|---|
| [`atelier`](atelier) | The command. It runs CPU and GPU jobs, records metrics from the files jobs wrote, reads sources, searches the web, posts to the run's board, and ends the track with `atelier finish`, which calls [the evidence gate](../verify/README.md) |
| [`BRIEF.md`](BRIEF.md) | The agent's instructions, and the reference for every `atelier` command. A template: the API fills in `{question}`, `{track}` and `{track_brief}` for each track |
| [`run.sh`](run.sh) | Starts the agent in the workspace and writes the event that tells the API it has ended, whatever happened |
| [`guard`](guard) and [`settings.json`](settings.json) | A Claude Code hook that refuses a tool call that would go around `atelier`: ssh to the GPU box, the API's routes called by hand, a write to the records or the approved plan |
| [`templates/`](templates/) | Experiments an agent copies and adapts: LoRA fine-tuning for the GPU box ([`experiment.sh`](templates/experiment.sh), [`prep_agnews.py`](templates/prep_agnews.py), [`config.yaml`](templates/config.yaml), [`score.py`](templates/score.py)) and a cart-pole simulation in Godot that runs in the workspace ([`sim.sh`](templates/sim.sh), [`sim.gd`](templates/sim.gd), [`sim.json`](templates/sim.json)) |
| [`fixtures/`](fixtures/) | Recorded pi output that the tests read |

## Tests

From the repository root:

```sh
uvx pytest -q harness
uvx --python 3.8 pytest -q harness/test_guard.py harness/test_atelier.py
```

The simulation tests skip without `godot` on the `PATH`. CI installs the build that [`sim.sh`](templates/sim.sh) pins and fails when a test is skipped ([`ci/`](../ci/README.md)).

## Before you change it

- `atelier` and `guard` use the standard library only and run on any Python from 3.8, because the workspace image's Python is whatever that image has. The second test command above is the check.
- `atelier` imports [`verify`](../verify/README.md), which sits one folder up here and beside it on a VM.
- A file reaches a workspace only if [`tracks.py`](../api/app/tracks.py) sends it: the four files in its `HARNESS_FILES`, everything in `templates/`, and the brief. A new file here needs a line there.
- The API hashes what it sends into the harness version that a run's approval event and its bundle name. Any change to those files changes it.
- The guard matches the text of a command, so it steers an agent and does not wall it in. A pi track runs with no hook at all. Whatever the guard refuses must also be refused by a track's token, a job's token or the API.
- pi exits 0 after its model calls fail, so [`run.sh`](run.sh) takes a pi track's status from `atelier filter-agent`, which exits 1 when the last model call failed. A pi track has no turn limit: the run's wall clock and its token limit bound it.
- Track `T<n>` numbers its jobs and web calls from `1000 * (n - 1) + 1`, a start the API writes into the workspace. The gate keys a run's jobs by id, so two tracks must never both have a `J1`.
