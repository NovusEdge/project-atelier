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
    (bindir / "ssh").write_text(
        f"#!/bin/sh\nfor a; do last=$a; done\n"
        f"SSH_ORIGINAL_COMMAND=\"$last\" PH_DATA={data} exec {sys.executable} {HERE / 'run-job'}\n")
    (bindir / "ssh").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    return data


def test_collects_a_model_and_a_dataset_with_checksums(box, tmp_path):
    out = box / "exp" / "run-1" / "E1" / "out"
    out.mkdir(parents=True)
    (out / "model.safetensors").write_bytes(b"w" * 1000)
    (box / "shared" / "run-1" / "ds").mkdir(parents=True)
    (box / "shared" / "run-1" / "ds" / "shard0.npz").write_bytes(b"d" * 500)
    for kind, name in (("model", "E1"), ("dataset", "ds")):
        dest = tmp_path / "store" / kind
        meta = collect_mod.collect("gpu", "key", kind, "run-1", name, dest)
        blob = (dest / "artifact.tar").read_bytes()
        assert meta["sha256"] == hashlib.sha256(blob).hexdigest() and meta["size"] == len(blob)
        assert json.loads((dest / "artifact.json").read_text()) == meta


def test_refuses_missing_oversize_and_bad_kind(box, tmp_path):
    dest = tmp_path / "store" / "x"
    with pytest.raises(collect_mod.CollectError, match="exited 5"):
        collect_mod.collect("gpu", "key", "dataset", "run-1", "nope", dest)
    with pytest.raises(collect_mod.CollectError, match="empty artifact"):
        collect_mod.collect("gpu", "key", "model", "run-1", "E2", dest)  # fetch tars an empty out/
    out = box / "exp" / "run-1" / "E1" / "out"
    out.mkdir(parents=True)
    (out / "big.bin").write_bytes(b"x" * 50_000)
    with pytest.raises(collect_mod.CollectError, match="cap"):
        collect_mod.collect("gpu", "key", "model", "run-1", "E1", dest, cap=10_000)
    with pytest.raises(collect_mod.CollectError):
        collect_mod.collect("gpu", "key", "weights", "run-1", "E1", dest)
    assert list(dest.iterdir()) == []  # nothing partial left behind
