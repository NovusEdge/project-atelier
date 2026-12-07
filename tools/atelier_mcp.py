# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp>=2.3,<3", "httpx>=0.28"]
# ///
"""atelier as MCP tools: open a session, talk to its lead, approve a plan, follow the run.

Talks to a deployed atelier over its web API. Settings come from the environment:
ATELIER_URL (https://<host>), ATELIER_USER and ATELIER_PASSWORD (the site's
basic auth). Add it to Claude Code with:

  claude mcp add atelier -e ATELIER_URL=... -e ATELIER_USER=... \\
    -e ATELIER_PASSWORD=... -- uv run --script tools/atelier_mcp.py

`atelier_mcp.py watch RUN_ID [--after N]` is a second mode, for a shell monitor rather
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
RUN_ENDED = ("done", "failed")

server = MCPServer(
    "atelier",
    instructions=(
        "atelier runs ML research. Open a project and a session on a model from models(), then "
        "talk to its lead with say(): it reads papers and proposes a plan. approve() starts the "
        "run; run() and wait_for_run() follow it. To follow a run without blocking, call "
        "watch_command() and run the command it returns in a background monitor (in Claude "
        "Code, the Monitor tool); wait_for_run() blocks instead. Approving starts a run that "
        "uses GPU time: show the user the plan and ask before approving."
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


def _read_from(artifact) -> str:
    """The end of a provenance line: the file and keys a metric was read from, if recorded."""
    if not isinstance(artifact, dict) or not artifact.get("path"):
        return ""
    where = f", read from {artifact['path']} at {artifact.get('key')}"
    return where + (
        f", baseline at {artifact['baseline_key']}" if artifact.get("baseline_key") else ""
    )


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

    A write is retried only when it cannot have reached the API (a refused connection, a 502 or
    503 from Caddy): after a read timeout or a 504 it may have been applied already.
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
                    "so check projects(), project() or session() before trying again"
                ) from e
            else:
                if r.status_code not in retry_codes or attempt == 4:
                    break
            await asyncio.sleep(3)
    if r.is_error:
        try:
            # FastAPI's detail holds every gate problem of a refused approval; keep it whole.
            detail = r.json()["detail"]
        except (ValueError, KeyError, TypeError):
            detail = r.text[:300]
        raise ToolError(f"{method} {path} -> {r.status_code}: {detail}")
    return r


async def _get(path: str, **params) -> dict | list:
    return (await _request("GET", path, params=params or None)).json()


async def _post(path: str, body: dict | None = None) -> dict:
    return (await _request("POST", path, json=body or {})).json()


async def _put(path: str, body: dict) -> dict:
    return (await _request("PUT", path, json=body)).json()


def _event_line(e: dict) -> str:
    m = (e.get("message") or "").replace("\n", " ")
    return f"{e['seq']:>5} {e['source']:<5} {e['type']:<10} {m[:300]}"


def _rule_md(r: dict) -> str:
    return (
        f"- rule for {r['hypothesis']}: {r['metric']} in {r['experiment']}, {r['better']} is "
        f"better, against {r['compare_to']}, on {r['seeds']} seed(s). Supported from a mean "
        f"gain of {r['supported']['mean_gain_min']}"
        f"{', every seed must improve' if r['supported'].get('every_seed_improves') else ''}"
        f", refuted up to {r['refuted']['mean_gain_max']}."
    )


def _plan_md(version: dict) -> list[str]:
    plan = version["plan"]
    out = [
        f"\n## Plan version {version['version']} ({version['status']}, by the {version['author']})",
        f"{plan['kind']} run. Intent: {plan['intent']}",
    ]
    out += [f"- {h['id']}: {h['text']}" for h in plan["hypotheses"]]
    out += [
        f"- {e['id']} (tests {e['hypothesis_id']}): {e['title']}, measures {e['measures']}, "
        f"~{e['est_gpu_minutes']} GPU-min"
        for e in plan["experiments"]
    ]
    out += [_rule_md(r) for r in plan.get("pass_rules") or []]
    out.append(f"GPU budget {_v(plan['limits']['gpu_budget_seconds'], ' s')}.")
    if plan.get("rules_sha256"):
        out.append(f"Rules frozen at approval, sha256 {plan['rules_sha256']}.")
    if version.get("run_id"):
        out.append(f"Approved: run `{version['run_id']}`.")
    return out


def _session_md(s: dict, last: int = 30) -> str:
    state = "the lead is working" if s["working"] else "waiting for you"
    out = [
        f"# {s['title'] or '(untitled)'}",
        f"session `{s['id']}` on {s['model']} · {state} · {s['tokens_used']:,} tokens used",
    ]
    for line in s["conversation"][-last:]:
        if line["kind"] in ("owner", "lead"):
            out.append(f"\n**{line['kind']}**: {line['text']}")
        else:
            out.append(f"- _{line['kind']}_: {line['text']}")
    if s.get("plan"):
        out += _plan_md(s["plan"])
    out += [f"\nRun `{r['id']}` ({r['kind']}): {r['status']}. {r['question']}" for r in s["runs"]]
    return "\n".join(out)


def _sources_md(sources: list[dict]) -> list[str]:
    out = []
    for s in sources:
        quote = "quote verified" if s.get("quote_verified") else "quote NOT found in text"
        out.append(
            f"- [{s['id']}] {s['title']}: {s.get('read_depth', '?')} text, "
            f"{s.get('chars', 0):,} chars, {quote}, relevance {s.get('relevance')}\n"
            f"  claim: {s['claim']}\n  {s['url']}"
        )
    return out


def _findings_md(f: dict) -> list[str]:
    out = ["\n## Verdicts"]
    for h in f["hypotheses"]:
        how = "computed from the pass rules" if h.get("computed") else "the agent's reading"
        out.append(f"- {h['id']} **{h['verdict']}** ({how}): {h['evidence']}")
        if h.get("agent_note"):
            out.append(f"  The agent's note: {h['agent_note']}")
    out += ["\n## Report", f["report_md"]]
    refused = f.get("gate") or {}
    if refused.get("problems"):
        out.append("\n## The evidence gate refused this run")
        out += [f"- {p}" for p in refused["problems"]]
    prov = f.get("provenance") or {}
    jobs = {j["job_id"]: j for j in prov.get("jobs", [])}
    if prov.get("metrics"):
        out.append("\n## Provenance")
    for m in prov.get("metrics", []):
        j = jobs.get(m.get("job_id") or "", {})
        out.append(
            f"- {m.get('id')} = {m['value']} (baseline {m.get('baseline')}) from job "
            f"{m.get('job_id')}: `{j.get('command', '?')[:160]}` exit {j.get('exit_code')}, "
            f"{j.get('gpu_seconds', 0):.0f} GPU-s{_read_from(m.get('artifact'))}"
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
    return out


def _run_md(r: dict) -> str:
    out = [
        f"# Run {r['id']}: {r['status']}{' (stalled)' if r.get('stalled') else ''}",
        r["question"],
        f"{r['gpu_seconds']:.0f} of {r['gpu_budget_seconds']} GPU-s",
    ]
    if r.get("failure"):
        f = r["failure"]
        out.append(f"Failed at {f['stage']} ({f['service']}): {f['message']}")
    plan = r.get("plan") or {}
    out += [_rule_md(x) for x in plan.get("pass_rules") or []]
    if plan.get("rules_sha256"):
        out.append(f"Rules frozen at approval, sha256 {plan['rules_sha256']}.")
    for x in r.get("experiments", []):
        ms = ", ".join(f"{m['name']} {m['value']} vs {_v(m.get('baseline'))}" for m in x["metrics"])
        out.append(f"- {x['id']}: {x['status']}, {x['gpu_seconds']:.0f} GPU-s. {ms}")
    if r.get("findings"):
        out += _findings_md(r["findings"])
    return "\n".join(out)


async def _until_idle(session_id: str, ctx: Context, max_wait_s: int = 600) -> dict:
    start = time.monotonic()
    while True:
        s = await _get(f"/sessions/{session_id}")
        waited = time.monotonic() - start
        if not s["working"] or waited > max_wait_s:
            return s
        await ctx.report_progress(waited, max_wait_s, "the lead is working")
        await asyncio.sleep(5)


async def _say(session_id: str, text: str, ctx: Context, wait: bool, last: int = 30) -> str:
    s = await _post(f"/sessions/{session_id}/messages", {"text": text})
    if wait:
        s = await _until_idle(session_id, ctx)
    return _session_md(s, last)


@tool
async def models() -> str:
    """The models a session's lead can run on."""
    return "\n".join(f"- `{m['id']}`" for m in await _get("/models"))


@tool
async def projects() -> str:
    """Every open project."""
    rows = await _get("/projects")
    return "\n".join(f"- `{p['id']}` {p['name']}" for p in rows) or "No projects."


@tool
async def new_project(name: str) -> str:
    """Create a project: a named topic that holds sessions, runs and a reading list."""
    p = await _post("/projects", {"name": name})
    return f"Project `{p['id']}` created."


@tool
async def project(project_id: str) -> str:
    """A project's sessions, runs and reading list."""
    p = await _get(f"/projects/{project_id}")
    out = [f"# {p['name']}", "\n## Sessions"]
    out += [f"- `{s['id']}` {s['title'] or '(untitled)'} on {s['model']}" for s in p["sessions"]]
    out += ["\n## Runs"]
    out += [f"- `{r['id']}` {r['kind']}, {r['status']}: {r['question']}" for r in p["runs"]]
    out += ["\n## Reading list"] + _sources_md(p["sources"])
    return "\n".join(out)


@tool
async def new_session(
    project_id: str, model: str, question: str, ctx: Context, wait: bool = True
) -> str:
    """Open a session on a model from models() and ask the lead a question. With wait, returns
    when the lead has answered."""
    s = await _post(f"/projects/{project_id}/sessions", {"model": model})
    return await _say(s["id"], question, ctx, wait)


@tool
async def say(session_id: str, text: str, ctx: Context, wait: bool = True) -> str:
    """Write to the session's lead. With wait, returns when the lead has answered."""
    return await _say(session_id, text, ctx, wait)


@tool
async def session(session_id: str, last: int = 30) -> str:
    """The session's last lines of conversation, its plan and its runs."""
    return _session_md(await _get(f"/sessions/{session_id}"), last)


@tool
async def edit_plan(session_id: str, plan: dict) -> str:
    """Replace the session's plan with your own version, pass rules included.

    plan is {"kind": "explore" | "test", "intent", "hypotheses": [{"id", "text"}],
    "experiments": [{"id", "hypothesis_id", "title", "measures", "est_gpu_minutes"}],
    "pass_rules": [...]}. A test run needs exactly one rule for each hypothesis:
    {"hypothesis", "experiment", "metric", "compare_to", "better": "higher" | "lower", "seeds",
    "supported": {"mean_gain_min", "every_seed_improves"}, "refuted": {"mean_gain_max"}}.
    The new version waits for approval; call approve with the version number it shows. Show the
    owner the plan and ask before approving.
    """
    return _session_md(await _put(f"/sessions/{session_id}/plan", plan), last=5)


@tool
async def approve(session_id: str, version: int) -> str:
    """Approve the plan version waiting in the session. That starts a run on real machines and
    uses GPU time: show the owner the plan and ask first."""
    s = await _post(f"/sessions/{session_id}/approve", {"version": version})
    started = [r for r in s["runs"] if r["status"] in ("starting", "running")]
    return f"Approved. Run `{started[-1]['id']}` is starting." if started else _session_md(s)


@tool
async def run(run_id: str) -> str:
    """A run's state, metrics, verdicts, report and provenance."""
    return _run_md(await _get(f"/runs/{run_id}"))


@tool
async def test_run(run_id: str) -> str:
    """Draft a test run from a finished explore run, in its session. The lead checks the rules."""
    return _session_md(await _post(f"/runs/{run_id}/test"), last=5)


@tool
async def run_events(
    run_id: str,
    after: int = 0,
    include_agent: bool = True,
    include_heartbeats: bool = False,
) -> str:
    """The run's event log after a cursor: jobs, metrics, web calls and the agent's messages.

    Returns at most 150 lines and the cursor to pass as `after` next time.
    """
    page = await _get(f"/runs/{run_id}/events", after=after)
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


def _is_chatter(e: dict) -> bool:
    return e["type"] == "heartbeat" or (e["source"] == "agent" and e["type"] == "tool")


@tool
async def wait_for_run(run_id: str, ctx: Context, after: int = 0, max_wait_s: int = 120) -> str:
    """Follow a run until it ends or max_wait_s passes (at most 540).

    Reports jobs, metrics, errors, web calls and the agent's messages, not heartbeats or tool
    calls, and sends progress while it waits. Call again with the returned cursor to go on.
    """
    limit = min(max(max_wait_s, 10), 540)
    start = time.monotonic()
    key: list[str] = []  # errors, metrics, deviations and the end: always kept
    other: list[str] = []
    while True:
        for e in await _get(f"/runs/{run_id}/events", after=after):
            after = e["seq"]
            if _is_chatter(e):
                continue
            important = e["type"] in (
                "error",
                "metric",
                "deviation",
                "finished",
                "done",
            )
            (key if important else other).append(_event_line(e))
        r = await _get(f"/runs/{run_id}")
        ended = r["status"] in RUN_ENDED
        if ended or time.monotonic() - start > limit:
            break
        await ctx.report_progress(time.monotonic() - start, limit, f"run {r['status']}")
        await asyncio.sleep(10)
    head = f"Run {r['status']}, {r['gpu_seconds']:.0f} GPU-s." + (
        " The run() tool shows the verdicts."
        if ended
        else f" Still going: call again with after={after}."
    )
    dropped = max(0, len(other) - 60)
    note = f"\n({dropped} earlier messages omitted; run_events shows them.)" if dropped else ""
    lines = sorted(key + other[dropped:], key=lambda ln: int(ln.split()[0]))
    body = "\n".join(lines) or "No new events."
    return f"{head}{note}\n\n{body}\n\ncursor: {after}"


@tool
async def watch_command(run_id: str, after: int = 0) -> str:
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
        f"uv run -q --script {script} watch {run_id} --after {after}\n\n"
        "Run it with the Monitor tool (or any background shell). It reads the site's settings "
        f"from {ENV_FILE}, prints one line per event, and exits after a line starting "
        "'RUN ENDED'. Then call run()."
    )


async def _watch(run_id: str, after: int) -> int:
    """`watch` mode: one flushed line per notable event; exit 0 when the run ends."""
    if not os.environ.get("ATELIER_URL") and ENV_FILE.exists():
        for line in ENV_FILE.read_text().splitlines():
            key, _, value = line.partition("=")
            os.environ.setdefault(key, value)
    while True:
        try:
            for e in await _get(f"/runs/{run_id}/events", after=after):
                after = e["seq"]
                if _is_chatter(e):
                    continue
                print(_event_line(e), flush=True)
            r = await _get(f"/runs/{run_id}")
        except ToolError as e:
            if "-> 404:" in str(e):
                print(f"RUN ENDED: there is no run {run_id}; check the id.", flush=True)
                return 1
            print(f"watch error (retrying): {e}", flush=True)
            await asyncio.sleep(15)
            continue
        if r["status"] in RUN_ENDED:
            print(
                f"RUN ENDED: {r['status']}, {r['gpu_seconds']:.0f} GPU-s. Call run('{run_id}').",
                flush=True,
            )
            return 0
        await asyncio.sleep(10)


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "watch":
        after = int(sys.argv[sys.argv.index("--after") + 1]) if "--after" in sys.argv else 0
        sys.exit(asyncio.run(_watch(sys.argv[2], after)))
    server.run()
