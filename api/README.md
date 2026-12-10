# The API

One FastAPI app in two modes, on Postgres. By default it is a node: it holds the owner's keys, runs the lead agent, starts and supervises the tracks of a run, checks their results and writes the finished run out as a bundle. With `MODE=registry` it is the registry: a public index that takes in published run records, checks and mirrors their files, and serves them.

[The main README](../README.md) shows where it sits among the other parts, and [the design](https://atelier.tngl.sh/docs/design/) describes each one.

## Tests

```sh
cd api && uv run ruff check . && uv run pytest -q
```

The tests run on SQLite with the durable workflows off, so they need no Postgres, no Docker and no key. No test reaches a real service: AT Protocol calls go to [a network faked in memory](tests/fakenet.py) and sandbox VMs to [a fake](tests/fakevms.py). One test uses real HTTP, against [a local network](../e2e/README.md): `just e2e`.

## Run a node

A real run needs provider keys and machines: a model for the lead agent ([Verda](https://verda.com/) Inference or [Anthropic](https://www.anthropic.com/)), [Keenable](https://keenable.ai/) for search, [Boat](https://boat.dev/) for the sandbox VMs, and a GPU box. A track's agent is Claude Code on the node's Anthropic key, or pi on a Verda Inference model. The GPU box is a Verda instance that the API creates on demand, or any Ubuntu 24.04 machine with an NVIDIA driver and Docker. Your own machine needs [Docker](https://www.docker.com/) too, for Postgres.

Copy [the settings file](.env.example) to `api/.env` and fill it in. Then, from the repository root:

```sh
just api         # Postgres in Docker, and the API on port 8000
just web         # the web app, with a Projects screen beside the record
just registry    # the same API in registry mode, on port 8001
```

[The host guide](../infra/README.md) covers a deployment, and [the MCP server](../tools/README.md) drives a node from Claude Code or Codex.

Before you deploy any of it:

- A node has one login, the owner's (`OWNER_USER`, `OWNER_PASSWORD`). The API checks it on every route that a workspace does not call with its own token, and with no password set those routes answer 503. Keep the API behind HTTPS.
- A request that changes something and carries an `Origin` is refused unless that origin is `PUBLIC_BASE_URL` or is listed in `WEB_ORIGINS`. Local development needs `WEB_ORIGINS=["http://127.0.0.1:5173"]`.
- A GPU job runs in Docker on the GPU box, which amounts to root on that machine. Use a box that holds nothing else.

## What code enforces at each step of a run

| Step | What code enforces | Where |
|---|---|---|
| Ask | The lead has typed tools and nothing else: no shell and no file access. Every search and fetch goes through one cache, which logs and counts it | [`lead.py`](app/lead.py), [`research.py`](app/research.py), [`webcache.py`](app/webcache.py) |
| Plan | No VM, agent or GPU job starts before the owner approves a plan. Approval hashes the pass rules and records the time | [`projects.py`](app/projects.py), [`gate.py`](app/gate.py) |
| Run | A workspace holds a token for its own track and no provider key: its model and web calls go through the API's gateways. Each GPU job needs a signed, single-use token. The lead's compute tools act only within what the approved plan lists | [`tracks.py`](app/tracks.py), [`llm_gateway.py`](app/llm_gateway.py), [`web_proxy.py`](app/web_proxy.py), [`jobtokens.py`](app/jobtokens.py), [`compute.py`](app/compute.py) |
| Check | A track's results count only when [the evidence gate](../verify/README.md) passes on what its workspace sent back, read against the API's own record of what the track was served. Code computes a test run's verdicts from its pass rules, and an agent that disagrees gets a note beside the verdict | [`supervise.py`](app/supervise.py), [`gate.py`](app/gate.py) |
| Replay | The finished run is written out as [a bundle](../bundle/README.md), field by field, so that no token, error text or sandbox id is copied into it | [`writer.py`](app/net/writer.py) |

## Before you change it

- There are no migrations. Tables are created at start, and a node refuses to start when a table predates its model: recreate the database.
- Runs are durable DBOS workflows ([`workflows.py`](app/workflows.py)). A workflow body holds no I/O, every call to the outside is a step, and a step must be safe to run again after a restart. The lead's tool calls also run again, so a tool must change nothing the second time.
- DBOS resumes only the workflows of its own `application_version`, a fixed string in [`main.py`](app/main.py). Changing it orphans every run in flight. The API runs as one worker process, because DBOS recovers pending workflows per process and two would both resume them.
- Access is denied by default ([`owner.py`](app/owner.py)). A new route that a workspace calls goes in `WORKSPACE_ROUTES` there and in the `@vm` pattern of [the Caddyfile](../infra/Caddyfile). A test compares the two.
- After changing a route or its models, run `just openapi` and commit [`openapi.json`](../openapi.json), then `cd web && pnpm types` and commit that too. CI fails when either is stale.
- The API reads its neighbours from disk by path and installs none of them: [`harness/`](../harness/README.md) and [`verify/`](../verify/README.md) to send to each workspace, the validator in [`bundle/`](../bundle/README.md), [`lexicons/`](../lexicons/README.md), [`network/`](../network/README.md) and the scripts in [`infra/`](../infra/README.md). That is why [the Dockerfile](Dockerfile) builds from the repository root. A new folder the API reads needs a `COPY` line there.
- [`approvals.py`](app/approvals.py) must stay a leaf module, for the reason its docstring gives. Run a new module's tests on their own once: the full suite's import order can hide an import cycle.
- [`tests/golden.py`](tests/golden.py) builds the run that `just examples` writes into [the example runs](../fixtures/README.md) through the bundle writer. A test fails when the committed copy differs.

## Where things are

Everything is under [`app/`](app/).

| Part | Files |
|---|---|
| Projects, sessions and plans | [`projects.py`](app/projects.py), [`plans.py`](app/plans.py), [`llm.py`](app/llm.py) (what a plan may hold), [`picker.py`](app/picker.py) |
| The lead agent and its tools | [`lead.py`](app/lead.py), [`research.py`](app/research.py), [`compute.py`](app/compute.py), [`coordinate.py`](app/coordinate.py), [`approvals.py`](app/approvals.py) |
| A run's tracks and workspaces | [`tracks.py`](app/tracks.py), [`workspaces.py`](app/workspaces.py), [`supervise.py`](app/supervise.py), [`workflows.py`](app/workflows.py), [`board.py`](app/board.py) |
| What a workspace calls | [`web_proxy.py`](app/web_proxy.py), [`llm_gateway.py`](app/llm_gateway.py), [`reading.py`](app/reading.py), with [`webcache.py`](app/webcache.py) and [`sources.py`](app/sources.py) behind them |
| The GPU box | [`gpubox.py`](app/gpubox.py), [`jobtokens.py`](app/jobtokens.py), [`artifacts.py`](app/artifacts.py) |
| Publishing and the registry | [`net/`](app/net/): the bundle writer, the node's publish routes, the registry and its ingest, the AT Protocol calls |
| Tables, the web contract, settings | [`models.py`](app/models.py), [`schemas.py`](app/schemas.py), [`config.py`](app/config.py) |
