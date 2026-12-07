import json
import os
import sys
from datetime import datetime, timedelta

import pytest
from conftest import add_run
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session
from test_tracks import TWO_TRACKS

from app import board, gpubox, jobtokens, workflows
from app.config import get_settings
from app.db import Base, get_engine
from app.main import app
from app.models import BoardRow, GpuBoxRow, RunRow, TrackRow, now

FAKE_BOX = r"""
import json, os, pathlib, sys
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps(["box", *sys.argv[1:]]) + "\n")
if sys.argv[1] == "up":
    empty = pathlib.Path(os.environ["FAKE_NO_STOCK"])
    left = int(empty.read_text()) if empty.exists() else 0
    if left:
        empty.write_text(str(left - 1))
        print("no 1H100.80S.30V in stock in FIN-02", file=sys.stderr)
        sys.exit(3)
    print(json.dumps({"id": "i-1", "host": "10.0.0.7"}))
"""
FAKE_SSH = r"""
import io, json, os, pathlib, sys, tarfile
args = sys.argv[1:]
options = dict(args[i + 1].split("=", 1) for i, a in enumerate(args) if a == "-o")
target, command = args[-2], args[-1]
host = target.split("@", 1)[1]
known = pathlib.Path(options["UserKnownHostsFile"])
recorded = known.read_text() if known.exists() else ""
if options["StrictHostKeyChecking"] == "accept-new" and not recorded:
    known.write_text(f"{host} ssh-ed25519 AAAAfake\n")
elif host not in recorded:
    sys.exit(255)  # as ssh does for a host it holds no key for
call = {"target": target, "command": command, "checking": options["StrictHostKeyChecking"]}
stdin = sys.stdin.buffer.read()
if command.startswith("rm -rf /root/atelier-gpu"):
    call["files"] = tarfile.open(fileobj=io.BytesIO(stdin)).getnames()
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps(["ssh", call]) + "\n")
if command == "doctor":
    print(os.environ.get("FAKE_DOCTOR", '{"schema_version": 1, "passed": true, "problems": []}'))
elif command == "status":
    if os.environ.get("FAKE_STATUS") == "down":
        sys.exit(255)
    print(os.environ.get("FAKE_STATUS", '{"jobs": 0, "idle_seconds": 0}'))
"""
FAKE_KEYGEN = 'print("ssh-ed25519 AAAAph ph")\n'
AUTH = {"Authorization": "Bearer " + "t" * 48}


@pytest.fixture
def box(database, tmp_path, monkeypatch):
    """The box command, ssh and ssh-keygen, faked. Returns a reader of the calls they got."""
    Base.metadata.create_all(get_engine())
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, source in (("box", FAKE_BOX), ("ssh", FAKE_SSH), ("ssh-keygen", FAKE_KEYGEN)):
        (bin_dir / name).write_text(f"#!{sys.executable}\n{source}")
        (bin_dir / name).chmod(0o755)
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("FAKE_NO_STOCK", str(tmp_path / "no_stock"))
    monkeypatch.setenv("GPU_BOX_COMMAND", str(bin_dir / "box"))
    monkeypatch.setenv("GPU_SSH_PRIVATE_KEY", "ph-key")
    monkeypatch.setenv("GPU_ADMIN_SSH_PRIVATE_KEY", "admin-key")
    monkeypatch.setenv("JOB_TOKEN_SECRET", "job-secret")
    monkeypatch.setattr(gpubox, "STOCK_RETRY_S", 0)
    monkeypatch.setattr(gpubox, "SSH_RETRY_S", 0)
    get_settings.cache_clear()

    def calls() -> list:
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    return calls


def row() -> GpuBoxRow:
    with Session(get_engine()) as s:
        return s.get(GpuBoxRow, "box")


def set_row(**values) -> None:
    with Session(get_engine()) as s:
        s.execute(update(GpuBoxRow).values(**values))
        s.commit()


async def up_box() -> None:
    """A box taken through the steps the workflow runs before it probes."""
    await gpubox.wake()
    await gpubox.start(1)
    await gpubox.prepare(1)
    await gpubox.check(1)


async def test_a_box_comes_up_through_the_box_command_its_setup_and_doctor(box):
    woken = await gpubox.wake()
    assert (woken.state, woken.generation) == ("starting", 1)
    await gpubox.start(1)
    await gpubox.prepare(1)
    await gpubox.check(1)
    ready = row()
    assert (ready.state, ready.host) == ("ready", "10.0.0.7")
    assert ready.host_key == "ssh-ed25519 AAAAfake"
    calls = box()
    assert calls[0] == ["box", "up", "atelier-gpu-1"]
    ssh = [c[1] for c in calls if c[0] == "ssh"]
    assert [c["target"] for c in ssh] == ["root@10.0.0.7"] * 3 + ["ph@10.0.0.7"]
    wanted = {
        "setup.sh",
        "run-job",
        "jobtoken.py",
        "doctor.py",
        "images.json",
        "images/torch/Dockerfile",
        "ph.pub",
        "job.secret",
    }
    assert wanted <= set(ssh[1]["files"])
    setup = "bash /root/atelier-gpu/setup.sh /root/atelier-gpu/ph.pub /root/atelier-gpu/job.secret"
    assert ssh[2]["command"] == setup
    assert (ssh[3]["command"], ssh[3]["checking"]) == ("doctor", "yes")


async def test_no_stock_is_asked_again_until_the_deadline(box, tmp_path, monkeypatch):
    await gpubox.wake()
    (tmp_path / "no_stock").write_text("2")
    await gpubox.start(1)
    assert [c for c in box() if c[0] == "box"] == [["box", "up", "atelier-gpu-1"]] * 3
    (tmp_path / "no_stock").write_text("99")
    monkeypatch.setattr(gpubox, "STOCK_WAIT_S", 0)
    with pytest.raises(gpubox.BoxError, match="in stock"):
        await gpubox.start(1)


async def test_a_box_that_fails_doctor_is_deleted_and_held_back(box, monkeypatch):
    report = {"schema_version": 1, "passed": False, "problems": ["driver 570.86 is older than 580"]}
    monkeypatch.setenv("FAKE_DOCTOR", json.dumps(report))
    await gpubox.wake()
    await gpubox.start(1)
    await gpubox.prepare(1)
    with pytest.raises(gpubox.BoxError, match="570.86") as failed:
        await gpubox.check(1)
    gpubox.note_failure(1, str(failed.value))
    assert await gpubox.stop(1) is True
    assert ["box", "down", "atelier-gpu-1"] in box()
    stopped = row()
    assert (
        stopped.state == "off" and "570.86" in stopped.error and stopped.doctor["passed"] is False
    )
    assert (await gpubox.wake()).state == "off"  # held back
    set_row(ended_at=now() - timedelta(minutes=31))
    again = await gpubox.wake()
    assert (again.state, again.generation, again.error) == ("starting", 2, None)


async def test_the_idle_clock_stops_a_quiet_box_and_a_late_ask_keeps_it(box, monkeypatch):
    await up_box()
    quiet = now() - timedelta(minutes=16)
    for status in ({"jobs": 1, "idle_seconds": 5000}, {"jobs": 0, "idle_seconds": 60}):
        set_row(busy_at=quiet)
        monkeypatch.setenv("FAKE_STATUS", json.dumps(status))
        assert await gpubox.probe(1) is False  # a job runs; a copy a minute ago
    monkeypatch.setenv("FAKE_STATUS", json.dumps({"jobs": 0, "idle_seconds": 5000}))
    await gpubox.keep_warm(1)
    set_row(busy_at=quiet)
    assert await gpubox.probe(1) is False  # kept warm
    await gpubox.keep_warm(0)
    await gpubox.wake()  # a run asks just before the probe decides
    assert await gpubox.probe(1) is False
    set_row(busy_at=quiet)
    assert await gpubox.probe(1) is True and row().state == "stopping"


async def test_a_box_that_stops_answering_is_deleted_after_ten_probes(box, monkeypatch):
    await up_box()
    await gpubox.keep_warm(2)
    monkeypatch.setenv("FAKE_STATUS", "down")
    assert [await gpubox.probe(1) for _ in range(10)] == [False] * 9 + [True]
    assert row().state == "stopping" and "did not answer" in row().error


def test_the_owner_keeps_the_box_warm_for_at_most_12_hours(box):
    with TestClient(app) as client:
        r = client.put("/api/gpu/keep-warm", json={"hours": 2})
        assert r.status_code == 200 and r.json()["state"] == "starting"
        until = datetime.fromisoformat(r.json()["keep_warm_until"])
        assert timedelta(hours=1, minutes=59) < until - now() <= timedelta(hours=2)
        assert client.put("/api/gpu/keep-warm", json={"hours": 13}).status_code == 422
        assert client.put("/api/gpu/keep-warm", json={"hours": 0}).json()["keep_warm_until"] is None
        assert client.get("/api/gpu").json()["managed"] is True


ASK = {"experiment": "E1", "job": "J1", "shares": None}


def _claims(token: str, use: str = "job") -> dict:
    return jobtokens.load().verify(b"job-secret", token, use)


def test_a_run_gets_the_box_once_it_is_ready_with_its_host_key(box, monkeypatch):
    add_run()
    add_run(ids=("p1", "s1", "r2"))
    with Session(get_engine()) as s:
        s.get(TrackRow, ("r2", "T1")).gpu_shares = 0
        s.commit()
    with TestClient(app) as client:
        bad = client.post("/api/runs/r1/gpu", json=ASK, headers={"Authorization": "Bearer x"})
        assert bad.status_code == 401
        assert client.post("/api/runs/r2/gpu", json=ASK, headers=AUTH).status_code == 403
        starting = client.post("/api/runs/r1/gpu", json=ASK, headers=AUTH)
        assert starting.status_code == 202 and "starting" in starting.json()["detail"]
        set_row(state="ready", host="10.0.0.7", host_key="ssh-ed25519 AAAAfake")
        ready = client.post("/api/runs/r1/gpu", json=ASK, headers=AUTH).json()
        pinned = {"host": "ph@10.0.0.7", "known_host": "10.0.0.7 ssh-ed25519 AAAAfake"}
        assert {k: ready[k] for k in pinned} == pinned and ready["shares"] == 4
        assert _claims(ready["token"])["job"] == "J1"
        assert gpubox.collect_target() == (pinned["host"], pinned["known_host"])
        set_row(state="off", error="no 1H100.80S.30V in stock", ended_at=now())
        failed = client.post("/api/runs/r1/gpu", json=ASK, headers=AUTH)
        assert failed.status_code == 503 and "failed to start" in failed.json()["detail"]
        assert "in stock" not in failed.json()["detail"]  # the raw error stays in GET /api/gpu
    monkeypatch.delenv("GPU_BOX_COMMAND")
    monkeypatch.setenv("GPU_HOST", "ph@gpu")
    get_settings.cache_clear()
    with TestClient(app) as client:
        fixed = client.post("/api/runs/r1/gpu", json={**ASK, "job": "J2"}, headers=AUTH).json()
        assert (fixed["host"], fixed["known_host"]) == ("ph@gpu", "")


def _ask(client, **body):
    return client.post("/api/runs/r1/gpu", json={**ASK, **body}, headers=AUTH)


def test_a_track_gets_a_job_token_only_within_its_shares_its_experiments_and_the_budget(
    box, monkeypatch
):
    monkeypatch.delenv("GPU_BOX_COMMAND")
    monkeypatch.setenv("GPU_HOST", "ph@gpu")
    get_settings.cache_clear()
    add_run(status="running", plan=TWO_TRACKS)  # T1 holds up to 2 shares and runs E1; T2 runs E2
    with TestClient(app) as client:
        ok = _ask(client).json()
        claims = _claims(ok["token"])
        got = [claims[k] for k in ("run", "track", "exp", "job", "shares", "cap")]
        assert got == ["r1", "T1", "E1", "J1", 2, 2] and claims["timeout"] == ok["timeout"]
        assert _claims(ok["fetch"], "fetch")["exp"] == "E1"
        too_many = _ask(client, shares=3).json()["detail"]
        assert too_many == "track T1 may hold up to 2 GPU shares at once; ask for fewer"
        assert _ask(client, experiment="E2").json()["detail"] == "E2 belongs to track T2"
        assert _ask(client, experiment="T1E1").status_code == 200  # unplanned, named for T1
        assert _ask(client, experiment="T2E1").json()["detail"] == "T2E1 belongs to track T2"
        unnamed = _ask(client, experiment="E7").json()["detail"]
        assert unnamed == "E7 is not in the plan; an unplanned experiment is T1E<n>"
        with Session(get_engine()) as s:
            run = s.get(RunRow, "r1")
            run.gpu_seconds = run.gpu_budget_seconds - 60
            s.commit()
        # 60 s of whole GPU over the track's 2 shares, whatever one job asks for
        assert _ask(client, shares=1).json()["timeout"] == 120
        with Session(get_engine()) as s:
            s.get(RunRow, "r1").gpu_seconds = 10**6
            s.commit()
        assert _ask(client).json()["detail"] == "the run's GPU budget is spent"


def test_no_box_starts_and_no_job_goes_without_a_job_secret(box, monkeypatch):
    monkeypatch.setenv("JOB_TOKEN_SECRET", "")
    get_settings.cache_clear()
    add_run()
    with TestClient(app) as client:
        r = client.post("/api/runs/r1/gpu", json=ASK, headers=AUTH)
        assert r.status_code == 503 and "JOB_TOKEN_SECRET" in r.json()["detail"]
        bad = client.post("/api/runs/r1/gpu", json=ASK, headers={"Authorization": "Bearer x"})
        assert bad.status_code == 401  # the token is checked before the setup is revealed
    assert row() is None  # asking did not start a box


async def test_a_box_does_not_start_without_a_job_secret(box, monkeypatch):
    monkeypatch.setenv("JOB_TOKEN_SECRET", "")
    get_settings.cache_clear()
    await gpubox.wake()
    with pytest.raises(gpubox.BoxError, match="JOB_TOKEN_SECRET"):
        await gpubox.start(1)
    assert [c for c in box() if c[0] == "box"] == []  # nothing was created, so nothing bills


async def test_a_delete_that_cannot_even_start_is_retried_not_raised(box, monkeypatch):
    await up_box()
    monkeypatch.setenv("GPU_BOX_COMMAND", "/nonexistent/box")
    get_settings.cache_clear()
    assert await gpubox.stop(1) is False
    assert row().state == "stopping" and "deleting the box failed" in row().error


async def test_a_database_error_in_a_probe_never_counts_as_a_silent_box(box, monkeypatch):
    await up_box()

    def blip(_status):
        raise OperationalError("select", {}, Exception("server closed the connection"))

    monkeypatch.setattr(gpubox, "_seen", blip)
    assert [await gpubox.probe(1) for _ in range(12)] == [False] * 12
    assert (row().state, row().misses) == ("ready", 0)


async def test_the_sweep_adopts_a_box_whose_workflow_ended_in_error(box, monkeypatch):
    await up_box()
    launched, known = [], {"gpubox-1": "ERROR", "gpubox-1-adopt-1": "CANCELLED"}

    async def status(workflow_id):
        return known.get(workflow_id)

    async def launch(workflow_id, workflow, generation):
        launched.append((workflow_id, workflow, generation))

    monkeypatch.setattr(gpubox, "_status", status)
    monkeypatch.setattr(gpubox, "_launch", launch)
    await gpubox.resume()
    assert launched == [("gpubox-1-adopt-2", gpubox.adopt_workflow, 1)]


async def test_the_sweep_starts_the_workflow_of_a_box_claimed_before_a_restart(box, monkeypatch):
    await gpubox.wake()
    launched = []

    async def status(_workflow_id):
        return None

    async def launch(workflow_id, workflow, generation):
        launched.append((workflow_id, workflow, generation))

    monkeypatch.setattr(gpubox, "_status", status)
    monkeypatch.setattr(gpubox, "_launch", launch)
    await gpubox.resume()
    assert launched == [("gpubox-1", gpubox.box_workflow, 1)]
    set_row(state="ready")  # a ready box with no workflow at all is adopted
    launched.clear()
    await gpubox.resume()
    assert launched == [("gpubox-1-adopt-1", gpubox.adopt_workflow, 1)]


async def test_a_box_a_run_is_still_collecting_from_is_not_deleted(box, monkeypatch):
    add_run()
    await up_box()
    monkeypatch.setenv("FAKE_STATUS", json.dumps({"jobs": 0, "idle_seconds": 5000}))
    gpubox.note_run("r1")
    set_row(busy_at=now() - timedelta(minutes=16))
    assert await gpubox.probe(1) is False
    gpubox.release_run("r1")
    assert await gpubox.probe(1) is True


async def test_keep_warm_does_not_lift_the_failure_hold(box):
    await gpubox.wake()
    set_row(state="off", error="no 1H100.80S.30V in stock", ended_at=now())
    await gpubox.keep_warm(1)
    assert (row().state, row().generation) == ("off", 1)


async def test_the_idle_clock_only_moves_forward(box):
    await up_box()
    recent = now() - timedelta(seconds=5)
    set_row(busy_at=recent)
    gpubox._seen({"jobs": 0, "idle_seconds": 600})  # older than what a run just wrote
    assert row().busy_at.replace(tzinfo=None) == recent.replace(tzinfo=None)
    gpubox._seen({"jobs": 1, "idle_seconds": 600})
    assert row().busy_at.replace(tzinfo=None) > recent.replace(tzinfo=None)


def test_outputs_the_box_could_not_give_are_recorded_on_the_run(box):
    add_run()
    lost = [{"name": "E1", "error": "not collected: the GPU box was off or no key reaches it"}]
    workflows._record_lost_outputs("r1", lost)
    with Session(get_engine()) as s:
        failure = s.get(RunRow, "r1").failure
    assert failure["stage"] == "collect" and "E1" in failure["message"]
    assert "GPU box was off" in failure["message"]


async def test_a_workflow_seen_enqueued_at_start_up_and_in_error_later_is_adopted(box, monkeypatch):
    await up_box()
    launched, known = [], {"gpubox-1": "ENQUEUED"}

    async def status(workflow_id):
        return known.get(workflow_id)

    async def launch(workflow_id, workflow, generation):
        launched.append(workflow_id)
        known[workflow_id] = "PENDING"

    monkeypatch.setattr(gpubox, "_status", status)
    monkeypatch.setattr(gpubox, "_launch", launch)
    await gpubox.resume()  # the start-up sweep: DBOS has not replayed the workflow yet
    assert launched == []
    known["gpubox-1"] = "ERROR"  # it replays, and ends in error
    await gpubox.resume()  # the scheduled sweep, five minutes on
    await gpubox.resume()  # and an overlapping one launches nothing more
    assert launched == ["gpubox-1-adopt-1"]


async def test_an_adoption_that_cannot_read_the_box_still_ends_in_a_delete(box, monkeypatch):
    await up_box()
    calls = []

    async def unreadable(_generation):
        raise OperationalError("select", {}, Exception("server closed the connection"))

    async def note(generation, message):
        calls.append(("note", message))

    stops = iter([False, True])

    async def stop(generation):
        calls.append(("stop", generation))
        return next(stops)

    async def nap():
        pass

    monkeypatch.setattr(gpubox, "box_state_step", unreadable)
    monkeypatch.setattr(gpubox, "box_note_step", note)
    monkeypatch.setattr(gpubox, "box_stop_step", stop)
    monkeypatch.setattr(gpubox, "_sleep", nap)
    await gpubox._adopt_box(1)
    assert [c[0] for c in calls] == ["note", "stop", "stop"]


async def test_a_delete_that_works_forgets_the_failed_attempts_that_came_before(box, monkeypatch):
    await up_box()
    good_command = get_settings().gpu_box_command
    monkeypatch.setenv("GPU_BOX_COMMAND", "/nonexistent/box")
    get_settings.cache_clear()
    assert await gpubox.stop(1) is False and row().error
    monkeypatch.setenv("GPU_BOX_COMMAND", good_command)
    get_settings.cache_clear()
    assert await gpubox.stop(1) is True
    assert (row().state, row().error) == ("off", None)
    assert (await gpubox.wake()).state == "starting"  # no hold: nothing failed to start


async def test_an_error_that_is_not_the_databases_still_ends_in_a_delete(box, monkeypatch):
    await up_box()

    def broken(_status):
        raise OSError("no space left on device")

    monkeypatch.setattr(gpubox, "_seen", broken)
    with pytest.raises(OSError):
        await gpubox.probe(1)


def test_a_track_moves_a_dataset_with_a_token_only_once_it_is_on_the_board(box, monkeypatch):
    monkeypatch.delenv("GPU_BOX_COMMAND")
    monkeypatch.setenv("GPU_HOST", "ph@gpu")
    get_settings.cache_clear()
    add_run(status="running")

    def ask(**body):
        return client.post("/api/runs/r1/data", json=body, headers=AUTH)

    with TestClient(app) as client:
        early = ask(name="roll", use="get")
        assert (
            early.status_code == 403
            and early.json()["detail"] == "no track has posted the dataset roll yet"
        )
        put = ask(name="roll", use="put").json()
        assert _claims(put["token"], "put") | {"exp_at": 0} == {
            "use": "put",
            "run": "r1",
            "name": "roll",
            "exp_at": 0,
        }
        done = ask(name="roll", use="done", text="roll: 3 files")
        assert done.status_code == 201 and (done.json()["id"], done.json()["name"]) == (
            "B1",
            "roll",
        )
        taken = ask(name="roll", use="put")
        assert taken.json()["detail"] == "the dataset roll is already on the board"
        assert ask(name="roll", use="done").status_code == 403
        assert _claims(ask(name="roll", use="get").json()["token"], "get")["name"] == "roll"


def test_a_run_without_gpu_shares_has_no_place_for_datasets(box):
    add_run(status="running")
    with Session(get_engine()) as s:
        s.get(TrackRow, ("r1", "T1")).gpu_shares = 0
        run = s.get(RunRow, "r1")
        run.plan = {**run.plan, "tracks": [{**run.plan["tracks"][0], "gpu_shares": 0}]}
        s.commit()
    with TestClient(app) as client:
        r = client.post("/api/runs/r1/data", json={"name": "roll", "use": "put"}, headers=AUTH)
        assert r.status_code == 403 and "no GPU box" in r.json()["detail"]


def test_the_data_route_answers_a_bad_token_before_it_tells_about_its_setup(box, monkeypatch):
    monkeypatch.setattr(jobtokens, "ready", lambda: False)
    add_run(status="running")
    with TestClient(app) as client:
        r = client.post(
            "/api/runs/r1/data",
            json={"name": "roll", "use": "put"},
            headers={"Authorization": "Bearer nope"},
        )
    assert r.status_code == 401
    with TestClient(app) as client:  # a valid caller learns that the secret is missing
        r = client.post("/api/runs/r1/data", json={"name": "roll", "use": "put"}, headers=AUTH)
    assert r.status_code == 503


def test_two_dataset_posts_of_one_name_cannot_both_land(box, monkeypatch):
    add_run(status="running")
    with Session(get_engine()) as s:
        s.add(BoardRow(run_id="r1", track="T1", kind="dataset", text="a", name="roll"))
        s.commit()
        s.add(BoardRow(run_id="r1", track="T1", kind="dataset", text="b", name="roll"))
        with pytest.raises(IntegrityError):
            s.commit()
    # A done that passed the name check just before another's commit is refused, not a 500.
    monkeypatch.setattr(board, "named", lambda *a: None)
    with TestClient(app) as client:
        r = client.post("/api/runs/r1/data", json={"name": "roll", "use": "done"}, headers=AUTH)
    assert r.status_code == 403 and "already on the board" in r.json()["detail"]
