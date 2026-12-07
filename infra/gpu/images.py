#!/usr/bin/env python3
"""The GPU box's images, from images.json beside this file: the local tag of each, and pulling or
building the ones the box lacks. Standard library only: it runs on the box's own Python.

  images.py tags      every image's local tag, as JSON
  images.py ensure    pulls or builds each image the box does not have, and nothing else

A tag is atelier/<name>:<12 hex digits>. A pulled image's digits come from its pinned digest, a
built image's from a hash of its definition folder, so a changed definition gets a new tag and is
built once, and an unchanged one is never built again.
"""

import hashlib
import json
import os
import pathlib
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
QUIET = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}


def _docker() -> str:
    return os.environ.get("PH_DOCKER", "docker")


def manifest() -> dict:
    return json.loads((HERE / "images.json").read_text())


def _definition_hash(folder: pathlib.Path) -> str:
    h = hashlib.sha256()
    for f in sorted(p for p in folder.rglob("*") if p.is_file()):
        h.update(f.relative_to(folder).as_posix().encode() + b"\0" + f.read_bytes() + b"\0")
    return h.hexdigest()[:12]


def tag(name: str, image: dict) -> str:
    if "pull" in image:
        return f"atelier/{name}:{image['pull'].rsplit('@sha256:', 1)[1][:12]}"
    return f"atelier/{name}:{_definition_hash(HERE / image['build'])}"


def tags() -> dict:
    return {name: tag(name, image) for name, image in manifest()["images"].items()}


def present(ref: str) -> bool:
    return subprocess.call([_docker(), "image", "inspect", ref], **QUIET) == 0


def ensure() -> None:
    for name, image in manifest()["images"].items():
        ref = tag(name, image)
        if present(ref):
            continue
        if "pull" in image:
            subprocess.check_call([_docker(), "pull", "-q", image["pull"]])
            subprocess.check_call([_docker(), "tag", image["pull"], ref])
        else:
            subprocess.check_call([_docker(), "build", "-q", "-t", ref, str(HERE / image["build"])])
        print(f"{name}: {ref}", flush=True)


def main() -> int:
    if sys.argv[1:] == ["tags"]:
        print(json.dumps(tags()))
        return 0
    if sys.argv[1:] == ["ensure"]:
        ensure()
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
