import importlib.util
import json
import pathlib
import shutil
import types

import pytest

HERE = pathlib.Path(__file__).parent


def _doctor():
    spec = importlib.util.spec_from_file_location("doctor", HERE / "doctor.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _tool(bin_dir: pathlib.Path, name: str, body: str) -> None:
    path = bin_dir / name
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(0o755)


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A box whose tools answer as a healthy one's do and whose caches hold what images.json
    lists. Returns the folder of the fake tools."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _tool(bin_dir, "nvidia-smi", "echo 580.178.04")
    _tool(bin_dir, "docker", "exit 0")
    _tool(bin_dir, "sinfo", "echo idle")
    data = tmp_path / "data"
    manifest = json.loads((HERE / "images.json").read_text())
    for kind in ("models", "datasets"):
        for repo in manifest[kind]:
            snapshot = data / "hf" / "hub" / f"{kind}--{repo.replace('/', '--')}" / "snapshots" / "a1"
            snapshot.mkdir(parents=True)
            (snapshot / "config.json").write_text("{}")
    (data / "uv").mkdir()
    env = {"PH_NVIDIA_SMI": bin_dir / "nvidia-smi", "PH_DOCKER": bin_dir / "docker",
           "PH_SINFO": bin_dir / "sinfo", "PH_DATA": data, "PH_RUN_DIR": tmp_path / "run"}
    for name, value in env.items():
        monkeypatch.setenv(name, str(value))
    # pytest's tmp_path can sit on a small tmpfs; the box's /data is the cache volume.
    monkeypatch.setattr(shutil, "disk_usage", lambda _: types.SimpleNamespace(free=100 * 2**30))
    return bin_dir


def test_a_ready_box_passes_and_says_so_where_run_job_looks(box, tmp_path):
    report = _doctor().check()
    assert report == {"schema_version": 1, "passed": True, "problems": []}
    assert json.loads((tmp_path / "run" / "doctor.json").read_text()) == report


def test_doctor_names_everything_that_is_missing(box, tmp_path, monkeypatch):
    _tool(box, "nvidia-smi", "echo 570.86.15")
    _tool(box, "docker", 'if [ "$1" = image ]; then exit 1; fi; if [ "$1" = run ]; then exit 125; fi')
    _tool(box, "sinfo", "echo down")
    shutil.rmtree(tmp_path / "data" / "hf")
    shutil.rmtree(tmp_path / "data" / "uv")
    monkeypatch.setattr(shutil, "disk_usage", lambda _: types.SimpleNamespace(free=3 * 2**30))
    report = _doctor().check()
    assert report["passed"] is False
    named = "\n".join(report["problems"])
    for missing in ("570.86.15", "image torch", "image halo", "container toolkit", "Qwen/Qwen3-0.6B",
                    "fancyzhx/ag_news", "uv cache", "3 GiB free", "Slurm"):
        assert missing in named, missing
