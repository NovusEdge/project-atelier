import asyncio
import base64
import json

import httpx
import pytest
from conftest import NODE_DID, PUBLISHER, publish_and_index

from app.config import get_settings
from app.net import atproto, registry

AUTH = {"Authorization": "Basic " + base64.b64encode(b"admin:tap-secret").decode()}


@pytest.fixture
def tap(registry, monkeypatch):
    monkeypatch.setenv("TAP_PASSWORD", "tap-secret")
    get_settings.cache_clear()
    return registry


def record_event(
    did: str, collection: str, rkey: str, action: str, cid: str | None = None, live: bool = True
) -> dict:
    record = {
        "live": live,
        "rev": "3k",
        "did": did,
        "collection": collection,
        "rkey": rkey,
        "action": action,
    }
    if cid is not None:
        record |= {"cid": cid, "record": {}}
    return {"id": 1, "type": "record", "record": record}


def test_tap_must_send_the_registry_password(tap):
    event = record_event(PUBLISHER, atproto.RUN, "x", "delete")
    assert tap.post("/api/tap", json=event).status_code == 401
    wrong = {"Authorization": "Basic " + base64.b64encode(b"admin:nope").decode()}
    assert tap.post("/api/tap", json=event, headers=wrong).status_code == 401


def test_a_new_run_record_from_tap_is_ingested(tap, net, licensed_run):
    net.account(PUBLISHER)
    net.account(NODE_DID)
    uri, cid = net.publish_run(PUBLISHER, licensed_run)
    net.attest_run(NODE_DID, uri, cid)
    at = atproto.parse_uri(uri)
    event = record_event(PUBLISHER, atproto.RUN, at.rkey, "create", cid)
    r = tap.post("/api/tap", json=event, headers=AUTH)
    assert r.status_code == 200
    assert r.json() == {"ok": "accepted"}
    assert tap.get(f"/api/runs/{at.key}").json()["state"] == "accepted"


def test_a_deleted_run_record_from_tap_leaves_the_stub(tap, net, licensed_run):
    at = publish_and_index(tap, net, licensed_run)
    r = tap.post(
        "/api/tap", json=record_event(PUBLISHER, atproto.RUN, at.rkey, "delete"), headers=AUTH
    )
    assert r.json() == {"ok": "withdrawn"}
    assert tap.get(f"/api/runs/{at.key}").json()["state"] == "withdrawn"


def test_a_deleted_account_from_tap_withdraws_its_runs(tap, net, licensed_run):
    at = publish_and_index(tap, net, licensed_run)
    identity = {"did": PUBLISHER, "handle": "alice.test", "is_active": False, "status": "deleted"}
    r = tap.post("/api/tap", json={"id": 2, "type": "identity", "identity": identity}, headers=AUTH)
    assert r.json() == {"ok": "identity"}
    status = tap.get(f"/api/runs/{at.key}").json()
    assert status["state"] == "withdrawn"
    assert status["publisher"] is None


def test_an_attestation_its_node_deletes_stops_counting(tap, net, licensed_run):
    at = publish_and_index(tap, net, licensed_run)
    event = record_event(NODE_DID, atproto.ATTESTATION, at.rkey, "delete")
    r = tap.post("/api/tap", json=event, headers=AUTH)
    assert r.json() == {"ok": "attestation"}
    assert tap.get(f"/api/runs/{at.key}").json()["attestation"] == "awaiting"


def test_a_full_queue_makes_tap_deliver_again(tap, net, licensed_run, monkeypatch):
    monkeypatch.setenv("INGEST_MAX_QUEUED", "0")
    get_settings.cache_clear()
    net.account(PUBLISHER)
    uri, cid = net.publish_run(PUBLISHER, licensed_run)
    event = record_event(PUBLISHER, atproto.RUN, atproto.parse_uri(uri).rkey, "create", cid)
    assert tap.post("/api/tap", json=event, headers=AUTH).status_code == 503


def test_other_collections_are_ignored(tap):
    event = record_event(
        PUBLISHER,
        "app.bsky.feed.post",
        "3k",
        "create",
        "bafyreidkjtvnkamj2t3fyt5j7jbvsufjmh5vc4ljsiyxyo75yfay27vhja",
    )
    assert tap.post("/api/tap", json=event, headers=AUTH).json() == {"ok": "ignored"}


@pytest.mark.parametrize("password", [""])
def test_an_unset_or_empty_password_refuses_everything(registry, monkeypatch, password):
    if password is None:
        monkeypatch.delenv("TAP_PASSWORD", raising=False)
    else:
        monkeypatch.setenv("TAP_PASSWORD", password)
    get_settings.cache_clear()
    empty = {"Authorization": "Basic " + base64.b64encode(b"admin:").decode()}
    event = record_event(PUBLISHER, atproto.RUN, "x", "delete")
    assert registry.post("/api/tap", json=event, headers=empty).status_code == 401


def test_a_non_ascii_authorization_header_is_refused(tap):
    event = record_event(PUBLISHER, atproto.RUN, "x", "delete")
    r = tap.post("/api/tap", json=event, headers={"Authorization": "Basic é".encode("latin-1")})
    assert r.status_code == 401


def test_an_identity_that_is_not_deleted_withdraws_nothing(tap, net, licensed_run):
    at = publish_and_index(tap, net, licensed_run)
    identity = {
        "did": PUBLISHER,
        "handle": "alice.test",
        "is_active": False,
        "status": "deactivated",
    }
    r = tap.post("/api/tap", json={"id": 3, "type": "identity", "identity": identity}, headers=AUTH)
    assert r.json() == {"ok": "identity"}
    assert tap.get(f"/api/runs/{at.key}").json()["state"] == "accepted"


def over_the_limit_event(tap, net, licensed_run, monkeypatch, *, rebuilding: bool, live: bool):
    monkeypatch.setenv("RUNS_PER_DAY", "0")
    monkeypatch.setenv("REGISTRY_REBUILDING", str(rebuilding).lower())
    get_settings.cache_clear()
    net.account(PUBLISHER)
    net.account(NODE_DID)
    uri, cid = net.publish_run(PUBLISHER, licensed_run)
    net.attest_run(NODE_DID, uri, cid)
    event = record_event(PUBLISHER, atproto.RUN, atproto.parse_uri(uri).rkey, "create", cid, live)
    return tap.post("/api/tap", json=event, headers=AUTH).json()["ok"]


@pytest.mark.parametrize("live", [False])
def test_the_daily_limit_applies_to_every_event_unless_the_registry_is_rebuilding(
    tap, net, licensed_run, monkeypatch, live
):
    ok = over_the_limit_event(tap, net, licensed_run, monkeypatch, rebuilding=False, live=live)
    assert ok.startswith("dropped")


def test_a_rebuilding_registry_still_limits_live_events(tap, net, licensed_run, monkeypatch):
    ok = over_the_limit_event(tap, net, licensed_run, monkeypatch, rebuilding=True, live=True)
    assert ok.startswith("dropped")


def test_a_rebuilding_registry_skips_the_daily_limit_for_backfill(
    tap, net, licensed_run, monkeypatch
):
    ok = over_the_limit_event(tap, net, licensed_run, monkeypatch, rebuilding=True, live=False)
    assert ok == "accepted"


GOOD_CID = "bafyreidkjtvnkamj2t3fyt5j7jbvsufjmh5vc4ljsiyxyo75yfay27vhja"


@pytest.mark.parametrize(
    ("did", "rkey", "cid"),
    [
        ("did:web:" + "a" * 100, "k" * 512, GOOD_CID),
        ("did:web:" + "a" * 300, "3k", GOOD_CID),
        (PUBLISHER, "3k", "QmYwAPJzv5CZsnA625s3Xf2nemtYgPpHdWEz79ojWnPbdG"),
    ],
    ids=["uri", "did", "cid-format"],
)
def test_a_record_past_the_size_bounds_is_acknowledged_as_dropped(tap, did, rkey, cid):
    r = tap.post("/api/tap", json=record_event(did, atproto.RUN, rkey, "create", cid), headers=AUTH)
    assert r.status_code == 200
    assert r.json()["ok"].startswith("dropped")


def test_the_registry_adds_the_trusted_nodes_to_tap(tap, monkeypatch):
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200)

    monkeypatch.setattr(atproto, "_transport", httpx.MockTransport(handler))
    monkeypatch.setenv("TAP_URL", "http://tap:2480")
    get_settings.cache_clear()
    asyncio.run(registry.add_nodes_to_tap())
    (request,) = sent
    assert (request.method, str(request.url)) == ("POST", "http://tap:2480/repos/add")
    assert request.headers["authorization"] == AUTH["Authorization"]
    assert json.loads(request.content) == {"dids": [NODE_DID]}


def test_nothing_is_sent_to_tap_when_no_node_is_trusted(tap, monkeypatch, tmp_path):
    empty = tmp_path / "none.json"
    empty.write_text('{"schema_version": 1, "nodes": []}')
    monkeypatch.setenv("TRUSTED_NODES_FILE", str(empty))
    monkeypatch.setattr(atproto, "_transport", httpx.MockTransport(lambda r: pytest.fail("sent")))
    monkeypatch.setenv("TAP_URL", "http://tap:2480")
    get_settings.cache_clear()
    asyncio.run(registry.add_nodes_to_tap())


def test_nothing_is_sent_to_tap_without_a_tap_url(tap, monkeypatch):
    monkeypatch.setattr(atproto, "_transport", httpx.MockTransport(lambda r: pytest.fail("sent")))
    monkeypatch.setenv("TAP_URL", "")
    get_settings.cache_clear()
    asyncio.run(registry.add_nodes_to_tap())
