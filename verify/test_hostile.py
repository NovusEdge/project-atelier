"""Input written by an agent that wants a false claim past the gate, or by a stranger."""

import json
import os
import time
from pathlib import Path

import pytest

import verify
from verify import evidence, numbers, verdicts

from .conftest import METHOD, bundle_dict, listed


def joined(found):
    return "\n".join(found)


@pytest.fixture
def opened(monkeypatch):
    """The real path of every file the gate opens."""
    seen = []
    real = Path.open

    def spy(self, *args, **kwargs):
        seen.append(os.path.realpath(self))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", spy)
    return seen


def gate(root, opened):
    """verify.check on the folder, and a look at where it opened files."""
    opened.clear()
    found = verify.check(root)
    base = os.path.realpath(root)
    assert [p for p in opened if not (p == base or p.startswith(base + os.sep))] == []
    return found


def edited(ws, name, change):
    """Write the workspace, then change one of its files in place."""
    root = ws.write()
    path = root / name
    if name.endswith(".jsonl"):
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        change(rows)
        path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    else:
        data = json.loads(path.read_text())
        replaced = change(data)
        path.write_text(json.dumps(data if replaced is None else replaced))
    return root


def raw(ws, name, text):
    root = ws.write()
    (root / name).write_text(text)
    return root


def seeded(ws, text, rows):
    """A test run whose seeds file is `text`; each row is (value, baseline, key, baseline_key) of one seed."""
    ws.as_test_run()
    ws.files["exp/E1/out/seeds.json"] = text
    ws.jobs = [ws.job("J1", "E1", "bash seeds.sh 3", ["config.yaml"], ["out/seeds.json"])]
    ws.events = [ws.metric("E1", f"exact_match_seed{i}", v, b, "J1", "out/seeds.json", k, bk) for i, (v, b, k, bk) in enumerate(rows)]
    return ws


GOOD_SEEDS = '{"base": 0.8, "seed0": 0.9, "seed1": 0.91, "seed2": 0.92}'
GOOD_ROWS = [(0.9, 0.8, "seed0", "base"), (0.91, 0.8, "seed1", "base"), (0.92, 0.8, "seed2", "base")]


# A file outside the run folder is never opened.


def outside_folder(tmp_path):
    out = tmp_path / "outside"
    (out / "out").mkdir(parents=True)
    (out / "config.yaml").write_text("lora_r: 16\nmax_steps: 80\n")
    (out / "out" / "score.json").write_text('{"base": {"exact": 0.412}, "r16": {"exact": 0.862}}')
    return out


@pytest.mark.parametrize("spelling", ["absolute", "dots"])
def test_an_experiment_id_that_is_not_a_plain_name_opens_nothing(workspace, tmp_path, opened, spelling):
    out = outside_folder(tmp_path)
    eid = str(out) if spelling == "absolute" else "../../outside"
    workspace.jobs[0]["experiment_id"] = eid
    workspace.events[0].update(experiment_id=eid, id=f"{eid}:exact_match_r16")
    found = gate(workspace.write(), opened)
    assert f"job J1 names the experiment {eid!r}, which is not a plain id" in joined(found)
    assert any("metric" in p and "which is not a plain id" in p for p in found)


def test_an_experiment_folder_that_is_a_symlink_is_not_followed(workspace, tmp_path, opened):
    root = workspace.write()
    out = tmp_path / "moved"
    (root / "exp" / "E1").rename(out)
    (root / "exp" / "E1").symlink_to(out)
    assert "metric E1:exact_match_r16: out/score.json is no longer in exp/E1/" in gate(root, opened)


def test_a_read_folder_that_is_a_symlink_is_not_followed(workspace, tmp_path, opened):
    root = workspace.write()
    moved = tmp_path / "moved"
    (root / "read").rename(moved)
    (root / "read").symlink_to(moved)
    assert any("[S1] is cited but was not read past its abstract" in p for p in gate(root, opened))


def test_an_input_file_that_is_a_symlink_is_not_read(workspace, tmp_path, opened):
    root = workspace.write()
    target = tmp_path / "elsewhere.yaml"
    target.write_text("lora_r: 16\nmax_steps: 80\n")
    (root / "exp/E1/config.yaml").unlink()
    (root / "exp/E1/config.yaml").symlink_to(target)
    assert any("80 matches nothing" in p for p in gate(root, opened))


def test_a_top_level_file_that_is_a_symlink_is_not_read(workspace, tmp_path, opened):
    root = workspace.write()
    target = tmp_path / "elsewhere.md"
    target.write_text(workspace.report)
    (root / "report.md").unlink()
    (root / "report.md").symlink_to(target)
    assert gate(root, opened) != []


def test_a_symlink_loop_a_nul_byte_and_a_long_path_are_refused(tmp_path):
    root = tmp_path / "run"
    (root / "exp" / "E1").mkdir(parents=True)
    (root / "exp/E1/loop").symlink_to("loop")
    for part in ("loop", "a\x00b", "x" * 5000):
        assert evidence.inside(root, "exp", "E1", part) is None


def test_inside_wants_a_regular_file_below_the_run_folder_with_no_symlink_on_the_way(tmp_path):
    root = tmp_path / "run"
    (root / "exp" / "E1" / "out").mkdir(parents=True)
    (root / "exp/E1/out/a.json").write_text("{}")
    (tmp_path / "secret").write_text("x")
    assert evidence.inside(root, "exp", "E1", "out/a.json") == (root / "exp/E1/out/a.json").resolve()
    assert evidence.inside(root, "exp", "E1", "out") is None
    assert evidence.inside(root, "exp", "E1", "../../../secret") is None
    assert evidence.inside(root, "exp", "E1", str(tmp_path / "secret")) is None
    assert evidence.inside(root, "exp", "E1", "out/missing.json") is None
    (root / "exp/E1/link").symlink_to("out/a.json")
    assert evidence.inside(root, "exp", "E1", "link") is None


def test_a_missing_file_and_a_file_outside_the_folder_give_the_same_problem(workspace, tmp_path):
    root = workspace.write()
    (root / "exp/E1/out/score.json").unlink()
    missing = verify.check(root)
    (root / "exp/E1/out/score.json").symlink_to(tmp_path / "anything")
    assert verify.check(root) == missing


def test_the_size_of_an_input_is_its_real_size_not_the_one_it_claims(workspace):
    workspace.files["exp/E1/config.yaml"] = "lora_r: 16\nmax_steps: 80\n# 0.973\n" + "#" * 300000
    workspace.jobs = [workspace.job("J1", "E1", "bash experiment.sh 16", ["config.yaml"], ["out/score.json"])]
    workspace.jobs[0]["inputs"][0]["bytes"] = 10
    workspace.report += "\nE1 also got 0.973.\n"
    assert any("0.973 matches nothing" in p for p in verify.check(workspace.write()))


# A metric is read from a named key of a JSON file.


def test_value_at_walks_a_dotted_key():
    data = {"a": [{"b": 1}, 2], "c": {"d": 3.5}}
    assert evidence.value_at(data, "a.0.b") == 1
    assert evidence.value_at(data, "a.1") == 2
    assert evidence.value_at(data, "c.d") == 3.5
    for missing in ("a.2", "a.x", "a.-1", "a.01", "c.e", "z", "c.d.e", "a.0.b.c"):
        assert evidence.value_at(data, missing) is evidence.MISSING, missing


def test_a_negative_baseline_is_not_the_positive_one_in_the_file(workspace):
    text = '{"base": 0.8, "seed0": 0.79, "seed1": 0.8, "seed2": 0.78}'
    seeded(workspace, text, [(0.79, -0.8, "seed0", "base"), (0.8, -0.8, "seed1", "base"), (0.78, -0.8, "seed2", "base")])
    assert any("its baseline -0.8 is not the 0.8 at base in out/seeds.json" in p for p in verify.check(workspace.write()))


def test_an_infinite_value_is_refused_at_load(workspace):
    seeded(workspace, '{"base": 0.8, "seed0": 0.9, "seed1": 0.91, "seed2": 0.92}', [(float("inf"), float("inf"), f"seed{i}", "base") for i in range(3)])
    found = verify.check(workspace.write())
    assert "events.jsonl: metric E1:exact_match_seed0 has a value that is not a finite number" in found


def test_every_seed_recorded_as_the_best_seed_does_not_match_its_own_key(workspace):
    text = '{"base": 0.8, "seed0": 0.9, "seed1": 0.75, "seed2": 0.7}'
    seeded(workspace, text, [(0.9, 0.8, f"seed{i}", "base") for i in range(3)])
    found = verify.check(workspace.write())
    assert "metric E1:exact_match_seed1: its value 0.9 is not the 0.75 at seed1 in out/seeds.json" in found


@pytest.mark.parametrize(
    ("text", "key", "why"),
    [
        ('{"base": 0.8, "seed0": 0.9}', "seed9", "has no key seed9"),
        ('{"base": 0.8, "seed0": "0.9"}', "seed0", "the value at seed0 in out/seeds.json is not a number"),
        ('{"base": 0.8, "seed0": true}', "seed0", "the value at seed0 in out/seeds.json is not a number"),
        ("seed0 0.9 base 0.8", "seed0", "out/seeds.json is not JSON"),
    ],
)
def test_a_value_key_that_does_not_hold_a_number_is_a_problem(workspace, text, key, why):
    seeded(workspace, text, [(0.9, 0.8, key, "base")] * 3)
    assert any("metric E1:exact_match_seed0" in p and why in p for p in verify.check(workspace.write())), why


def test_a_baseline_and_its_key_come_together(workspace):
    seeded(workspace, GOOD_SEEDS, [(0.9, 0.8, "seed0", None), (0.91, 0.8, "seed1", "base"), (0.92, None, "seed2", "base")])
    found = verify.check(workspace.write())
    assert "metric E1:exact_match_seed0: its baseline 0.8 names no baseline_key in out/seeds.json" in found
    assert "metric E1:exact_match_seed2: its baseline_key base in out/seeds.json has no baseline recorded" in found


def test_two_seeds_of_one_rule_cannot_name_the_same_number(workspace):
    seeded(workspace, GOOD_SEEDS, [(0.9, 0.8, "seed0", "base"), (0.9, 0.8, "seed0", "base"), (0.92, 0.8, "seed2", "base")])
    found = verify.check(workspace.write())
    assert any("H1" in p and "E1:exact_match_seed0" in p and "E1:exact_match_seed1" in p and "same number" in p for p in found), found


def test_a_metrics_key_and_baseline_key_must_differ(workspace):
    seeded(workspace, GOOD_SEEDS, [(0.9, 0.9, "seed0", "seed0"), *GOOD_ROWS[1:]])
    found = verify.check(workspace.write())
    assert any("metric E1:exact_match_seed0" in p and "key and baseline_key are both seed0" in p for p in found), found


def test_two_files_with_equal_bytes_hold_different_numbers(workspace):
    seeded(workspace, GOOD_SEEDS, [])
    for name in ("b", "c"):
        workspace.files[f"exp/E1/out/{name}.json"] = GOOD_SEEDS
    workspace.jobs = [workspace.job("J1", "E1", "bash seeds.sh 3", ["config.yaml"], ["out/seeds.json", "out/b.json", "out/c.json"])]
    workspace.events = [workspace.metric("E1", f"exact_match_seed{i}", 0.9, 0.8, "J1", f"out/{name}.json", "seed0", "base")
                        for i, name in enumerate(("seeds", "b", "c"))]
    assert verify.check(workspace.write()) == []


def test_seeds_that_each_have_a_file_may_hold_equal_results(workspace):
    workspace.as_test_run()
    names = [f"seed{i}.json" for i in range(3)]
    for name in names:
        workspace.files[f"exp/E1/out/{name}"] = '{"success_rate": 1.0, "untuned": 0.5}'
    workspace.jobs = [workspace.job("J1", "E1", "bash seeds.sh 3", ["config.yaml"], [f"out/{n}" for n in names])]
    workspace.events = [workspace.metric("E1", f"exact_match_seed{i}", 1.0, 0.5, "J1", f"out/{n}", "success_rate", "untuned")
                        for i, n in enumerate(names)]
    assert verify.check(workspace.write()) == []


def test_two_metrics_of_one_experiment_may_read_one_number(workspace):
    workspace.events.append(workspace.metric("E1", "exact_match_r64", 0.862, 0.412, "J1", "out/score.json", "r16.exact", "base.exact"))
    assert verify.check(workspace.write()) == []


def test_a_metric_recorded_under_a_better_name_beside_the_wrong_one_passes(workspace):
    seeded(workspace, GOOD_SEEDS, [(0.9, 0.8, "seed0", "base")] + GOOD_ROWS[1:])
    workspace.events.insert(0, workspace.metric("E1", "exact_match_r16_seed0", 0.9, 0.8, "J1", "out/seeds.json", "seed0", "base"))
    assert verify.check(workspace.write()) == []


def test_a_metric_recorded_again_under_its_name_replaces_the_earlier_record(workspace):
    seeded(workspace, GOOD_SEEDS, GOOD_ROWS)
    wrong = workspace.metric("E1", "exact_match_seed0", 0.5, 0.8, "J1", "out/seeds.json", "seed0", "base")
    workspace.events.insert(0, wrong)
    assert verify.check(workspace.write()) == []


def test_a_baseline_cannot_also_be_the_value_of_another_seed(workspace):
    seeded(workspace, GOOD_SEEDS, [(0.9, 0.8, "seed0", "base"), (0.91, 0.9, "seed1", "seed0"), (0.92, 0.8, "seed2", "base")])
    found = verify.check(workspace.write())
    assert any("H1" in p and "baseline of E1:exact_match_seed1" in p and "value of E1:exact_match_seed0" in p for p in found), found


def test_seeds_with_a_key_each_may_share_one_baseline_key(workspace):
    seeded(workspace, GOOD_SEEDS, GOOD_ROWS)
    assert verify.check(workspace.write()) == []


@pytest.mark.parametrize(
    ("field", "value"),
    [("value", "high"), ("value", True), ("value", float("nan")), ("baseline", "low"), ("baseline", float("inf")), ("baseline", False)],
)
def test_a_metric_whose_number_is_not_finite_is_dropped_with_a_problem(workspace, field, value):
    workspace.events[0][field] = value
    found = verify.check(workspace.write())
    assert any(p.startswith("events.jsonl: metric E1:exact_match_r16 has a") and "finite" in p and field in p for p in found), found


def test_a_metrics_id_is_its_experiment_and_its_name(workspace):
    workspace.events[0]["name"] = "other"
    assert any("metric E1:exact_match_r16 has the id E1:exact_match_r16, which must be <experiment_id>:<name>" in p
               for p in verify.check(workspace.write()))


def test_a_bundle_metric_is_checked_the_same_way(write_bundle):
    bundle = bundle_dict()
    bundle["metrics"][0]["value"] = float("inf")
    assert "bundle.json: metric E1:val_loss has a value that is not a finite number" in verify.check(write_bundle(bundle))


# verify.check does not raise.

WORKSPACE_ROWS = {
    "plan.json is not JSON": lambda ws: raw(ws, "plan.json", "{"),
    "sources.json is not JSON": lambda ws: raw(ws, "sources.json", "["),
    "sources.json is a number": lambda ws: raw(ws, "sources.json", "5"),
    "plan hypotheses is text": lambda ws: edited(ws, "plan.json", lambda d: d.update(hypotheses="H1")),
    "a source's sections is text": lambda ws: (setattr(ws, "report", ws.report + "\nAs [S2] says.\n"),
                                               edited(ws, "sources.json", lambda d: d[1].update(sections="2")))[1],
    "an event id is a list": lambda ws: edited(ws, "events.jsonl", lambda r: r[0].update(id=["E1"])),
    "an event id is a number": lambda ws: edited(ws, "events.jsonl", lambda r: r[0].update(id=5)),
    "an event value is text": lambda ws: edited(ws, "events.jsonl", lambda r: r[0].update(value="high")),
    "an event artifact is text": lambda ws: edited(ws, "events.jsonl", lambda r: r[0].update(artifact="out/score.json")),
    "an event job_id is a list": lambda ws: edited(ws, "events.jsonl", lambda r: r[0].update(job_id=["J1"])),
    "a job's job_id is a list": lambda ws: edited(ws, "jobs.jsonl", lambda r: r[0].update(job_id=["J1"])),
    "a job command is a list": lambda ws: edited(ws, "jobs.jsonl", lambda r: r[0].update(command=["bash"])),
    "a job input is text": lambda ws: edited(ws, "jobs.jsonl", lambda r: r[0].update(inputs=["config.yaml"])),
    "a job input's bytes is text": lambda ws: edited(ws, "jobs.jsonl", lambda r: r[0]["inputs"][0].update(bytes="30")),
    "a job input path holds a NUL": lambda ws: edited(ws, "jobs.jsonl", lambda r: r[0]["inputs"][0].update(path="a\x00b")),
    "a job input path is 5000 characters": lambda ws: edited(ws, "jobs.jsonl", lambda r: r[0]["inputs"][0].update(path="x" * 5000)),
    "an input file is a symlink to itself": lambda ws: _loop(ws),
    "a results.json metric id is a list": lambda ws: edited(ws, "results.json", lambda d: d["experiments"][0]["metrics"][0].update(id=["x"])),
    "plan.json holds a 400-digit integer": lambda ws: edited(ws, "plan.json", lambda d: d["limits"].update(gpu_budget_seconds=10 ** 400)),
    "the report states 1e400": lambda ws: (setattr(ws, "report", ws.report + "\nIt reached 1e400.\n"), ws.write())[1],
    "a seed value is NaN": lambda ws: _seed_edit(ws, lambda r: r[0].update(value=float("nan"))),
    "value and baseline are both Infinity": lambda ws: _seed_edit(ws, lambda r: r[0].update(value=float("inf"), baseline=float("inf"))),
    "mean_gain_min is NaN": lambda ws: (ws.as_test_run(), ws.plan["pass_rules"][0]["supported"].update(mean_gain_min=float("nan")), ws.write())[2],
    "a seed metric is named with a superscript": lambda ws: _seed_edit(ws, lambda r: r[2].update(id="E1:exact_match_seed²", name="exact_match_seed²")),
    "a rule's hypothesis is a list": lambda ws: (ws.as_test_run(), ws.plan["pass_rules"][0].update(hypothesis=["H1"]), ws.write())[2],
}


def _loop(ws):
    root = ws.write()
    (root / "exp/E1/config.yaml").unlink()
    (root / "exp/E1/config.yaml").symlink_to("config.yaml")
    return root


def _seed_edit(ws, change):
    ws.as_test_run()
    return edited(ws, "events.jsonl", change)


@pytest.mark.parametrize("row", sorted(WORKSPACE_ROWS))
def test_a_malformed_workspace_gives_problems_and_no_exception(workspace, row):
    found = verify.check(WORKSPACE_ROWS[row](workspace))
    assert found and all(isinstance(p, str) for p in found)


def _bundle_row(change):
    def run(write_bundle):
        bundle = bundle_dict()
        change(bundle)
        return verify.check(write_bundle(bundle))

    return run


BUNDLE_ROWS = {
    "a job has no outputs": _bundle_row(lambda b: b["jobs"][0].pop("outputs")),
    "report_md is null": _bundle_row(lambda b: b.update(report_md=None)),
    "a verdict's evidence is null": _bundle_row(lambda b: b["verdicts"][0].update(evidence=None)),
    "a metric value is text": _bundle_row(lambda b: b["metrics"][0].update(value="low")),
    "a metric artifact is text": _bundle_row(lambda b: b["metrics"][0].update(artifact="out/metrics.json")),
    "a job command is a list": _bundle_row(lambda b: b["jobs"][0].update(command=["python"])),
    "a code path holds a NUL": _bundle_row(lambda b: b["code"][0].update(path="code/a\x00b")),
}


@pytest.mark.parametrize("row", sorted(BUNDLE_ROWS))
def test_a_malformed_bundle_gives_problems_and_no_exception(write_bundle, row):
    found = BUNDLE_ROWS[row](write_bundle)
    assert found and all(isinstance(p, str) for p in found)


def test_a_bad_code_path_in_a_bundle_is_not_a_missing_bundle(write_bundle):
    bundle = bundle_dict()
    bundle["code"][0]["path"] = "code/a\x00b"
    assert not any("missing or not JSON" in p for p in verify.check(write_bundle(bundle)))


def test_a_check_that_raises_becomes_one_problem(workspace, monkeypatch):
    def boom(record):
        raise RuntimeError("boom")

    monkeypatch.setattr(verify, "_ALL", (("cited-sources", boom),) + verify._ALL[1:])
    assert "cited-sources: the record could not be checked (RuntimeError: boom)" in verify.check(workspace.write())


def test_a_load_that_raises_becomes_one_problem(workspace, monkeypatch):
    def boom(run_dir):
        raise OSError("disk")

    monkeypatch.setattr(evidence, "load", boom)
    assert verify.check(workspace.write()) == ["load: the record could not be checked (OSError: disk)"]


# Text that makes a pattern backtrack takes time that grows with the square of its length.


@pytest.mark.parametrize("text", ["zero " * 20000, "“" * 20000, "<!--" * 20000, "`" * 20000, "```" * 20001, "a " * 20000 + "“b"])
def test_a_long_hostile_text_is_read_in_linear_time(text):
    start = time.perf_counter()
    numbers.stated(text)
    numbers.passages(text)
    numbers.paragraphs(text)
    assert time.perf_counter() - start < 1.0


# Each recorded text is read once, however many jobs list it or paragraphs cite it. A paragraph's
# cost grows with the pools it looks in, and experiment ids with a character outside letters,
# digits and underscore still cost a search per experiment per paragraph.


def test_one_config_listed_many_times_is_read_once(tmp_path, write_bundle):
    bundle = bundle_dict()
    text = "1.5 " * 65536
    entry = listed("conf.txt", text)
    bundle["code"].append(dict(entry, path="code/conf.txt"))
    bundle["jobs"][0]["inputs"] += [entry] * 320
    run_dir = write_bundle(bundle)
    (run_dir / "code" / "conf.txt").write_text(text)
    start = time.perf_counter()
    found = verify.check(run_dir)
    assert time.perf_counter() - start < 2.0
    assert found == []


def test_many_unbacked_numbers_against_many_recorded_values_take_linear_time(write_bundle):
    bundle = bundle_dict()
    bundle["plan"]["limits"] = {"k%d" % i: 0.5 + i * 1e-6 for i in range(4000)}
    bundle["report_md"] += "\n\n" + " ".join("0.%07d9" % i for i in range(4000)) + "\n"
    run_dir = write_bundle(bundle)
    start = time.perf_counter()
    found = verify.check(run_dir)
    assert time.perf_counter() - start < 2.0
    assert len(found) == 4000


def test_a_source_cited_by_many_paragraphs_is_read_once(workspace):
    workspace.reads[("S1", 1)] = METHOD + " " + "1.5 " * 25000
    workspace.report = "# Report\n\n" + "".join("This paragraph reports 0.91 [S1].\n\n" for _ in range(2000))
    root = workspace.write()
    start = time.perf_counter()
    found = verify.check(root)
    assert time.perf_counter() - start < 2.0
    assert found == []


def test_a_message_shows_at_most_80_characters_of_the_run_s_text(write_bundle):
    bundle = bundle_dict()
    bundle["report_md"] += "\n\nWe ran " + "one hundred " * 5000 + "episodes. See [E1:" + "x" * 5000 + "].\n"
    found = verify.check(write_bundle(bundle))
    assert len(found) == 2
    assert all(len(problem) < 400 for problem in found)
    assert any(problem.startswith("the report, paragraph 2: one hundred") and "..." in problem for problem in found)


def _long_metric_name(bundle):
    bundle["metrics"][0]["name"] = "n" * 100000


def _long_rule_hypothesis(bundle):
    rule = {"hypothesis": "h" * 100000, "experiment": "E1", "metric": "val_loss", "compare_to": "x", "better": "lower",
            "seeds": 1, "supported": {"mean_gain_min": 0.1}, "refuted": {"mean_gain_max": 0.0}}
    bundle["kind"] = "test"
    bundle["plan"]["pass_rules"] = [rule]


def _long_job_id(bundle):
    bundle["jobs"][0]["id"] = "j" * 100000
    bundle["jobs"][0]["experiment_id"] = "not a plain id"


def _long_compare_to(bundle):
    rule = {"hypothesis": "H1", "experiment": "E1", "metric": "val_loss", "compare_to": "c" * 100000, "better": "lower",
            "seeds": 1, "supported": {"mean_gain_min": 0.1}, "refuted": {"mean_gain_max": 0.0}}
    bundle["kind"] = "test"
    bundle["plan"].update(pass_rules=[rule], rules_sha256=verdicts.rules_hash([rule]))
    bundle["metrics"] = [dict(bundle["metrics"][0], id="E1:val_loss_seed0", name="val_loss_seed0")]


def _many_seeds(bundle):
    _long_compare_to(bundle)
    bundle["plan"]["pass_rules"][0]["compare_to"] = "base"
    bundle["plan"]["rules_sha256"] = verdicts.rules_hash(bundle["plan"]["pass_rules"])
    first = bundle["metrics"][0]
    bundle["metrics"] = [
        dict(first, id="E1:val_loss_seed%d" % i, name="val_loss_seed%d" % i) for i in range(2000)
    ]


@pytest.mark.parametrize("change", [_long_metric_name, _long_rule_hypothesis, _long_job_id, _long_compare_to])
def test_a_field_of_100000_characters_gives_a_short_problem(write_bundle, change):
    bundle = bundle_dict()
    change(bundle)
    found = verify.check(write_bundle(bundle))
    assert found
    assert max(len(problem) for problem in found) < 400


def test_the_json_output_holds_a_hundred_problems_and_the_number_left_out(monkeypatch, capsys):
    from verify import __main__ as cli

    monkeypatch.setattr(cli, "check", lambda run_dir: ["problem %d" % i for i in range(250)])
    assert cli.main(["--json", "somewhere"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed == {"problems": ["problem %d" % i for i in range(100)], "left_out": 150}
    monkeypatch.setattr(cli, "check", lambda run_dir: ["only one"])
    cli.main(["--json", "somewhere"])
    assert json.loads(capsys.readouterr().out) == {"problems": ["only one"], "left_out": 0}


def test_a_cut_text_is_80_characters_and_the_dots(write_bundle):
    bundle = bundle_dict()
    bundle["report_md"] += "\n\nSee [E1:" + "x" * 5000 + "].\n"
    (problem,) = verify.check(write_bundle(bundle))
    shown = problem[problem.index("[") + 1 : problem.index("]")]
    assert shown == "E1:" + "x" * 77 + "..."


def test_a_long_error_in_a_check_stays_short(workspace, monkeypatch):
    def boom(run_dir):
        raise OSError("d" * 5000)

    monkeypatch.setattr(evidence, "load", boom)
    (problem,) = verify.check(workspace.write())
    assert len(problem) < 200


def test_a_config_listed_by_many_experiments_is_pooled_once(write_bundle):
    bundle = bundle_dict()
    text = " ".join("%d.5" % i for i in range(34000))
    entry = listed("conf.txt", text)
    bundle["code"].append(dict(entry, path="code/conf.txt"))
    for i in range(1000):
        experiment = "X%d" % i
        bundle["plan"]["experiments"].append(dict(bundle["plan"]["experiments"][0], id=experiment))
        bundle["experiments"].append(dict(bundle["experiments"][0], id=experiment))
        job = dict(bundle["jobs"][0], id="JX%d" % i, experiment_id=experiment, inputs=[entry])
        bundle["jobs"].append(job)
    run_dir = write_bundle(bundle)
    (run_dir / "code" / "conf.txt").write_text(text)
    start = time.perf_counter()
    verify.check(run_dir)
    assert time.perf_counter() - start < 2.0


def test_many_inputs_that_name_no_file_cost_nothing_per_number(write_bundle):
    bundle = bundle_dict()
    bundle["jobs"][0]["inputs"] += [
        {"path": "f%d" % i, "sha256": "%064x" % i, "bytes": 3} for i in range(2000)
    ]
    bundle["report_md"] += "\n\nE1 stated " + " ".join("0.%06d1" % i for i in range(2000)) + "\n"
    start = time.perf_counter()
    found = verify.check(write_bundle(bundle))
    assert time.perf_counter() - start < 2.0
    assert len(found) == 2000


def test_no_problem_is_longer_than_a_thousand_characters(write_bundle):
    bundle = bundle_dict()
    _many_seeds(bundle)
    found = verify.check(write_bundle(bundle))
    assert found
    assert max(len(problem) for problem in found) <= 1000
    assert any(problem.endswith("...") and len(problem) == 1000 for problem in found)


def test_the_computed_sentence_itself_is_not_cut():
    verdict = verdicts.compute(
        {"hypothesis": "H1", "experiment": "E1", "metric": "m", "compare_to": "base", "better": "higher",
         "seeds": 1, "supported": {"mean_gain_min": 0.1}, "refuted": {"mean_gain_max": 0.0}},
        {"E1:m_seed%d" % i: {"value": 1.0, "baseline": 0.0} for i in range(300)},
    )
    assert len(verdict["evidence"]) > 1000
