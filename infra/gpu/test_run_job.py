import base64
import hashlib
import hmac
import importlib.machinery
import importlib.util
import io
import json
import os
import pathlib
import subprocess
import sys
import tarfile
import time

RUN_JOB = pathlib.Path(__file__).parent / "run-job"
SECRET = b"test-secret"


def _load():
    loader = importlib.machinery.SourceFileLoader("run_job", str(RUN_JOB))
    spec = importlib.util.spec_from_loader("run_job", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def _env(tmp_path, command: str, **extra):
    secret = tmp_path / "job.secret"
    secret.write_bytes(SECRET)
    run_dir = tmp_path / "run"  # a box that has passed doctor; a test passes PH_RUN_DIR for one that has not
    run_dir.mkdir(exist_ok=True)
    (run_dir / "doctor.json").write_text('{"schema_version": 1, "passed": true, "problems": []}')
    return {**os.environ, "SSH_ORIGINAL_COMMAND": command, "PH_DATA": str(tmp_path / "data"),
            "PH_JOB_SECRET_FILE": str(secret), "PH_GPU_COUNT": "4", "PH_RUN_DIR": str(run_dir), **extra}


def _call(tmp_path, command: str, stdin: bytes = b"", **extra):
    return subprocess.run([sys.executable, str(RUN_JOB)], input=stdin, env=_env(tmp_path, command, **extra),
                          capture_output=True, check=False)


def mint(claims: dict, secret: bytes = SECRET) -> str:
    """The reference token minting the API must match."""
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    sig = hmac.new(secret, payload.encode(), hashlib.sha256).digest()
    return payload + "." + base64.urlsafe_b64encode(sig).rstrip(b"=").decode()


def _claims(**over):
    return {"use": "job", "job": "J1", "run": "run-1", "track": "T1", "exp": "E1", "shares": 1,
            "cap": 4, "timeout": 600, "exp_at": time.time() + 600, **over}


def _fetch_token(**over) -> str:
    return mint({"use": "fetch", "run": "run-1", "exp": "E1", "exp_at": time.time() + 60, **over})


def _tar(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def test_rejects_unknown_and_malformed_commands(tmp_path):
    for command in ["", "bash -c id", "fetch ../x E1", "fetch run-1 E1;id", "run run-1 E1 abc -- true",
                    "run run-1 E1 60 -- true", "fetch run-1 E1", "job tok", "job tok true",
                    "put run-1 d", "put", "put a b",
                    "get run-1 d", "get", "get a b", "queue x", "doctor x", "status x"]:
        assert _call(tmp_path, command).returncode == 2, command
    assert not (tmp_path / "data" / "exp").exists()


def test_valid_token_verifies(tmp_path, monkeypatch):
    for k, v in _env(tmp_path, "").items():
        monkeypatch.setenv(k, v)
    mod = _load()
    assert mod.verify_token(mint(_claims()))["job"] == "J1"
    # the 4 GPUs of the node; a token over its cap is refused, so the cap rises with it
    assert mod.verify_token(mint(_claims(shares=16, cap=16)))["shares"] == 16


def test_bad_tokens_are_refused(tmp_path, monkeypatch):
    for k, v in _env(tmp_path, "").items():
        monkeypatch.setenv(k, v)
    mod = _load()
    bad = [
        mint(_claims(), secret=b"other"),             # forged
        mint(_claims(exp_at=time.time() - 1)),        # expired
        mint(_claims(shares=17)),                     # more than the node's 16 shares, and only one node
        mint(_claims(shares=0)),
        mint(_claims(shares=True)),
        mint(_claims(use="fetch")),                   # a fetch token runs nothing
        mint(_claims(shares=3, cap=2)),               # more than the track may hold
        mint(_claims(cap=0)),
        mint({k: v for k, v in _claims().items() if k != "track"}),
        mint(_claims(shares="1")),
        mint(_claims(timeout=99999)),
        mint(_claims(run="../x")),
        mint({k: v for k, v in _claims().items() if k != "job"}),
        "not-a-token",
        mint(_claims()) + "x",
    ]
    for token in bad:
        assert mod.verify_token(token) is None, token


def test_job_with_bad_token_runs_nothing(tmp_path):
    token = mint(_claims(), secret=b"other")
    res = _call(tmp_path, f"job {token} -- nvidia-smi")
    assert res.returncode == 3
    assert not (tmp_path / "data" / "exp").exists()


def _data(use: str, name: str, run: str = "run-1") -> str:
    return mint({"use": use, "run": run, "name": name, "exp_at": time.time() + 60})


def test_put_unpacks_a_dataset_and_get_returns_it(tmp_path):
    res = _call(tmp_path, f"put {_data('put', 'hopper_rand')}", stdin=_tar({"shard0.npz": b"abc"}))
    assert res.returncode == 0, res.stderr
    d = tmp_path / "data" / "shared" / "run-1" / "hopper_rand"
    assert (d / "shard0.npz").read_bytes() == b"abc"
    got = _call(tmp_path, f"get {_data('get', 'hopper_rand')}")
    assert "./shard0.npz" in tarfile.open(fileobj=io.BytesIO(got.stdout)).getnames()
    assert _call(tmp_path, f"get {_data('get', 'none')}").returncode == 5
    assert _call(tmp_path, f"get {_data('put', 'hopper_rand')}").returncode == 3  # a put token


def test_put_refuses_escape_overwrite_and_size(tmp_path):
    assert _call(tmp_path, f"put {_data('put', 'x')}", stdin=_tar({"../evil": b"x"})).returncode == 4
    assert not (tmp_path / "data" / "shared" / "evil").exists()
    assert not (tmp_path / "data" / "shared" / "run-1" / "x").exists()
    assert _call(tmp_path, f"put {_data('put', 'ok')}", stdin=_tar({"a": b"1"})).returncode == 0
    assert _call(tmp_path, f"put {_data('put', 'ok')}", stdin=_tar({"a": b"2"})).returncode == 4
    big = _call(tmp_path, f"put {_data('put', 'big')}", stdin=_tar({"a": b"x" * 4096}),
                PH_PUT_CAP_BYTES="1024")  # fmt: skip
    assert big.returncode == 4
    leftovers = [p.name for p in (tmp_path / "data" / "shared" / "run-1").iterdir()]
    assert sorted(leftovers) == ["ok"]


def test_placement_packs_shares_then_takes_whole_nodes(tmp_path, monkeypatch):
    for k, v in _env(tmp_path, "", PH_GPU_COUNT="8", PH_NODES="2").items():
        monkeypatch.setenv(k, v)
    mod = _load()
    assert mod.placement(1) == ["--gres=shard:1", "--nodes=1", "--ntasks=1"]   # a quarter of one GPU
    assert mod.placement(4) == ["--gres=shard:4", "--nodes=1", "--ntasks=1"]   # one whole GPU
    assert mod.placement(32) == ["--gres=shard:32", "--nodes=1", "--ntasks=1"]  # the node's 8 GPUs
    assert mod.placement(64) == ["--nodes=2", "--ntasks-per-node=1", "--exclusive"]
    assert mod.placement(40) is None   # more than a node, not whole nodes
    assert mod.placement(96) is None   # more nodes than the cluster has


def _fake_srun(tmp_path):
    log = tmp_path / "srun.args"
    fake = tmp_path / "srun"
    fake.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$@\" > {log}\n")
    fake.chmod(0o755)
    return str(fake), log


def test_job_queues_in_slurm_with_its_shares(tmp_path):
    srun, log = _fake_srun(tmp_path)
    res = _call(tmp_path, f"job {mint(_claims(shares=2))} -- python train.py", stdin=_tar({"train.py": b""}),
                PH_SRUN=srun)
    assert res.returncode == 0, res.stderr
    args = log.read_text().splitlines()
    assert "--gres=shard:2" in args and "--job-name=ph-run-1-E1-J1" in args and "--time=13" in args
    spec = json.loads(args[args.index("--step") + 1])
    assert spec["cmd"] == ["python", "train.py"]
    assert "PH_MEM_FRACTION=0.5" in spec["env"] and f"{tmp_path}/data/shared/run-1:/data/shared/run-1:ro" in spec["mounts"]
    assert f"{tmp_path}/data/uv:/data/uv" in spec["mounts"]
    runs = f"{tmp_path}/data/exp/run-1"
    assert f"{runs}:{runs}:ro" in spec["mounts"] and f"{runs}/E1:{runs}/E1" in spec["mounts"]


def test_a_job_token_runs_once(tmp_path):
    srun, log = _fake_srun(tmp_path)
    cmd = f"job {mint(_claims())} -- python train.py"
    assert _call(tmp_path, cmd, stdin=_tar({}), PH_SRUN=srun).returncode == 0
    log.unlink()
    replay = _call(tmp_path, cmd, stdin=_tar({}), PH_SRUN=srun)
    assert replay.returncode == 3 and b"already used" in replay.stderr
    assert not log.exists()  # srun never ran for the replay


def test_step_runs_the_container_on_the_allocated_gpu_and_cleans_up(tmp_path):
    calls = tmp_path / "docker.calls"
    docker = tmp_path / "docker"
    # The version probe (`run --entrypoint python`) answers what the image ships and is not a job.
    docker.write_text(f"#!/bin/sh\nif [ \"$3\" = --entrypoint ]; then echo 2.11.0a0+abc; echo numpy==1.26.4; exit 0; fi\n"
                      f"echo \"$@\" >> {calls}\n")
    docker.chmod(0o755)
    spec = {"name": "ph-r-e-j", "timeout": 30, "workdir": "/data/exp/r/e", "cmd": ["echo", "hi"],
            "mounts": [], "env": ["-e", "PH_MEM_FRACTION=0.25"]}
    env = {**os.environ, "PH_DOCKER": str(docker), "CUDA_VISIBLE_DEVICES": "3", "SLURM_NNODES": "1",
           "PH_RUN_DIR": str(tmp_path / "run")}
    res = subprocess.run([sys.executable, str(RUN_JOB), "--step", json.dumps(spec)], env=env, capture_output=True)
    assert res.returncode == 0, res.stderr
    run_line, rm_line = calls.read_text().splitlines()
    assert '--gpus "device=3"' in run_line and "PH_MEM_FRACTION=0.25" in run_line
    assert "atelier/halo:aaeab65bf047" in run_line
    # One constraint file, read-only: the image's own lines and torch at the version it ships.
    pin = next((tmp_path / "run" / "pins").iterdir())
    assert pin.read_text() == "numpy==1.26.4\ntorch==2.11.0a0+abc\n"
    assert "UV_CONSTRAINT=/etc/ph-constraint.txt " in run_line
    assert f"{pin}:/etc/ph-constraint.txt:ro" in run_line
    assert rm_line == "rm -f ph-r-e-j"


def test_no_job_runs_until_doctor_passes(tmp_path):
    srun, log = _fake_srun(tmp_path)
    fresh = tmp_path / "fresh-box"
    fresh.mkdir()
    never = _call(tmp_path, f"job {mint(_claims())} -- true", stdin=_tar({}), PH_SRUN=srun, PH_RUN_DIR=str(fresh))
    assert never.returncode == 6 and b"doctor has not run" in never.stderr
    failed = {"schema_version": 1, "passed": False, "problems": ["driver 570.86 is older than 580"]}
    (fresh / "doctor.json").write_text(json.dumps(failed))
    res = _call(tmp_path, f"job {mint(_claims())} -- true", stdin=_tar({}), PH_SRUN=srun, PH_RUN_DIR=str(fresh))
    assert res.returncode == 6 and b"570.86" in res.stderr
    assert not log.exists() and not (tmp_path / "data" / "exp").exists()


def test_status_counts_running_jobs_and_the_quiet_seconds(tmp_path):
    docker = tmp_path / "docker"
    docker.write_text("#!/bin/sh\nprintf 'ph-run-1-E1\\nph-run-1-E2-J3\\n'\n")
    docker.chmod(0o755)

    def status():
        return json.loads(_call(tmp_path, "status", PH_DOCKER=str(docker)).stdout)

    assert status() == {"jobs": 2, "idle_seconds": None}
    assert _call(tmp_path, f"fetch {_fetch_token()}").returncode == 0  # a copy is activity
    activity = tmp_path / "run" / "last-activity"
    os.utime(activity, (time.time() - 300, time.time() - 300))
    assert 299 <= status()["idle_seconds"] <= 302
    assert 299 <= status()["idle_seconds"] <= 302  # asking is not activity


def _holding(tmp_path, track: str, job: str, pid: int, shares: int) -> None:
    """A job of the track, as run-job records it while the job runs."""
    d = tmp_path / "run" / "tracks" / f"run-1-{track}"
    d.mkdir(parents=True, exist_ok=True)
    (d / job).write_text(f"{pid} {shares}")


def test_a_track_cannot_hold_more_shares_than_its_cap(tmp_path):
    srun, log = _fake_srun(tmp_path)
    _holding(tmp_path, "T1", "J1", os.getpid(), 3)  # a job of T1 that still runs
    over = _call(tmp_path, f"job {mint(_claims(job='J2', shares=2))} -- true", stdin=_tar({}), PH_SRUN=srun)
    assert over.returncode == 7
    assert b"run-job: refused: track T1 holds 3 of its 4 GPU shares" in over.stderr
    assert not log.exists()
    fits = _call(tmp_path, f"job {mint(_claims(job='J3'))} -- true", stdin=_tar({}), PH_SRUN=srun)
    assert fits.returncode == 0, fits.stderr
    other = mint(_claims(job="J4", track="T2", shares=4))
    assert _call(tmp_path, f"job {other} -- true", stdin=_tar({}), PH_SRUN=srun).returncode == 0
    held = tmp_path / "run" / "tracks" / "run-1-T1"
    assert sorted(p.name for p in held.iterdir() if not p.name.startswith(".")) == ["J1"]


def test_a_job_that_died_holds_no_share(tmp_path):
    srun, _ = _fake_srun(tmp_path)
    gone = subprocess.Popen(["true"])
    gone.wait()
    _holding(tmp_path, "T1", "J1", gone.pid, 4)  # killed hard: its record stayed behind
    res = _call(tmp_path, f"job {mint(_claims(job='J2', shares=4))} -- true", stdin=_tar({}), PH_SRUN=srun)
    assert res.returncode == 0, res.stderr
    assert not (tmp_path / "run" / "tracks" / "run-1-T1" / "J1").exists()


def test_fetch_reads_an_experiments_out_only_with_its_fetch_token(tmp_path):
    out = tmp_path / "data" / "exp" / "run-1" / "E1" / "out"
    out.mkdir(parents=True)
    (out / "score.json").write_text("{}")
    res = _call(tmp_path, f"fetch {_fetch_token()}")
    assert res.returncode == 0, res.stderr
    assert "./score.json" in tarfile.open(fileobj=io.BytesIO(res.stdout)).getnames()
    assert _call(tmp_path, f"fetch {mint(_claims())}").returncode == 3  # a job token fetches nothing


def test_a_job_id_reused_in_another_experiment_still_counts_and_a_torn_record_is_dropped(tmp_path):
    srun, _ = _fake_srun(tmp_path)
    _holding(tmp_path, "T1", "E1-J1", os.getpid(), 3)  # E1's J1 still runs on 3 of 4 shares
    (tmp_path / "run" / "tracks" / "run-1-T1" / "E9-J9").write_text("")  # a torn record
    over = _call(tmp_path, f"job {mint(_claims(exp='E7', shares=2))} -- true", stdin=_tar({}), PH_SRUN=srun)
    assert over.returncode == 7 and b"holds 3 of its 4" in over.stderr
    held = tmp_path / "run" / "tracks" / "run-1-T1"
    assert sorted(p.name for p in held.iterdir() if not p.name.startswith(".")) == ["E1-J1"]
