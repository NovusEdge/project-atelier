import hashlib
import json

import pytest
import validate
from conftest import event
from validate import check_bundle


def test_an_unknown_version_is_named_and_nothing_else_is_reported(bundle_dict, write_run):
    bundle_dict["schema_version"] = 7
    del bundle_dict["question"]
    problems = check_bundle(write_run(bundle_dict))
    assert len(problems) == 1
    assert "schema_version 7" in problems[0]
    assert "[1]" in problems[0]


def test_the_id_must_match_the_folder(bundle_dict, write_run, tmp_path):
    run_dir = write_run(bundle_dict)
    moved = tmp_path / "2026-12-04-another-name-ab12"
    run_dir.rename(moved)
    assert any("does not match the folder name" in p for p in check_bundle(moved))


def test_a_missing_bundle_file_is_one_problem(tmp_path):
    empty = tmp_path / "2026-12-04-empty-ab12"
    empty.mkdir()
    assert check_bundle(empty) == ["2026-12-04-empty-ab12: bundle.json is missing"]


def test_events_must_count_up_from_one(bundle_dict, write_run):
    problems = check_bundle(write_run(bundle_dict, [event(1), event(3)]))
    assert any("line 2: seq is 3, expected 2" in p for p in problems)


def test_an_event_line_that_is_not_json_is_reported_with_its_line(bundle_dict, write_run):
    raw = json.dumps(event(1)) + "\n{not json\n"
    assert any("events.jsonl line 2: not JSON" in p for p in check_bundle(write_run(bundle_dict, raw_events=raw)))


def test_an_event_without_a_version_is_rejected(bundle_dict, write_run):
    bad = event(1)
    del bad["schema_version"]
    assert any("'schema_version' is a required property" in p for p in check_bundle(write_run(bundle_dict, [bad])))


def _with_media(bundle_dict, data: bytes, path: str = "media/E1-clip.mp4") -> dict:
    bundle_dict["media"] = [
        {
            "experiment_id": "E1",
            "name": "clip.mp4",
            "path": path,
            "sha256": hashlib.sha256(data).hexdigest(),
            "bytes": len(data),
            "job_id": None,
        }
    ]
    return bundle_dict


def test_listed_media_must_exist(bundle_dict, write_run):
    run_dir = write_run(_with_media(bundle_dict, b"video"))
    assert any("is listed but the file is missing" in p for p in check_bundle(run_dir))


def test_media_must_match_its_hash(bundle_dict, write_run):
    run_dir = write_run(_with_media(bundle_dict, b"video"))
    (run_dir / "media").mkdir()
    (run_dir / "media" / "E1-clip.mp4").write_bytes(b"other")
    assert any("does not match its sha256" in p for p in check_bundle(run_dir))


def test_a_media_path_cannot_leave_the_bundle(bundle_dict, write_run, tmp_path):
    (tmp_path / "outside.mp4").write_bytes(b"video")
    run_dir = write_run(_with_media(bundle_dict, b"video", path="media/../../outside.mp4"))
    problems = check_bundle(run_dir)
    assert any("outside the bundle" in p for p in problems)
    assert not any("does not match its sha256" in p for p in problems)


SECRET_KINDS = {
    "anthropic": "sk-ant-api03-ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789",
    "openai": "sk-ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789",
    "openai project": "sk-proj-ABCDEFGHIJ_KLMNOPQRSTUVWXYZ-0123456789",
    "hugging face": "hf_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789",
    "github ghp": "ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789",
    "aws": "AKIAABCDEFGHIJKLMNOP",
    "bearer": "Bearer abcdefghijklmnop0123456789",
    "private key": "-----BEGIN RSA PRIVATE KEY-----",
}


@pytest.mark.parametrize("secret", SECRET_KINDS.values(), ids=SECRET_KINDS.keys())
def test_every_kind_of_secret_is_caught(bundle_dict, write_run, secret):
    problems = check_bundle(write_run(bundle_dict, [event(1, message=f"token {secret} end")]))
    assert any("looks like it contains a secret" in p for p in problems)
    assert not any(secret[8:20] in p for p in problems)


def test_a_task_id_is_not_a_secret(bundle_dict, write_run):
    message = "task-0123456789abcdef0123456789 and risk-0123456789abcdef0123456789"
    assert check_bundle(write_run(bundle_dict, [event(1, message=message)])) == []


def test_a_secret_in_a_field_of_the_wrong_type_is_not_echoed(bundle_dict, write_run):
    secret = "sk-ant-api03-ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    bundle_dict["usage"]["gpu_seconds"] = secret
    problems = check_bundle(write_run(bundle_dict))
    assert problems
    assert not any("ABCDEF" in p or "sk-ant" in p for p in problems)


def test_a_symlinked_bundle_file_is_rejected_and_never_read(bundle_dict, write_run, tmp_path):
    run_dir = write_run(bundle_dict)
    outside = tmp_path / "outside.json"
    outside.write_text('{"leaked": "TOPSECRETCONTENT"')
    (run_dir / "bundle.json").unlink()
    (run_dir / "bundle.json").symlink_to(outside)
    problems = check_bundle(run_dir)
    assert any("symlink" in p and "bundle.json" in p for p in problems)
    assert not any("TOPSECRETCONTENT" in p for p in problems)


def test_a_symlinked_media_file_is_rejected(bundle_dict, write_run, tmp_path):
    run_dir = write_run(_with_media(bundle_dict, b"video"))
    (tmp_path / "outside.mp4").write_bytes(b"video")
    (run_dir / "media").mkdir()
    (run_dir / "media" / "E1-clip.mp4").symlink_to(tmp_path / "outside.mp4")
    assert any("symlink" in p and "media/E1-clip.mp4" in p for p in check_bundle(run_dir))


def test_nan_in_the_bundle_is_rejected(bundle_dict, write_run):
    bundle_dict["metrics"] = [
        {"id": "E1:loss", "experiment_id": "E1", "name": "loss", "value": float("nan"), "baseline": None, "job_id": None}
    ]
    problems = check_bundle(write_run(bundle_dict))
    assert any("bundle.json" in p and "strict JSON" in p for p in problems)


def test_infinity_in_an_event_is_rejected_with_its_line(bundle_dict, write_run):
    problems = check_bundle(write_run(bundle_dict, [event(1), event(2, value=float("inf"))]))
    assert any("events.jsonl line 2" in p and "strict JSON" in p for p in problems)


def test_a_file_that_is_not_listed_is_reported(bundle_dict, write_run):
    run_dir = write_run(bundle_dict)
    (run_dir / "adapter_model.safetensors").write_bytes(b"weights")
    assert any("adapter_model.safetensors" in p and "not listed" in p for p in check_bundle(run_dir))


def test_weights_cannot_be_listed_as_media(bundle_dict, write_run):
    run_dir = write_run(_with_media(bundle_dict, b"w", path="media/E1-adapter.safetensors"))
    assert any("bundle.json/media/0/path" in p for p in check_bundle(run_dir))


def test_a_media_path_of_dot_dot_is_rejected(bundle_dict, write_run):
    run_dir = write_run(_with_media(bundle_dict, b"w", path="media/.."))
    assert any("bundle.json/media/0/path" in p for p in check_bundle(run_dir))


def test_a_quote_over_2000_characters_is_rejected(bundle_dict, write_run):
    bundle_dict["sources"] = [
        {
            "id": "S1", "url": "https://example.test", "title": "t", "quote": "q" * 2001,
            "quote_verified": True, "chars": 10, "sha256": "a" * 64, "read_depth": "full",
        }
    ]
    assert any("bundle.json/sources/0/quote" in p for p in check_bundle(write_run(bundle_dict)))


def test_a_bundle_over_the_size_limit_is_rejected(bundle_dict, write_run, monkeypatch):
    monkeypatch.setattr(validate, "MAX_BYTES", 100)
    assert any("the limit is 100" in p for p in check_bundle(write_run(bundle_dict)))


def test_the_command_exits_one_and_prints_problems(bundle_dict, write_run, capsys):
    bundle_dict["schema_version"] = 7
    run_dir = write_run(bundle_dict)
    assert validate.main([str(run_dir)]) == 1
    assert "schema_version 7" in capsys.readouterr().out


def test_the_command_exits_zero_for_a_valid_bundle(bundle_dict, write_run):
    assert validate.main([str(write_run(bundle_dict))]) == 0


def _in_wrong_type_field(bundle_dict, write_run, text):
    bundle_dict["usage"]["gpu_seconds"] = text
    return check_bundle(write_run(bundle_dict))


def test_a_private_key_block_is_redacted_whole(bundle_dict, write_run):
    key = "-----BEGIN RSA PRIVATE KEY-----\nMADEUPBODYLINEONE\nMADEUPBODYLINETWO\n-----END RSA PRIVATE KEY-----"
    problems = _in_wrong_type_field(bundle_dict, write_run, key)
    assert problems
    assert not any("MADEUPBODY" in p or "END RSA" in p or "BEGIN RSA" in p for p in problems)


def test_a_private_key_block_with_no_end_line_is_redacted_to_the_end(bundle_dict, write_run):
    key = "-----BEGIN PRIVATE KEY-----\nMADEUPBODYLINEONE\nMADEUPBODYLINETWO"
    problems = _in_wrong_type_field(bundle_dict, write_run, key)
    assert problems
    assert not any("MADEUPBODY" in p for p in problems)


def test_a_bearer_token_with_base64_characters_is_redacted_whole(bundle_dict, write_run):
    problems = _in_wrong_type_field(bundle_dict, write_run, "Bearer abcd+efgh/ijkl=mnop+qrst/uv==")
    assert problems
    assert not any(f in p for p in problems for f in ("efgh", "ijkl", "mnop", "uv=="))


@pytest.mark.parametrize(
    "secret",
    ["sk-svcacct-ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789", "github_pat_ABCDEFGHIJKLMNOPQRSTUV_0123456789abcdef"],
    ids=["openai service account", "github fine-grained"],
)
def test_more_key_kinds_are_caught(bundle_dict, write_run, secret):
    problems = check_bundle(write_run(bundle_dict, [event(1, message=f"token {secret} end")]))
    assert any("events.jsonl line 1: looks like it contains a secret" in p for p in problems)


NEWLINE_KEYS = ["hf_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"]


@pytest.mark.parametrize("key", NEWLINE_KEYS)
def test_a_key_after_a_newline_in_an_event_message_is_found(bundle_dict, write_run, key):
    problems = check_bundle(write_run(bundle_dict, [event(1), event(2, message=f"export it\n{key}")]))
    assert any("events.jsonl line 2: looks like it contains a secret" in p for p in problems)


@pytest.mark.parametrize("key", NEWLINE_KEYS)
def test_a_key_after_a_newline_in_report_md_is_found(bundle_dict, write_run, key):
    bundle_dict["report_md"] = f"# Report\n{key}"
    assert any("bundle.json: looks like it contains a secret" in p for p in check_bundle(write_run(bundle_dict)))


@pytest.mark.parametrize("key", NEWLINE_KEYS)
def test_a_key_after_a_newline_in_a_wrong_type_field_is_not_echoed(bundle_dict, write_run, key):
    problems = _in_wrong_type_field(bundle_dict, write_run, f"first line\n{key}")
    assert problems
    assert not any("ABCDEFGH" in p for p in problems)


@pytest.mark.parametrize(
    "text",
    [
        "key%3Dsk-ant-api03-ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789",
        "line\\nhf_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789",
    ],
    ids=["percent-encoded", "literal backslash n"],
)
def test_a_key_after_an_escape_or_percent_encoding_is_found(bundle_dict, write_run, text):
    problems = check_bundle(write_run(bundle_dict, [event(1, message=text)]))
    assert any("events.jsonl line 1: looks like it contains a secret" in p for p in problems)
    assert not any("ABCDEFGH" in p for p in problems)


def test_a_word_ending_in_n_before_a_task_id_is_still_not_a_secret(bundle_dict, write_run):
    assert check_bundle(write_run(bundle_dict, [event(1, message="spawn-0123456789abcdef0123456789 task-0123456789abcdef0123456789")])) == []


def test_a_key_in_a_text_media_file_is_rejected_without_being_printed(bundle_dict, write_run):
    key = b"export K=sk-ant-api03-ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789\n"
    run_dir = write_run(_with_media(bundle_dict, key, path="media/E1-log.txt"))
    (run_dir / "media").mkdir()
    (run_dir / "media" / "E1-log.txt").write_bytes(key)
    problems = check_bundle(run_dir)
    assert any("media/E1-log.txt" in p and "looks like it contains a secret" in p for p in problems)
    assert not any("ABCDEFGH" in p or "sk-ant" in p for p in problems)


def test_a_text_media_file_without_a_key_passes(bundle_dict, write_run):
    data = b"step 1 ok\nstep 2 ok\n"
    run_dir = write_run(_with_media(bundle_dict, data, path="media/E1-log.txt"))
    (run_dir / "media").mkdir()
    (run_dir / "media" / "E1-log.txt").write_bytes(data)
    assert check_bundle(run_dir) == []


def test_a_key_in_a_file_that_is_not_json_is_still_reported(bundle_dict, write_run):
    raw = '{not json hf_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789\n'
    problems = check_bundle(write_run(bundle_dict, raw_events=raw))
    assert any("events.jsonl line 1: looks like it contains a secret" in p for p in problems)
    assert not any("ABCDEFGH" in p for p in problems)


def test_a_run_folder_that_is_a_symlink_is_rejected(bundle_dict, write_run, tmp_path):
    run_dir = write_run(bundle_dict)
    links = tmp_path / "links"
    links.mkdir()
    link = links / run_dir.name
    link.symlink_to(run_dir)
    problems = check_bundle(link)
    assert problems and all("symlink" in p for p in problems)


REF = {
    "uri": "at://did:plc:abc123/dev.khimani.atelier.run/bafkreienxwzmorrpz2v74nvhg62e2vu7iell37wsbjyfagiy3nvwwsvyay",
    "cid": "bafyreidkjtvnkamj2t3fyt5j7jbvsufjmh5vc4ljsiyxyo75yfay27vhja",
}


def code_entry(path: str, data: bytes) -> dict:
    return {"path": path, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}


def with_code(write_run, bundle_dict, files: dict[str, bytes], listed: list[dict] | None = None):
    listed = [code_entry(p, d) for p, d in files.items()] if listed is None else listed
    run_dir = write_run(dict(bundle_dict, code=listed))
    for path, data in files.items():
        (run_dir / path).parent.mkdir(parents=True, exist_ok=True)
        (run_dir / path).write_bytes(data)
    return run_dir


def test_a_code_file_must_match_its_hash_and_size(write_run, bundle_dict):
    listed = [{"path": "code/train.py", "sha256": "0" * 64, "bytes": 3}]
    problems = check_bundle(with_code(write_run, bundle_dict, {"code/train.py": b"print(1)\n"}, listed))
    assert "code: 'code/train.py' does not match its sha256" in problems
    assert "code: 'code/train.py' is 9 bytes, not the 3 listed" in problems


def test_a_code_file_must_be_utf8_text(write_run, bundle_dict):
    problems = check_bundle(with_code(write_run, bundle_dict, {"code/blob.py": b"\xff\xfe\x00"}))
    assert "code: 'code/blob.py' is not UTF-8 text" in problems


def test_a_listed_code_file_that_is_missing_is_a_problem(write_run, bundle_dict):
    run_dir = write_run(dict(bundle_dict, code=[code_entry("code/train.py", b"x")]))
    assert "code: 'code/train.py' is listed but the file is missing" in check_bundle(run_dir)


def test_code_holds_at_most_five_megabytes(write_run, bundle_dict):
    files = {f"code/part{n}.txt": b"a" * 1_000_000 for n in range(6)}
    assert "code/ holds 6000000 bytes; the limit is 5242880" in check_bundle(with_code(write_run, bundle_dict, files))


def test_one_code_file_holds_at_most_one_megabyte(write_run, bundle_dict):
    problems = check_bundle(with_code(write_run, bundle_dict, {"code/big.txt": b"a" * (1024 * 1024 + 1)}))
    assert any(p.startswith("bundle.json/code/0/bytes") for p in problems)


@pytest.mark.parametrize("path", ["code/../bundle.json", "code/.git/config", "code//x.py", "code/", "src/train.py", "/code/x.py"])
def test_a_code_path_must_be_a_plain_path_under_code(write_run, bundle_dict, path):
    run_dir = write_run(dict(bundle_dict, code=[code_entry(path, b"x")]))
    assert any(p.startswith("bundle.json/code/0/path") for p in check_bundle(run_dir))


def test_a_secret_in_code_is_found_and_not_repeated(write_run, bundle_dict):
    key = "sk-ant-" + "a" * 30
    problems = check_bundle(with_code(write_run, bundle_dict, {"code/train.py": f"KEY = '{key}'\n".encode()}))
    assert "code: 'code/train.py' looks like it contains a secret" in problems
    assert not any(key in p for p in problems)


def test_the_network_fields_take_a_licence_a_did_and_strong_references(write_run, bundle_dict):
    bundle = dict(bundle_dict, license="CC-BY-4.0", node="did:plc:abc123", fork_of=REF)
    assert check_bundle(write_run(bundle)) == []


def test_a_reproduction_records_its_kind_outcome_and_metrics(write_run, bundle_dict):
    reproduction = {
        "kind": "rerun",
        "outcome": "partial",
        "metrics": [{"metric": "E1:loss", "original": 0.5, "reproduced": 0.61, "tolerance": 0.05, "within": False}],
    }
    assert check_bundle(write_run(dict(bundle_dict, reproduces=REF, reproduction=reproduction))) == []


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("node", "plc:abc"),
    ],
)
def test_a_malformed_network_field_is_a_problem(write_run, bundle_dict, field, value):
    problems = check_bundle(write_run(dict(bundle_dict, **{field: value})))
    assert any(p.startswith(f"bundle.json/{field}") for p in problems)


IMPOSSIBLE_TIMES = [
    "2026-02-30T10:00:00Z",
    "2026-12-04T25:00:00Z",
    "2026-12-04T10:00:00+99:99",
    "2026-12-04T10:00:60Z",
]


@pytest.mark.parametrize("time", IMPOSSIBLE_TIMES)
@pytest.mark.parametrize("field", ["created_at"])
def test_a_time_that_matches_the_pattern_but_is_not_a_time_is_a_problem(write_run, bundle_dict, field, time):
    problems = check_bundle(write_run(dict(bundle_dict, **{field: time})))
    assert any(p.startswith(f"bundle.json/{field}") and "not a time" in p for p in problems)


@pytest.mark.parametrize("time", IMPOSSIBLE_TIMES[:1])
def test_an_event_time_that_is_not_a_time_is_a_problem(write_run, bundle_dict, time):
    problems = check_bundle(write_run(bundle_dict, events=[event(1, ts=time)]))
    assert any(p.startswith("events.jsonl line 1/ts") and "not a time" in p for p in problems)


def test_a_time_nested_in_the_bundle_is_checked(write_run, bundle_dict):
    bundle_dict["plan"]["approved_at"] = "2026-02-30T10:00:00Z"
    assert any("approved_at" in p and "not a time" in p for p in check_bundle(write_run(bundle_dict)))
