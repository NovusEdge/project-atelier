import json
import shutil

import pytest
from conftest import NODE_DID, PUBLISHER, publish_and_index
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import create_app
from app.net import atproto
from app.net import registry as registry_module


def fork(run_dir, original: atproto.AtUri, cid: str):
    """A copy of a run that names `original` as the run it was forked from."""
    new = run_dir.parent / "2026-12-02-example-fork"
    shutil.copytree(run_dir, new)
    bundle = json.loads((new / "bundle.json").read_text())
    bundle |= {
        "id": new.name,
        "created_at": "2026-12-02T12:00:00.000000Z",
        "fork_of": {"uri": str(original), "cid": cid},
    }
    (new / "bundle.json").write_text(json.dumps(bundle, indent=1) + "\n")
    return new


def record_cid(net, at: atproto.AtUri) -> str:
    return atproto.record_cid(net.accounts[at.did].records[(at.collection, at.rkey)])


def post_unindexable(client) -> int:
    body = {"uri": f"at://{PUBLISHER}/app.bsky.feed.post/x", "cid": "b" + "a" * 58}
    return client.post("/api/index", json=body).status_code


def test_a_registry_serves_neither_the_run_api_nor_the_model_gateway(registry):
    assert registry.post("/api/runs/r1/llm/anthropic/v1/messages", json={}).status_code == 404
    assert registry.post("/api/projects", json={}).status_code == 404


def test_the_31st_index_request_in_a_minute_from_one_address_is_refused(registry):
    assert {post_unindexable(registry) for _ in range(30)} == {422}
    refused = registry.post("/api/index", json={"uri": "x", "cid": "b" + "a" * 58})
    assert refused.status_code == 429
    assert refused.json()["detail"] == "too many requests from this address; try again in a minute"


def test_another_address_is_not_held_up_by_the_first(registry):
    for _ in range(31):
        post_unindexable(registry)
    other = TestClient(registry.app, client=("203.0.113.9", 4000))
    assert post_unindexable(other) == 422


def test_the_index_window_resets_after_a_minute(registry, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(registry_module, "_clock", lambda: now[0])
    for _ in range(31):
        post_unindexable(registry)
    assert post_unindexable(registry) == 429
    now[0] += 61
    assert post_unindexable(registry) == 422


def test_the_record_lists_attested_runs_only(registry, net, licensed_run):
    original = publish_and_index(registry, net, licensed_run)
    publish_and_index(
        registry, net, fork(licensed_run, original, record_cid(net, original)), attest=False
    )
    runs = registry.get("/runs/index.json").json()["runs"]
    assert [r["key"] for r in runs] == [original.key]
    assert (runs[0]["license"], runs[0]["node"], runs[0]["id"]) == (
        "CC-BY-4.0",
        NODE_DID,
        licensed_run.name,
    )


def test_the_status_of_an_attested_run(registry, net, licensed_run):
    at = publish_and_index(registry, net, licensed_run)
    status = registry.get(f"/api/runs/{at.key}").json()
    assert status["state"] == "accepted"
    assert status["attestation"] == "attested"
    assert status["attestation_uri"] == f"at://{NODE_DID}/{atproto.ATTESTATION}/{at.rkey}"
    assert (status["publisher"], status["node"], status["license"]) == (
        PUBLISHER,
        NODE_DID,
        "CC-BY-4.0",
    )


def test_the_status_of_a_refused_run_gives_the_reason(registry, net, licensed_run):
    net.account(PUBLISHER)
    uri, cid = net.publish_run(PUBLISHER, licensed_run, kind="explore")
    registry.post("/api/index", json={"uri": uri, "cid": cid})
    status = registry.get(f"/api/runs/{atproto.parse_uri(uri).key}").json()
    assert (status["state"], status["reason"], status["attestation"]) == (
        "refused",
        "the record and bundle.json disagree on kind",
        None,
    )


def test_an_unknown_run_has_no_status(registry):
    assert registry.get(f"/api/runs/{PUBLISHER}/bafkreinothing").status_code == 404


def test_a_fork_and_its_original_point_at_each_other(registry, net, licensed_run):
    original = publish_and_index(registry, net, licensed_run)
    forked = publish_and_index(
        registry, net, fork(licensed_run, original, record_cid(net, original))
    )
    assert registry.get(f"/api/runs/{original.key}").json()["forks"] == [forked.key]
    assert registry.get(f"/api/runs/{forked.key}").json()["fork_of"] == original.key


def test_mirrored_files_carry_their_path_type_and_no_sniffing(registry, net, licensed_run):
    at = publish_and_index(registry, net, licensed_run)
    bundle = registry.get(f"/runs/{at.key}/bundle.json")
    assert bundle.content == (licensed_run / "bundle.json").read_bytes()
    assert bundle.headers["content-type"] == "application/json"
    assert bundle.headers["x-content-type-options"] == "nosniff"
    assert bundle.headers["content-security-policy"] == "default-src 'none'; sandbox"
    assert (
        registry.get(f"/runs/{at.key}/code/episodes.py")
        .headers["content-type"]
        .startswith("text/plain")
    )


def test_a_mirrored_file_answers_a_byte_range(registry, net, licensed_run):
    at = publish_and_index(registry, net, licensed_run)
    part = registry.get(f"/runs/{at.key}/bundle.json", headers={"Range": "bytes=0-3"})
    assert (part.status_code, part.content) == (
        206,
        (licensed_run / "bundle.json").read_bytes()[:4],
    )


@pytest.mark.parametrize("path", ["index.html", "../../../etc/passwd", "media/missing.png"])
def test_the_mirror_serves_nothing_a_bundle_cannot_hold(registry, net, licensed_run, path):
    at = publish_and_index(registry, net, licensed_run)
    assert registry.get(f"/runs/{at.key}/{path}").status_code == 404


def test_a_refused_run_has_no_files(registry, net, licensed_run):
    net.account(PUBLISHER)
    uri, cid = net.publish_run(PUBLISHER, licensed_run, kind="explore")
    registry.post("/api/index", json={"uri": uri, "cid": cid})
    assert registry.get(f"/runs/{atproto.parse_uri(uri).key}/bundle.json").status_code == 404


def test_the_registry_serves_the_web_app_at_every_page_address(
    tmp_path, monkeypatch, database, net
):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html>app")
    (dist / "assets" / "app.js").write_text("console.log(1)")
    monkeypatch.setenv("MODE", "registry")
    monkeypatch.setenv("WEB_DIST_DIR", str(dist))
    get_settings.cache_clear()
    with TestClient(create_app()) as client:
        assert client.get(f"/run/{PUBLISHER}/bafkreix").text == "<!doctype html>app"
        assert client.get("/assets/app.js").text == "console.log(1)"
        assert client.get("/api/nothing").status_code == 404
        assert client.get("/api/health").json() == {"status": "ok"}
