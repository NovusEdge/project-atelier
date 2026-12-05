import json

import index
from index import build_index


def put(tmp_path, bundle_dict, run_name, created_at, verdicts):
    b = dict(bundle_dict, id=run_name, created_at=created_at)
    b["verdicts"] = [
        {"hypothesis_id": f"H{n}", "verdict": v, "computed": False, "evidence": "", "agent_note": None}
        for n, v in enumerate(verdicts, 1)
    ]
    (tmp_path / run_name).mkdir()
    (tmp_path / run_name / "bundle.json").write_text(json.dumps(b))


def test_runs_are_listed_newest_first_with_verdict_counts(tmp_path, bundle_dict):
    put(tmp_path, bundle_dict, "2026-12-03-older-ab12", "2026-12-03T10:00:00Z", ["supported", "inconclusive"])
    put(tmp_path, bundle_dict, "2026-12-04-newer-cd34", "2026-12-04T10:00:00Z", ["refuted"])
    out = build_index(tmp_path)
    assert out["schema_version"] == 1
    assert [r["id"] for r in out["runs"]] == ["2026-12-04-newer-cd34", "2026-12-03-older-ab12"]
    assert out["runs"][1]["verdicts"] == {"supported": 1, "refuted": 0, "inconclusive": 1}
    assert out["runs"][0] == {
        "id": "2026-12-04-newer-cd34",
        "question": "Does rank matter?",
        "kind": "explore",
        "origin": "atelier",
        "status": "done",
        "created_at": "2026-12-04T10:00:00Z",
        "verdicts": {"supported": 0, "refuted": 1, "inconclusive": 0},
        "experiments": 1,
        "has_video": False,
    }


def test_an_empty_folder_gives_an_empty_list(tmp_path):
    assert build_index(tmp_path) == {"schema_version": 1, "runs": []}


def test_the_command_writes_index_json_and_ignores_its_own_output(tmp_path, bundle_dict):
    put(tmp_path, bundle_dict, "2026-12-04-newer-cd34", "2026-12-04T10:00:00Z", [])
    assert index.main([str(tmp_path)]) == 0
    assert index.main([str(tmp_path)]) == 0
    written = json.loads((tmp_path / "index.json").read_text())
    assert [r["id"] for r in written["runs"]] == ["2026-12-04-newer-cd34"]


def media(path):
    return {"experiment_id": "E1", "name": path, "path": path, "sha256": "0" * 64, "bytes": 1, "job_id": None}


def test_has_video_is_true_only_for_a_video_file(tmp_path, bundle_dict):
    put(tmp_path, dict(bundle_dict, media=[media("media/E1-curve.png"), media("media/E1-log.csv")]),
        "2026-12-04-picture-ab12", "2026-12-04T10:00:00Z", [])
    put(tmp_path, dict(bundle_dict, media=[media("media/E1-curve.png"), media("media/E1-rollout.MP4")]),
        "2026-12-04-video-cd34", "2026-12-04T11:00:00Z", [])
    put(tmp_path, dict(bundle_dict, media=[media("media/E1-rollout.webm")]),
        "2026-12-04-webm-ef56", "2026-12-04T12:00:00Z", [])
    by_id = {r["id"]: r["has_video"] for r in build_index(tmp_path)["runs"]}
    assert by_id == {"2026-12-04-picture-ab12": False, "2026-12-04-video-cd34": True, "2026-12-04-webm-ef56": True}


def test_runs_are_ordered_by_the_moment_not_by_the_text_of_the_time(tmp_path, bundle_dict):
    # As text the first of these sorts last, yet 10:00 at +02:00 is 08:00 UTC, the earliest moment.
    put(tmp_path, bundle_dict, "2026-12-04-offset-ab12", "2026-12-04T10:00:00+02:00", [])
    put(tmp_path, bundle_dict, "2026-12-04-whole-cd34", "2026-12-04T09:00:00Z", [])
    put(tmp_path, bundle_dict, "2026-12-04-fraction-ef56", "2026-12-04T09:00:00.5Z", [])
    assert [r["id"] for r in build_index(tmp_path)["runs"]] == [
        "2026-12-04-fraction-ef56",
        "2026-12-04-whole-cd34",
        "2026-12-04-offset-ab12",
    ]
