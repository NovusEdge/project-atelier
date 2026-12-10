# Atelier

**AI research open to anyone and owned by everyone.**

Atelier runs machine-learning research for you and keeps a record of each run that a stranger can check. You ask a question, a lead agent reads the papers and proposes a plan, and once you approve it, agents run the experiments in sandboxes and on a GPU. Code checks every number in the report against what the jobs recorded, and the finished run is a folder of files that anyone can replay in a browser.

It is under construction. [The roadmap](https://atelier.tngl.sh/roadmap/) shows what is built and what comes next.

[Website](https://atelier.tngl.sh/) · [Roadmap](https://atelier.tngl.sh/roadmap/) · [Design](https://atelier.tngl.sh/docs/design/) · [Principles](https://atelier.tngl.sh/docs/principles/) · [Discord](https://discord.gg/7BXxAUxDWg)

![Atelier's version 1: the web app and run bundles, the API on a CPU host, workspaces on sandbox VMs, jobs on a GPU box, and the search and model providers they call](docs/architecture/atelier-v1.svg)

The diagram shows version 1 as designed. A few of its parts, such as the simulation server and serving, are still planned: [the design](https://atelier.tngl.sh/docs/design/) says which exist.

## Try it

You need [uv](https://docs.astral.sh/uv/), [just](https://just.systems/), [Node](https://nodejs.org/) 26 and [pnpm](https://pnpm.io/) 12. None of this needs a key, a database or a GPU.

```sh
git clone https://tangled.org/atelier.tngl.sh/atelier && cd atelier
just web                                 # replay the five example runs at the address it prints
uvx python -m verify fixtures/runs/*/    # run the evidence gate over them: no output, exit 0
just test                                # every suite, in a few minutes; the simulation tests skip without Godot
```

[`verify/`](verify/README.md) shows the gate refusing a false claim, and [`api/`](api/README.md) says how to run a node on your own keys and machines.

## Where things are

Each folder's README says what it holds, how to run its tests and what to know before changing it.

| Folder | Holds |
|---|---|
| [`api/`](api/README.md) | The node and the registry, one FastAPI app in two modes. How to run a node, and what code enforces at each step of a run |
| [`harness/`](harness/README.md) | `atelier`, the one command an agent uses inside a workspace, with the agent's brief and the experiment templates |
| [`verify/`](verify/README.md) | The evidence gate, on the standard library alone, for Python 3.8 and later |
| [`bundle/`](bundle/README.md) | The bundle format: its schemas, its validator, the index script and the script that writes the example runs |
| [`fixtures/`](fixtures/README.md) | The five example runs |
| [`web/`](web/README.md) | The web app: the record, the run page and its replay, projects, sessions and publishing |
| [`lexicons/`](lexicons/README.md) | The AT Protocol record types for a run, an attestation and a node |
| [`network/`](network/README.md) | The list of nodes whose attestations the registry counts |
| [`infra/`](infra/README.md) | Compose files and scripts for the CPU host, the GPU box and the sandbox VM image |
| [`tools/`](tools/README.md) | The MCP server, for using a node from Claude Code, Codex or another MCP client |
| [`e2e/`](e2e/README.md) | The local AT Protocol network that the publish test runs against |
| [`ci/`](ci/README.md) | What CI installs, and the sign-off check |
| [`docs/`](docs/origin.md) | Where the code came from |

The documents are on the site, and their sources are in the [docs repository](https://tangled.org/atelier.tngl.sh/docs):

- [The design](https://atelier.tngl.sh/docs/design/) describes each part of version 1 and says which exist.
- [The principles](https://atelier.tngl.sh/docs/principles/) say what the parts are for and what comes after version 1.
- [Governance](https://atelier.tngl.sh/docs/governance/) covers who decides and how decisions are recorded.
- [The roadmap](https://atelier.tngl.sh/roadmap/) shows the build phases in order.
- Two shorter guides cover [how a result is checked](https://atelier.tngl.sh/checking/) and [the bundle format](https://atelier.tngl.sh/bundle-format/).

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
