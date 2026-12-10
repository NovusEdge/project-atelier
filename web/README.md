# The web app

The browser side of [Atelier](../README.md): the record of runs, a run's page with its replay, a node's projects and sessions, and publishing a run. It is React and TypeScript on Vite, with TanStack Router and Query and Tailwind.

One build serves three kinds of site. Over a plain folder of run bundles it shows the record and replays runs. On a registry it shows the runs that registry lists. On a node it adds the projects and sessions screens, which appear once a node answers at `/api`.

## Run it

From the repository root, with Node 26 and pnpm 12:

```sh
just web
```

Open `http://127.0.0.1:5173`. With nothing else running, it serves [the example runs](../fixtures/README.md) and needs no key and no database. Use `127.0.0.1` and not `localhost`: sign-in for publishing is an OAuth loopback client, which must be opened at that address.

| Variable | Effect on the dev server |
|---|---|
| `ATELIER_RUNS_DIR` | Serves another folder of runs. Name the folder that holds `runs/`, which must hold `runs/index.json` |
| `ATELIER_NODE` | Where a node's routes go, `http://127.0.0.1:8000` by default. With `just api` running, the projects and sessions screens work at `/projects` |
| `ATELIER_APPVIEW` | Sends the record and its runs to a registry instead of a folder, for example `http://127.0.0.1:8001` with `just registry` running |

## Check it

```sh
cd web && pnpm check    # lint, tests, build, type check, and a check of what the build holds
cd web && pnpm fix      # apply the formatter and the safe lint fixes
```

The tests always read the example runs, whatever `ATELIER_RUNS_DIR` holds.

## Generated files

Four things under `src/` are written by tools. Do not edit them: change the source and regenerate.

| Generated | From | Command |
|---|---|---|
| [`src/bundle/schema.gen.ts`](src/bundle/schema.gen.ts) | [The bundle schemas](../bundle/README.md) | `pnpm types` |
| [`src/api/schema.gen.ts`](src/api/schema.gen.ts) | [`openapi.json`](../openapi.json), which `just openapi` writes from the API's models | `pnpm types` |
| [`src/lexicons/`](src/lexicons/) | [The lexicons](../lexicons/README.md) | `pnpm lex` |
| [`src/routeTree.gen.ts`](src/routeTree.gen.ts) | The files in [`src/routes/`](src/routes/) | The dev server and the build |

Commit the result. `just ci-web` fails when the first three are stale.

## Before you change it

- [`reduce.ts`](src/bundle/reduce.ts) is the one function that turns a run's events into the state a replay shows at a moment. [A test](src/bundle/timeline.test.ts) replays every example run and holds its final state to its record, so a new event type is handled there and never by a special case for one run.
- Every colour and font is a token in the `@theme` block of [`index.css`](src/index.css), and Tailwind's own palette is switched off. The look is askfolo's, copied value for value ([where the code came from](../docs/origin.md)). Add no colour outside `@theme`.
- A build holds no run bundles and no [Agentation](https://www.npmjs.com/package/agentation), a development tool that this project does not ship. [`check-dist.mjs`](scripts/check-dist.mjs) fails the build on either, and `pnpm check` runs it.
- The render tests cannot see width: one long unbreakable string can widen a page past a phone's screen. [`check-width.mjs`](scripts/check-width.mjs) measures the pages at 390 px. It needs the dev server running and `chromium` on the `PATH`, so CI does not run it. Run it after a layout change.
- A request from the browser that changes something reaches a node only when the page's origin is the node's own or is listed in its `WEB_ORIGINS`, and the browser has to hold the node's owner login. [`api/`](../api/README.md) covers both.

## Where things are

| Folder | Holds |
|---|---|
| [`src/routes/`](src/routes/) | One file per page: the record, a run, projects, a session, publishing, sign-in, the list of nodes |
| [`src/bundle/`](src/bundle/) | Loading a bundle, the reducer, the timeline and the replay clock |
| [`src/run/`](src/run/) | The run page: plan, progress, findings, the report with its citations, the replay bar |
| [`src/session/`](src/session/) | A session on a node: the conversation with the lead, the plan and its approval, a live run |
| [`src/net/`](src/net/) | Publishing: AT Protocol sign-in, the preview, the upload and the record |
| [`src/api/`](src/api/) | The client for a node's API |
