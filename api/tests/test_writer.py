import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import golden
import pytest
from conftest import FIXTURE_RUNS
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app import supervise
from app.config import get_settings
from app.db import Base, get_engine
from app.models import (
    BoardRow,
    EventRow,
    MediaRow,
    ReadRow,
    RunFileRow,
    RunRow,
    SourceRow,
    TrackRow,
)
from app.net import bundles, writer

T0 = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)


def test_event_keys_match_schema():
    schema = json.loads((bundles.BUNDLE_DIR / "schema" / "event.v1.schema.json").read_text())
    optional = set(schema["properties"]) - set(schema["required"])
    assert set(writer.EVENT_KEYS) == optional


def row(n: int, source: str, track: str | None, seconds: int, payload: dict) -> EventRow:
    """A stored line: its own time inside, and the row's time when the API polled, 30 s later."""
    stamped = {"ts": (T0 + timedelta(seconds=seconds)).isoformat(), **payload}
    when = T0 + timedelta(seconds=seconds + 30)
    return EventRow(id=n, run_id="r", source=source, seq=n, track=track, ts=when, payload=stamped)


def lines(*rows: EventRow, end: int = 60) -> list[dict]:
    return writer.timeline(
        list(rows), owner={"E1": "T1"}, metric_ids={"E1:loss"},
        ended_at=T0 + timedelta(seconds=end), scrub=str,
    )  # fmt: skip


def test_ordered_by_line_time():
    out = lines(
        row(1, "agent", "T1", 20, {"type": "text", "message": "second"}),
        row(2, "run", "T1", 10, {"type": "step", "message": "first"}),
    )
    assert [(e["seq"], e["message"]) for e in out] == [
        (1, "first"),
        (2, "second"),
        (3, "The run ended."),
    ]


def test_row_fields_win():
    planted = {"type": "text", "message": "hi", "track": "T9", "seq": 99, "source": "lead"}
    first, _ = lines(row(1, "agent", "T1", 5, {**planted, "schema_version": 7}))
    assert (first["track"], first["seq"], first["source"]) == ("T1", 1, "agent")
    assert first["schema_version"] == 1


def test_null_keys_dropped():
    tool, _ = lines(row(1, "agent", "T1", 5, {"type": "tool", "name": None, "cost_usd": 0.1}))
    assert tool == {
        "schema_version": 1, "seq": 1, "ts": "2026-12-02T09:00:05+00:00", "track": "T1",
        "source": "agent", "type": "tool", "message": "",
    }  # fmt: skip


def test_done_lines_become_tracks():
    out = lines(
        row(1, "run", "T1", 10, {"type": "done", "message": "agent exited"}),
        row(2, "run", "T2", 20, {"type": "done", "message": "agent exited"}),
        end=15,
    )
    assert [(e["type"], e["track"], e["message"]) for e in out] == [
        ("track", "T1", "T1: agent exited"),
        ("track", "T2", "T2: agent exited"),
        ("done", None, "The run ended."),
    ]
    assert out[-1]["ts"] == out[-2]["ts"]  # the last line was stamped after the run's end


def test_foreign_lines_dropped():
    metric = {"type": "metric", "experiment_id": "E1", "name": "loss", "value": 0.5}
    out = lines(
        row(1, "run", "T1", 1, metric),
        row(2, "run", "T2", 2, metric),  # another track's line about T1's experiment
        row(3, "run", "T1", 3, {**metric, "experiment_id": "E9"}),
        row(4, "run", "T1", 4, {**metric, "name": "acc"}),  # a metric the bundle does not hold
        row(5, "run", "T1", 5, {"type": "heartbeat", "experiment_id": "E9", "gpu_seconds": 3.0}),
        row(6, "run", "T1", 6, {"type": "error", "experiment_id": "E9", "message": "refused"}),
    )
    assert [(e["type"], e["track"], e.get("experiment_id")) for e in out[:-1]] == [
        ("metric", "T1", "E1"),
        ("error", "T1", "E9"),
    ]


def test_experiments_follow_reduce():
    seen = [
        {"type": "experiment", "experiment_id": "E1", "status": "pending"},
        {"type": "heartbeat", "experiment_id": "E1", "gpu_seconds": 5.0},
        {"type": "experiment", "experiment_id": "E1", "status": "done", "gpu_seconds": 12.5},
        {"type": "experiment", "experiment_id": "E2"},
        {"type": "heartbeat", "experiment_id": "E3"},  # no seconds: the reducer skips it
        {"type": "metric", "experiment_id": "E4", "name": "x", "value": 1.0},
    ]
    assert writer.experiments_of(seen, {"E1": "T1", "E2": "T2"}) == [
        {"id": "E1", "track_id": "T1", "status": "done", "gpu_seconds": 12.5},
        {"id": "E2", "track_id": "T2", "status": "running", "gpu_seconds": 0.0},
    ]


def test_secrets_scrubbed_everywhere():
    planted = {"type": "xSECRET", "message": "mSECRET", "name": "nSECRET", "status": "sSECRET"}
    out = writer.timeline(
        [row(1, "agent", "T1", 5, planted)], owner={}, metric_ids=set(),
        ended_at=T0, scrub=lambda s: s.replace("SECRET", "[gone]"),
    )  # fmt: skip
    first = out[0]
    assert "SECRET" not in str(out)
    assert (first["type"], first["message"], first["name"], first["status"]) == (
        "x[gone]", "m[gone]", "n[gone]", "s[gone]",
    )  # fmt: skip


def test_malformed_lines_survive():
    metric = {"type": "metric", "experiment_id": "E1", "name": "loss"}
    out = lines(
        row(1, "run", "T1", 1, {"type": "note", "ts": "0001-01-01T00:00:00+01:00"}),
        row(2, "run", "T1", 2, {**metric, "value": 10**400}),
        row(3, "run", "T1", 3, {**metric, "experiment_id": ["E1"]}),
    )
    # the note's bad time falls back to the row's, 30 s after the metric's own
    assert [e["type"] for e in out] == ["metric", "note", "done"]
    assert "value" not in out[0]


def test_unowned_track_dropped():
    heartbeat = {"type": "heartbeat", "experiment_id": "E9", "gpu_seconds": 1.0}
    assert [e["type"] for e in lines(row(1, "run", None, 1, heartbeat))] == ["done"]


def test_bundle_id_rules():
    long = RunRow(id="3f9a00000000", question="Does a derivative term help? " * 5, started_at=T0)
    assert writer.bundle_id(long) == (
        "2026-12-02-does-a-derivative-term-help-does-a-derivative-term-help-does-3f9a"
    )
    other = RunRow(id="77aa00000000", question=long.question, started_at=T0)
    assert writer.bundle_id(other).endswith("-77aa")  # same day, same words, another run
    no_ascii = RunRow(id="ab12cd34ef56", question="日本語のみ？", started_at=T0)
    assert writer.bundle_id(no_ascii) == "2026-12-02-run-ab12"


@pytest.fixture
def run(database):
    Base.metadata.create_all(get_engine())
    with Session(get_engine()) as s:
        golden.build(s)
    return golden.RUN


def write(tmp_path: Path, **over) -> tuple[Path, list[str]]:
    out = tmp_path / "runs" / golden.BUNDLE_ID
    out.parent.mkdir(exist_ok=True)
    return out, writer.write(golden.RUN, out, **over)


def bundle_of(out: Path) -> dict:
    return json.loads((out / "bundle.json").read_text())


def change(edit) -> None:
    with Session(get_engine()) as s:
        edit(s)
        s.commit()


def kept_file(path: str, data: bytes) -> RunFileRow:
    digest = hashlib.sha256(data).hexdigest()
    return RunFileRow(run_id=golden.RUN, track="T1", path=path, sha256=digest, content=data)


def stop_t2(s: Session) -> None:
    """T2 stopped by the lead, so it read nothing back, and the run done on T1 alone."""
    t2 = s.get(TrackRow, (golden.RUN, "T2"))
    t2.outcome, t2.findings = "stopped", None
    t2.failure = {"stage": "run", "service": "lead", "message": "E2 is moot after 12 minutes."}
    run = s.get(RunRow, golden.RUN)
    rows = s.scalars(select(TrackRow).where(TrackRow.run_id == golden.RUN).order_by(TrackRow.id))
    run.findings = supervise.combine(run.plan, list(rows), None)[0].model_dump(mode="json")


def test_golden_passes_gates(run, tmp_path):
    out, left_out = write(tmp_path)
    assert left_out == []
    assert bundles.check(out) == []
    assert bundles.evidence_problems_bounded(out) == ([], 0)


def test_sources_cited_or_read(run, tmp_path):
    out, _ = write(tmp_path)
    assert [s["id"] for s in bundle_of(out)["sources"]] == ["S1"]  # S2: neither cited nor read
    change(lambda s: s.add(ReadRow(run_id=golden.RUN, track_id="T2", source_id="S2", section=1,
                                    chars=10, sha256="0" * 64)))  # fmt: skip
    out, _ = write(tmp_path)
    assert [(x["id"], x["sha256"]) for x in bundle_of(out)["sources"]] == [
        ("S1", golden.sha(golden.PAPER)),
        ("S2", golden.sha(golden.OTHER)),
    ]


def test_cited_unread_source_kept(run, tmp_path):
    change(lambda s: s.execute(delete(ReadRow).where(ReadRow.run_id == golden.RUN)))
    out, _ = write(tmp_path)
    assert [x["id"] for x in bundle_of(out)["sources"]] == ["S1"]  # cited by report and H1
    assert bundles.check(out) == []


def test_dropped_post_cites_nothing(run, tmp_path):
    # In a bundle the gate skips numbers in a sentence that cites a source: 37 stands apart.
    change(lambda s: s.add(BoardRow(run_id=golden.RUN, at=golden.at(100), track="T1",
                                    kind="finding",
                                    text="I read [S2]. It took 37 minutes.")))  # fmt: skip
    out, left_out = write(tmp_path)
    assert [x["id"] for x in bundle_of(out)["sources"]] == ["S1"]
    assert len(left_out) == 1 and left_out[0].startswith("board post B4: 37 matches nothing")
    assert bundles.check(out) == []


def test_no_infra_ids(run, tmp_path):
    out, _ = write(tmp_path)
    text = "".join(p.read_text() for p in sorted(out.rglob("*")) if p.is_file())
    assert "bx_golden" not in text and "Run E1." not in text  # a sandbox id, a brief
    assert not any(token in text for token in golden.TOKENS.values())
    assert bundle_of(out)["tracks"][0]["workspace"] == {
        "vm": "V1", "size": "default", "cpus": 1.5, "memory_gb": 3, "gpu_shares": 0,
    }  # fmt: skip


def test_secrets_replaced(run, tmp_path, monkeypatch):
    # Built at run time, so the leak check's key pattern finds no key in this file.
    body = "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVo"
    key = f"-----BEGIN {'OPENSSH'} PRIVATE KEY-----\n{body}\n-----END {'OPENSSH'} PRIVATE KEY-----"
    monkeypatch.setenv("GPU_SSH_PRIVATE_KEY", key)
    get_settings.cache_clear()
    token = golden.TOKENS["T1"]

    def plant(s):
        said = {
            "type": "tool",
            "name": token,
            "message": f"echo {token}; sed -n 2p /opt/ph/gpu-key # {body}",
        }
        s.add(EventRow(run_id=golden.RUN, source="agent", seq=900, track="T1", ts=golden.at(80),
                       payload={"ts": golden.at(80).isoformat(), **said}))  # fmt: skip
        run_row = s.get(RunRow, golden.RUN)
        report = run_row.findings["report_md"] + f"\n\nThe token was {token}."
        run_row.findings = {**run_row.findings, "report_md": report}

    change(plant)
    out, _ = write(tmp_path)
    text = (out / "bundle.json").read_text() + (out / "events.jsonl").read_text()
    assert token not in text and body not in text
    assert text.count("[redacted]") == 4


def test_token_code_left_out(run, tmp_path):
    held = f"TOKEN = '{golden.TOKENS['T1']}'\n".encode()
    change(lambda s: s.add(kept_file("exp/E1/notes.py", held)))
    out, left_out = write(tmp_path)
    assert left_out == ["code/E1/notes.py: it holds a key or a track's token"]
    assert not (out / "code" / "E1" / "notes.py").exists()


def test_bad_files_left_out(run, tmp_path):
    def add(s):
        s.add(kept_file("exp/E1/.cache/x.py", b"x = 1\n"))
        s.add(kept_file("exp/E1/table.bin", b"\xff\xfe"))

    change(add)
    out, left_out = write(tmp_path)
    assert left_out == [
        "code/E1/.cache/x.py: a bundle cannot hold a file at this path",
        "code/E1/table.bin: it is not UTF-8 text",
    ]
    assert bundles.check(out) == []


def test_quote_cut(run, tmp_path):
    def lengthen(s):
        source = s.get(SourceRow, ("golden", "S1"))
        source.info = {**source.info, "quote": "x" * 3000}

    change(lengthen)
    out, _ = write(tmp_path)
    assert len(bundle_of(out)["sources"][0]["quote"]) == 2000


def test_unbacked_post_left_out(run, tmp_path):
    change(lambda s: s.add(BoardRow(run_id=golden.RUN, at=golden.at(100), track="T1",
                                    kind="finding",
                                    text="Seed 1 ran.\n\nIt took 37 minutes.")))  # fmt: skip
    out, left_out = write(tmp_path)
    assert [p["id"] for p in bundle_of(out)["board"]] == ["B1", "B2", "B3"]
    assert len(left_out) == 1
    assert left_out[0].startswith("board post B4: paragraph 2: 37 matches nothing")
    assert bundles.check(out) == []


def test_unanswered_gets_calculator(run, tmp_path):
    change(stop_t2)
    out, _ = write(tmp_path)
    assert bundle_of(out)["verdicts"][-1] == {
        "hypothesis_id": "H2",
        "verdict": "inconclusive",
        "computed": True,
        "evidence": "Inconclusive, too few seeds: 0 of the 2 seeds the rule asks for were "
        "recorded with a baseline.",
        "agent_note": "Its track T2 was stopped.",
    }
    assert bundles.check(out) == []


def test_post_naming_dropped_metric(run, tmp_path):
    def post(s):
        stop_t2(s)
        s.add(BoardRow(run_id=golden.RUN, at=golden.at(137), track="T2", kind="finding",
                       text="E2 reached [E2:max_abs_x_seed0]."))  # fmt: skip

    change(post)
    out, left_out = write(tmp_path)
    assert left_out == [
        "board post B4: [E2:max_abs_x_seed0] is not a recorded metric (use atelier metric)"
    ]
    assert bundles.check(out) == []


def test_video_names_cleaned(run, tmp_path):
    def add(s):
        for name in ("pd run.mp4", "pd?run.mp4", "über.mp4"):
            s.add(MediaRow(id=f"{golden.RUN}/E1/{name}", project_id="golden", run_id=golden.RUN,
                           experiment_id="E1", name=name, job_id="J1", content=name.encode(),
                           sha256=hashlib.sha256(name.encode()).hexdigest()))  # fmt: skip

    change(add)
    out, left_out = write(tmp_path)
    assert [m["path"] for m in bundle_of(out)["media"]] == [
        "media/E1-pd-run.mp4",
        "media/E1--ber.mp4",
    ]
    assert left_out == ["media/E1-pd-run.mp4: a bundle cannot hold a video of this name"]
    assert bundles.check(out) == []


def test_old_run_unrecorded(run, tmp_path):
    def forget(s):
        approved = s.scalars(select(EventRow).where(EventRow.seq == 0)).one()
        approved.payload = {k: v for k, v in approved.payload.items() if k != "harness_version"}

    change(forget)
    out, _ = write(tmp_path)
    assert bundle_of(out)["harness_version"] == "unrecorded"


def test_token_in_path_refused(run, tmp_path):
    change(lambda s: s.add(kept_file(f"exp/E1/{golden.TOKENS['T1']}.json", b"{}\n")))
    out = tmp_path / "runs" / golden.BUNDLE_ID
    with pytest.raises(ValueError, match="bundle.json holds a track token"):
        writer.write(golden.RUN, out)
    assert list(out.parent.iterdir()) == []


def test_lost_race_leaves_one(run, tmp_path, monkeypatch):
    out, _ = write(tmp_path)
    real_rmtree = writer.shutil.rmtree

    def other_write_lands(path, *args, **kwargs):
        real_rmtree(path, *args, **kwargs)
        if path == out:
            out.mkdir()
            (out / "bundle.json").write_text("{}")

    monkeypatch.setattr(writer.shutil, "rmtree", other_write_lands)
    writer.write(golden.RUN, out)
    assert (out / "bundle.json").read_text() == "{}"
    assert [p.name for p in out.parent.iterdir()] == [golden.BUNDLE_ID]


def test_golden_is_committed(database, tmp_path):
    def files(root: Path) -> dict[str, bytes]:
        return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*"))
                if p.is_file()}  # fmt: skip

    written = golden.main(tmp_path)
    assert files(written) == files(FIXTURE_RUNS / golden.BUNDLE_ID)
