import json
import shutil
from pathlib import Path

import pytest
from conftest import TEST_RUN

from app import gate
from app.net import atproto, bundles


@pytest.fixture
def run_dir(licensed_run) -> Path:
    return licensed_run


def record_for(run_dir: Path, **over) -> dict:
    bundle = json.loads((run_dir / "bundle.json").read_text())
    files = [
        {
            "path": p,
            "bytes": len(d),
            "blob": {
                "$type": "blob",
                "ref": {"$link": atproto.blob_cid(d)},
                "mimeType": bundles.mime_type(p),
                "size": len(d),
            },
        }
        for p, d in bundles.files(run_dir).items()
    ]
    record = {
        "$type": atproto.RUN,
        "schemaVersion": 1,
        "kind": bundle["kind"],
        "license": bundle["license"],
        "node": bundle["node"],
        "files": files,
        "createdAt": "2026-12-05T10:00:00Z",
    }
    return record | over


def test_a_finished_example_run_passes_the_gate(run_dir):
    assert bundles.check(run_dir) == []
    assert bundles.publishing_problems(json.loads((run_dir / "bundle.json").read_text())) == []


def rewrite_bundle(run_dir: Path, change) -> None:
    bundle = json.loads((run_dir / "bundle.json").read_text())
    change(bundle)
    (run_dir / "bundle.json").write_text(json.dumps(bundle))


def test_a_report_that_states_a_number_the_run_did_not_record_is_not_published(run_dir):
    rewrite_bundle(run_dir, lambda b: b.update(report_md=b["report_md"] + "\nThe share was 0.97."))
    (problem,) = bundles.check(run_dir)
    assert "0.97 matches nothing this run recorded" in problem


def test_a_verdict_that_is_not_the_computed_one_is_not_published(run_dir):
    rewrite_bundle(run_dir, lambda b: b["verdicts"][0].update(verdict="supported"))
    (problem,) = bundles.check(run_dir)
    assert "the verdict of H1 is not the one its pass rule gives" in problem


def test_an_attestation_names_the_gates_checks_too():
    assert bundles.CHECKS[-len(gate.verify.BUNDLE_CHECKS) :] == list(gate.verify.BUNDLE_CHECKS)
    # The attestation lexicon allows at most 32 names of at most 64 characters.
    assert len(bundles.CHECKS) <= 32 and all(len(name) <= 64 for name in bundles.CHECKS)


@pytest.mark.parametrize(
    ("over", "problem"),
    [
        ({"origin": "hackathon"}, "runs from the hackathon are never published"),
        ({"status": "failed"}, "the run did not finish"),
    ],
)
def test_the_gate_refuses_hackathon_and_unfinished_runs(run_dir, over, problem):
    # The report states a number nothing recorded: a gate that ran after the refusal would add it.
    unbacked = "\nThe share was 0.97."
    rewrite_bundle(run_dir, lambda b: b.update(over, report_md=b["report_md"] + unbacked))
    assert bundles.check(run_dir) == [problem]


def test_publishing_needs_a_licence_and_a_node():
    assert bundles.publishing_problems({"license": None, "node": None}) == [
        "the bundle has no licence",
        "the bundle names no node",
    ]


@pytest.mark.parametrize(
    ("path", "mime"),
    [
        ("bundle.json", "application/json"),
        ("events.jsonl", "text/plain"),
        ("media/E3-rollout.mp4", "video/mp4"),
        ("media/E1-curve.png", "image/png"),
        ("media/E1-scores.json", "application/json"),
        ("code/E1/config.json", "text/plain"),
        ("code/train.py", "text/plain"),
    ],
)
def test_a_file_has_one_content_type_given_by_its_path(path, mime):
    assert bundles.mime_type(path) == mime


@pytest.mark.parametrize(
    "path",
    [
        "index.html",
        "media/x.html",
        "media/x.svg",
        "../bundle.json",
        "code/../x",
        "code/.git/config",
        "/bundle.json",
        "media/sub/x.png",
        "media/E1-curve.PNG",
        "media/..",
        "media/.",
        "",
        "media\\x.png",
        "code\\x.py",
        "code/" + "a" * 236,
    ],
)
def test_a_path_a_bundle_cannot_hold_has_no_content_type(path):
    assert bundles.mime_type(path) is None


def test_a_record_that_repeats_the_bundle_agrees_with_it(run_dir):
    bundle = json.loads((run_dir / "bundle.json").read_text())
    assert bundles.agreement(record_for(run_dir), bundle) == []


@pytest.mark.parametrize(
    ("over", "field"),
    [
        ({"license": "CC0-1.0"}, "license"),
        ({"node": "did:plc:other"}, "node"),
        ({"kind": "explore"}, "kind"),
        (
            {"forkOf": {"uri": f"at://did:plc:x/{atproto.RUN}/bafkreix", "cid": "bafyreix"}},
            "forkOf",
        ),
        (
            {"reproduces": {"uri": f"at://did:plc:x/{atproto.RUN}/bafkreix", "cid": "bafyreix"}},
            "reproduces",
        ),
    ],
)
def test_a_record_that_disagrees_with_its_bundle_says_where(run_dir, over, field):
    bundle = json.loads((run_dir / "bundle.json").read_text())
    assert bundles.agreement(record_for(run_dir, **over), bundle) == [
        f"the record and bundle.json disagree on {field}"
    ]


def test_a_record_naming_exactly_the_nodes_files_has_no_file_problems(run_dir):
    assert bundles.file_problems(record_for(run_dir), bundles.files(run_dir)) == []


def test_a_record_naming_other_files_is_caught(run_dir):
    record = record_for(run_dir)
    record["files"] = [f for f in record["files"] if f["path"] != "events.jsonl"]
    record["files"][0]["blob"]["ref"]["$link"] = atproto.blob_cid(b"something else")
    record["files"].append(
        {
            "path": "code/extra.py",
            "bytes": 1,
            "blob": {
                "$type": "blob",
                "ref": {"$link": atproto.blob_cid(b"x")},
                "mimeType": "text/plain",
                "size": 1,
            },
        }
    )
    problems = bundles.file_problems(record, bundles.files(run_dir))
    assert "events.jsonl: the record does not name it" in problems
    assert "code/extra.py: the node holds no such file" in problems
    assert any("the uploaded file differs from the node's" in p for p in problems)


def test_a_record_naming_a_file_twice_is_caught(run_dir):
    record = record_for(run_dir)
    wrong = json.loads(json.dumps(record["files"][0]))
    wrong["blob"]["ref"]["$link"] = atproto.blob_cid(b"something else")
    record["files"].insert(0, wrong)
    problems = bundles.file_problems(record, bundles.files(run_dir))
    assert f"{wrong['path']}: the record names it twice" in problems


def test_a_record_with_the_wrong_type_or_size_for_a_file_is_caught(run_dir):
    record = record_for(run_dir)
    record["files"][0]["blob"]["mimeType"] = "text/html"
    record["files"][0]["bytes"] += 1
    path = record["files"][0]["path"]
    size = len(bundles.files(run_dir)[path])
    assert bundles.file_problems(record, bundles.files(run_dir)) == [
        f"{path}: uploaded as text/html, not {bundles.mime_type(path)}",
        f"{path}: the record says {size + 1} bytes, the file is {size}",
    ]


def test_files_skips_a_symlink(run_dir, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    (run_dir / "code" / "link.txt").symlink_to(outside)
    assert "code/link.txt" not in bundles.files(run_dir)


def test_a_stub_keeps_what_a_reproduction_needs_and_drops_the_rest(run_dir):
    bundle = json.loads((run_dir / "bundle.json").read_text())
    s = bundles.stub(bundle)
    assert set(s) == set(bundle)
    for kept in (
        "question",
        "plan",
        "experiments",
        "metrics",
        "verdicts",
        "harness_version",
        "models",
        "code",
        "license",
        "node",
    ):
        assert s[kept] == bundle[kept]
    assert [j["command"] for j in s["jobs"]] == [j["command"] for j in bundle["jobs"]]
    assert [j["inputs"] for j in s["jobs"]] == [j["inputs"] for j in bundle["jobs"]]
    assert all(j["log_tail"] == [] for j in s["jobs"])
    assert [(x["url"], x["sha256"]) for x in s["sources"]] == [
        (x["url"], x["sha256"]) for x in bundle["sources"]
    ]
    assert all(x["quote"] == "" and x["title"] == "" for x in s["sources"])
    for dropped in ("report_md", "next_directions", "board", "decisions", "samples", "media"):
        assert not s[dropped]


def test_a_stub_is_still_a_valid_bundle(run_dir, tmp_path):
    stub_dir = tmp_path / "stub" / TEST_RUN
    stub_dir.mkdir(parents=True)
    s = bundles.stub(json.loads((run_dir / "bundle.json").read_text()))
    (stub_dir / "bundle.json").write_text(json.dumps(s))
    (stub_dir / "events.jsonl").write_text("")
    shutil.copytree(run_dir / "code", stub_dir / "code")
    assert bundles.validate.check_bundle(stub_dir) == []


def test_a_summary_names_the_first_five_problems_and_counts_the_rest():
    assert bundles.summary(["a", "b"]) == "a; b"
    assert bundles.summary([str(i) for i in range(5)]) == "0; 1; 2; 3; 4"
    assert bundles.summary([str(i) for i in range(8)]) == "0; 1; 2; 3; 4; and 3 more"
    assert bundles.summary(["a"], more=7) == "a; and 7 more"
    assert bundles.summary([str(i) for i in range(8)], more=100) == "0; 1; 2; 3; 4; and 103 more"


@pytest.fixture
def fake_verify(tmp_path, monkeypatch):
    """Replaces the gate the child process runs with a package whose main is the given code."""

    def install(main: str) -> None:
        package = tmp_path / "fakegate" / "verify"
        package.mkdir(parents=True, exist_ok=True)
        (package / "__init__.py").write_text("")
        (package / "__main__.py").write_text(main)
        monkeypatch.setattr(gate, "VERIFY_DIR", package)

    return install


def test_the_bounded_gate_returns_the_problems_of_the_real_gate(run_dir):
    assert bundles.evidence_problems_bounded(run_dir) == ([], 0)
    rewrite_bundle(run_dir, lambda b: b.update(report_md=b["report_md"] + "\nThe share was 0.97."))
    (problem,), left_out = bundles.evidence_problems_bounded(run_dir)
    assert left_out == 0
    assert "0.97 matches nothing this run recorded" in problem


def test_a_gate_that_runs_out_of_time_is_stopped(run_dir, fake_verify, monkeypatch):
    fake_verify("import time\ntime.sleep(30)\n")
    monkeypatch.setattr(bundles, "GATE_SECONDS", 0.3)
    with pytest.raises(bundles.GateTimeoutError):
        bundles.evidence_problems_bounded(run_dir)


def test_a_gate_that_allocates_past_its_limit_is_an_error(run_dir, fake_verify, monkeypatch):
    fake_verify('x = bytearray(512 * 1024 * 1024)\nprint(\'{"problems": [], "left_out": 0}\')\n')
    monkeypatch.setattr(bundles, "GATE_MEMORY_BYTES", 256 * 1024 * 1024)
    with pytest.raises(bundles.GateError):
        bundles.evidence_problems_bounded(run_dir)


@pytest.mark.parametrize(
    "output",
    [
        "not json",
        "{}",
        "[]",
        "[1, 2]",
        '"x"',
        "",
        '{"problems": [1], "left_out": 0}',
        '{"problems": [], "left_out": "many"}',
        '{"problems": [], "left_out": -1}',
        '{"problems": []}',
    ],
)
def test_a_gate_that_prints_anything_but_problems_and_a_count_is_an_error(
    run_dir, fake_verify, output
):
    fake_verify(f"print({output!r})\n")
    with pytest.raises(bundles.GateError) as caught:
        bundles.evidence_problems_bounded(run_dir)
    assert type(caught.value) is bundles.GateError


def test_a_gate_that_fails_after_printing_no_problems_is_an_error(run_dir, fake_verify):
    fake_verify('print(\'{"problems": [], "left_out": 0}\')\nraise SystemExit(1)\n')
    with pytest.raises(bundles.GateError):
        bundles.evidence_problems_bounded(run_dir)


def test_a_limit_that_cannot_be_set_is_a_gate_error(run_dir, monkeypatch):
    def refuse():
        raise OSError("no limits here")

    monkeypatch.setattr(bundles, "_limit_memory", refuse)
    with pytest.raises(bundles.GateError):
        bundles.evidence_problems_bounded(run_dir)


def test_a_gate_that_exits_with_an_error_is_an_error(run_dir, fake_verify):
    fake_verify("raise SystemExit(3)\n")
    with pytest.raises(bundles.GateError):
        bundles.evidence_problems_bounded(run_dir)


def test_the_child_gets_no_secret_from_the_environment(run_dir, fake_verify, monkeypatch):
    monkeypatch.setenv("ATELIER_SECRET", "hunter2")
    fake_verify(
        "import json, os\n"
        "print(json.dumps({'problems': [k for k in os.environ if 'SECRET' in k], 'left_out': 0}))\n"
    )
    assert bundles.evidence_problems_bounded(run_dir) == ([], 0)


def test_the_bounded_gate_reports_how_many_problems_the_child_left_out(run_dir):
    numbers = " ".join(f"0.{i:07d}1" for i in range(150))
    rewrite_bundle(run_dir, lambda b: b.update(report_md=b["report_md"] + "\n\n" + numbers))
    problems, left_out = bundles.evidence_problems_bounded(run_dir)
    assert (len(problems), left_out) == (100, 50)
