import asyncio
import json
import shutil

import golden
import pytest
from conftest import FIXTURE_RUNS, NODE_DID, PUBLISHER, TEST_RUN, add_run
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_engine
from app.main import create_app
from app.models import PublicationRow, RunFileRow, RunRow, VmRow
from app.net import atproto, bundles, writer
from app.net import node as node_api

HACK_RUN = "2026-12-01-example-not-for-publishing"
STRANGER = "did:plc:stranger000000000000000000"


@pytest.fixture
def runs(tmp_path):
    runs = tmp_path / "node-runs"
    shutil.copytree(FIXTURE_RUNS / TEST_RUN, runs / TEST_RUN)
    shutil.copytree(FIXTURE_RUNS / TEST_RUN, runs / HACK_RUN)
    bundle = json.loads((runs / HACK_RUN / "bundle.json").read_text()) | {
        "id": HACK_RUN,
        "origin": "hackathon",
    }
    (runs / HACK_RUN / "bundle.json").write_text(json.dumps(bundle, indent=1) + "\n")
    return runs


@pytest.fixture
def node(runs, monkeypatch, database, net):
    net.account(NODE_DID, pds="https://node-pds.test")
    net.account(PUBLISHER)
    net.account(STRANGER)
    settings = {
        "NODE_DID": NODE_DID,
        "NODE_APP_PASSWORD": "app-password",
        "NODE_RUNS_DIR": str(runs),
        "NODE_PUBLISHERS": json.dumps([PUBLISHER]),
        "APPVIEW_URL": "https://appview.test",
        "WEB_ORIGINS": json.dumps(["http://127.0.0.1:5173"]),
    }
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()
    with TestClient(create_app()) as client:
        yield client


def licensed(node, run_id: str = TEST_RUN) -> dict:
    return node.put(f"/api/node/runs/{run_id}/license", json={"license": "CC-BY-4.0"}).json()


def published(node, net, runs, run_id: str = TEST_RUN, did: str = PUBLISHER) -> tuple[str, str]:
    preview = licensed(node, run_id)
    return net.publish_run(did, runs / run_id, createdAt=preview["created_at"])


def attest(node, uri: str, cid: str, run_id: str = TEST_RUN):
    return node.post(f"/api/node/runs/{run_id}/attest", json={"uri": uri, "cid": cid})


def link_bundle_json(runs, tmp_path):
    """Replaces the test run's bundle.json with a symlink to a copy outside the run folder."""
    outside = tmp_path / "outside-bundle.json"
    bundle = runs / TEST_RUN / "bundle.json"
    shutil.move(bundle, outside)
    bundle.symlink_to(outside)


def test_the_preview_lists_every_file_with_its_size_and_type(node):
    p = node.get(f"/api/node/runs/{TEST_RUN}").json()
    assert (p["license"], p["published"], p["problems"]) == (None, None, [])
    assert {f["path"]: f["mime_type"] for f in p["files"]} == {
        "bundle.json": "application/json",
        "code/episodes.py": "text/plain",
        "events.jsonl": "text/plain",
    }
    assert p["total_bytes"] == sum(f["bytes"] for f in p["files"])


def test_the_list_says_why_a_run_cannot_be_published(node, runs):
    listed = {r["id"]: r for r in node.get("/api/node/runs").json()}
    assert listed[TEST_RUN]["problems"] == []
    assert HACK_RUN not in listed
    path = runs / TEST_RUN / "bundle.json"
    path.write_text(json.dumps(json.loads(path.read_text()) | {"status": "failed"}, indent=1))
    again = {r["id"]: r for r in node.get("/api/node/runs").json()}
    assert again[TEST_RUN]["problems"] == ["the run did not finish"]


def test_choosing_a_licence_writes_it_and_the_node_into_the_bundle(node, runs):
    first = licensed(node)
    bundle = json.loads((runs / TEST_RUN / "bundle.json").read_text())
    assert (bundle["license"], bundle["node"]) == ("CC-BY-4.0", NODE_DID)
    assert (first["license"], first["node"]) == ("CC-BY-4.0", NODE_DID)
    again = node.put(f"/api/node/runs/{TEST_RUN}/license", json={"license": "CC0-1.0"}).json()
    assert again["license"] == "CC0-1.0"
    assert again["created_at"] == first["created_at"]


def test_a_licence_must_be_an_spdx_identifier(node):
    assert (
        node.put(f"/api/node/runs/{TEST_RUN}/license", json={"license": "CC BY 4.0"}).status_code
        == 422
    )


def test_the_browser_fetches_each_file_from_the_node(node, runs):
    r = node.get(f"/api/node/runs/{TEST_RUN}/files/bundle.json")
    assert r.content == (runs / TEST_RUN / "bundle.json").read_bytes()
    assert r.headers["content-type"] == "application/json"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert node.get(f"/api/node/runs/{TEST_RUN}/files/index.html").status_code == 404
    assert node.get(f"/api/node/runs/{HACK_RUN}/files/bundle.json").status_code == 403


def test_a_link_leading_out_of_the_run_is_not_served(node, runs, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("private")
    (runs / TEST_RUN / "code" / "leak.py").symlink_to(secret)
    assert node.get(f"/api/node/runs/{TEST_RUN}/files/code/leak.py").status_code == 404
    assert (
        node.get(f"/api/node/runs/{TEST_RUN}/files/%2e%2e/{HACK_RUN}/bundle.json").status_code
        == 404
    )


def test_a_run_whose_bundle_json_is_a_link_is_refused_with_a_message(node, net, runs, tmp_path):
    uri, cid = published(node, net, runs)
    link_bundle_json(runs, tmp_path)
    for r in (
        node.get(f"/api/node/runs/{TEST_RUN}"),
        attest(node, uri, cid),
        node.get(f"/api/node/runs/{TEST_RUN}/attestation"),
    ):
        assert (r.status_code, "not a plain file" in r.json()["detail"]) == (422, True)
    assert TEST_RUN not in [r["id"] for r in node.get("/api/node/runs").json()]


def test_a_published_run_is_attested_once_and_the_registry_told(node, net, runs):
    uri, cid = published(node, net, runs)
    first = attest(node, uri, cid)
    assert (first.status_code, first.json()["state"]) == (202, "written")
    rkey = atproto.parse_uri(uri).rkey
    attestation = net.accounts[NODE_DID].records[(atproto.ATTESTATION, rkey)]
    assert attestation["subject"] == {"uri": uri, "cid": cid}
    att_uri = f"at://{NODE_DID}/{atproto.ATTESTATION}/{rkey}"
    assert first.json()["uri"] == att_uri
    assert net.posted == [
        ("https://appview.test/api/index", {"uri": att_uri, "cid": atproto.record_cid(attestation)})
    ]
    assert attest(node, uri, cid).json() == first.json()
    assert sum(k[0] == atproto.ATTESTATION for k in net.accounts[NODE_DID].records) == 1
    assert node.get(f"/api/node/runs/{TEST_RUN}").json()["published"] == {"uri": uri, "cid": cid}


def test_a_published_run_keeps_its_licence_and_its_address(node, net, runs):
    uri, cid = published(node, net, runs)
    attest(node, uri, cid)
    assert (
        node.put(f"/api/node/runs/{TEST_RUN}/license", json={"license": "CC0-1.0"}).status_code
        == 409
    )
    assert attest(node, f"at://{PUBLISHER}/{atproto.RUN}/bafkreiother", cid).status_code == 409


def test_only_the_listed_publishers_get_an_attestation(node, net, runs):
    uri, cid = published(node, net, runs, did=STRANGER)
    assert attest(node, uri, cid).status_code == 403


def test_the_node_says_whether_it_attests_for_an_account(node):
    assert node.get(f"/api/node/publishers/{PUBLISHER}").json() == {"allowed": True}
    assert node.get(f"/api/node/publishers/{STRANGER}").json() == {"allowed": False}


def test_a_record_naming_other_files_is_refused(node, net, runs):
    uri, _ = published(node, net, runs)
    at = atproto.parse_uri(uri)
    value = json.loads(json.dumps(net.accounts[PUBLISHER].records[(atproto.RUN, at.rkey)]))
    value["files"] = [f for f in value["files"] if f["path"] != "code/episodes.py"]
    r = attest(node, uri, net.put(PUBLISHER, atproto.RUN, at.rkey, value))
    assert r.status_code == 422
    assert "code/episodes.py: the record does not name it" in r.json()["detail"]


def test_a_record_whose_key_is_not_the_bundle_cid_is_refused(node, net, runs):
    uri, _ = published(node, net, runs)
    value = net.accounts[PUBLISHER].records[(atproto.RUN, atproto.parse_uri(uri).rkey)]
    cid = net.put(PUBLISHER, atproto.RUN, "bafkreiother", value)
    r = attest(node, f"at://{PUBLISHER}/{atproto.RUN}/bafkreiother", cid)
    assert (r.status_code, "record key" in r.json()["detail"]) == (422, True)


def test_a_run_from_the_hackathon_is_refused_at_every_endpoint(node):
    run = f"/api/node/runs/{HACK_RUN}"
    assert HACK_RUN not in [r["id"] for r in node.get("/api/node/runs").json()]
    refused = [
        node.get(run),
        node.put(f"{run}/license", json={"license": "CC-BY-4.0"}),
        node.get(f"{run}/files/bundle.json"),
        attest(node, "at://x/y/z", "c", run_id=HACK_RUN),
    ]
    for r in refused:
        assert (r.status_code, r.json()["detail"]) == (
            403,
            "runs from the hackathon are never published",
        )


def test_a_run_whose_bundle_json_does_not_parse_is_treated_like_one_from_the_hackathon(node, runs):
    (runs / HACK_RUN / "bundle.json").write_text("{")
    assert HACK_RUN not in [r["id"] for r in node.get("/api/node/runs").json()]
    assert node.get(f"/api/node/runs/{HACK_RUN}/files/bundle.json").status_code == 422


def test_a_run_that_fails_the_gate_serves_no_files(node, runs):
    bundle = json.loads((runs / TEST_RUN / "bundle.json").read_text()) | {"status": "failed"}
    (runs / TEST_RUN / "bundle.json").write_text(json.dumps(bundle, indent=1) + "\n")
    r = node.get(f"/api/node/runs/{TEST_RUN}/files/code/episodes.py")
    assert (r.status_code, r.json()["detail"]) == (403, "the run did not finish")


def test_a_run_the_evidence_gate_refuses_serves_no_files(node, runs):
    bundle = json.loads((runs / TEST_RUN / "bundle.json").read_text())
    bundle["report_md"] += "\nThe share was 0.97.\n"
    (runs / TEST_RUN / "bundle.json").write_text(json.dumps(bundle, indent=1) + "\n")
    r = node.get(f"/api/node/runs/{TEST_RUN}/files/bundle.json")
    assert r.status_code == 403
    assert "0.97 matches nothing this run recorded" in r.json()["detail"]


def test_a_run_the_evidence_gate_refuses_is_not_attested(node, net, runs):
    bundle = json.loads((runs / TEST_RUN / "bundle.json").read_text())
    bundle["report_md"] += "\nThe share was 0.97.\n"
    (runs / TEST_RUN / "bundle.json").write_text(json.dumps(bundle, indent=1) + "\n")
    uri, cid = published(node, net, runs)
    r = attest(node, uri, cid)
    assert r.status_code == 422
    assert "0.97 matches nothing this run recorded" in r.json()["detail"]


def count_sessions(monkeypatch) -> list[str]:
    opened = []
    real = atproto.create_session

    async def counting(pds, did, password):
        opened.append(did)
        return await real(pds, did, password)

    monkeypatch.setattr(atproto, "create_session", counting)
    return opened


def test_the_node_reuses_its_pds_session_across_writes(node, net, monkeypatch):
    opened = count_sessions(monkeypatch)
    node_api._sessions.clear()
    asyncio.run(node_api.write_node_record())
    asyncio.run(node_api.write_node_record())
    assert opened == [NODE_DID]


def test_a_rejected_token_makes_the_node_open_one_new_session_and_retry(node, net, monkeypatch):
    opened = count_sessions(monkeypatch)
    node_api._sessions.clear()
    asyncio.run(node_api.write_node_record())
    for key in node_api._sessions:
        node_api._sessions[key] = "expired-token"
    asyncio.run(node_api.write_node_record())
    assert opened == [NODE_DID, NODE_DID]
    asyncio.run(node_api.write_node_record())
    assert opened == [NODE_DID, NODE_DID]


def test_a_new_cid_queued_while_the_old_one_is_written_stays_queued_for_the_next_try(
    node, net, runs, monkeypatch
):
    uri, cid = published(node, net, runs)
    net.down.add("node-pds.test")
    assert attest(node, uri, cid).json()["state"] == "queued"
    net.down.clear()
    newer = f"at://{PUBLISHER}/{atproto.RUN}/bafkreinewer"
    real_write = node_api._write

    async def write_while_republished(target, record):
        written = await real_write(target, record)
        node_api._set(TEST_RUN, uri=newer, cid="bafynewer")
        return written

    monkeypatch.setattr(node_api, "_write", write_while_republished)
    assert asyncio.run(node_api.attest(TEST_RUN)) is False
    assert node_api._publication(TEST_RUN).state == "queued"
    monkeypatch.setattr(node_api, "_write", real_write)
    assert asyncio.run(node_api.attest(TEST_RUN)) is True
    written = node_api._publication(TEST_RUN)
    assert (written.state, written.cid) == ("written", "bafynewer")


def test_an_attestation_that_cannot_be_written_yet_is_written_on_a_later_try(node, net, runs):
    uri, cid = published(node, net, runs)
    net.down.add("node-pds.test")
    queued = attest(node, uri, cid).json()
    assert queued["state"] == "queued"
    assert "could not be written yet" in queued["error"]
    net.down.clear()
    assert asyncio.run(node_api.attest(TEST_RUN)) is True
    assert node.get(f"/api/node/runs/{TEST_RUN}/attestation").json()["state"] == "written"


def test_the_web_app_may_call_the_node_from_its_origin(node):
    headers = {
        "Origin": "http://127.0.0.1:5173",
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type",
    }
    r = node.options(f"/api/node/runs/{TEST_RUN}/attest", headers=headers)
    assert r.headers["access-control-allow-origin"] == "http://127.0.0.1:5173"


def test_the_node_record_names_the_node_and_its_operator(node, net):
    asyncio.run(node_api.write_node_record())
    record = net.accounts[NODE_DID].records[(atproto.NODE, "self")]
    assert (record["name"], record["operator"], record["schemaVersion"]) == (
        "Atelier node",
        NODE_DID,
        1,
    )


def test_a_queued_attestation_whose_first_try_raised_is_written_on_the_next_request(
    node, net, runs, monkeypatch
):
    uri, cid = published(node, net, runs)
    real_write = node_api._write

    async def broken(*args):
        raise RuntimeError("the disk is full")

    monkeypatch.setattr(node_api, "_write", broken)
    first = attest(node, uri, cid).json()
    assert first["state"] == "queued"
    assert "the disk is full" in first["error"]
    assert "the disk is full" in node.get(f"/api/node/runs/{TEST_RUN}/attestation").json()["error"]
    monkeypatch.setattr(node_api, "_write", real_write)
    again = attest(node, uri, cid).json()
    assert (again["state"], again["error"]) == ("written", None)


def test_a_publisher_whose_pds_is_down_gets_a_502_and_nothing_is_queued(node, net, runs):
    uri, cid = published(node, net, runs)
    net.down.add("pds.test")
    assert attest(node, uri, cid).status_code == 502
    assert node.get(f"/api/node/runs/{TEST_RUN}/attestation").json()["state"] == "draft"


def test_the_attestation_is_written_while_the_registry_is_down(node, net, runs):
    uri, cid = published(node, net, runs)
    net.down.add("appview.test")
    assert attest(node, uri, cid).json()["state"] == "written"
    assert net.posted == []


def test_a_foreign_origin_gets_no_cors_header(node):
    headers = {"Origin": "https://evil.test", "Access-Control-Request-Method": "POST"}
    r = node.options(f"/api/node/runs/{TEST_RUN}/attest", headers=headers)
    assert "access-control-allow-origin" not in r.headers


def test_a_second_record_that_wins_the_race_during_the_check_is_not_attested(
    node, net, runs, monkeypatch
):
    uri, cid = published(node, net, runs)
    real_check = node_api._check_record

    async def check_then_lose_the_race(run_dir, body):
        await real_check(run_dir, body)
        node_api._set(TEST_RUN, state="queued", uri="at://other/x/y", cid="bafyother")

    monkeypatch.setattr(node_api, "_check_record", check_then_lose_the_race)
    assert attest(node, uri, cid).status_code == 409


def test_an_attestation_the_lexicon_would_refuse_is_not_queued(node, net, runs):
    licensed(node)
    path = runs / TEST_RUN / "bundle.json"
    bundle = json.loads(path.read_text()) | {"harness_version": "v" * 200}
    path.write_text(json.dumps(bundle, indent=1) + "\n")
    uri, cid = net.publish_run(PUBLISHER, runs / TEST_RUN, createdAt="2026-12-05T10:00:00.000Z")
    r = attest(node, uri, cid)
    assert r.status_code == 422
    assert node.get(f"/api/node/runs/{TEST_RUN}/attestation").json()["state"] == "draft"


def test_the_licence_replaces_bundle_json_atomically(node, monkeypatch):
    replaced = []
    real_replace = node_api.os.replace
    monkeypatch.setattr(
        node_api.os, "replace", lambda a, b: (replaced.append(b), real_replace(a, b))
    )
    licensed(node)
    assert [p.name for p in map(node_api.Path, replaced)] == ["bundle.json"]


def test_a_node_without_its_runs_folder_or_password_says_so(node, monkeypatch, tmp_path):
    monkeypatch.setenv("NODE_APP_PASSWORD", "")
    get_settings.cache_clear()
    assert attest(node, "at://x/y/z", "c").status_code == 501
    monkeypatch.setenv("NODE_RUNS_DIR", str(tmp_path / "missing"))
    get_settings.cache_clear()
    r = node.get("/api/node/runs")
    assert (r.status_code, "missing" in r.json()["detail"]) == (501, True)


@pytest.fixture
def finished(node):
    with Session(get_engine()) as s:
        golden.build(s)
    return golden.BUNDLE_ID


def opened(node, run_id: str) -> dict:
    return node.post(f"/api/node/runs/{run_id}/open").json()


def test_only_finished_runs_offered(node, finished):
    add_run(status="failed", ids=("p2", "s2", "r2"))
    add_run(status="done", ids=("p3", "s3", "r3"))
    with Session(get_engine()) as s:
        vm = s.get(VmRow, ("r3", "V1"))
        vm.sandbox_id, vm.state = "bx_r3", "open"  # its workflow has not torn it down yet
        s.commit()
    listed = {r["id"]: r for r in node.get("/api/node/runs").json()}
    assert sorted(listed) == sorted([TEST_RUN, finished])
    assert (listed[finished]["origin"], listed[finished]["problems"]) == ("atelier", [])


def test_open_refuses_unfinished(node, runs):
    add_run(status="done", ids=("p3", "s3", "r3"))
    with Session(get_engine()) as s:
        vm = s.get(VmRow, ("r3", "V1"))
        vm.sandbox_id, vm.state = "bx_r3", "open"
        s.commit()
        wanted = writer.bundle_id(s.get(RunRow, "r3"))
    before = sorted(p.name for p in runs.iterdir())
    assert node.post(f"/api/node/runs/{wanted}/open").status_code == 404
    assert sorted(p.name for p in runs.iterdir()) == before


def test_open_writes_once(node, finished, monkeypatch):
    calls = []
    real = writer.write

    def counted(*args, **kwargs):
        calls.append(args)
        return real(*args, **kwargs)

    monkeypatch.setattr(writer, "write", counted)
    for _ in range(2):  # the page asks again on every focus
        assert node.post(f"/api/node/runs/{finished}/open").status_code == 200
    assert len(calls) == 1


def test_reopen_keeps_licence(node, finished):
    opened(node, finished)
    licensed(node, finished)
    again = opened(node, finished)
    assert (again["license"], again["node"]) == ("CC-BY-4.0", NODE_DID)


def test_rebuild_keeps_licence(node, finished, runs):
    opened(node, finished)
    licensed(node, finished)
    (runs / finished / "code" / "E1" / "pd.json").unlink()
    rebuilt = node.post(f"/api/node/runs/{finished}/rebuild").json()
    assert (rebuilt["license"], rebuilt["node"], rebuilt["can_rebuild"]) == (
        "CC-BY-4.0",
        NODE_DID,
        True,
    )
    assert (runs / finished / "code" / "E1" / "pd.json").exists()


def test_recorded_run_not_rebuilt(node, finished):
    opened(node, finished)
    licensed(node, finished)
    with Session(get_engine()) as s:
        pub = s.get(PublicationRow, finished)
        pub.state, pub.uri, pub.cid = "queued", f"at://{PUBLISHER}/{atproto.RUN}/k", "c"
        s.commit()
    assert node.post(f"/api/node/runs/{finished}/rebuild").status_code == 409
    assert opened(node, finished)["can_rebuild"] is False


def test_left_out_shown(node, finished):
    with Session(get_engine()) as s:
        s.add(RunFileRow(run_id=golden.RUN, track="T1", path="exp/E1/.env", sha256="0" * 64,
                         content=b"A=1\n"))  # fmt: skip
        s.commit()
    left_out = ["code/E1/.env: a bundle cannot hold a file at this path"]
    assert opened(node, finished)["left_out"] == left_out
    assert node.get(f"/api/node/runs/{finished}").json()["left_out"] == left_out


def test_registry_gate_shown(node, finished, monkeypatch):
    def slow(run_dir):
        raise bundles.GateTimeoutError

    monkeypatch.setattr(bundles, "evidence_problems_bounded", slow)
    assert opened(node, finished)["problems"] == [
        "the registry's evidence gate would stop after 10 seconds"
    ]


def test_unknown_runs_refused(node):
    assert node.post("/api/node/runs/2026-12-02-nothing-here-0000/open").status_code == 404
    assert node.post(f"/api/node/runs/{TEST_RUN}/rebuild").status_code == 404  # not this node's


def test_token_in_path_refused(node, finished, runs):
    path = f"exp/E1/{golden.TOKENS['T1']}.json"
    with Session(get_engine()) as s:
        s.add(
            RunFileRow(run_id=golden.RUN, track="T1", path=path, sha256="0" * 64, content=b"{}\n")
        )
        s.commit()
    r = node.post(f"/api/node/runs/{finished}/open")
    assert (r.status_code, "track token" in r.json()["detail"]) == (422, True)
    assert not (runs / finished).exists()
