import json
import os
import stat
import subprocess
from pathlib import Path

RUN_SH = Path(__file__).with_name("run.sh")


def _script(path: Path, body: str) -> None:
    path.write_text("#!/usr/bin/env bash\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def _run(tmp_path: Path) -> tuple[list[str], dict[str, str], str]:
    bin_dir, work = tmp_path / "bin", tmp_path / "work"
    bin_dir.mkdir()
    work.mkdir()
    (work / "BRIEF.md").write_text("brief")
    _script(
        bin_dir / "claude",
        f'printf "%s\\n" "$@" > {tmp_path}/argv\nenv > {tmp_path}/env\necho "{{}}"\n',
    )
    _script(
        bin_dir / "ph",
        f'if [ "$1" = filter-agent ]; then cat; else echo "$@" >> {tmp_path}/events; fi\n',
    )
    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "PH_WORK": str(work),
        "PH_MODEL": "m",
        "PH_MAX_TURNS": "5",
    }
    subprocess.run(["bash", str(RUN_SH)], env=env, check=False, timeout=30)
    argv = (tmp_path / "argv").read_text().splitlines()
    child_env = dict(
        line.split("=", 1) for line in (tmp_path / "env").read_text().splitlines() if "=" in line
    )
    return argv, child_env, (tmp_path / "events").read_text()


def test_agent_cannot_background_work_or_wait_on_monitors(tmp_path):
    # A -p session that ends its turn waiting on a background job or a Monitor never wakes
    # again, and run.sh then reports the run done with the GPU job still running.
    argv, env, _ = _run(tmp_path)
    disallowed = argv[argv.index("--disallowedTools") + 1].split(",")
    assert {"Monitor", "TaskStop", "WebFetch", "WebSearch"} <= set(disallowed)
    assert env["CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"] == "1"


def test_agent_runs_with_the_guard_hook(tmp_path):
    argv, _, _ = _run(tmp_path)
    assert argv[argv.index("--settings") + 1] == "/opt/ph/settings.json"
    settings = json.loads(RUN_SH.with_name("settings.json").read_text())
    (entry,) = settings["hooks"]["PreToolUse"]
    assert {"Bash", "Write", "Edit"} <= set(entry["matcher"].split("|"))
    assert entry["hooks"] == [{"type": "command", "command": "/opt/ph/guard"}]


def test_foreground_bash_can_outlast_a_gpu_job(tmp_path):
    _, env, _ = _run(tmp_path)
    assert int(env["BASH_MAX_TIMEOUT_MS"]) >= 20 * 60 * 1000
    assert int(env["BASH_DEFAULT_TIMEOUT_MS"]) >= 20 * 60 * 1000


def test_done_is_written_when_the_agent_exits(tmp_path):
    _, _, events = _run(tmp_path)
    assert events.startswith("event done")
