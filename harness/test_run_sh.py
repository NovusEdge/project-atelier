import json
import os
import stat
import subprocess
from pathlib import Path

RUN_SH = Path(__file__).with_name("run.sh")


def _script(path: Path, body: str) -> None:
    path.write_text("#!/usr/bin/env bash\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def _run(tmp_path: Path, agent="claude", **extra) -> tuple[list[str], dict[str, str], str]:
    bin_dir, work = tmp_path / "bin", tmp_path / "work"
    bin_dir.mkdir()
    work.mkdir()
    (work / "BRIEF.md").write_text("brief")
    _script(
        bin_dir / agent,
        f'printf "%s\\n" "$@" > {tmp_path}/argv\nenv > {tmp_path}/env\necho "{{}}"\n',
    )
    _script(
        bin_dir / "atelier",
        f'if [ "$1" = filter-agent ]; then cat; exit ${{FILTER_EXIT:-0}}; else echo "$@" >> {tmp_path}/events; fi\n',
    )
    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "PH_WORK": str(work),
        "PH_MODEL": "m",
        "PH_MAX_TURNS": "5",
        **extra,
    }
    subprocess.run(["bash", str(RUN_SH)], env=env, check=False, timeout=30)
    argv = (tmp_path / "argv").read_text().splitlines()
    child_env = dict(
        line.split("=", 1) for line in (tmp_path / "env").read_text().splitlines() if "=" in line
    )
    return argv, child_env, (tmp_path / "events").read_text()


def test_run_sh_starts_the_agent_on_atelier_paths_and_writes_done(tmp_path):
    argv, env, events = _run(tmp_path)
    # A -p session that ends its turn waiting on a background job or a Monitor never wakes
    # again, and run.sh then reports the run done with the GPU job still running.
    disallowed = argv[argv.index("--disallowedTools") + 1].split(",")
    assert {"Monitor", "TaskStop", "WebFetch", "WebSearch"} <= set(disallowed)
    assert env["CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"] == "1"

    assert argv[argv.index("--settings") + 1] == "/opt/ph/settings.json"
    settings = json.loads(RUN_SH.with_name("settings.json").read_text())
    (entry,) = settings["hooks"]["PreToolUse"]
    assert {"Bash", "Write", "Edit"} <= set(entry["matcher"].split("|"))
    assert entry["hooks"] == [{"type": "command", "command": "/opt/ph/guard"}]

    assert int(env["BASH_MAX_TIMEOUT_MS"]) >= 20 * 60 * 1000
    assert int(env["BASH_DEFAULT_TIMEOUT_MS"]) >= 20 * 60 * 1000
    assert events.startswith("event done")


def test_a_pi_track_runs_pi_with_the_gateways_models_json(tmp_path):
    models = tmp_path / "pi-models.json"
    models.write_text('{"providers": {}}')
    home = tmp_path / "home"
    argv, env, events = _run(
        tmp_path, agent="pi", PH_HARNESS="pi", PH_PI_MODELS=str(models), HOME=str(home)
    )
    assert argv[:6] == ["--mode", "json", "--no-session", "--provider", "atelier", "--model"]
    assert argv[6] == "m" and argv[-1] == "brief"
    assert env["PI_OFFLINE"] == "1"
    assert (home / ".pi" / "agent" / "models.json").read_text() == '{"providers": {}}'
    assert events.startswith("event done")


def test_a_pi_run_whose_last_model_call_failed_is_done_with_code_1(tmp_path):
    models = tmp_path / "pi-models.json"
    models.write_text("{}")
    _, _, events = _run(
        tmp_path, agent="pi", PH_HARNESS="pi", PH_PI_MODELS=str(models), HOME=str(tmp_path), FILTER_EXIT="1"
    )
    assert events.strip().endswith("--code 1")
