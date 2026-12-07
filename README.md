# Atelier

Atelier is being built to run machine-learning research for you and to keep a record that anyone can check. You ask a question. An agent reads the papers and proposes a plan. Once you approve it, agents run the experiments on GPUs and in simulators, and the finished run is written out as a folder of files that anyone can replay in a browser. Parts of that work today and parts do not, and the table and the list below say which.

The aim is larger than one tool. Atelier is being built so that research at this scale can be done by a community: on shared compute, with every run on a public record, and with the resulting models owned by the people who made them. The shared compute pool and the rules for ownership are not designed yet. They will be written in the open, in the [docs repository](https://tangled.org/atelier.tngl.sh/docs).

## Where it stands

Atelier is under construction. This is what the repository holds today.

| Part | State |
|---|---|
| Run bundles, in `bundle/` and `fixtures/runs/` | Works. A versioned file format for a finished run, a validator, and five example runs, one of them written by the API's bundle writer, which turns a node's finished run into a bundle |
| Web app, in `web/` | Works for replays. A record page lists the runs, and a run page replays one from its events at 1, 10 or 60 times speed |
| API, in `api/` | Works. A lead agent per session researches, drafts a plan and, once you approve it, opens the plan's sandbox VMs and starts one agent per track. Tracks post to a shared board, hand each other datasets, and run GPU jobs on one box; the API's model gateway and web routes count what each track spends |
| Harness, in `harness/` | Works. `atelier` is the one command an agent uses inside a sandbox. The templates cover LoRA fine-tuning and a cart-pole simulation in Godot |
| Evidence gate, in `verify/` | Works. Checks a finished run against its own records: each decimal, percentage and number above ten in the report matches a record, each metric was read from a file a job wrote, and each cited source was read past its abstract. In a test run it computes every verdict from pass rules fixed at approval. `atelier finish` runs it in the sandbox, and the API runs it again when the run ends |
| Infrastructure, in `infra/` | Scripts for one CPU host, one GPU box and the sandbox VM |
| MCP server, in `tools/` | Works against a running API |

Designed and not built yet: the simulation server and its rigs, and serving a trained model. `design.md` in the [docs repository](https://tangled.org/atelier.tngl.sh/docs) describes each of them.

Two things to know before you deploy any of it:

- A node's API checks one login, the owner's, on every route a workspace does not call with its own token (`OWNER_USER`, `OWNER_PASSWORD`). With no password set those routes answer 503. Keep the API behind HTTPS.
- A GPU job runs in Docker on the GPU box, which amounts to root on that machine. Use a box that holds nothing else.

## Run it

You need [uv](https://docs.astral.sh/uv/), [just](https://just.systems/), Node 26 and pnpm 12. uv fetches Python 3.13 by itself.

```sh
just test    # every suite: the API, the harness, the evidence gate, the bundle format and the web app
just web     # the web app on http://localhost:5173, showing the example runs
```

The tests need no keys, no database and no GPU. `just ci` runs what CI runs. It also needs Godot 4.7 on the `PATH`, because CI refuses to skip the simulation tests.

To show another folder of run bundles, set `ATELIER_RUNS_DIR` to a folder that holds `runs/`, laid out like `fixtures/`. `uvx python bundle/index.py <folder>/runs` writes the `index.json` the web app reads. Nothing in this repository writes a bundle from a real run yet.

Running the API for real needs keys for its providers and machines to run on. `api/.env.example` lists the settings, and `infra/README.md` describes the hosts.

## Contributing

Atelier lives on [Tangled](https://tangled.org/atelier.tngl.sh/atelier). [CONTRIBUTING.md](CONTRIBUTING.md) says how to send a change, and [SECURITY.md](SECURITY.md) how to report a problem in private.

Decisions that shape the code are recorded in `.docket/ledger.jsonl`, each with its reason, the alternatives it beat, and what it would cost to get wrong.

## Licence

Apache License 2.0. The text is in [LICENSE](LICENSE).

## Origin

Atelier began as postharmonic, a project built by a team at the NS27 Arctic Express hackathon in December 2026. [docs/origin.md](docs/origin.md) says where the code came from.
