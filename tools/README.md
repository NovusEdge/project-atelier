# Atelier from an MCP client

Atelier runs machine-learning research for you: it reads the papers, proposes a plan and, once you approve, runs the experiments. `atelier_mcp.py` lets Claude Code, Claude Desktop, Codex or any other MCP client use a running Atelier API. You ask a question, read the sources and the plan, approve it, follow the run, and read the findings, all from the chat. The server calls the API over HTTP, and nothing runs on your machine except the script.

## What you need

- [uv](https://docs.astral.sh/uv/). The script declares its own dependencies (`mcp`, `httpx`), so there is nothing else to install.
- A clone of this repository.
- The address of an Atelier API you may use, as `ATELIER_URL`. The examples below write it as `https://atelier.example.org`.
- If that deployment sits behind basic auth, also `ATELIER_USER` and `ATELIER_PASSWORD`. The API has no login of its own, so a deployment that anyone can reach should sit behind one.

## Claude Code

From the repository root:

```sh
claude mcp add atelier --scope user \
  -e ATELIER_URL=https://atelier.example.org \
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
| `research(question)` | Starts a project, then waits up to 3 minutes for the sources and the plan |
| `get_project(project_id)` | Sources, plan, run state and verdicts |
| `list_projects()` | Every project, newest first |
| `approve(project_id)` | Starts the run. **A run uses GPU time**: the server tells the client to show you the plan and ask first |
| `watch_command(project_id)` | A shell command that follows the run without blocking the chat. In Claude Code, the agent runs it with the Monitor tool and gets one notification per job, metric and error |
| `wait_for_run(project_id)` | Follows the run inside the tool call, for clients without a monitor. Returns after 2 minutes with a cursor to continue |
| `run_events(project_id, after)` | The raw event log after a cursor |
| `findings(project_id)` | The report, the verdicts, where every number came from (job, command, exit code, GPU time) and links to any videos the run rendered |

A first session can be as short as: "Use atelier to find out whether label smoothing helps when Qwen3-0.6B is fine-tuned on a few hundred AG News examples. Show me the plan before approving, then watch the run."

## When something goes wrong

- **`-> 401`** in a tool error means the user or password is wrong.
- **`cannot reach atelier`** means the API is down or unreachable from your network. The server retries for about 12 seconds first, which covers a redeploy.
- **`watch_command` without the server's environment.** It writes the settings to `~/.cache/atelier/env`, readable only by you, so the shell command it returns works without them.
