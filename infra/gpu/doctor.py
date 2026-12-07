#!/usr/bin/env python3
"""Checks that this GPU box can take jobs, and names what is missing. Standard library only.

  doctor.py    prints {"schema_version": 1, "passed": ..., "problems": [...]}, keeps it in
               $PH_RUN_DIR/doctor.json (default /run/ph), where run-job looks before it takes a
               job, and exits 1 when a check failed

It checks the NVIDIA driver against images.json's floor, that a container gets the GPUs, the free
space on /data, that every image, model and dataset of images.json is in the cache, the uv cache,
and that Slurm has a node ready. setup.sh runs it last; the API runs it through run-job doctor.
"""

import json
import os
import pathlib
import shutil
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import images  # noqa: E402 - found through the path line above


def _run(*args: str) -> str | None:
    """A command's output, or None when it fails or is not installed."""
    try:
        done = subprocess.run(args, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout if done.returncode == 0 else None


def _driver(floor: int) -> list:
    out = _run(os.environ.get("PH_NVIDIA_SMI", "nvidia-smi"), "--query-gpu=driver_version",
               "--format=csv,noheader")
    if not out or not out.split():
        return ["no NVIDIA driver: nvidia-smi lists no GPU"]
    version = out.split()[0]
    if int(version.split(".")[0]) < floor:
        return [f"driver {version} is older than {floor}, which the images' CUDA needs"]
    return []


def _caches(data: pathlib.Path, manifest: dict, tags: dict) -> list:
    problems = [f"image {name} ({ref}) is not in the cache"
                for name, ref in tags.items() if not images.present(ref)]
    hub = data / "hf" / "hub"
    for kind in ("model", "dataset"):
        for repo in manifest[f"{kind}s"]:
            snapshots = hub / f"{kind}s--{repo.replace('/', '--')}" / "snapshots"
            if not any(snapshots.glob("*/*")):
                problems.append(f"{kind} {repo} is not in the cache")
    if not (data / "uv").is_dir():
        problems.append(f"the uv cache {data / 'uv'} is missing")
    return problems


def _toolkit(cached: list) -> list:
    if not cached:
        return ["the container toolkit is unchecked: no image is in the cache to run"]
    docker = os.environ.get("PH_DOCKER", "docker")
    if _run(docker, "run", "--rm", "--gpus", "all", cached[0], "nvidia-smi", "-L") is None:
        return ["the NVIDIA container toolkit gives a container no GPU (docker run --gpus all failed)"]
    return []


def _disk(data: pathlib.Path, floor_gib: int) -> list:
    free = shutil.disk_usage(data).free / 2**30
    return [] if free >= floor_gib else [f"{data} has {free:.0f} GiB free, less than {floor_gib}"]


def _scheduler() -> list:
    out = _run(os.environ.get("PH_SINFO", "sinfo"), "-h", "-o", "%t")
    if out and out.split()[0] in ("idle", "mix", "alloc"):
        return []
    return [f"Slurm has no node ready for jobs (sinfo: {(out or 'no answer').strip()})"]


def check() -> dict:
    manifest, tags = images.manifest(), images.tags()
    data = pathlib.Path(os.environ.get("PH_DATA", "/data"))
    problems = _driver(manifest["driver_min"])
    problems += _caches(data, manifest, tags)
    problems += _toolkit([ref for ref in tags.values() if images.present(ref)])
    problems += _disk(data, manifest["disk_free_min_gib"])
    problems += _scheduler()
    report = {"schema_version": 1, "passed": not problems, "problems": problems}
    run_dir = pathlib.Path(os.environ.get("PH_RUN_DIR", "/run/ph"))
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "doctor.json").write_text(json.dumps(report))
    return report


def main() -> int:
    report = check()
    print(json.dumps(report))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
