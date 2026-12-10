# The evidence gate

`verify` checks what a run claims against what it recorded. It takes a run's folder and returns a list of problems. The run passes when the list is empty.

In [Atelier](../README.md) a track's results count only once this gate finds nothing. [How a result is checked](https://atelier.tngl.sh/checking/) explains the checks to a reader of a run, and [the design](https://atelier.tngl.sh/docs/design/) covers pass rules and verdicts.

## Use it

From the repository root:

```sh
uvx python -m verify fixtures/runs/*/           # prints each run's problems; exits 1 when there are any
uvx python -m verify --json fixtures/runs/2026-12-01-example-test   # one run, as {"problems": [...], "left_out": N}; exits 0
```

On [the example runs](../fixtures/README.md) the first command prints nothing and exits 0. From Python, `verify.check(run_dir)` returns the same list and never raises.

The folder is either a workspace (`results.json`, `report.md` and the records that `atelier` wrote) or a run bundle (`bundle.json`). A bundle holds no paper text, so the two checks that need it, `read-past-abstract` and `quoted-passages`, apply to a workspace only.

## Watch it refuse a false claim

In the example test run, hypothesis H1 is inconclusive: its mean gain is 0.99996 and its pass rule asks for 1.0. Copy the run's record, change that verdict to supported, and run the gate on the copy:

```sh
mkdir -p /tmp/claimed
sed 's/"verdict": "inconclusive"/"verdict": "supported"/' fixtures/runs/2026-12-01-example-test/bundle.json > /tmp/claimed/bundle.json
uvx python -m verify /tmp/claimed
```

```
/tmp/claimed: the verdict of H1 is not the one its pass rule gives, which is inconclusive: Mean gain 0.99996 against untuned over 3 seeds ([E1:success_rate_seed0], [E1:success_rate_seed1], [E1:success_rate_seed2]): under the 1.0 that supported needs, over the 0.5 that refuted needs.
```

The gate exits 1 and names the problem.

## Tests

```sh
uvx pytest -q verify
uvx --python 3.8 pytest -q verify    # the oldest Python a workspace may have
```

[The hostile tests](test_hostile.py) feed the gate input written by an agent that wants a false claim through, or by a stranger.

## Before you change it

- It uses the standard library only, and no syntax or library call newer than Python 3.8. The same files run on a sandbox VM, on whatever Python its image has.
- It runs in three places. [The harness](../harness/README.md) calls it from `atelier finish`, which exits 1 until it finds no problem. [The API](../api/README.md) loads it from this folder by path ([`gate.py`](../api/app/gate.py)) and never installs it. A node runs it again on what a workspace sent back, against its own record of what the track read, and on a bundle before publishing it. The registry runs `python -m verify --json` as a child process, with a time and a memory limit, on every bundle it ingests ([`bundles.py`](../api/app/net/bundles.py)). CI runs it over the example runs.
- It fails closed. The folder may be written by an agent that wants a false claim through, so a record that cannot be read, or a check that raises, is itself a problem.
- The API sends every `*.py` file here to each workspace, except the tests and [`conftest.py`](conftest.py), and hashes them into the harness version that a bundle names ([`tracks.py`](../api/app/tracks.py)). A change here changes that version.
- The example runs must still pass. `just examples` rewrites them and runs the gate over them.

## Files

| File | Holds |
|---|---|
| [`__init__.py`](__init__.py) | `check`, and the list of checks a workspace and a bundle each get |
| [`evidence.py`](evidence.py) | Reads what a run recorded, from a workspace folder or a bundle folder |
| [`checks.py`](checks.py) | The checks: cited sources, metric provenance, metric tokens, stated numbers, reading past the abstract, quoted passages, verdicts |
| [`numbers.py`](numbers.py) | Finds the numbers and citations in text an agent wrote |
| [`verdicts.py`](verdicts.py) | Pass rules, the hash an approval freezes, and the verdicts computed from them |
| [`__main__.py`](__main__.py) | The command line |
