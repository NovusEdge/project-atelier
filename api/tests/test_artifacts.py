import json
import os
import sys
from pathlib import Path

from app import artifacts

RUN_JOB = Path(__file__).resolve().parents[2] / "infra" / "gpu" / "run-job"


def test_finished_experiments_uses_each_experiments_last_gpu_job():
    jobs = [
        {"kind": "gpu", "experiment_id": "E1", "exit_code": 1},
        {"kind": "gpu", "experiment_id": "E2", "exit_code": 0},
        {"kind": "gpu", "experiment_id": "E1", "exit_code": 0},
        {"kind": "gpu", "experiment_id": "E3", "exit_code": 0},
        {"kind": "gpu", "experiment_id": "E3", "exit_code": 2},
        {"kind": "cpu", "experiment_id": "E4", "exit_code": 0},
        {"kind": "gpu", "experiment_id": "../../x", "exit_code": 0},
    ]
    assert artifacts.finished_experiments(jobs) == ["E1", "E2"]


def test_collect_run_copies_out_through_run_job(tmp_path, monkeypatch):
    data = tmp_path / "data"
    out = data / "exp" / "run-1" / "E1" / "out"
    out.mkdir(parents=True)
    (out / "model.pt").write_bytes(b"w" * 100)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (
        bindir / "ssh"
    ).write_text(  # a fake ssh: runs run-job here with the last argument as the command
        "#!/bin/sh\nfor a; do last=$a; done\n"
        f'SSH_ORIGINAL_COMMAND="$last" PH_DATA={data} exec {sys.executable} {RUN_JOB}\n'
    )
    (bindir / "ssh").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    jobs = [
        {"kind": "gpu", "experiment_id": "E1", "exit_code": 0},
        {"kind": "gpu", "experiment_id": "E2", "exit_code": 0},
    ]  # E2 has no out/ on the box: empty tar
    got = artifacts.collect_run("ph@gpu", "KEY", "run-1", jobs, str(tmp_path / "store"))
    assert got[0]["name"] == "E1" and got[0]["size"] > 100
    assert (got[1]["name"], got[1]["error"]) == ("E2", "empty artifact")
    meta = json.loads((tmp_path / "store" / "run-1" / "E1" / "artifact.json").read_text())
    assert meta == got[0]
    assert artifacts.collect_run("", "KEY", "run-1", jobs, str(tmp_path / "store")) == []
