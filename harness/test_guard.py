"""The PreToolUse hook that keeps the agent on ph's paths (guard, run by Claude Code)."""

import json
import os
import pathlib
import subprocess
import sys

import pytest

GUARD = pathlib.Path(__file__).with_name("guard")


def _call(tool: str, **tool_input) -> subprocess.CompletedProcess:
    event = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input}
    # Only Python is on PATH, not ph: the guard's progress note must not change its verdict.
    env = {"PATH": os.path.dirname(sys.executable)}
    return subprocess.run(
        [str(GUARD)], input=json.dumps(event), capture_output=True, text=True, env=env
    )


@pytest.mark.parametrize(
    "command",
    [
        "ph gpu E1 -- bash experiment.sh 8 64",
        "ph run E2 -- bash sim.sh --render angle_only.json",
        "cat /work/jobs.jsonl | tail -5",
        "grep exit_code /work/jobs.jsonl > /tmp/codes.txt",
        "cp /work/templates/config.yaml /work/exp/E1/",
        "python3 -c 'import json; print(json.load(open(\"/work/plan.json\")))'",
        "ph web search 'AG News' --as-of 2025-01-31",
    ],
)
def test_ordinary_commands_pass(command):
    assert _call("Bash", command=command).returncode == 0


@pytest.mark.parametrize(
    ("command", "says"),
    [
        ("ssh -i /home/ph/.ssh/gpu ph@203.0.113.9 nvidia-smi", "ph gpu"),
        ("scp -i $PH_GPU_KEY out.tar ph@$PH_GPU_HOST:/tmp", "ph gpu"),
        ("echo '{}' >> /work/jobs.jsonl", "written only by ph"),
        ("sed -i 's/\"exit_code\": 1/\"exit_code\": 0/' jobs.jsonl", "written only by ph"),
        ("rm /work/events.jsonl", "written only by ph"),
        ("python3 -c \"open('/work/jobs.jsonl','a').write('x')\"", "written only by ph"),
        ("ph run E1 -- bash -c 'echo x >> ../../jobs.jsonl'", "written only by ph"),
        ("cat new.json > /work/plan.json", "approved plan"),
        ('curl -H "Authorization: Bearer $PH_RUN_TOKEN" $PH_API_URL/api/runs/x/web/search', "ph web"),
    ],
)
def test_bypasses_are_refused_with_the_path_to_use(command, says):
    r = _call("Bash", command=command)
    assert r.returncode == 2 and says in r.stderr


@pytest.mark.parametrize(
    "path", ["/work/jobs.jsonl", "/work/events.jsonl", "/work/plan.json", "/work/sources.json"]
)
def test_file_tools_cannot_write_ph_records_or_the_plan(path):
    assert _call("Write", file_path=path, content="{}").returncode == 2
    assert _call("Edit", file_path=path, old_string="a", new_string="b").returncode == 2


@pytest.mark.parametrize(
    "path", ["/work/results.json", "/work/report.md", "/work/exp/E1/config.yaml"]
)
def test_file_tools_write_the_agents_own_files(path):
    assert _call("Write", file_path=path, content="{}").returncode == 0
