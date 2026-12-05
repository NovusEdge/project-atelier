# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp>=2.3,<3", "httpx>=0.28"]
# ///
"""atelier as MCP tools: ask, read the map and plan, approve, follow the run, read findings.

Talks to a deployed atelier over its web API. Settings come from the environment:
ATELIER_URL (https://<host>), ATELIER_USER and ATELIER_PASSWORD (the site's
basic auth). Add it to Claude Code with:

  claude mcp add atelier -e ATELIER_URL=... -e ATELIER_USER=... \\
    -e ATELIER_PASSWORD=... -- uv run --script tools/atelier_mcp.py

`atelier_mcp.py watch PROJECT_ID [--after N]` is a second mode, for a shell monitor rather
than MCP: it prints one line per run event and exits when the run ends.
"""

import asyncio
import functools
import os
import sys
import time
from pathlib import Path

import httpx
from mcp.server.mcpserver import Context, MCPServer

# The SDK hides any other exception's message behind "Error executing tool".
from mcp.server.mcpserver.exceptions import ToolError

# Where watch_command leaves the site's settings for `watch`, which a shell starts without the
# MCP server's environment. Only the user can read it.
ENV_FILE = Path.home() / ".cache" / "atelier" / "env"
SETTINGS = ("ATELIER_URL", "ATELIER_USER", "ATELIER_PASSWORD")

server = MCPServer(
    "atelier",
    instructions=(
        "atelier runs ML research: research() maps papers and writes a plan; "
        "approve() starts a run where an agent trains models on a GPU; findings() returns "
        "verdicts with the jobs and metrics behind every number. To follow a run without "
        "blocking, call watch_command() and run the command it returns in a background "
        "monitor (in Claude Code, the Monitor tool); wait_for_run() blocks instead. "
        "Approving starts a run that uses GPU time: show the user the plan and ask before approving."
    ),
)


def tool(fn):
    """server.tool(), with every unexpected exception turned into a ToolError that says what."""

    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        try:
            return await fn(*args, **kwargs)
        except ToolError:
            raise
        except Exception as e:
            raise ToolError(f"{type(e).__name__}: {e}") from e

    return server.tool()(wrapper)


def _v(value, unit: str = "") -> str:
    return "n/a" if value is None else f"{value}{unit}"


def _client() -> httpx.AsyncClient:
    user = os.environ.get("ATELIER_USER", "")
    return httpx.AsyncClient(
        base_url=os.environ["ATELIER_URL"].rstrip("/") + "/api",
        # The API has no login of its own; a deployment behind basic auth needs these.
        auth=(user, os.environ.get("ATELIER_PASSWORD", "")) if user else None,
        timeout=60,
    )


async def _request(method: str, path: str, **kw) -> httpx.Response:
    """Retries through a deploy's restart (Caddy answers 502 for ~10 s); otherwise raises with
    the status and body, so the tool error says what went wrong.

    A POST is retried only when it cannot have reached the API (a refused connection, a 502 or
    503 from Caddy): after a read timeout or a 504 it may have created a project already.
    """
    idempotent = method == "GET"
    retry_errors = httpx.TransportError if idempotent else httpx.ConnectError
    retry_codes = (502, 503, 504) if idempotent else (502, 503)
    async with _client() as c:
        for attempt in range(5):
            try:
                r = await c.request(method, path, **kw)
            except retry_errors as e:
                if attempt == 4:
                    raise ToolError(f"{method} {path}: cannot reach atelier ({e})") from e
            except httpx.TransportError as e:
                raise ToolError(
                    f"{method} {path}: no answer ({type(e).__name__}); it may have been applied, "
                    "so check list_projects or get_project before trying again"
                ) from e
            else:
                if r.status_code not in retry_codes or attempt == 4:
                    break
            await asyncio.sleep(3)
    if r.is_error:
        raise ToolError(f"{method} {path} -> {r.status_code}: {r.text[:300]}")
    return r


async def _get(path: str, **params) -> dict | list:
    return (await _request("GET", path, params=params or None)).json()


def _project_md(p: dict) -> str:
    out = [f"# {p['question']}", f"id `{p['id']}` · status **{p['status']}**"]
    if p.get("failure"):
        f = p["failure"]
        out.append(f"Failed at {f['stage']} ({f['service']}): {f['message']}")
    if p.get("sources"):
        out.append("\n## Sources (map)")
        for s in p["sources"]:
            quote = "quote verified" if s.get("quote_verified") else "quote NOT found in text"
            out.append(
                f"- [{s['id']}] {s['title']}: {s.get('read_depth', '?')} text, "
                f"{s.get('chars', 0):,} chars, {quote}, relevance {s.get('relevance')}\n"
                f"  claim: {s['claim']}\n  {s['url']}"
            )
    plan = p.get("plan")
    if plan:
        out.append(f"\n## Plan\nIntent: {plan.get('intent', '')}")
        out += [f"- {h['id']}: {h['text']}" for h in plan["hypotheses"]]
        out += [
            f"- {e['id']} (tests {e['hypothesis_id']}): {e['title']}, measures "
            f"{e['measures']}, ~{e['est_gpu_minutes']} GPU-min"
            for e in plan["experiments"]
        ]
        lim = plan.get("limits") or {}
        out.append(f"GPU budget {_v(lim.get('gpu_budget_seconds'), ' s')}.")
    run = p.get("run")
    if run:
        out.append(
            f"\n## Run\n{run['status']}{' (stalled)' if run.get('stalled') else ''}: "
            f"{run['gpu_seconds']:.0f} of {run['gpu_budget_seconds']} GPU-s"
        )
        for x in run.get("experiments", []):
            ms = ", ".join(
                f"{m['name']} {m['value']} vs {_v(m.get('baseline'))}" for m in x["metrics"]
            )
            out.append(f"- {x['id']}: {x['status']}, {x['gpu_seconds']:.0f} GPU-s. {ms}")
    f = p.get("findings")
    if f:
        out.append("\n## Verdicts")
        out += [f"- {h['id']} **{h['verdict']}**: {h['evidence']}" for h in f["hypotheses"]]
    return "\n".join(out)


def _event_line(e: dict) -> str:
    m = (e.get("message") or "").replace("\n", " ")
    return f"{e['seq']:>5} {e['source']:<5} {e['type']:<10} {m[:300]}"


@tool
async def list_projects() -> str:
    """List research projects, newest first, with their status."""
    rows = await _get("/projects")
    return (
        "\n".join(f"- `{p['id']}` {p['status']}: {p['question']}" for p in rows) or "No projects."
    )


@tool
async def research(question: str, ctx: Context, wait_for_plan: bool = True) -> str:
    """Start a research project: atelier searches and reads papers, then writes a plan.

    With wait_for_plan (default) this waits up to 3 minutes for the map and plan, sending
    progress; if it is still going after that, call get_project with the returned id.
    """
    p = (await _request("POST", "/projects", json={"question": question})).json()
    start = time.monotonic()
    while (
        wait_for_plan and p["status"] in ("mapping", "planning") and time.monotonic() - start < 180
    ):
        await ctx.report_progress(time.monotonic() - start, 180, f"{p['status']} {p['id']}")
        await asyncio.sleep(4)
        p = await _get(f"/projects/{p['id']}")
    return _project_md(p)


@tool
async def get_project(project_id: str) -> str:
    """A project's sources, plan, run state and verdicts."""
    return _project_md(await _get(f"/projects/{project_id}"))


@tool
async def approve(project_id: str) -> str:
    """Approve a planned project's plan and start the run. The run uses GPU time."""
    r = await _request("POST", f"/projects/{project_id}/approve")
    return _project_md(r.json())


@tool
async def run_events(
    project_id: str, after: int = 0, include_agent: bool = True, include_heartbeats: bool = False
) -> str:
    """The run's event log after a cursor: jobs, metrics, web calls and the agent's messages.

    Returns at most 150 lines and the cursor to pass as `after` next time.
    """
    page = await _get(f"/projects/{project_id}/events", after=after)
    shown = [
        e
        for e in page[:150]
        if (include_agent or e["source"] != "agent")
        and (include_heartbeats or e["type"] != "heartbeat")
    ]
    cursor = page[:150][-1]["seq"] if page else after
    more = " More events follow: call again with this cursor." if len(page) > 150 else ""
    if not shown:
        return f"No new events to show after {after}. next cursor: {cursor}.{more}"
    return "\n".join(_event_line(e) for e in shown) + f"\n\nnext cursor: {cursor}.{more}"


@tool
async def wait_for_run(project_id: str, ctx: Context, after: int = 0, max_wait_s: int = 120) -> str:
    """Follow a running project until its run ends or max_wait_s passes (at most 540).

    Reports jobs, metrics, errors, web calls and the agent's messages, not heartbeats or tool
    calls, and sends progress while it waits. Call again with the returned cursor to go on.
    """
    p = await _get(f"/projects/{project_id}")
    waiting_for = {
        "mapping": "its map; call get_project in a minute",
        "planning": "its plan; call get_project in a minute",
        "planned": "approval; show the user the plan, then call approve",
    }
    if p["status"] in waiting_for:
        return f"No run yet: project {project_id} is {p['status']}, waiting for {waiting_for[p['status']]}."
    limit = min(max(max_wait_s, 10), 540)
    start = time.monotonic()
    key: list[str] = []  # errors, metrics, deviations and the end: always kept
    other: list[str] = []
    while True:
        for e in await _get(f"/projects/{project_id}/events", after=after):
            after = e["seq"]
            if e["type"] == "heartbeat" or (e["source"] == "agent" and e["type"] == "tool"):
                continue
            important = e["type"] in ("error", "metric", "deviation", "finished", "done")
            (key if important else other).append(_event_line(e))
        p = await _get(f"/projects/{project_id}")
        ended = p["status"] in ("done", "failed")
        if ended or time.monotonic() - start > limit:
            break
        await ctx.report_progress(time.monotonic() - start, limit, f"run {p['status']}")
        await asyncio.sleep(10)
    run = p.get("run") or {}
    head = (
        f"Project {p['status']}; run {_v(run.get('status'))}, {run.get('gpu_seconds', 0):.0f} "
        "GPU-s."
        + ("" if ended else f" Still going: call again with after={after}.")
    )
    dropped = max(0, len(other) - 60)
    note = f"\n({dropped} earlier messages omitted; run_events shows them.)" if dropped else ""
    lines = sorted(key + other[dropped:], key=lambda ln: int(ln.split()[0]))
    body = "\n".join(lines) or "No new events."
    return f"{head}{note}\n\n{body}\n\ncursor: {after}"


@tool
async def findings(project_id: str) -> str:
    """A finished run's report, verdicts, and the provenance of every metric."""
    p = await _get(f"/projects/{project_id}")
    f = p.get("findings")
    if not f:
        return f"No findings yet; the project is {p['status']}."
    prov = f.get("provenance") or {}
    jobs = {j["job_id"]: j for j in prov.get("jobs", [])}
    out = [f["report_md"], "\n## Provenance"]
    for m in prov.get("metrics", []):
        j = jobs.get(m.get("job_id") or "", {})
        out.append(
            f"- {m.get('id')} = {m['value']} (baseline {m.get('baseline')}) from job "
            f"{m.get('job_id')}: `{j.get('command', '?')[:160]}` exit {j.get('exit_code')}, "
            f"{j.get('gpu_seconds', 0):.0f} GPU-s"
        )
    if f.get("media"):
        site = os.environ["ATELIER_URL"].rstrip("/")
        out.append("\n## Videos (open in a browser signed in to the site)")
        out += [
            f"- {v['experiment_id']} {v['name']}: {site}{v['url']} "
            f"({v['bytes'] / 1000:.0f} KB, from job {_v(v.get('job_id'))})"
            for v in f["media"]
        ]
    out.append("\n## Next directions")
    out += [f"- {d}" for d in f.get("next_directions", [])]
    return "\n".join(out)


@tool
async def watch_command(project_id: str, after: int = 0) -> str:
    """A shell command that follows a run without blocking this conversation.

    Run it in a background monitor (Claude Code's Monitor tool): it prints one line per job,
    metric, error, web call and agent message, then a final RUN ENDED line, and exits.
    """
    ENV_FILE.parent.mkdir(parents=True, exist_ok=True)
    ENV_FILE.touch(mode=0o600, exist_ok=True)
    ENV_FILE.chmod(0o600)
    ENV_FILE.write_text("".join(f"{k}={os.environ.get(k, '')}\n" for k in SETTINGS))
    script = Path(__file__).resolve()
    return (
        f"uv run -q --script {script} watch {project_id} --after {after}\n\n"
        "Run it with the Monitor tool (or any background shell). It reads the site's settings "
        f"from {ENV_FILE}, prints one line per event, and exits after a line starting "
        "'RUN ENDED'. Then call findings()."
    )


async def _watch(project_id: str, after: int) -> int:
    """`watch` mode: one flushed line per notable event; exit 0 when the run ends."""
    if not os.environ.get("ATELIER_URL") and ENV_FILE.exists():
        for line in ENV_FILE.read_text().splitlines():
            key, _, value = line.partition("=")
            os.environ.setdefault(key, value)
    while True:
        try:
            for e in await _get(f"/projects/{project_id}/events", after=after):
                after = e["seq"]
                if e["type"] == "heartbeat" or (e["source"] == "agent" and e["type"] == "tool"):
                    continue
                print(_event_line(e), flush=True)
            p = await _get(f"/projects/{project_id}")
        except ToolError as e:
            print(f"watch error (retrying): {e}", flush=True)
            await asyncio.sleep(15)
            continue
        if p["status"] in ("done", "failed"):
            run = p.get("run") or {}
            print(
                f"RUN ENDED: project {p['status']}, {run.get('gpu_seconds', 0):.0f} GPU-s. "
                f"Call findings('{project_id}').",
                flush=True,
            )
            return 0
        if p["status"] not in ("running",):
            print(f"RUN ENDED: no run, project is {p['status']}.", flush=True)
            return 1
        await asyncio.sleep(10)


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "watch":
        after = int(sys.argv[sys.argv.index("--after") + 1]) if "--after" in sys.argv else 0
        sys.exit(asyncio.run(_watch(sys.argv[2], after)))
    server.run()
