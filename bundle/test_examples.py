import json
from datetime import UTC, datetime
from pathlib import Path

import examples
import pytest
from validate import check_bundle

FIXTURES = Path(__file__).parent.parent / "fixtures" / "runs"

IDS = [
    "2026-12-01-example-explore",
    "2026-12-01-example-web-only",
    "2026-12-01-example-test",
    "2026-12-01-example-failed",
]
# The run the bundle writer writes from api/tests/golden.py; the API's tests check its copy.
WRITER_RUN = "2026-12-02-example-written-by-the-bundle-writer-does-a-derivative-term-c0ff"


def written(tmp_path) -> dict[str, dict]:
    assert examples.write(tmp_path) == IDS
    return {run_id: json.loads((tmp_path / run_id / "bundle.json").read_text()) for run_id in IDS}


def files(root) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_every_example_is_a_valid_bundle_that_says_it_is_one(tmp_path):
    for run_id, bundle in written(tmp_path).items():
        assert check_bundle(tmp_path / run_id) == []
        assert bundle["origin"] == "example"
        assert bundle["question"].startswith("Example: ")


def test_the_explore_run_has_media_and_a_verdict_of_each_kind(tmp_path):
    run = written(tmp_path)["2026-12-01-example-explore"]
    assert {v["verdict"] for v in run["verdicts"]} == {"supported", "refuted", "inconclusive"}
    assert sorted(m["path"] for m in run["media"]) == ["media/E3-first-frame.png", "media/E3-rollout.mp4"]
    assert {"gpu", "cpu", "web"} <= {j["kind"] for j in run["jobs"]}
    assert run["jobs"][0]["kind"] == "web"
    render = next(j for j in run["jobs"] if j["kind"] == "cpu")
    assert {o["sha256"] for o in render["outputs"]} == {m["sha256"] for m in run["media"]}
    assert any(m["baseline"] is not None for m in run["metrics"])
    assert None not in run["usage"].values()
    for cited in ("[S1]", "[E1:val_loss_seed0]", "`atelier cite [S1]`"):
        assert cited in run["report_md"]


def test_the_web_only_run_ran_only_web_jobs_and_reports_its_sources_sizes(tmp_path):
    run = written(tmp_path)["2026-12-01-example-web-only"]
    assert run["experiments"] == [] and len(run["plan"]["experiments"]) == 2
    assert [j["kind"] for j in run["jobs"]] == ["web", "web", "web"]
    assert {j["experiment_id"] for j in run["jobs"]} == {"web"}
    lines = (tmp_path / run["id"] / "events.jsonl").read_text().splitlines()
    fetched = [json.loads(line)["message"] for line in lines if "atelier web fetch" in line]
    assert len(fetched) == len(run["sources"]) == 2
    for message, s in zip(fetched, run["sources"], strict=True):
        assert s["url"] in message and message.endswith(f": {s['chars']:,} characters")


def test_the_test_run_has_frozen_rules_and_computed_verdicts(tmp_path):
    run = written(tmp_path)["2026-12-01-example-test"]
    assert run["kind"] == "test" and len(run["plan"]["pass_rules"]) == 2
    assert len(run["plan"]["rules_sha256"]) == 64 and run["plan"]["approved_at"] is not None
    assert len(run["verdicts"]) == 2 and all(v["computed"] for v in run["verdicts"])
    under = next(m for m in run["metrics"] if m["id"] == "E1:success_rate_seed1")
    assert under["value"] == 0.99996 < run["plan"]["pass_rules"][0]["supported"]["mean_gain_min"]
    # Three jobs for each experiment, the most the harness lets one experiment run.
    assert [j["experiment_id"] for j in run["jobs"]] == ["E1"] * 3 + ["E2"] * 3
    assert run["plan"]["limits"]["jobs_per_experiment"] == 3
    listed = {c["path"]: c["sha256"] for c in run["code"]}
    read = {f"code/{i['path']}": i["sha256"] for job in run["jobs"] for i in job["inputs"]}
    assert read
    assert listed == read


def test_the_failed_run_has_a_failed_job_and_no_report(tmp_path):
    run = written(tmp_path)["2026-12-01-example-failed"]
    assert run["status"] == "failed" and run["failure"]["message"]
    assert [j["exit_code"] for j in run["jobs"]] == [1, 1]
    assert run["report_md"] == "" and run["verdicts"] == []
    assert [e["id"] for e in run["experiments"]] == ["E1"] and len(run["plan"]["experiments"]) == 2
    assert run["usage"]["tokens_in"] is None and run["usage"]["tokens_out"] is None
    assert run["models"]["agents"] == [] and run["tracks"][0]["agent"]["model"] is None


def test_a_source_counts_as_read_in_full_only_when_its_text_is_long_enough(tmp_path):
    sources = [s for run in written(tmp_path).values() for s in run["sources"]]
    for s in sources:
        assert s["read_depth"] == ("full" if s["chars"] > 15000 else "abstract")
    assert {s["read_depth"] for s in sources} == {"full", "abstract"}


def test_a_run_refuses_an_event_that_would_put_its_record_out_of_step():
    run = examples.Run("2026-12-01-example-guard", datetime(2026, 12, 1, tzinfo=UTC))
    with pytest.raises(AssertionError, match="compute"):
        run.say(0, "run", "metric", "loss 1.0", name="loss", value=1.0)
    run.say(5, "agent", "text", "later")
    with pytest.raises(AssertionError, match="before the event it follows"):
        run.say(4, "agent", "text", "earlier")


def test_writing_again_replaces_an_earlier_copy_and_gives_the_same_files(tmp_path):
    written(tmp_path)
    first = files(tmp_path)
    (tmp_path / IDS[0] / "media" / "stale.png").write_bytes(b"left over")
    (tmp_path / IDS[1] / "notes.txt").write_text("left over")
    written(tmp_path)
    assert files(tmp_path) == first


def test_the_committed_examples_are_what_the_script_writes(tmp_path):
    written(tmp_path)
    committed = {
        name: data for name, data in files(FIXTURES).items() if name.split("/")[0] in IDS
    }
    assert committed == files(tmp_path)
    entries = sorted(p.name for p in FIXTURES.iterdir() if p.name != "index.json")
    assert entries == sorted([*IDS, WRITER_RUN])
