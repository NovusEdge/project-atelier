# The example runs

[`runs/`](runs/) holds five run bundles that the tests, the web app and CI all read. Nothing in them was measured, and each says so: its `origin` is `example` and its question starts with "Example:". They exist so that every case [the bundle format](../bundle/README.md) has to carry has a run to show it.

| Run | The case it covers |
|---|---|
| [`2026-12-01-example-explore`](runs/2026-12-01-example-explore/) | A full explore run: three experiments, a verdict of each kind, and a video |
| [`2026-12-01-example-test`](runs/2026-12-01-example-test/) | A test run with frozen pass rules and computed verdicts, one of them just under its rule: a mean gain of 0.99996 where the rule asks for 1.0 |
| [`2026-12-01-example-web-only`](runs/2026-12-01-example-web-only/) | A run that made only web calls and ran no experiment |
| [`2026-12-01-example-failed`](runs/2026-12-01-example-failed/) | A run that failed: a failed job and no report |
| [`2026-12-02-example-written-by-the-bundle-writer-...`](runs/2026-12-02-example-written-by-the-bundle-writer-does-a-derivative-term-c0ff/) | A two-track test run, written by the API's bundle writer from rows in a database, the way a node writes a real run |

[`runs/index.json`](runs/index.json) is the list of them that the web app's first page shows.

## See them

`just web` from the repository root serves this folder and replays any of the five in a browser ([`web/`](../web/README.md)). [Replay an example](https://atelier.tngl.sh/replay/) explains each part of the page.

## Change them

Never edit a file here by hand. [A script](../bundle/examples.py) writes the first four runs, and the bundle writer writes the fifth from [a run built in the API's tests](../api/tests/golden.py). After changing either:

```sh
just examples
```

It rewrites all five, validates them, runs [the evidence gate](../verify/README.md) over them and rewrites the index. Commit the result. A bundle test and an API test fail when the committed files differ from what would be written, and CI fails when the index is stale.

## Before you change them

- Every example must pass both the validator and the evidence gate. An example's report is held to its records like any other: a number in it has to match a recorded value, and a test run's verdicts have to be the ones its pass rules give.
- These files are public, so the validator's secret scan must pass on each one.
- The web app's tests replay every run here and hold its final state to its events ([`timeline.test.ts`](../web/src/bundle/timeline.test.ts)), and [the end-to-end test](../e2e/README.md) publishes the example test run. A new example joins all of them.
- `runs/` holds the five folders and `index.json` and nothing else: a test compares the list.
