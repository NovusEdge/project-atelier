from app.runlog import fold, parse, split_complete_lines


def test_split_complete_lines_keeps_partial_tail():
    lines, used = split_complete_lines(b'{"a":1}\n{"b":2}\n{"c":')
    assert lines == [b'{"a":1}', b'{"b":2}'] and used == 16


def test_split_complete_lines_empty_and_no_newline():
    assert split_complete_lines(b"") == ([], 0)
    assert split_complete_lines(b'{"half"') == ([], 0)


def test_parse_skips_garbage():
    assert parse([b'{"type":"step","message":"x"}', b"not json", b"[1,2]"]) == [
        {"type": "step", "message": "x"}
    ]


def test_fold_tracks_status_metrics_and_gpu():
    events = [
        {"type": "experiment", "experiment_id": "E1", "status": "running"},
        {"type": "heartbeat", "experiment_id": "E1", "gpu_seconds": 30},
        {"type": "metric", "experiment_id": "E1", "name": "exact_match", "value": 0.86},
        {"type": "experiment", "experiment_id": "E1", "status": "done", "gpu_seconds": 95.5},
        {"type": "experiment", "experiment_id": "E2", "status": "running"},
    ]
    e1, e2 = fold(events)
    assert (e1.id, e1.status, e1.gpu_seconds, e1.metrics[0].value) == ("E1", "done", 95.5, 0.86)
    assert (e2.id, e2.status) == ("E2", "running")


def test_fold_keeps_metric_id_and_job_id():
    (e1,) = fold(
        [
            {
                "type": "metric",
                "experiment_id": "E1",
                "name": "em",
                "value": 1,
                "id": "E1:em",
                "job_id": "j1",
            }
        ]
    )
    assert (e1.metrics[0].id, e1.metrics[0].job_id) == ("E1:em", "j1")


def test_gpu_time_sums_every_job_and_reads_heartbeats_as_run_totals():
    # ph's heartbeat carries the run's cumulative GPU seconds, not the experiment's.
    events = [
        {"type": "experiment", "experiment_id": "E1", "status": "running", "job_id": "J1"},
        {
            "type": "experiment",
            "experiment_id": "E1",
            "status": "failed",
            "job_id": "J1",
            "gpu_seconds": 20,
        },
        {"type": "experiment", "experiment_id": "E1", "status": "running", "job_id": "J2"},
        {"type": "heartbeat", "experiment_id": "E1", "job_id": "J2", "gpu_seconds": 50},
        {
            "type": "experiment",
            "experiment_id": "E1",
            "status": "done",
            "job_id": "J2",
            "gpu_seconds": 95.5,
        },
        {"type": "experiment", "experiment_id": "E2", "status": "running", "job_id": "J3"},
        {"type": "heartbeat", "experiment_id": "E2", "job_id": "J3", "gpu_seconds": 145.5},
    ]
    e1, e2 = fold(events)
    assert (e1.gpu_seconds, e2.gpu_seconds) == (115.5, 30.0)
    assert e1.status == "done" and e2.status == "running"
