"""The PreToolUse hook that keeps the agent on atelier's paths (guard, run by Claude Code)."""

import json
import os
import pathlib
import subprocess
import sys

import pytest

GUARD = pathlib.Path(__file__).with_name("guard")


def _call(tool: str, **tool_input) -> subprocess.CompletedProcess:
    event = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input}
    # Only Python is on PATH, not atelier: the guard's progress note must not change its verdict.
    env = {"PATH": os.path.dirname(sys.executable)}
    return subprocess.run(
        [str(GUARD)], input=json.dumps(event), capture_output=True, text=True, env=env
    )


@pytest.mark.parametrize(
    "command",
    [
        "atelier gpu E1 -- bash experiment.sh 8 64",
        "cat /work/jobs.jsonl | tail -5",
        "grep exit_code /work/jobs.jsonl > /tmp/codes.txt",
        "cp /work/templates/config.yaml /work/exp/E1/",
        "python3 -c 'import json; print(json.load(open(\"/work/plan.json\")))'",
        "cat /work/read/S3/2.md | head -40",
        "ls -ln /work/read/S3/",
        "grep -n 'ln(' /work/read/S2/1.md",
        "cat /work/read/S2/1.md > /work/exp/E1/notes.txt",
        "cp /work/read/S2/1.md /work/exp/E1/notes.md",
        "cp /work/jobs.jsonl /tmp/x",
        "cp -r /work/read/S2 /work/exp/E1/",
    ],
)
def test_ordinary_commands_pass(command):
    assert _call("Bash", command=command).returncode == 0


@pytest.mark.parametrize(
    ("command", "says"),
    [
        ("ssh -i /home/ph/.ssh/gpu ph@203.0.113.9 nvidia-smi", "atelier gpu"),
        ("scp -i $PH_GPU_KEY out.tar ph@$PH_GPU_HOST:/tmp", "atelier gpu"),
        ("cat /opt/ph/gpu-key", "atelier gpu"),
        ("echo '{}' >> /work/jobs.jsonl", "written only by atelier"),
        ("sed -i 's/\"exit_code\": 1/\"exit_code\": 0/' jobs.jsonl", "written only by atelier"),
        ("rm /work/events.jsonl", "written only by atelier"),
        ("python3 -c \"open('/work/jobs.jsonl','a').write('x')\"", "written only by atelier"),
        ("atelier run E1 -- bash -c 'echo x >> ../../jobs.jsonl'", "written only by atelier"),
        ("cat new.json > /work/plan.json", "approved plan"),
        ('curl -H "Authorization: Bearer $PH_RUN_TOKEN" $PH_API_URL/api/runs/x/web/search', "atelier web"),
        ("curl -d '{}' http://api/api/runs/x/read", "atelier read"),
        ("echo '{}' >> /work/reads.jsonl", "written only by atelier"),
        ("echo 'Rank 16 reaches 0.99.' > /work/read/S3/2.md", "written only by atelier read"),
        ("rm -r read/S3", "written only by atelier read"),
        ("cp x /work/reads.jsonl", "written only by atelier"),
        ("cp /tmp/forged/jobs.jsonl /work/", "written only by atelier"),
        ("cd /tmp/forged && cp jobs.jsonl /work", "written only by atelier"),
        ("cp /tmp/forged/events.jsonl ./", "written only by atelier"),
        ("cd /work && cp /tmp/plan.json .", "approved plan"),
        ("cp x /work/read/S3/2.md", "written only by atelier read"),
        ("cd /work && cp x read/S3/2.md", "written only by atelier read"),
        ("ls; ln -sf x /work/jobs.jsonl", "written only by atelier"),
        ("bash -c 'rm /work/jobs.jsonl'", "written only by atelier"),
        ('sh -c "mv x /work/reads.jsonl"', "written only by atelier"),
        ("sudo rm /work/jobs.jsonl", "written only by atelier"),
        ("timeout 5 rm /work/jobs.jsonl", "written only by atelier"),
        ("env rm /work/jobs.jsonl", "written only by atelier"),
        ("nohup mv x /work/events.jsonl", "written only by atelier"),
        ("if true; then rm /work/jobs.jsonl; fi", "written only by atelier"),
        ("{ rm /work/jobs.jsonl; }", "written only by atelier"),
        ("xargs rm < list.txt /work/jobs.jsonl", "written only by atelier"),
        ("atelier run E1 -- bash -c 'mv forged.jsonl ../../jobs.jsonl'", "written only by atelier"),
        ("for f in a; do cp x /work/jobs.jsonl; done", "written only by atelier"),
        ("sudo cp x /work/jobs.jsonl 2>&1", "written only by atelier"),
        ("mv /work/jobs.jsonl /tmp/away", "written only by atelier"),
        ("time nice truncate -s 0 /work/events.jsonl", "written only by atelier"),
        ("bash -c 'cp x /work/read/S3/2.md'", "written only by atelier read"),
    ],
)
def test_bypasses_are_refused_with_the_path_to_use(command, says):
    r = _call("Bash", command=command)
    assert r.returncode == 2 and says in r.stderr


@pytest.mark.parametrize(
    "path",
    ["/work/jobs.jsonl", "/work/plan.json",
     "/work/read/S3/2.md", "read/S3/9.md", "/work/read/./S3/2.md", "/work/read//S3/2.md",
     "/work/exp/E1/../../jobs.jsonl"],
)
def test_file_tools_cannot_write_ph_records_or_the_plan(path):
    assert _call("Write", file_path=path, content="{}").returncode == 2
    assert _call("Edit", file_path=path, old_string="a", new_string="b").returncode == 2


@pytest.mark.parametrize(
    "path", ["/work/results.json", "/work/report.md", "/work/exp/E1/config.yaml", "/work/exp/E1/read/Summary.md"]
)
def test_file_tools_write_the_agents_own_files(path):
    assert _call("Write", file_path=path, content="{}").returncode == 0


def test_the_guard_loads_on_the_oldest_python_it_must_support():
    import ast

    ast.parse(GUARD.read_text(), feature_version=(3, 8))
    assert "from __future__ import annotations" in GUARD.read_text()
