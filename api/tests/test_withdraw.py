import asyncio
import json
import shutil

import pytest
from conftest import FIXTURE_RUNS, NODE_DID, PUBLISHER, publish_and_index
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_engine
from app.models import NetRunRow
from app.net import atproto, bundles, ingest

DELETED = "the publisher deleted this record"
OTHER_CID = "bafyreidkjtvnkamj2t3fyt5j7jbvsufjmh5vc4ljsiyxyo75yfay27vhja"


@pytest.fixture
def run_with_media(tmp_path):
    dest = tmp_path / "media-runs" / "2026-12-01-example-explore"
    shutil.copytree(FIXTURE_RUNS / dest.name, dest)
    bundle = json.loads((dest / "bundle.json").read_text()) | {
        "license": "CC-BY-4.0",
        "node": NODE_DID,
    }
    (dest / "bundle.json").write_text(json.dumps(bundle, indent=1) + "\n")
    return dest


def run_row(uri: str) -> NetRunRow | None:
    with Session(get_engine()) as s:
        return s.get(NetRunRow, uri)


def index(registry, uri: str, cid: str):
    return registry.post("/api/index", json={"uri": uri, "cid": cid})


def refused_for_good(registry, net, run_dir, kind="explore") -> str:
    """Publishes a run whose record disagrees with its bundle on kind, so the registry fetches
    it and refuses it for good."""
    net.account(PUBLISHER)
    uri, cid = net.publish_run(PUBLISHER, run_dir, kind=kind)
    assert index(registry, uri, cid).json() == {"state": "refused"}
    return uri


def test_a_withdrawn_run_leaves_exactly_the_stub(registry, net, licensed_run, tmp_path):
    at = publish_and_index(registry, net, licensed_run)
    ingest.withdraw(str(at))
    bundle = json.loads((licensed_run / "bundle.json").read_text())
    assert registry.get(f"/runs/{at.key}/bundle.json").json() == bundles.stub(bundle)
    assert registry.get(f"/runs/{at.key}/events.jsonl").text == ""
    code = registry.get(f"/runs/{at.key}/code/episodes.py")
    assert code.content == (licensed_run / "code" / "episodes.py").read_bytes()
    assert sorted(p.name for p in (tmp_path / "mirror" / at.did / at.rkey).iterdir()) == ["code"]
    status = registry.get(f"/api/runs/{at.key}").json()
    assert (status["state"], status["publisher"]) == ("withdrawn", PUBLISHER)
    assert registry.get("/runs/index.json").json()["runs"] == []
    for path in ("bundle.json", "events.jsonl", "code/episodes.py"):
        headers = registry.get(f"/runs/{at.key}/{path}").headers
        assert headers["x-content-type-options"] == "nosniff", path
        assert headers["content-security-policy"] == "default-src 'none'; sandbox", path


def test_a_withdrawn_run_serves_none_of_its_media(registry, net, run_with_media):
    at = publish_and_index(registry, net, run_with_media)
    media = json.loads((run_with_media / "bundle.json").read_text())["media"][0]["path"]
    assert registry.get(f"/runs/{at.key}/{media}").status_code == 200
    ingest.withdraw(str(at))
    assert registry.get(f"/runs/{at.key}/{media}").status_code == 404


def test_withdrawing_twice_finishes_a_cleanup_that_failed(
    registry, net, licensed_run, tmp_path, monkeypatch
):
    at = publish_and_index(registry, net, licensed_run)
    mirror = tmp_path / "mirror" / at.did / at.rkey
    real = ingest._keep_only_code

    def failing(path):
        raise OSError("disk error")

    monkeypatch.setattr(ingest, "_keep_only_code", failing)
    with pytest.raises(OSError, match="disk error"):
        ingest.withdraw(str(at))
    assert run_row(str(at)).state == "withdrawn"
    assert (mirror / "bundle.json").exists()
    monkeypatch.setattr(ingest, "_keep_only_code", real)
    ingest.withdraw(str(at))
    assert sorted(p.name for p in mirror.iterdir()) == ["code"]


def test_a_record_the_registry_never_fetched_is_forgotten_when_deleted(registry, net, licensed_run):
    net.account(PUBLISHER)
    uri, cid = net.publish_run(PUBLISHER, licensed_run)
    net.down.add("pds.test")
    assert index(registry, uri, cid).json() == {"state": "refused"}
    assert run_row(uri).retryable
    ingest.withdraw(uri)
    assert registry.get(f"/api/runs/{atproto.parse_uri(uri).key}").status_code == 404


def test_a_fetched_record_that_is_deleted_stays_as_a_refused_row(registry, net, licensed_run):
    uri = refused_for_good(registry, net, licensed_run)
    mirror = ingest.mirror_dir(atproto.parse_uri(uri))
    mirror.mkdir(parents=True, exist_ok=True)
    ingest.withdraw(uri)
    row = run_row(uri)
    assert (row.state, row.reason, row.retryable) == ("refused", DELETED, False)
    assert not mirror.exists()


def test_deleting_a_fetched_record_does_not_reset_the_daily_limit(
    registry, net, licensed_run, run_with_media, monkeypatch
):
    monkeypatch.setenv("RUNS_PER_DAY", "1")
    get_settings.cache_clear()
    ingest.withdraw(refused_for_good(registry, net, licensed_run))
    uri, cid = net.publish_run(PUBLISHER, run_with_media)
    assert index(registry, uri, cid).status_code == 429


def test_a_repost_of_a_deleted_fetched_record_keeps_its_row(registry, net, licensed_run):
    uri = refused_for_good(registry, net, licensed_run)
    at = atproto.parse_uri(uri)
    del net.accounts[PUBLISHER].records[(atproto.RUN, at.rkey)]
    assert index(registry, uri, OTHER_CID).json() == {"state": "refused"}
    row = run_row(uri)
    assert (row.state, row.reason, row.retryable) == ("refused", DELETED, False)


def test_an_ingest_running_when_its_record_is_deleted_leaves_no_files(
    registry, net, licensed_run, monkeypatch
):
    net.account(PUBLISHER)
    uri, cid = net.publish_run(PUBLISHER, licensed_run)
    real = ingest._mirror

    def mirror_then_delete(run_dir, at):
        ingest.withdraw(uri)
        real(run_dir, at)

    monkeypatch.setattr(ingest, "_mirror", mirror_then_delete)
    asyncio.run(_queue_and_ingest(uri, cid))
    assert not ingest.mirror_dir(atproto.parse_uri(uri)).exists()
    assert run_row(uri).state != "accepted"


def test_a_withdrawal_during_get_record_stops_the_ingest_before_any_blob(
    registry, net, licensed_run, monkeypatch
):
    net.account(PUBLISHER)
    uri, cid = net.publish_run(PUBLISHER, licensed_run)
    real = atproto.get_record

    async def withdrawn_meanwhile(pds, at):
        record = await real(pds, at)
        ingest.withdraw(uri)
        return record

    monkeypatch.setattr(atproto, "get_record", withdrawn_meanwhile)
    asyncio.run(_queue_and_ingest(uri, cid))
    assert net.fetched_blobs == []
    assert not ingest.mirror_dir(atproto.parse_uri(uri)).exists()


async def _queue_and_ingest(uri: str, cid: str) -> None:
    from app.net import registry as registry_module

    registry_module._claim(atproto.parse_uri(uri), cid)
    await ingest.ingest(uri)


def test_a_deleted_account_is_applied_to_every_state_of_its_runs(
    registry, net, licensed_run, run_with_media, tmp_path
):
    web_only = tmp_path / "web-only" / "2026-12-01-example-web-only"
    shutil.copytree(FIXTURE_RUNS / web_only.name, web_only)
    bundle = json.loads((web_only / "bundle.json").read_text())
    (web_only / "bundle.json").write_text(
        json.dumps(bundle | {"license": "CC-BY-4.0", "node": NODE_DID}, indent=1) + "\n"
    )
    accepted = publish_and_index(registry, net, licensed_run)
    withdrawn = publish_and_index(registry, net, web_only)
    ingest.withdraw(str(withdrawn))
    refused = refused_for_good(registry, net, run_with_media, kind="test")
    ingest.withdraw_account(PUBLISHER)
    for at in (accepted, withdrawn):
        status = registry.get(f"/api/runs/{at.key}").json()
        assert (status["state"], status["publisher"]) == ("withdrawn", None)
    assert run_row(refused).reason == DELETED
    key = atproto.parse_uri(refused).key
    assert registry.get(f"/api/runs/{key}").json()["publisher"] is None


def test_a_deleted_node_account_removes_its_attestations(registry, net, licensed_run):
    at = publish_and_index(registry, net, licensed_run)
    assert registry.get(f"/api/runs/{at.key}").json()["attestation"] == "attested"
    ingest.withdraw_account(NODE_DID)
    status = registry.get(f"/api/runs/{at.key}").json()
    assert (status["attestation"], status["attestation_uri"]) == ("awaiting", None)
    assert registry.get("/runs/index.json").json()["runs"] == []


def test_publishing_the_same_run_again_does_not_bring_it_back(registry, net, licensed_run):
    at = publish_and_index(registry, net, licensed_run)
    ingest.withdraw(str(at))
    cid = atproto.record_cid(net.accounts[PUBLISHER].records[(atproto.RUN, at.rkey)])
    assert index(registry, str(at), cid).json() == {"state": "withdrawn"}
