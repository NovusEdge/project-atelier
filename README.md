# Atelier

**AI research open to anyone and owned by everyone.**

Atelier runs machine-learning research for you and keeps a record of each run that a stranger can check. You ask a question. A lead agent reads the papers and proposes a plan. Once you approve it, agents run the experiments in sandboxes and on a GPU. Before a run can end, code checks every number in its report against what the jobs recorded. The finished run is a folder of files that anyone can replay in a browser.

It is under construction. Six of the nine build phases of version 1 are done: today you can replay the example runs, run the checks yourself, and run a node on your own keys and machines. The shared compute and the community ownership in the line above are a first draft in [the principles](https://atelier.tngl.sh/docs/principles/), with no code yet.

[Website](https://atelier.tngl.sh/) · [Roadmap](https://atelier.tngl.sh/roadmap/) · [Design](https://atelier.tngl.sh/docs/design/) · [Principles](https://atelier.tngl.sh/docs/principles/) · [Discord](https://discord.gg/7BXxAUxDWg)

## Why

Labs and companies own the strongest models and decide alone what those models are trained to do. Research also runs on permission: a lab, a grant or a committee decides who may try an idea.

Atelier is for people outside those institutions, who have a question and some compute but no way to run serious experiments together or to have strangers trust the results. Version 1 builds the parts that trust depends on: plans approved before anything runs, results checked in code, and a record anyone can replay. Pooled compute and models owned by the communities that train them come after it.

## What works today

| What | State | Today |
|---|---|---|
| Replay a run in a browser | Built | The web app lists a folder of runs and plays one back from its events at 1, 10 or 60 times speed. Five example runs come with the code. |
| Check a run against its own records | Built | The evidence gate holds each number in a report to a recorded value, each metric to the job that wrote it, and each verdict of a test run to pass rules fixed at approval. In the sandbox and in the API it also checks that every cited paper was read past its abstract and that every quote lies in text the agent was served. A separate validator checks the file format. |
| Run research on a node | Built | A lead agent on the model you pick reads, proposes a plan and, once you approve it, runs up to four agents at once in sandbox workspaces. They split one GPU, post to a shared board, and stop at limits on GPU time, web calls, tokens and wall-clock time. It needs your own provider keys and machines. |
| Use a node from an MCP client | Built | With [the MCP server](tools/README.md), Claude Code, Codex or another MCP client opens a session, shows you the plan, starts the run you approve and follows it. |
| Publish a run to an open record | Partly built | A node's owner publishes a run as a record in their own AT Protocol repository, and a registry indexes it, mirrors its files and runs the gate on them again. This is tested end to end against a local network only. Nobody but the owner can publish through a node, [the list of trusted nodes](network/README.md) is empty, and the first published runs are still to come. |
| Kinds of experiment | Partly built | The templates cover LoRA fine-tuning on the GPU and a cart-pole simulation in Godot. The simulation server with its rigs, the check that runs one seed again, and a template that trains a small GPT against a baseline are designed. |
| Serve a model that a run trained | Planned | An OpenAI-compatible endpoint for the adapters a run produced. |
| Run a node without a sandbox provider | Planned | Workspaces as containers on your own Docker host. The same phase puts the lead's tools on MCP, so that Claude Code or Codex can take the lead's place. |
| Lend compute, sign receipts, reproduce runs, form communities | Planned, after version 1 | [The principles](https://atelier.tngl.sh/docs/principles/) hold the first draft. Each part gets a design of its own before any code. |

[The roadmap](https://atelier.tngl.sh/roadmap/) shows the phases in order.

## Try it

You need [uv](https://docs.astral.sh/uv/), [just](https://just.systems/), [Node](https://nodejs.org/) 26 and [pnpm](https://pnpm.io/) 12. uv fetches Python 3.13 by itself. Steps 1 to 3 need no key, no database and no GPU.

```sh
git clone https://tangled.org/atelier.tngl.sh/atelier
cd atelier
```

### 1. Replay a run

```sh
just web
```

Open the address it prints, which is `http://127.0.0.1:5173` unless that port is taken. The first page, The record, lists the five example runs. Open one and press Replay.

Nothing in the examples was measured. [A script](bundle/examples.py) writes four of them and the API's bundle writer writes the fifth, so that [the example runs](fixtures/runs/) cover the cases the format has to carry: a full explore run, a test run whose metric lands just under its pass rule, a run that made only web calls, and a run that failed. [Replay an example](https://atelier.tngl.sh/replay/) explains each part of the page.

### 2. Watch the gate refuse a false claim

In the example test run, hypothesis H1 is inconclusive: its mean gain is 0.99996 and its pass rule asks for 1.0. Copy the run's record, change that verdict to supported, and run the evidence gate on the copy:

```sh
mkdir -p /tmp/claimed
sed 's/"verdict": "inconclusive"/"verdict": "supported"/' fixtures/runs/2026-12-01-example-test/bundle.json > /tmp/claimed/bundle.json
uvx python -m verify /tmp/claimed
```

```
/tmp/claimed: the verdict of H1 is not the one its pass rule gives, which is inconclusive: Mean gain 0.99996 against untuned over 3 seeds ([E1:success_rate_seed0], [E1:success_rate_seed1], [E1:success_rate_seed2]): under the 1.0 that supported needs, over the 0.5 that refuted needs.
```

The gate exits 1 and names the problem. On the untouched examples, `uvx python -m verify fixtures/runs/*/` prints nothing and exits 0.

### 3. Run the tests

```sh
just test
```

This runs every suite in a few minutes: the API, the harness and GPU scripts, the evidence gate, the bundle format, the web app, and one end-to-end test that publishes an example run through a local AT Protocol network. Without [Godot](https://godotengine.org/) 4.7 on the `PATH` the simulation tests skip. `just ci` runs what CI runs and fails when a test is skipped.

### Run a node

A real run needs provider keys and machines: a model for the lead agent ([Verda](https://verda.com/) Inference or [Anthropic](https://www.anthropic.com/)), [Keenable](https://keenable.ai/) for search, [Boat](https://boat.dev/) for the sandbox VMs, an Anthropic key for the agents in the workspaces, and a GPU box. The GPU box is a Verda instance that the API creates on demand, or any Ubuntu 24.04 machine with an NVIDIA driver and Docker. Your own machine needs [Docker](https://www.docker.com/) too, because the API keeps its data in Postgres.

Copy [the settings file](api/.env.example) to `api/.env` and fill it in. `just api` then starts Postgres and the API on port 8000, and `just web` adds a Projects screen beside the record. [The host guide](infra/README.md) covers a deployment.

Before you deploy any of it:

- A node has one login, the owner's (`OWNER_USER`, `OWNER_PASSWORD`). The API checks it on every route that a workspace does not call with its own token, and with no password set those routes answer 503. Keep the API behind HTTPS.
- A GPU job runs in Docker on the GPU box, which amounts to root on that machine. Use a box that holds nothing else.

## How it fits together

![Atelier's version 1: the web app and run bundles, the API on a CPU host, workspaces on sandbox VMs, jobs on a GPU box, and the search and model providers they call](docs/architecture/atelier-v1.svg)

The diagram shows version 1 as designed. A few of its parts, such as the simulation server and serving, are still planned: [What works today](#what-works-today) says which.

Code enforces a limit at each step of a run.

| Step | What happens | What code enforces |
|---|---|---|
| Ask | You open a session in a project and pick the lead agent's model. The lead searches and reads. | The lead has typed tools and nothing else: no shell and no file access. Every search and fetch goes through one gateway that caches, logs and counts it. |
| Plan | The lead proposes hypotheses, pass rules, tracks and the compute it wants. You edit the plan and approve it. | Nothing that costs money runs before approval. Approval hashes the pass rules and records the time. |
| Run | The lead opens sandbox VMs and starts one agent per track. Agents write code, send GPU jobs and post to a shared board. | A workspace holds a token for its own track and no provider key. Each GPU job needs a signed, single-use token. |
| Check | A track finishes only through the evidence gate, and the API runs the gate again against its own records. | Code computes a test run's verdicts from its pass rules. An agent that disagrees gets a note beside the verdict, and the verdict stays. |
| Replay | The run is written out as a bundle: its final state, its timeline of events and its media. | One function turns events into the state a page shows, and a test holds every example's final state to its events. |

[The design](https://atelier.tngl.sh/docs/design/) describes each part and says which exist. [The principles](https://atelier.tngl.sh/docs/principles/) say what the parts are for and what comes after version 1. Shorter guides cover [how a result is checked](https://atelier.tngl.sh/checking/) and [the bundle format](https://atelier.tngl.sh/bundle-format/).

## Where things are

| Folder | Holds |
|---|---|
| [`api/`](api/) | The node and the registry, one FastAPI app in two modes on Postgres: the lead agent, plans, tracks, the model and web gateways, the GPU box's life cycle, the bundle writer and publishing |
| [`harness/`](harness/) | `atelier`, the one command an agent uses inside a workspace, with the agent's brief and the experiment templates |
| [`verify/`](verify/) | The evidence gate, on the standard library alone, for Python 3.8 and later |
| [`bundle/`](bundle/) | The bundle's schemas, its validator, the index script and the script that writes the example runs |
| [`fixtures/`](fixtures/) | The five example runs |
| [`web/`](web/) | The web app: the record, the run page, projects, sessions and publishing |
| [`lexicons/`](lexicons/) | The AT Protocol record types for a run, an attestation and a node |
| [`network/`](network/) | The list of nodes whose attestations the registry counts |
| [`infra/`](infra/) | Compose files and scripts for the CPU host, the GPU box and the sandbox VM image |
| [`tools/`](tools/) | The MCP server |
| [`e2e/`](e2e/) | The local AT Protocol network that the publish test runs against |
| [`ci/`](ci/) | What CI installs, and the sign-off check |
| [`docs/`](docs/) | Where the code came from |

## Take part

Atelier is early, and a question or a small fix is a good first step.

- [Join the Discord](https://discord.gg/7BXxAUxDWg) to ask a question, follow the build, or tell us what you would run. If you are not on Discord, the [website](https://atelier.tngl.sh/#join) has a waitlist.
- Open an issue or send a change on [Tangled](https://tangled.org/atelier.tngl.sh/atelier), where a Bluesky or other AT Protocol account signs you in. [The contributing guide](CONTRIBUTING.md) says how a change gets in, including the sign-off that every commit needs.
- Report a security problem in private, the way [the security policy](SECURITY.md) describes.

Decisions that shape the code are recorded in [the decision ledger](.docket/ledger.jsonl), each with its reason, the alternatives it beat, and what it would cost to get wrong. [The governance document](https://atelier.tngl.sh/docs/governance/) says who decides today and what is still open.

## Licence

The code is under the Apache License 2.0: see [the licence](LICENSE) and [the notice](NOTICE). The documents in the [docs repository](https://tangled.org/atelier.tngl.sh/docs) are under CC-BY-4.0.

## Origin

Atelier began as postharmonic, which Aliasgar Khimani's team built at the NS27 Arctic Express hackathon on 3 December 2026. The web app's look comes from askfolo's site. [Where the code came from](docs/origin.md) credits the team and lists what was copied, what changed, and what was written new.
