import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest
from conftest import NODE_DID, PUBLISHER
from dbos import error as dbos_error
from dbos._context import get_workflow_start_options
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_engine
from app.models import NetBlockRow, NetRunRow
from app.net import atproto, bundles, ingest
from app.net import registry as registry_module

STRANGER = "did:plc:stranger000000000000000000"
OTHER_CID = "bafyreidkjtvnkamj2t3fyt5j7jbvsufjmh5vc4ljsiyxyo75yfay27vhja"


@pytest.fixture
def accounts(net):
    for did in (PUBLISHER, NODE_DID, STRANGER):
        net.account(did)
    return net


def index(registry, uri: str, cid: str):
    return registry.post("/api/index", json={"uri": uri, "cid": cid})


def run_row(uri: str) -> NetRunRow:
    with Session(get_engine()) as s:
        return s.get(NetRunRow, uri)


def state_of(uri: str) -> str:
    with Session(get_engine()) as s:
        return ingest.attestation_state(s, s.get(NetRunRow, uri), datetime.now(UTC))[0]


def edit_bundle(run_dir, **over) -> None:
    bundle = json.loads((run_dir / "bundle.json").read_text()) | over
    (run_dir / "bundle.json").write_text(json.dumps(bundle, indent=1) + "\n")


def rewrite(net, uri: str, change) -> str:
    """Changes a stored record and returns its new CID."""
    at = atproto.parse_uri(uri)
    value = json.loads(json.dumps(net.accounts[at.did].records[(at.collection, at.rkey)]))
    change(value)
    return net.put(at.did, at.collection, at.rkey, value)


def test_an_attested_run_is_accepted_mirrored_and_attested(
    registry, accounts, licensed_run, tmp_path
):
    uri, cid = accounts.publish_run(PUBLISHER, licensed_run)
    accounts.attest_run(NODE_DID, uri, cid)
    response = index(registry, uri, cid)
    assert (response.status_code, response.json()) == (202, {"state": "accepted"})
    at = atproto.parse_uri(uri)
    mirrored = tmp_path / "mirror" / at.did / at.rkey
    assert (mirrored / "bundle.json").read_bytes() == (licensed_run / "bundle.json").read_bytes()
    assert (mirrored / "code" / "episodes.py").read_bytes() == (
        licensed_run / "code" / "episodes.py"
    ).read_bytes()
    assert state_of(uri) == "attested"
    assert run_row(uri).summary["key"] == at.key


def test_an_error_checking_the_attestation_does_not_undo_an_accepted_run(
    registry, accounts, licensed_run, monkeypatch
):
    async def broken(uri):
        raise RuntimeError("the database went away")

    monkeypatch.setattr(ingest, "check_attestation", broken)
    uri, cid = accounts.publish_run(PUBLISHER, licensed_run)
    response = index(registry, uri, cid)
    assert (response.status_code, response.json()) == (202, {"state": "accepted"})
    assert run_row(uri).state == "accepted"


def test_indexing_the_same_version_twice_fetches_it_once(registry, accounts, licensed_run):
    uri, cid = accounts.publish_run(PUBLISHER, licensed_run)
    index(registry, uri, cid)
    fetched = len(accounts.fetched_blobs)
    assert index(registry, uri, cid).json() == {"state": "accepted"}
    assert len(accounts.fetched_blobs) == fetched


def test_a_new_version_of_an_accepted_record_is_ignored(registry, accounts, licensed_run):
    uri, cid = accounts.publish_run(PUBLISHER, licensed_run)
    index(registry, uri, cid)
    newer = rewrite(accounts, uri, lambda v: v.update(createdAt="2026-12-06T10:00:00.000Z"))
    assert index(registry, uri, newer).json() == {"state": "accepted"}
    assert run_row(uri).cid == cid


def test_a_run_with_no_attestation_awaits_one_for_24_hours(registry, accounts, licensed_run):
    uri, cid = accounts.publish_run(PUBLISHER, licensed_run)
    index(registry, uri, cid)
    assert state_of(uri) == "awaiting"
    with Session(get_engine()) as s:
        s.get(NetRunRow, uri).indexed_at = datetime.now(UTC) - timedelta(hours=25)
        s.commit()
    assert state_of(uri) == "unattested"


def test_an_attestation_indexed_later_attests_the_run(registry, accounts, licensed_run):
    uri, cid = accounts.publish_run(PUBLISHER, licensed_run)
    index(registry, uri, cid)
    att_uri, att_cid = accounts.attest_run(NODE_DID, uri, cid)
    assert index(registry, att_uri, att_cid).json() == {"state": "indexed"}
    assert state_of(uri) == "attested"


def test_an_attestation_from_an_unlisted_node_does_not_count(registry, accounts, licensed_run):
    edit_bundle(licensed_run, node=STRANGER)
    uri, cid = accounts.publish_run(PUBLISHER, licensed_run)
    accounts.attest_run(STRANGER, uri, cid)
    index(registry, uri, cid)
    assert run_row(uri).state == "accepted"
    assert state_of(uri) == "awaiting"


def test_an_attestation_of_another_version_does_not_count(registry, accounts, licensed_run):
    uri, cid = accounts.publish_run(PUBLISHER, licensed_run)
    accounts.attest_run(NODE_DID, uri, OTHER_CID)
    index(registry, uri, cid)
    assert state_of(uri) == "awaiting"


@pytest.mark.parametrize(
    ("bundle_over", "reason"),
    [
        ({"origin": "hackathon"}, "runs from the hackathon are never published"),
        ({"report_md": "key: sk-ant-" + "a" * 30}, "looks like it contains a secret"),
    ],
)
def test_a_bundle_that_fails_the_gate_is_refused_with_the_reason(
    registry, accounts, licensed_run, bundle_over, reason
):
    edit_bundle(licensed_run, **bundle_over)
    uri, cid = accounts.publish_run(PUBLISHER, licensed_run, license="CC-BY-4.0")
    assert index(registry, uri, cid).json() == {"state": "refused"}
    assert reason in run_row(uri).reason
    assert "sk-ant-" not in run_row(uri).reason


def state_after_refusal(registry, accounts, licensed_run, **over):
    edit_bundle(licensed_run, **over)
    uri, cid = accounts.publish_run(PUBLISHER, licensed_run, license="CC-BY-4.0")
    assert index(registry, uri, cid).json() == {"state": "refused"}
    return uri, cid


def test_a_report_with_a_number_the_run_did_not_record_is_refused_and_may_be_tried_again(
    registry, accounts, licensed_run
):
    report = json.loads((licensed_run / "bundle.json").read_text())["report_md"]
    uri, cid = state_after_refusal(
        registry, accounts, licensed_run, report_md=report + "\nThe share was 0.97.\n"
    )
    row = run_row(uri)
    assert row.reason.startswith("the run failed the evidence gate: ")
    assert "0.97 matches nothing this run recorded" in row.reason
    assert row.retryable


@pytest.mark.parametrize("error", [bundles.GateTimeoutError()])
def test_an_evidence_gate_that_cannot_finish_refuses_the_run_for_now(
    registry, accounts, licensed_run, monkeypatch, error
):
    def broken(run_dir):
        raise error

    monkeypatch.setattr(bundles, "evidence_problems_bounded", broken)
    uri, cid = accounts.publish_run(PUBLISHER, licensed_run, license="CC-BY-4.0")
    assert index(registry, uri, cid).json() == {"state": "refused"}
    row = run_row(uri)
    assert row.retryable
    assert row.reason == (
        "the evidence gate could not finish; publishing again after five minutes retries"
    )


def test_a_reason_counts_the_problems_the_gate_left_out_too(registry, accounts, licensed_run):
    bundle = json.loads((licensed_run / "bundle.json").read_text())
    numbers = " ".join(f"0.{i:07d}1" for i in range(150))
    edit_bundle(licensed_run, report_md=bundle["report_md"] + "\n\n" + numbers)
    uri, cid = accounts.publish_run(PUBLISHER, licensed_run, license="CC-BY-4.0")
    index(registry, uri, cid)
    assert run_row(uri).reason.endswith("; and 145 more")


def age_refusal(uri: str, minutes: int) -> None:
    with Session(get_engine()) as s:
        row = s.get(NetRunRow, uri)
        row.indexed_at = row.indexed_at - timedelta(minutes=minutes)
        s.commit()


def test_a_run_the_gate_refused_is_not_checked_again_at_once(
    registry, accounts, licensed_run, monkeypatch
):
    monkeypatch.setattr(
        bundles, "evidence_problems_bounded", lambda run_dir: (["a number is off"], 0)
    )
    uri, cid = accounts.publish_run(PUBLISHER, licensed_run, license="CC-BY-4.0")
    index(registry, uri, cid)
    fetched = len(accounts.fetched_blobs)
    monkeypatch.setattr(bundles, "evidence_problems_bounded", lambda run_dir: ([], 0))
    assert index(registry, uri, cid).json() == {"state": "refused"}
    assert len(accounts.fetched_blobs) == fetched
    age_refusal(uri, 6)
    assert index(registry, uri, cid).json() == {"state": "accepted"}
    assert len(accounts.fetched_blobs) > fetched


def test_other_cids_do_not_get_a_refused_record_past_the_hold(
    registry, accounts, licensed_run, monkeypatch
):
    monkeypatch.setattr(
        bundles, "evidence_problems_bounded", lambda run_dir: (["a number is off"], 0)
    )
    uri, cid = accounts.publish_run(PUBLISHER, licensed_run, license="CC-BY-4.0")
    index(registry, uri, cid)
    before = run_row(uri)
    fetched = len(accounts.fetched_blobs)
    for letter in "abc":
        assert index(registry, uri, "b" + letter * 60).json() == {"state": "refused"}
    after = run_row(uri)
    assert len(accounts.fetched_blobs) == fetched
    assert (after.cid, after.reason, after.retryable, after.indexed_at) == (
        before.cid,
        before.reason,
        before.retryable,
        before.indexed_at,
    )
    monkeypatch.setattr(bundles, "evidence_problems_bounded", lambda run_dir: ([], 0))
    age_refusal(uri, 6)
    assert index(registry, uri, OTHER_CID).json() == {"state": "accepted"}


def test_a_run_the_bundle_rules_refuse_stays_refused(registry, accounts, licensed_run, monkeypatch):
    uri, cid = state_after_refusal(registry, accounts, licensed_run, origin="hackathon")
    assert not run_row(uri).retryable
    monkeypatch.setattr(bundles, "evidence_problems_bounded", lambda run_dir: ([], 0))
    fetched = len(accounts.fetched_blobs)
    index(registry, uri, cid)
    assert (run_row(uri).state, len(accounts.fetched_blobs)) == ("refused", fetched)


def test_the_gate_does_not_hold_the_event_loop(registry, accounts, licensed_run, monkeypatch):
    seen = []

    def slow(run_dir):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            seen.append(False)
        else:
            seen.append(True)
        return [], 0

    monkeypatch.setattr(bundles, "evidence_problems_bounded", slow)
    uri, cid = accounts.publish_run(PUBLISHER, licensed_run, license="CC-BY-4.0")
    index(registry, uri, cid)
    assert seen == [False]


def test_a_file_that_does_not_match_its_cid_is_refused(registry, accounts, licensed_run):
    uri, cid = accounts.publish_run(PUBLISHER, licensed_run)
    events = atproto.blob_cid((licensed_run / "events.jsonl").read_bytes())
    accounts.accounts[PUBLISHER].blobs[events] = b"altered"
    index(registry, uri, cid)
    assert "does not match its CID" in run_row(uri).reason


def test_files_over_the_size_limit_are_refused_before_any_is_fetched(
    registry, accounts, licensed_run, monkeypatch
):
    monkeypatch.setattr(bundles.validate, "MAX_BYTES", 1000)
    uri, cid = accounts.publish_run(PUBLISHER, licensed_run)
    index(registry, uri, cid)
    assert "the limit is 1000" in run_row(uri).reason
    assert accounts.fetched_blobs == []


# Files sort as bundle.json, code/episodes.py, events.jsonl, so [1] is code.
@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (
            lambda v: v["files"][1].update(path="../evil.json"),
            "'../evil.json' is not a path a bundle may hold",
        ),
        (lambda v: v["files"][1]["blob"].update(mimeType="text/html"), "declared as text/html"),
        (lambda v: v["files"].append(v["files"][0]), "the record names a file twice"),
        (
            lambda v: v["files"].append({**v["files"][1], "path": "code/episodes.py/x.py"}),
            "'code/episodes.py' is named as a file and as a folder",
        ),
        (lambda v: v.pop("createdAt"), "not a valid run record"),
    ],
)
def test_an_unsafe_file_list_is_refused_before_any_file_is_fetched(
    registry, accounts, licensed_run, tmp_path, change, reason
):
    uri, _ = accounts.publish_run(PUBLISHER, licensed_run)
    cid = rewrite(accounts, uri, change)
    index(registry, uri, cid)
    assert reason in run_row(uri).reason
    assert accounts.fetched_blobs == []
    assert not (tmp_path / "mirror").exists()


def test_a_record_whose_key_is_not_its_bundle_cid_is_refused(registry, accounts, licensed_run):
    uri, _ = accounts.publish_run(PUBLISHER, licensed_run)
    value = accounts.accounts[PUBLISHER].records[(atproto.RUN, atproto.parse_uri(uri).rkey)]
    cid = accounts.put(PUBLISHER, atproto.RUN, "bafkreiother", value)
    other = f"at://{PUBLISHER}/{atproto.RUN}/bafkreiother"
    index(registry, other, cid)
    assert run_row(other).reason == "the record key is not the CID of bundle.json"


def test_an_unreachable_pds_is_a_refusal_a_later_request_retries(registry, accounts, licensed_run):
    uri, cid = accounts.publish_run(PUBLISHER, licensed_run)
    accounts.down.add("pds.test")
    assert index(registry, uri, cid).json() == {"state": "refused"}
    assert run_row(uri).retryable
    accounts.down.clear()
    age_refusal(uri, 6)
    assert index(registry, uri, cid).json() == {"state": "accepted"}


def test_an_unexpected_error_is_a_retryable_refusal_that_writes_no_mirror(
    registry, accounts, licensed_run, tmp_path, monkeypatch
):
    def broken(run_dir):
        raise RuntimeError("a bug")

    monkeypatch.setattr(bundles, "bundle_problems", broken)
    uri, cid = accounts.publish_run(PUBLISHER, licensed_run)
    assert index(registry, uri, cid).json() == {"state": "refused"}
    row = run_row(uri)
    assert row.retryable
    assert row.reason == (
        "the run could not be checked; publishing again after five minutes retries"
    )
    assert not (tmp_path / "mirror").exists()


def test_a_blocked_account_is_refused_before_anything_is_fetched(registry, accounts, licensed_run):
    uri, cid = accounts.publish_run(PUBLISHER, licensed_run)
    with Session(get_engine()) as s:
        s.add(NetBlockRow(did=PUBLISHER, reason="spam"))
        s.commit()
    response = index(registry, uri, cid)
    assert response.status_code == 403
    assert "spam" in response.json()["detail"]
    assert accounts.fetched_blobs == []


@pytest.mark.parametrize(("setting", "status"), [("RUNS_PER_DAY", 429), ("INGEST_MAX_QUEUED", 503)])
def test_the_daily_limit_and_the_queue_bound_answer_before_anything_is_fetched(
    registry, accounts, licensed_run, monkeypatch, setting, status
):
    monkeypatch.setenv(setting, "0")
    get_settings.cache_clear()
    uri, cid = accounts.publish_run(PUBLISHER, licensed_run)
    assert index(registry, uri, cid).status_code == status
    assert accounts.fetched_blobs == []


@pytest.mark.parametrize("uri", ["https://example.com/run"])
def test_the_registry_indexes_only_run_and_attestation_records(registry, uri):
    assert index(registry, uri, OTHER_CID).status_code == 422


def test_a_queued_again_row_shows_no_old_refusal(registry, accounts, licensed_run, monkeypatch):
    edit_bundle(licensed_run, origin="hackathon")
    uri, cid = accounts.publish_run(PUBLISHER, licensed_run, license="CC-BY-4.0")
    index(registry, uri, cid)
    assert run_row(uri).reason
    seen = []
    real = ingest.ingest

    async def looking(queued_uri):
        row = run_row(queued_uri)
        seen.append((row.state, row.reason, row.retryable))
        await real(queued_uri)

    monkeypatch.setattr(ingest, "ingest", looking)
    index(registry, uri, OTHER_CID)
    assert seen == [("queued", None, False)]


def test_records_that_do_not_exist_leave_the_accounts_limit_alone(registry, accounts, licensed_run):
    for n in range(25):
        missing = f"at://{PUBLISHER}/{atproto.RUN}/missing{n}"
        assert index(registry, missing, OTHER_CID).json() == {"state": "refused"}
        assert run_row(missing) is None
    uri, cid = accounts.publish_run(PUBLISHER, licensed_run)
    assert index(registry, uri, cid).json() == {"state": "accepted"}


def test_a_refusal_for_good_is_not_fetched_again_when_a_new_cid_is_posted(
    registry, accounts, licensed_run
):
    edit_bundle(licensed_run, origin="hackathon")
    uri, cid = accounts.publish_run(PUBLISHER, licensed_run, license="CC-BY-4.0")
    index(registry, uri, cid)
    reason, fetched = run_row(uri).reason, len(accounts.fetched_blobs)
    assert fetched > 0
    assert index(registry, uri, OTHER_CID).json() == {"state": "refused"}
    assert (run_row(uri).reason, run_row(uri).cid) == (reason, cid)
    assert len(accounts.fetched_blobs) == fetched


def test_a_queued_row_answers_queued_whatever_cid_is_posted(
    registry, accounts, licensed_run, monkeypatch
):
    uri, cid = accounts.publish_run(PUBLISHER, licensed_run)
    at = atproto.parse_uri(uri)

    class Deduplicated:
        async def enqueue_async(self, *args):
            raise dbos_error.DBOSQueueDeduplicatedError("workflow", "ingest", uri)

    monkeypatch.setenv("DBOS_ENABLED", "true")
    get_settings.cache_clear()
    monkeypatch.setattr(registry_module, "queue", Deduplicated())
    with Session(get_engine()) as s:
        s.add(NetRunRow(uri=uri, did=at.did, rkey=at.rkey, cid=cid, state="queued"))
        s.commit()
    assert index(registry, uri, OTHER_CID).json() == {"state": "queued"}
    assert run_row(uri).cid == cid
    assert accounts.fetched_blobs == []


def test_each_enqueue_gets_its_own_workflow_id_and_the_uri_as_its_deduplication_id(
    registry, accounts, licensed_run, monkeypatch
):
    uri, cid = accounts.publish_run(PUBLISHER, licensed_run)
    seen = []

    class Recording:
        async def enqueue_async(self, *args):
            options = get_workflow_start_options()
            seen.append((options.assigned_id.workflow_id, options.deduplication_id))

    monkeypatch.setenv("DBOS_ENABLED", "true")
    get_settings.cache_clear()
    monkeypatch.setattr(registry_module, "queue", Recording())
    assert index(registry, uri, cid).json() == {"state": "queued"}
    assert index(registry, uri, OTHER_CID).json() == {"state": "queued"}
    (first, dedup), (second, _) = seen
    assert first.startswith("ingest-") and first != second
    assert dedup == uri


def test_a_late_ingest_does_not_replace_an_accepted_run(registry, accounts, licensed_run):
    uri, cid = accounts.publish_run(PUBLISHER, licensed_run)
    index(registry, uri, cid)
    mirrored = ingest.mirror_dir(atproto.parse_uri(uri)) / "events.jsonl"
    accepted_events = mirrored.read_bytes()
    # Only the record pins events.jsonl, so a changed event still passes the gate.
    events = licensed_run / "events.jsonl"
    lines = events.read_text().splitlines()
    last = json.loads(lines[-1])
    last["message"] = "a different ending"
    events.write_text("\n".join([*lines[:-1], json.dumps(last)]) + "\n")
    assert bundles.check(licensed_run) == []
    later_uri, later_cid = accounts.publish_run(PUBLISHER, licensed_run)
    assert later_uri == uri
    assert later_cid != cid
    fetched = len(accounts.fetched_blobs)
    asyncio.run(ingest.ingest(uri))
    assert (run_row(uri).state, run_row(uri).cid, run_row(uri).reason) == ("accepted", cid, None)
    assert mirrored.read_bytes() == accepted_events
    assert len(accounts.fetched_blobs) == fetched


def test_a_failure_after_the_mirror_is_written_removes_it(
    registry, accounts, licensed_run, tmp_path, monkeypatch
):
    def broken(*args):
        raise RuntimeError("the database refused the row")

    monkeypatch.setattr(ingest, "_accept", broken)
    uri, cid = accounts.publish_run(PUBLISHER, licensed_run)
    assert index(registry, uri, cid).json() == {"state": "refused"}
    assert run_row(uri).retryable
    assert not ingest.mirror_dir(atproto.parse_uri(uri)).exists()


def test_a_slow_publisher_hits_the_ingest_deadline_and_may_try_again(
    registry, accounts, licensed_run, tmp_path, monkeypatch
):
    async def slow(*args):
        await asyncio.sleep(5)

    monkeypatch.setattr(ingest, "INGEST_DEADLINE", 0.05)
    monkeypatch.setattr(atproto, "get_blob", slow)
    uri, cid = accounts.publish_run(PUBLISHER, licensed_run)
    assert index(registry, uri, cid).json() == {"state": "refused"}
    assert run_row(uri).retryable
    assert run_row(uri).reason == (
        "fetching and checking the run took too long; publishing again after five minutes retries"
    )
    assert not (tmp_path / "mirror").exists()


def test_only_a_run_whose_trusted_node_has_not_attested_it_is_waited_for(
    registry, accounts, licensed_run
):
    uri, cid = accounts.publish_run(PUBLISHER, licensed_run)
    assert not ingest.awaiting_attestation(uri)
    index(registry, uri, cid)
    assert ingest.awaiting_attestation(uri)
    accounts.attest_run(NODE_DID, uri, cid)
    asyncio.run(ingest.check_attestation(uri))
    assert not ingest.awaiting_attestation(uri)


def test_a_run_of_an_unlisted_node_is_not_waited_for(registry, accounts, licensed_run):
    edit_bundle(licensed_run, node=STRANGER)
    uri, cid = accounts.publish_run(PUBLISHER, licensed_run)
    index(registry, uri, cid)
    assert not ingest.awaiting_attestation(uri)


def test_two_first_posts_for_one_uri_do_not_fail(registry, accounts, licensed_run, monkeypatch):
    uri, cid = accounts.publish_run(PUBLISHER, licensed_run)
    real, calls = registry_module._claim, []

    def racing(at, posted, *rest):
        calls.append(posted)
        if len(calls) == 1:
            raise IntegrityError("insert", {}, Exception("duplicate"))
        return real(at, posted, *rest)

    monkeypatch.setattr(registry_module, "_claim", racing)
    assert index(registry, uri, cid).status_code == 202
    assert len(calls) == 2
