"""Publishes an example run from a node through a local reference PDS into the registry, by the
direct index path. Needs Node and `pnpm install` in e2e/: `just e2e`."""

import json
import os
import shutil
import subprocess
import threading
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.db import get_engine
from app.main import create_app
from app.net import atproto

ROOT = Path(__file__).resolve().parents[2]
TEST_RUN = "2026-12-01-example-test"


@pytest.fixture(scope="module")
def devnet():
    proc = subprocess.Popen(
        ["node", "network.mjs"],
        cwd=ROOT / "e2e",
        stdout=subprocess.PIPE,
        text=True,
        env={**os.environ, "LOG_ENABLED": "false"},
    )
    # Killing the process closes its stdout, which ends the loop below.
    deadline = threading.Timer(120, proc.kill)
    try:
        info = None
        deadline.start()
        for line in proc.stdout:
            if line.startswith("ATELIER_NET "):
                info = json.loads(line.removeprefix("ATELIER_NET "))
                break
        deadline.cancel()
        assert info, "the local network did not start in 120 seconds"
        # Keep draining its output, so the network never blocks on a full pipe.
        threading.Thread(target=proc.stdout.read, daemon=True).start()
        yield info
    finally:
        # A non-daemon timer left running holds pytest's exit for the full 120 seconds.
        deadline.cancel()
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


@pytest.fixture
def apps(devnet, tmp_path, monkeypatch):
    """A node and a registry in this process, sharing one SQLite file, both on the local network."""
    runs = tmp_path / "node-runs"
    shutil.copytree(ROOT / "fixtures" / "runs" / TEST_RUN, runs / TEST_RUN)
    trusted = tmp_path / "trusted-nodes.json"
    trusted.write_text(
        json.dumps({"schema_version": 1, "nodes": [{"did": devnet["node"]["did"], "name": "e2e"}]})
    )
    monkeypatch.chdir(tmp_path)  # keeps a developer's api/.env out
    monkeypatch.delenv("APP_ENV", raising=False)
    env = {
        "DBOS_ENABLED": "false",
        "DATABASE_URL": f"sqlite:///{tmp_path / 'e2e.db'}",
        "PLC_URL": devnet["plc"],
        "ALLOW_PRIVATE_NETWORK": "true",
        "MIRROR_DIR": str(tmp_path / "mirror"),
        "TRUSTED_NODES_FILE": str(trusted),
        "NODE_DID": devnet["node"]["did"],
        "NODE_APP_PASSWORD": devnet["node"]["password"],
        "NODE_RUNS_DIR": str(runs),
        "NODE_PUBLISHERS": json.dumps([devnet["publisher"]["did"]]),
        "APPVIEW_URL": "",
        "OWNER_PASSWORD": "e2e",
    }
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    get_engine.cache_clear()
    monkeypatch.setenv("MODE", "registry")
    get_settings.cache_clear()
    registry_app = create_app()
    monkeypatch.setenv("MODE", "node")
    get_settings.cache_clear()
    node_app = create_app()
    with TestClient(node_app) as node, TestClient(registry_app) as registry:
        node.auth = ("owner", "e2e")
        # A browser always names its origin on a PUT or POST; the owner check compares it.
        node.headers["Origin"] = get_settings().public_base_url
        yield node, registry, runs
    get_settings.cache_clear()
    get_engine.cache_clear()


def publish_as_browser(devnet, node, preview: dict) -> tuple[str, str]:
    """What the web app does: fetch the files from the node, upload them, write the record last."""
    pds, did = devnet["pds"], devnet["publisher"]["did"]
    login = {"identifier": did, "password": devnet["publisher"]["password"]}
    token = httpx.post(f"{pds}/xrpc/com.atproto.server.createSession", json=login).json()[
        "accessJwt"
    ]
    auth = {"Authorization": f"Bearer {token}"}
    files = []
    for f in preview["files"]:
        data = node.get(f"/api/node/runs/{TEST_RUN}/files/{f['path']}").content
        headers = auth | {"Content-Type": f["mime_type"]}
        blob = httpx.post(
            f"{pds}/xrpc/com.atproto.repo.uploadBlob", content=data, headers=headers
        ).json()["blob"]
        files.append({"path": f["path"], "blob": blob, "bytes": len(data)})
    record = {
        "$type": atproto.RUN,
        "schemaVersion": 1,
        "kind": preview["kind"],
        "license": preview["license"],
        "node": preview["node"],
        "files": files,
        "createdAt": preview["created_at"],
    }
    rkey = next(f["blob"]["ref"]["$link"] for f in files if f["path"] == "bundle.json")
    body = {"repo": did, "collection": atproto.RUN, "rkey": rkey, "record": record}
    written = httpx.post(f"{pds}/xrpc/com.atproto.repo.putRecord", json=body, headers=auth).json()
    return written["uri"], written["cid"]


def test_a_run_is_published_attested_indexed_and_mirrored(devnet, apps):
    node, registry, runs = apps
    publisher = devnet["publisher"]["did"]
    assert node.get(f"/api/node/publishers/{publisher}").json() == {"allowed": True}
    preview = node.put(f"/api/node/runs/{TEST_RUN}/license", json={"license": "CC-BY-4.0"}).json()
    assert preview["problems"] == []
    uri, cid = publish_as_browser(devnet, node, preview)
    attest = {"uri": uri, "cid": cid}
    assert node.post(f"/api/node/runs/{TEST_RUN}/attest", json=attest).json()["state"] == "written"
    assert registry.post("/api/index", json=attest).json() == {"state": "accepted"}
    key = atproto.parse_uri(uri).key
    status = registry.get(f"/api/runs/{key}").json()
    assert (status["attestation"], status["publisher"], status["license"]) == (
        "attested",
        devnet["publisher"]["did"],
        "CC-BY-4.0",
    )
    assert [r["key"] for r in registry.get("/runs/index.json").json()["runs"]] == [key]
    assert (
        registry.get(f"/runs/{key}/bundle.json").content
        == (runs / TEST_RUN / "bundle.json").read_bytes()
    )

    # A publish retried from the start writes the same record, and nothing doubles.
    again = node.get(f"/api/node/runs/{TEST_RUN}").json()
    assert again["created_at"] == preview["created_at"]
    assert publish_as_browser(devnet, node, again) == (uri, cid)
    assert node.post(f"/api/node/runs/{TEST_RUN}/attest", json=attest).json()["state"] == "written"
    assert registry.post("/api/index", json=attest).json() == {"state": "accepted"}
    assert len(registry.get("/runs/index.json").json()["runs"]) == 1
