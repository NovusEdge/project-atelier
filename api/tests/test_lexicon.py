import pytest

from app.net.lexicon import LexiconError, _check, validate_record

RUN = "dev.khimani.atelier.run"
CID = "bafyreidkjtvnkamj2t3fyt5j7jbvsufjmh5vc4ljsiyxyo75yfay27vhja"
BLOB = {
    "$type": "blob",
    "ref": {"$link": "bafkreienxwzmorrpz2v74nvhg62e2vu7iell37wsbjyfagiy3nvwwsvyay"},
    "mimeType": "text/plain",
    "size": 8,
}


def run_record(**over) -> dict:
    record = {
        "$type": RUN,
        "schemaVersion": 1,
        "kind": "test",
        "license": "CC-BY-4.0",
        "node": "did:plc:abc123",
        "files": [
            {"path": "bundle.json", "blob": BLOB, "bytes": 8},
            {"path": "events.jsonl", "blob": BLOB, "bytes": 8},
        ],
        "createdAt": "2026-12-05T10:00:00.000Z",
    }
    return record | over


def test_an_unknown_field_is_allowed():
    assert validate_record(RUN, run_record(extra="later fields are not an error")) == []


@pytest.mark.parametrize(
    ("over", "problem"),
    [
        ({"schemaVersion": 2}, "schemaVersion: expected 1"),
        ({"schemaVersion": True}, "schemaVersion: expected an integer"),
        ({"kind": "guess"}, "kind: expected one of ['explore', 'test']"),
        ({"node": "plc:abc"}, "node: not a valid did"),
        ({"createdAt": "yesterday"}, "createdAt: not a valid datetime"),
        ({"license": "x" * 65}, "license: longer than 64 bytes"),
        (
            {"files": [{"path": "bundle.json", "blob": BLOB, "bytes": 8}]},
            "files: fewer than 2 items",
        ),
        (
            {"forkOf": {"uri": "https://example.com/x", "cid": CID}},
            "forkOf/uri: not a valid at-uri",
        ),
    ],
)
def test_a_bad_field_is_named(over, problem):
    assert problem in validate_record(RUN, run_record(**over))


def test_a_missing_field_is_named():
    record = run_record()
    del record["license"]
    assert "license: required" in validate_record(RUN, record)


def test_the_type_must_be_the_collection():
    problems = validate_record(RUN, run_record(**{"$type": "app.bsky.feed.post"}))
    assert problems == [f"$type: expected {RUN}"]


def test_a_file_must_hold_a_blob_reference():
    record = run_record()
    record["files"][0]["blob"] = {"$link": BLOB["ref"]["$link"]}
    assert "files/0/blob: expected a blob" in validate_record(RUN, record)


def test_an_attestation_and_a_node_record_validate():
    attestation = {
        "$type": "dev.khimani.atelier.attestation",
        "schemaVersion": 1,
        "subject": {"uri": f"at://did:plc:abc123/{RUN}/bafkreix", "cid": CID},
        "checks": ["schema"],
        "harnessVersion": "atelier@example",
        "createdAt": "2026-12-05T10:00:00Z",
    }
    node = {
        "$type": "dev.khimani.atelier.node",
        "schemaVersion": 1,
        "name": "A node",
        "operator": "did:plc:abc123",
    }
    assert validate_record("dev.khimani.atelier.attestation", attestation) == []
    assert validate_record("dev.khimani.atelier.node", node) == []


def test_a_part_of_the_language_it_does_not_check_raises():
    with pytest.raises(LexiconError):
        _check({"type": "string", "maxGraphemes": 3}, "abc", RUN, "/x", [])
