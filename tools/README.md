# Atelier from an MCP client

[Atelier](../README.md) runs machine-learning research for you: it reads the papers, proposes a plan and, once you approve, runs the experiments. [The MCP server](atelier_mcp.py) lets Claude Code, Claude Desktop, Codex or any other MCP client use a running node. You open a session with a lead agent, talk to it about your question, read its plan, approve a version, follow the run, and read the findings, all from the chat. The server calls [the node's API](../api/README.md) over HTTP, and nothing runs on your machine except the script.

## What you need

- [uv](https://docs.astral.sh/uv/). The script declares its own dependencies (`mcp`, `httpx`), so there is nothing else to install.
- A clone of this repository.
- The address of a node you may use, as `ATELIER_URL`. The examples below write it as `https://atelier.example.org`.
- That node's owner login, as `ATELIER_USER` and `ATELIER_PASSWORD`. A node has one login, and its API asks for it on every route this server calls. The user is `owner` unless the node sets `OWNER_USER`, and the password is the node's `OWNER_PASSWORD`. The script sends a login only when `ATELIER_USER` is set.

## Claude Code

From the repository root:

```sh
claude mcp add atelier --scope user \
  -e ATELIER_URL=https://atelier.example.org \
  -e ATELIER_USER=owner -e ATELIER_PASSWORD='<password>' \
  -- uv run --script "$PWD/tools/atelier_mcp.py"
```

Check it with `claude mcp list`, which should show `atelier: ... Connected`. Inside a session, `/mcp` lists its tools and reconnects it after the script changes.

## Claude Desktop

Add this to `claude_desktop_config.json` (Settings, Developer, Edit Config), then restart the app. Claude Desktop does not read your shell's `PATH`, so give the full path to `uv` (from `which uv`) and to the script:

```json
{
  "mcpServers": {
    "atelier": {
      "command": "/full/path/to/uv",
      "args": ["run", "--script", "/full/path/to/atelier/tools/atelier_mcp.py"],
      "env": {
        "ATELIER_URL": "https://atelier.example.org",
        "ATELIER_USER": "<user>",
        "ATELIER_PASSWORD": "<password>"
      }
    }
  }
}
```

## Codex

In `~/.codex/config.toml`:

```toml
[mcp_servers.atelier]
command = "uv"
args = ["run", "--script", "/full/path/to/atelier/tools/atelier_mcp.py"]
env = { ATELIER_URL = "https://atelier.example.org", ATELIER_USER = "<user>", ATELIER_PASSWORD = "<password>" }
```

## Tools

| Tool | Does |
|---|---|
| `models()` | The models a session's lead can run on |
| `projects()` | Every open project |
| `new_project(name)` | Creates a project: a named topic that holds sessions, runs and a reading list |
| `project(project_id)` | The project's sessions, runs and reading list |
| `new_session(project_id, model, question)` | Opens a session on a model from `models()` and asks its lead the question. Waits until the lead has answered |
| `say(session_id, text)` | Writes to the lead, which reads papers and proposes plan versions. Waits until it has answered |
| `session(session_id, last)` | The last lines of the conversation, the latest plan version and the session's runs |
| `edit_plan(session_id, plan)` | Replaces the plan with your own version, pass rules included. It waits for approval like the lead's versions |
| `approve(session_id, version)` | Starts a run from that plan version. **A run uses GPU time**: the server tells the client to show you the plan and ask first |
| `run(run_id)` | The run's state, metrics, verdicts, report, where every number came from (job, command, exit code, GPU time) and links to any videos |
| `run_events(run_id, after)` | The raw event log after a cursor |
| `wait_for_run(run_id)` | Follows the run inside the tool call, for clients without a monitor. Returns after 2 minutes with a cursor to continue |
| `test_run(run_id)` | Drafts a test run, with pass rules, from a finished explore run, in its session. The lead checks the rules and you approve as usual |
| `watch_command(run_id)` | A shell command that follows the run without blocking the chat. In Claude Code, the agent runs it with the Monitor tool and gets one notification per job, metric and error |

A first session: `new_project`, then `new_session` with your question, then `say` until the lead has proposed a plan you like (`edit_plan` if you want to change it yourself), then `approve`, `wait_for_run` and `run`. For example: "Use atelier to find out whether label smoothing helps when Qwen3-0.6B is fine-tuned on a few hundred AG News examples. Show me the plan before approving, then watch the run."

## When something goes wrong

- `-> 401` in a tool error means the user or password is missing or wrong.
- `-> 503: set OWNER_PASSWORD` means the node has no owner password set. Until it has one, every route this server calls answers 503.
- `cannot reach atelier` means the API is down or unreachable from your network. The server retries for about 12 seconds first, which covers a redeploy.
- `watch_command` returns a shell command that runs without the server's environment. To make that work it writes the three settings, the password included, to `~/.cache/atelier/env`, readable only by you.

## Changing the server

The script is one file with its dependencies declared at the top, and no test covers it. It calls the node's routes for projects, sessions, models and runs, which [`openapi.json`](../openapi.json) describes, so a change to one of those routes needs a change here. `watch` is a second mode of the same script, for a shell: `uv run --script tools/atelier_mcp.py watch RUN_ID` prints one line per run event and exits when the run ends.
