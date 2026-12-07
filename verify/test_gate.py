import json

import verify
from verify import verdicts

from .conftest import bundle_dict, listed, sha


def problems(workspace):
    return verify.check(workspace.write())


def one(found, text):
    assert len(found) == 1 and text in found[0], found


def test_a_consistent_explore_run_passes(workspace):
    assert problems(workspace) == []


def test_a_consistent_test_run_passes(workspace):
    assert problems(workspace.as_test_run()) == []


def test_check_1_results_json_has_the_expected_shape(workspace):
    workspace.results["hypotheses"][0]["verdict"] = "probably"
    one(problems(workspace), "hypothesis H1 has verdict 'probably'")
    (workspace.root / "results.json").write_text("{not json")
    one(verify.check(workspace.root), "results.json is missing or not JSON")


def test_an_empty_report_is_a_problem(workspace):
    workspace.report = " \n"
    assert "report.md is missing or empty" in problems(workspace)


def test_check_2_a_cited_source_is_in_the_reading_list(workspace):
    workspace.report += "\nOthers agree [S9].\n"
    one(problems(workspace), "[S9] is not a source in the reading list")


def test_check_3_a_metric_traces_to_a_job_that_succeeded(workspace):
    workspace.jobs[0]["exit_code"] = 1
    # A job that failed set nothing, so the settings the report states lose their record too.
    assert "metric E1:exact_match_r16 names job J1, which failed or belongs to another experiment" in problems(workspace)
    workspace.jobs = []
    assert "metric E1:exact_match_r16 names no job that ran" in problems(workspace)


def test_check_3_the_file_a_metric_names_is_one_its_job_wrote_and_is_unchanged(workspace):
    workspace.write()
    (workspace.root / "exp/E1/out/score.json").write_text('{"r16": {"exact": 0.99}}')
    one(verify.check(workspace.root), "out/score.json changed after job J1 wrote it; record it again with atelier metric")
    workspace.events[0]["artifact"] = {"path": "out/other.json", "sha256": sha("x"), "key": "r16.exact"}
    one(problems(workspace), "names out/other.json, which job J1 did not write")


def test_check_3_the_value_and_the_baseline_are_in_the_file(workspace):
    workspace.events[0]["value"] = 0.9
    workspace.results["experiments"][0]["metrics"][0]["value"] = 0.9
    one(problems(workspace), "metric E1:exact_match_r16: its value 0.9 is not the 0.862 at r16.exact in out/score.json")
    workspace.events[0].update(value=0.862, baseline=0.3)
    workspace.results["experiments"][0]["metrics"][0].update(value=0.862, baseline=0.3)
    found = problems(workspace)
    assert "metric E1:exact_match_r16: its baseline 0.3 is not the 0.412 at base.exact in out/score.json" in found


def test_check_3_a_job_records_a_hash_for_every_input(workspace):
    workspace.jobs[0]["inputs"][0]["sha256"] = None
    assert "job J1 read config.yaml without recording a hash" in problems(workspace)


def test_check_3_results_json_states_the_recorded_values(workspace):
    workspace.results["experiments"][0]["metrics"][0]["value"] = 0.9
    one(problems(workspace), "metric E1:exact_match_r16 = 0.9 (baseline 0.412) in results.json does not match")


def test_check_4_a_metric_token_names_a_recorded_metric(workspace):
    workspace.report += "\nIt also reached [E1:lenient_match_r16].\n"
    one(problems(workspace), "[E1:lenient_match_r16] is not a recorded metric")


def test_check_5_a_number_matches_a_recorded_value(workspace):
    workspace.report += "\nThe adapter reached 0.93 on a second set.\n"
    one(problems(workspace), "report.md, paragraph 4: 0.93 matches nothing this run recorded")


def test_check_5_reads_numbers_written_as_words(workspace):
    # The manner of a report that once passed a check for digits: every decimal spelled out.
    workspace.report = (
        "# Report\n\nThe adapter lifted exact match by six tenths, to nine tenths, where the base model "
        "scored one half. That is a gain of seventy percent.\n"
    )
    found = problems(workspace)
    # "nine tenths" stands: the recorded 0.862 rounds to it.
    assert [p.split(":")[1].split(" matches")[0].strip() for p in found] == ["six tenths", "one half", "seventy percent"]


def test_check_5_a_setting_may_be_stated_as_its_command_or_config_has_it(workspace):
    workspace.report += "\nE1 trained rank 16 for 80 steps.\n"
    assert problems(workspace) == []
    # The config file changed after the job read it, so its numbers are no longer that job's settings.
    workspace.write()
    (workspace.root / "exp/E1/config.yaml").write_text("lora_r: 16\nmax_steps: 500\n")
    stated = [p.split(":")[1].split(" matches")[0].strip() for p in verify.check(workspace.root)]
    assert stated == ["80", "80"]  # in the report's first paragraph and in the one added above


def test_check_5_a_setting_belongs_to_the_experiment_the_paragraph_names(workspace):
    workspace.plan["experiments"].append({"id": "E2", "hypothesis_id": "H1", "title": "Rank 64", "measures": "exact_match"})
    workspace.files["exp/E2/config.yaml"] = "lora_r: 64\n"
    workspace.files["exp/E2/out/score.json"] = '{"r64": {"exact": 0.87}, "base": {"exact": 0.412}}'
    workspace.jobs.append(workspace.job("J2", "E2", "bash experiment.sh 64", ["config.yaml"], ["out/score.json"]))
    workspace.report += "\nE1 trained at rank 64.\n"
    one(problems(workspace), "64 matches nothing this run recorded")


def test_check_5_a_number_beside_a_source_is_in_what_was_read_of_it(workspace):
    workspace.report += "\nThe paper reports 0.97 on a harder task [S1].\n"
    one(problems(workspace), "0.97 matches nothing this run recorded")


def test_check_5_a_test_run_may_state_the_gain_its_verdict_was_computed_from(workspace):
    workspace.as_test_run()
    workspace.report += "\nThe mean gain was 0.11, over the 0.05 the rule asks for on 3 seeds.\n"
    assert problems(workspace) == []


def test_check_6_a_cited_source_was_read_past_its_abstract(workspace):
    del workspace.reads[("S1", 1)]
    workspace.report = "# Report\n\nExact match reached [E1:exact_match_r16], as [S1] expects.\n"
    one(problems(workspace), "[S1] is cited but was not read past its abstract: run atelier read S1 --section 1")
    workspace.report = "# Report\n\nExact match reached [E1:exact_match_r16], as [S2] expects.\n"
    one(problems(workspace), "[S2] has only its abstract on record, so it cannot be cited")


def test_check_6_a_read_whose_file_was_edited_does_not_count(workspace):
    workspace.write()
    (workspace.root / "read/S1/1.md").write_text("Method. Rank 16 reaches 0.99.")
    found = verify.check(workspace.root)
    assert any("[S1] is cited but was not read past its abstract" in p for p in found)


def test_check_7_a_quoted_passage_is_in_what_was_read(workspace):
    workspace.report = workspace.report.replace("low ranks suffice", "low ranks always suffice")
    one(problems(workspace), '"low ranks always suffice" is not in the sections of S1 this run read')


def test_check_7_a_quote_may_cross_two_sections_read_in_a_row(workspace):
    workspace.report += '\nIt opens "changes accuracy. Method. We train" [S1].\n'
    assert problems(workspace) == []


def test_check_7_a_quote_is_checked_wherever_its_citation_stands(workspace):
    for sentence in ('As [S1] puts it, "rank never matters at all".', 'They write "rank never matters at all", [S1].',
                     '"rank never matters at all" is not what [S1] writes.'):
        workspace.report = workspace.report.replace("# Report", f"# Report\n\n{sentence}", 1)
        one(problems(workspace), '"rank never matters at all" is not in the sections of S1 this run read')
        workspace.report = workspace.report.replace(f"\n\n{sentence}", "", 1)


def test_check_7_checks_the_sources_the_paragraph_cites_and_only_passages_of_three_words(workspace):
    workspace.sources[1]["sections"] = 2
    workspace.reads.update({("S2", 0): "Abstract.", ("S2", 1): "Body. We find tuning matters a lot in our runs."})
    workspace.report += '\nIt says "rank never" [S1], and as [S1, S2] note, "low ranks suffice" holds.\n'
    assert problems(workspace) == []
    workspace.report += '\nAs [S2] notes, "low ranks suffice" holds, and "tuning matters a lot" too.\n'
    one(problems(workspace), '"low ranks suffice" is not in the sections of S2 this run read')
    workspace.report = workspace.report.replace("[S2] notes", "notes")
    assert problems(workspace) == []  # no source cited, no quote checked


def test_check_8_an_explore_verdict_cites_the_metric_its_plan_names(workspace):
    workspace.results["hypotheses"][0]["evidence"] = "It rose a lot."
    one(problems(workspace), "hypothesis H1 is supported but its evidence cites no [E#:metric]")
    workspace.results["hypotheses"][0].update(verdict="inconclusive", evidence=" ")
    one(problems(workspace), "hypothesis H1 is inconclusive but gives no reason")
    workspace.results["hypotheses"] = []
    one(problems(workspace), "hypothesis H1 has no verdict")


def renamed(workspace, old, new, measures=None):
    """Call a metric something else everywhere the run mentions it."""
    for attr in ("events", "results"):
        setattr(workspace, attr, json.loads(json.dumps(getattr(workspace, attr)).replace(old, new)))
    workspace.report = workspace.report.replace(old, new)
    if measures:
        workspace.plan["experiments"][0]["measures"] = measures


def test_check_8_a_verdict_cites_a_metric_of_its_own_experiment(workspace):
    workspace.plan["hypotheses"].append({"id": "H2", "text": "A lower rank costs speed."})
    workspace.plan["experiments"].append({"id": "E2", "hypothesis_id": "H2", "title": "Rank 4", "measures": "exact_match"})
    workspace.results["hypotheses"].append({"id": "H2", "verdict": "refuted", "evidence": "Exact match stayed at [E1:exact_match_r16]."})
    one(problems(workspace), "hypothesis H2 must cite [E2:exact_match]")


def test_check_8_a_verdict_cites_the_metric_the_plan_names_for_its_experiment(workspace):
    workspace.events.append(workspace.metric("E1", "lenient_match_r16", 0.412, None, "J1", "out/score.json", "base.exact"))
    workspace.results["hypotheses"][0]["evidence"] = "It rose to [E1:lenient_match_r16]."
    one(problems(workspace), "hypothesis H1 must cite [E1:exact_match]")


def test_check_8_a_look_alike_of_the_planned_metric_is_refused(workspace):
    renamed(workspace, "exact_match_r16", "exact_matches")
    one(problems(workspace), "hypothesis H1 must cite [E1:exact_match]")


def test_check_8_a_per_rank_and_a_per_config_form_of_the_planned_metric_are_accepted(workspace):
    assert problems(workspace) == []  # exact_match_r16 for the planned exact_match
    renamed(workspace, "exact_match_r16", "seconds_balanced_angle_only", measures="seconds_balanced")
    assert problems(workspace) == []


def test_check_8_a_test_runs_rules_are_the_approved_ones(workspace):
    workspace.as_test_run()
    workspace.plan["pass_rules"][0]["supported"]["mean_gain_min"] = 0.02
    one(problems(workspace), "the pass rules are not the ones that were approved")


def test_check_8_a_test_run_needs_the_agents_word_on_every_hypothesis_but_not_its_agreement(workspace):
    workspace.as_test_run()
    workspace.results["hypotheses"][0]["verdict"] = "refuted"
    assert problems(workspace) == []
    workspace.results["hypotheses"] = []
    one(problems(workspace), "hypothesis H1 has no entry: its computed verdict is supported")


def test_check_8_two_entries_for_one_hypothesis_are_a_problem(workspace):
    workspace.results["hypotheses"].append(dict(workspace.results["hypotheses"][0]))
    one(problems(workspace), "hypothesis H1 has 2 entries")


def test_check_5_a_job_that_failed_lends_no_setting(workspace):
    workspace.jobs.append(workspace.job("J2", "E1", "echo 0.973", [], [], exit_code=1))
    workspace.report += "\nE1 got 0.973 somewhere.\n"
    one(problems(workspace), "0.973 matches nothing")
    workspace.jobs[1]["exit_code"] = 0
    assert problems(workspace) == []


def test_check_2_a_citation_of_several_sources_cites_each(workspace):
    workspace.report += "\nBoth agree [S1, S9] and [S1; S8].\n"
    found = problems(workspace)
    assert "[S9] is not a source in the reading list" in found and "[S8] is not a source in the reading list" in found


def bundle_problems(write_bundle, **over):
    bundle = bundle_dict()
    bundle.update(over)
    return verify.check(write_bundle(bundle))


def test_a_consistent_bundle_passes_the_checks_a_bundle_can_carry(write_bundle):
    assert bundle_problems(write_bundle) == []
    assert verify.BUNDLE_CHECKS == ("cited-sources", "metric-provenance", "metric-tokens", "stated-numbers", "verdict-rules")


def test_a_bundle_fails_on_a_number_no_record_backs(write_bundle):
    one(bundle_problems(write_bundle, report_md="Width 256 reached 0.38."), "the report: 0.38 matches nothing")


def test_check_10_a_board_post_states_a_result_as_a_token(write_bundle):
    post = {"id": "B1", "ts": "2026-12-04T10:00:00Z", "track_id": None, "kind": "finding", "text": "Width 256 reached 0.38.", "to": None}
    one(bundle_problems(write_bundle, board=[post]), "board post B1: 0.38 matches nothing")


def test_a_bundle_may_state_a_setting_from_its_code_folder(write_bundle):
    assert bundle_problems(write_bundle, report_md="E1 used a width of 256 for 3 epochs.") == []
    one(bundle_problems(write_bundle, report_md="E1 used a width of 512."), "512 matches nothing")


def test_a_bundle_cannot_check_a_number_beside_a_source_in_the_same_sentence(write_bundle):
    assert bundle_problems(write_bundle, report_md="The paper reports 0.97 [S1].") == []
    assert bundle_problems(write_bundle, report_md="It reached 0.97 as [S1, S1] says. All done") == []


def test_a_citation_elsewhere_in_the_paragraph_exempts_no_number_of_a_bundle(write_bundle):
    for report in ("Width reached 0.97. As [S1] expects.", "Width reached 0.97\nAs [S1] expects.", "Width reached 0.97! [S1]"):
        one(bundle_problems(write_bundle, report_md=report), "0.97 matches nothing")


def test_a_bundles_metric_names_a_job_with_a_hashed_output(write_bundle):
    bundle = bundle_dict()
    bundle["jobs"][0]["outputs"] = []
    one(verify.check(write_bundle(bundle)), "metric E1:val_loss: job J1 recorded no output file with a hash")


def test_a_test_bundles_verdicts_are_the_computed_ones(write_bundle):
    rule = {"hypothesis": "H1", "experiment": "E1", "metric": "val_loss", "compare_to": "width 128", "better": "lower",
            "seeds": 2, "supported": {"mean_gain_min": 0.1}, "refuted": {"mean_gain_max": 0.0}}
    bundle = bundle_dict()
    bundle["kind"] = "test"
    bundle["plan"].update(pass_rules=[rule], rules_sha256=verdicts.rules_hash([rule]))
    bundle["jobs"][0]["outputs"] = [listed("out/metrics.json", "{}")]
    bundle["metrics"] = [{"id": f"E1:val_loss_seed{i}", "experiment_id": "E1", "name": f"val_loss_seed{i}", "value": v,
                          "baseline": 0.53, "job_id": "J1"} for i, v in enumerate((0.412, 0.405))]
    computed = verdicts.compute(rule, {m["id"]: m for m in bundle["metrics"]})
    assert computed["verdict"] == "supported"
    bundle["report_md"] = "Both seeds fell: [E1:val_loss_seed0] and [E1:val_loss_seed1]."
    bundle["board"] = []
    good = {"hypothesis_id": "H1", "verdict": "supported", "computed": True, "evidence": computed["evidence"], "agent_note": None}
    bundle["verdicts"] = [good]
    run_dir = write_bundle(bundle)
    assert verify.check(run_dir) == []
    for wrong in ({"verdict": "refuted"}, {"computed": False}, {"evidence": "It fell."}):
        bundle["verdicts"] = [{**good, **wrong}]
        (run_dir / "bundle.json").write_text(json.dumps(bundle))
        one(verify.check(run_dir), "the verdict of H1 is not the one its pass rule gives, which is supported")


def test_an_explore_bundle_cannot_mark_a_verdict_computed(write_bundle):
    bundle = bundle_dict()
    bundle["verdicts"][0]["computed"] = True
    one(verify.check(write_bundle(bundle)), "hypothesis H1 is marked computed")


def test_two_verdicts_for_one_hypothesis_in_a_bundle_are_a_problem(write_bundle):
    bundle = bundle_dict()
    bundle["verdicts"].append(dict(bundle["verdicts"][0]))
    one(verify.check(write_bundle(bundle)), "hypothesis H1 has 2 entries")


def test_a_failed_run_owes_no_verdicts(write_bundle):
    assert bundle_problems(write_bundle, status="failed", verdicts=[], report_md="") == []


def test_a_folder_that_is_not_a_bundle_gives_a_problem_and_no_traceback(write_bundle, tmp_path):
    run_dir = write_bundle(bundle_dict())
    (run_dir / "bundle.json").write_text('{"schema_version": 1}')
    one(verify.check(run_dir), "bundle.json does not have the shape of a bundle")
    (run_dir / "bundle.json").write_text("[")
    one(verify.check(run_dir), "bundle.json is missing or not JSON")


def test_the_command_line_prints_each_problem_and_exits_1(write_bundle, capsys):
    from verify.__main__ import main

    good = write_bundle(bundle_dict())
    assert main([str(good)]) == 0
    (good / "bundle.json").write_text(json.dumps({**bundle_dict(), "report_md": "It reached 0.38."}))
    assert main([str(good)]) == 1
    assert "0.38 matches nothing" in capsys.readouterr().out
    assert main([]) == 2
