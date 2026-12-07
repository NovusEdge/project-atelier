from datetime import UTC, datetime

import pytest
from conftest import add_run
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session
from test_tracks import TWO_TRACKS

from app.db import get_engine
from app.main import app
from app.models import BoardRow, DecisionRow, EventRow, RequestRow, TrackRow, VmRow
from app.runlog import findings_from

RESULTS = {
    "experiments": [
        {
            "id": "E1",
            "status": "done",
            "gpu_seconds": 209.4,
            "metrics": [
                {
                    "id": "E1:exact_match",
                    "name": "exact_match",
                    "value": 0.862,
                    "baseline": 0.412,
                    "job_id": "J2",
                }
            ],
        }
    ],
    "hypotheses": [
        {"id": "H1", "verdict": "supported", "evidence": "Rose to 0.862 [E1:exact_match]."}
    ],
    "next_directions": ["Try three seeds."],
}
JOB = {
    "job_id": "J2",
    "experiment_id": "E1",
    "kind": "gpu",
    "command": "bash run.sh",
    "inputs": [{"path": "E1/config.yaml", "sha256": "ab", "bytes": 10}],
    "started_at": "2026-12-03T15:00:00+00:00",
    "ended_at": "2026-12-03T15:03:30+00:00",
    "exit_code": 0,
    "gpu_seconds": 209.4,
    "log_path": "E1/J2.log",
    "outputs": [],
}


def test_findings_carry_report_and_provenance():
    f = findings_from(RESULTS, "# Report\nRose [E1:exact_match].", [JOB, {"not": "a job"}])
    assert f.report_md.startswith("# Report")
    assert f.hypotheses[0].verdict == "supported"
    assert [j.job_id for j in f.provenance.jobs] == ["J2"]
    assert f.provenance.metrics[0].id == "E1:exact_match"


@pytest.fixture
def client(database):
    with TestClient(app) as c:
        yield c


def test_events_after_a_seq_in_order(client):
    add_run()
    with Session(get_engine()) as s:
        for seq, src in ((1, "run"), (1, "agent"), (2, "run")):
            s.add(
                EventRow(
                    run_id="r1",
                    source=src,
                    seq=seq,
                    ts=datetime.now(UTC),
                    payload={"type": "step", "message": f"{src}{seq}"},
                )
            )
        s.commit()
    # seq is one cursor across both sources, in insertion order.
    events = client.get("/api/runs/r1/events", params={"after": 2}).json()
    assert [(e["seq"], e["source"], e["message"]) for e in events] == [(3, "run", "run2")]
    assert len(client.get("/api/runs/r1/events").json()) == 3


def test_provenance_metrics_come_from_recorded_events_not_the_agents_file():
    results = {
        **RESULTS,
        "experiments": [
            {
                **RESULTS["experiments"][0],
                "metrics": [
                    {
                        "id": "E1:exact_match",
                        "name": "exact_match",
                        "value": 0.862,
                        "baseline": 0.412,
                    }
                ],
            }
        ],
    }
    recorded = [
        {
            "type": "metric",
            "id": "E1:exact_match",
            "experiment_id": "E1",
            "name": "exact_match",
            "value": 0.862,
            "baseline": 0.412,
            "job_id": "J2",
        },
    ]
    f = findings_from(results, "", [JOB], recorded)
    assert [(m.id, m.job_id) for m in f.provenance.metrics] == [("E1:exact_match", "J2")]
    assert f.experiments[0].metrics[0].job_id == "J2"


def test_findings_keep_the_file_and_keys_a_metric_was_read_from():
    artifact = {
        "path": "out/score.json",
        "sha256": "ab" * 32,
        "key": "r16.exact",
        "baseline_key": "base.exact",
    }
    event = {
        "type": "metric",
        "id": "E1:em",
        "experiment_id": "E1",
        "name": "em",
        "value": 0.862,
        "baseline": 0.412,
        "job_id": "J2",
        "artifact": artifact,
    }
    hostile = {**event, "id": "E1:em2", "artifact": "out/s.json"}
    f = findings_from({"experiments": []}, "", [JOB], [event, hostile])
    assert [m.artifact for m in f.provenance.metrics] == [artifact, None]


def test_a_runs_detail_shows_its_vms_its_tracks_and_the_leads_reasons(client):
    add_run(status="running", plan=TWO_TRACKS)
    with Session(get_engine()) as s:
        s.get(VmRow, ("r1", "V1")).state = "open"
        t2 = s.get(TrackRow, ("r1", "T2"))
        t2.status, t2.outcome = "ended", "stopped"
        t2.failure = {"stage": "run", "service": "lead", "message": "Order is settled."}
        s.add(
            DecisionRow(
                run_id="r1", tool="stop_agent", reason="Order is settled.", detail={"track": "T2"}
            )
        )
        s.add(
            DecisionRow(
                run_id="r1",
                tool="set_gpu_shares",
                reason="Slow.",
                detail={"track": "T1", "before": 2, "shares": 1},
            )
        )
        s.add(
            EventRow(
                run_id="r1",
                source="run",
                seq=1,
                track="T2",
                ts=datetime.now(UTC),
                payload={"type": "track", "message": "T2 ended: stopped"},
            )
        )
        s.commit()
    run = client.get("/api/runs/r1").json()
    assert [(v["id"], v["size"], v["state"]) for v in run["vms"]] == [("V1", "default", "open")]
    assert [(t["id"], t["status"], t["outcome"]) for t in run["tracks"]] == [
        ("T1", "running", None),
        ("T2", "ended", "stopped"),
    ]
    assert run["tracks"][1]["failure"]["message"] == "Order is settled."
    assert "token" not in run["tracks"][0]  # a track's token never leaves the API
    assert [(d["tool"], d["track"], d["gpu_shares"]) for d in run["decisions"]] == [
        ("stop_agent", "T2", None),
        ("set_gpu_shares", "T1", 1),
    ]
    assert run["decisions"][0]["reason"] == "Order is settled."
    assert client.get("/api/runs/r1/events").json()[-1]["track"] == "T2"


def test_a_runs_detail_shows_its_board_and_what_waits_for_the_owner(client):
    add_run(status="running")
    with Session(get_engine()) as s:
        s.add(BoardRow(run_id="r1", track="T1", kind="finding", text="Loss fell."))
        s.add(
            RequestRow(run_id="r1", kind="web_calls", detail={"amount": 30}, reason="More reading.")
        )
        s.commit()
    run = client.get("/api/runs/r1").json()
    assert [(p["id"], p["track"], p["kind"], p["text"]) for p in run["board"]] == [
        ("B1", "T1", "finding", "Loss fell.")
    ]
    assert [(r["id"], r["what"], r["status"]) for r in run["requests"]] == [
        (1, "30 more web calls, 7 of them paid", "waiting")
    ]
