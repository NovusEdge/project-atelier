# The bundle format

A finished run of [Atelier](../README.md) is written out as a bundle: a folder that holds the run's final state, its timeline of events, and the media and code it lists. This folder defines that format and checks a folder against it. [The bundle format guide](https://atelier.tngl.sh/bundle-format/) walks through the fields, and [the design](https://atelier.tngl.sh/docs/design/) says what a bundle is for.

A bundle folder is named after the run's id and holds:

- `bundle.json`, the run's final state: its plan, tracks, jobs, metrics, verdicts and report.
- `events.jsonl`, one event per line, numbered from 1 with no gap.
- The files that `bundle.json` lists under `media` and `code`, each with its SHA-256, and nothing else.

## Files

| File | What it does |
|---|---|
| [`schema/`](schema/) | The JSON Schemas (draft 2020-12) of `bundle.json` and of one event |
| [`validate.py`](validate.py) | Checks bundle folders against the schemas and the rules a schema cannot state: listed files match their hashes, times parse, nothing is a symlink, nothing looks like a secret, the whole bundle is at most 20 MiB and its code at most 5 MiB |
| [`index.py`](index.py) | Writes `index.json` for a folder of bundles: the rows a list of runs shows, newest first |
| [`examples.py`](examples.py) | Writes four of [the example runs](../fixtures/README.md), with the test pattern in [`example_media/`](example_media/) as their media |

## Use it

From the repository root:

```sh
uvx --with jsonschema==4.26.0 python bundle/validate.py fixtures/runs/*/   # prints each problem; exits 1 when there are any
uvx python bundle/index.py fixtures/runs                                   # rewrites fixtures/runs/index.json
uvx --with jsonschema==4.26.0 pytest -q bundle                             # the tests
```

`just examples` rewrites the example runs, then validates them, runs [the evidence gate](../verify/README.md) over them and indexes them.

## Before you change it

- The validator checks the format. Whether a report's numbers are true to the run's records is the evidence gate's job, and a run is published only when both pass.
- Every stored format carries `schema_version`. The validator and [the web app](../web/README.md) refuse a version they do not know.
- After a change in [`schema/`](schema/), run `cd web && pnpm types` and commit [the generated types](../web/src/bundle/schema.gen.ts). CI fails when they are stale.
- After a change to [`examples.py`](examples.py), run `just examples` and commit the result. A test fails when the committed example runs differ from what the script writes.
- [The API](../api/README.md) loads [`validate.py`](validate.py) from this folder by path, for the checks a node makes before it publishes a run and the registry makes when it ingests one ([`bundles.py`](../api/app/net/bundles.py)). The API pins the same `jsonschema` version as the commands above.
- The secret scan is part of the format. The example runs are public, so each must pass it, and no problem the validator prints repeats any part of a secret it found.
