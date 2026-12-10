# CI scripts

The scripts that [Atelier](../README.md)'s CI needs beyond the test suites themselves. The pipeline is [the Tangled workflow file](../.tangled/workflows/ci.yml): three jobs, `python`, `web` and `e2e`, on a push to `main` and on a pull request against it.

Every test and build check is a recipe in [the justfile](../justfile), so you can run what CI runs:

```sh
just ci    # ci-python, ci-web and e2e; needs Godot 4.7 on the PATH
```

`just test` runs the same suites and lets the simulation tests skip without Godot. `just ci` fails when a test is skipped, and also fails when a generated file is stale: [`openapi.json`](../openapi.json), the web app's generated types and lexicon modules, and the example runs' index.

## Files

| File | What it does |
|---|---|
| [`setup.sh`](setup.sh) | Installs what one job needs into `~/.local` on a bare CI machine: `ci/setup.sh python`, `web` or `e2e`. It checks the just and Node downloads against their digests. On your own machine, install uv, just, Node and pnpm the way you usually do |
| [`install-godot.sh`](install-godot.sh) | Installs the Godot build the simulation template uses. It reads the version and its SHA-512 from [`sim.sh`](../harness/templates/sim.sh), so the pin has one home |
| [`signoff.sh`](signoff.sh) | Fails when a commit in a range has no `Signed-off-by` trailer: `ci/signoff.sh origin/main..HEAD`. Tangled has no such check of its own, so the workflow runs this on pull requests |
| [`test_signoff.py`](test_signoff.py) | Its tests: `uvx pytest -q ci` |

## Before you change it

- A new check goes into a `just` recipe, and the workflow calls the recipe. The sign-off check is the one step that runs only in the workflow, on a pull request.
- CI fetches 50 commits. [`signoff.sh`](signoff.sh) refuses a range whose two ends share no fetched commit, since `git log` would otherwise stop at the boundary and pass commits it never read.
- The workflow's machines are a stock AlmaLinux image with git added, so the workflow installs `tar`, `gzip` and, for Node, `libatomic` before [`setup.sh`](setup.sh) runs.
- [The contributing guide](../CONTRIBUTING.md) explains the sign-off and how a pull request reaches CI.
