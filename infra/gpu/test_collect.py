import hashlib
import importlib.util
import json
import os
import pathlib
import sys

import pytest

HERE = pathlib.Path(__file__).parent
spec = importlib.util.spec_from_file_location("collect", HERE / "collect.py")
collect_mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(collect_mod)


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A fake `ssh` on PATH that runs run-job locally with the last argument as the forced command."""
    data = tmp_path / "data"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    secret = tmp_path / "job.secret"
    secret.write_bytes(b"test-secret")
    (bindir / "ssh").write_text(
        f"#!/bin/sh\nprintf '%s\\n' \"$*\" >> {tmp_path / 'ssh.args'}\nfor a; do last=$a; done\n"
        f"SSH_ORIGINAL_COMMAND=\"$last\" PH_DATA={data} PH_JOB_SECRET_FILE={secret} "
        f"exec {sys.executable} {HERE / 'run-job'}\n")
    (bindir / "ssh").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    return data


def fetch_token(run: str, exp: str) -> str:
    spec = importlib.util.spec_from_file_location("jobtoken", HERE / "jobtoken.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.mint(b"test-secret", {"use": "fetch", "run": run, "exp": exp, "exp_at": 4e9})


def get_token(run: str, name: str) -> str:
    spec = importlib.util.spec_from_file_location("jobtoken", HERE / "jobtoken.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.mint(b"test-secret", {"use": "get", "run": run, "name": name, "exp_at": 4e9})


def test_collects_a_model_and_a_dataset_with_checksums(box, tmp_path):
    out = box / "exp" / "run-1" / "E1" / "out"
    out.mkdir(parents=True)
    (out / "model.safetensors").write_bytes(b"w" * 1000)
    (box / "shared" / "run-1" / "ds").mkdir(parents=True)
    (box / "shared" / "run-1" / "ds" / "shard0.npz").write_bytes(b"d" * 500)
    for kind, name, make in (("model", "E1", fetch_token), ("dataset", "ds", get_token)):
        dest = tmp_path / "store" / kind
        meta = collect_mod.collect("gpu", "key", kind, "run-1", name, dest, token=make("run-1", name))
        blob = (dest / "artifact.tar").read_bytes()
        assert meta["sha256"] == hashlib.sha256(blob).hexdigest() and meta["size"] == len(blob)
        assert json.loads((dest / "artifact.json").read_text()) == meta


def test_refuses_missing_oversize_and_bad_kind(box, tmp_path):
    dest = tmp_path / "store" / "x"
    with pytest.raises(collect_mod.CollectError, match="exited 5"):
        collect_mod.collect("gpu", "key", "dataset", "run-1", "nope", dest, token=get_token("run-1", "nope"))
    with pytest.raises(collect_mod.CollectError, match="empty artifact"):
        collect_mod.collect("gpu", "key", "model", "run-1", "E2", dest, token=fetch_token("run-1", "E2"))  # fetch tars an empty out/
    out = box / "exp" / "run-1" / "E1" / "out"
    out.mkdir(parents=True)
    (out / "big.bin").write_bytes(b"x" * 50_000)
    with pytest.raises(collect_mod.CollectError, match="cap"):
        collect_mod.collect("gpu", "key", "model", "run-1", "E1", dest, cap=10_000,
                            token=fetch_token("run-1", "E1"))
    with pytest.raises(collect_mod.CollectError, match="fetch or get token"):
        collect_mod.collect("gpu", "key", "model", "run-1", "E1", dest)
    with pytest.raises(collect_mod.CollectError, match="fetch or get token"):
        collect_mod.collect("gpu", "key", "dataset", "run-1", "ds", dest)
    with pytest.raises(collect_mod.CollectError):
        collect_mod.collect("gpu", "key", "weights", "run-1", "E1", dest)
    assert list(dest.iterdir()) == []  # nothing partial left behind


def test_a_known_host_is_pinned(box, tmp_path):
    out = box / "exp" / "run-1" / "E1" / "out"
    out.mkdir(parents=True)
    (out / "w.bin").write_bytes(b"w" * 10)
    known = tmp_path / "known_hosts"
    known.write_text("gpu ssh-ed25519 AAAAkey\n")
    collect_mod.collect("gpu", "key", "model", "run-1", "E1", tmp_path / "store", known_hosts=str(known),
                        token=fetch_token("run-1", "E1"))
    args = (tmp_path / "ssh.args").read_text()
    assert f"UserKnownHostsFile={known}" in args and "StrictHostKeyChecking=yes" in args
