import json
import os
import sys
from pathlib import Path

from app import artifacts, jobtokens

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


def test_an_artifact_store_that_cannot_be_created_is_an_error_on_each_experiment(tmp_path):
    (tmp_path / "file").write_text("")
    jobs = [{"kind": "gpu", "experiment_id": "E1", "exit_code": 0}]
    got = artifacts.collect_run(
        "ph@gpu", "KEY", "run-1", jobs, str(tmp_path / "file" / "store"), tokens={"E1": "t"}
    )
    assert got[0]["name"] == "E1" and "cannot be created" in got[0]["error"]


def test_collect_run_copies_out_through_run_job(tmp_path, monkeypatch):
    data = tmp_path / "data"
    out = data / "exp" / "run-1" / "E1" / "out"
    out.mkdir(parents=True)
    (out / "model.pt").write_bytes(b"w" * 100)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    secret = tmp_path / "job.secret"
    secret.write_bytes(b"s")
    (
        bindir / "ssh"
    ).write_text(  # a fake ssh: runs run-job here with the last argument as the command
        "#!/bin/sh\nfor a; do last=$a; done\n"
        f'SSH_ORIGINAL_COMMAND="$last" PH_DATA={data} PH_JOB_SECRET_FILE={secret} '
        f"exec {sys.executable} {RUN_JOB}\n"
    )
    (bindir / "ssh").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    jobs = [
        {"kind": "gpu", "experiment_id": "E1", "exit_code": 0},
        {"kind": "gpu", "experiment_id": "E2", "exit_code": 0},
    ]  # E2 has no out/ on the box: empty tar
    jt = jobtokens.load()
    tokens = {
        e: jt.mint(b"s", {"use": "fetch", "run": "run-1", "exp": e, "exp_at": 4e9})
        for e in ("E1", "E2")
    }
    got = artifacts.collect_run(
        "ph@gpu", "KEY", "run-1", jobs, str(tmp_path / "store"), tokens=tokens
    )
    assert got[0]["name"] == "E1" and got[0]["size"] > 100
    assert (got[1]["name"], got[1]["error"]) == ("E2", "empty artifact")
    meta = json.loads((tmp_path / "store" / "run-1" / "E1" / "artifact.json").read_text())
    assert meta == got[0]
    gone = artifacts.collect_run("", "KEY", "run-1", jobs, str(tmp_path / "store"))
    assert [(g["name"], "GPU box was off" in g["error"]) for g in gone] == [
        ("E1", True),
        ("E2", True),
    ]
    assert artifacts.collect_run("", "KEY", "run-1", [], str(tmp_path / "store")) == []
