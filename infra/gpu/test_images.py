import importlib.util
import json
import pathlib
import shutil

import pytest

HERE = pathlib.Path(__file__).parent


def _load(folder: pathlib.Path):
    spec = importlib.util.spec_from_file_location("images_under_test", folder / "images.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def copy(tmp_path):
    """images.py, its manifest and the definitions, copied so that a test can change them."""
    for name in ("images.py", "images.json"):
        shutil.copy(HERE / name, tmp_path / name)
    shutil.copytree(HERE / "images", tmp_path / "images")
    return tmp_path


def test_a_tag_follows_the_pinned_digest_or_the_definition(copy):
    before = _load(copy).tags()
    assert before["halo"] == "atelier/halo:aaeab65bf047"
    assert _load(copy).tags() == before  # nothing but a change gives a new tag
    (copy / "images" / "torch" / "libs.in").write_text("numpy\n")
    after = _load(copy).tags()
    assert after["torch"] != before["torch"] and after["halo"] == before["halo"]


def test_ensure_pulls_or_builds_only_what_is_missing(copy, tmp_path, monkeypatch):
    log, have = tmp_path / "docker.calls", tmp_path / "have"
    docker = tmp_path / "docker"
    docker.write_text(
        f'#!/bin/sh\necho "$@" >> {log}\n'
        f'if [ "$1" = image ]; then grep -qxF "$3" {have}; exit $?; fi\n'
    )
    docker.chmod(0o755)
    monkeypatch.setenv("PH_DOCKER", str(docker))
    images = _load(copy)
    tags = images.tags()
    pull = json.loads((copy / "images.json").read_text())["images"]["halo"]["pull"]

    have.write_text(tags["halo"] + "\n")
    images.ensure()
    calls = [c for c in log.read_text().splitlines() if not c.startswith("image inspect")]
    assert calls == [f"build -q -t {tags['torch']} {copy / 'images' / 'torch'}"]

    log.unlink()
    have.write_text(tags["torch"] + "\n")
    images.ensure()
    calls = [c for c in log.read_text().splitlines() if not c.startswith("image inspect")]
    assert calls == [f"pull -q {pull}", f"tag {pull} {tags['halo']}"]
