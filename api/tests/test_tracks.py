import io
import json
import shutil
import tarfile

import pytest
from conftest import PLAN, add_run, add_source
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import reading, tracks
from app.config import get_settings
from app.db import get_engine
from app.main import app
from app.models import ReadRow, RunRow, TrackRow, VmRow
from app.schemas import PassRule

TOKEN = "t" * 48
TWO_TRACKS = {
    **PLAN.model_dump(mode="json"),
    "kind": "test",
    "hypotheses": [{"id": "H1", "text": "Rank 16 helps."}, {"id": "H2", "text": "Order helps."}],
    "experiments": [
        {
            "id": "E1",
            "hypothesis_id": "H1",
            "title": "rank",
            "measures": "exact_match",
            "est_gpu_minutes": 2,
        },
        {
            "id": "E2",
            "hypothesis_id": "H2",
            "title": "order",
            "measures": "exact_match",
            "est_gpu_minutes": 2,
        },
    ],
    "pass_rules": [
        PassRule(
            hypothesis=h,
            experiment=e,
            metric="exact_match",
            compare_to="base",
            better="higher",
            seeds=1,
            supported={"mean_gain_min": 0.05},
            refuted={"mean_gain_max": 0.01},
        ).model_dump()
        for h, e in (("H1", "E1"), ("H2", "E2"))
    ],
    "rules_sha256": "f" * 64,
    "tracks": [
        {
            **PLAN.tracks[0].model_dump(),
            "experiments": ["E1"],
            "cpus": 1.5,
            "memory_gb": 3,
            "gpu_shares": 2,
        },
        {
            **PLAN.tracks[0].model_dump(),
            "id": "T2",
            "title": "Order",
            "experiments": ["E2"],
            "cpus": 1.5,
            "memory_gb": 3,
            "gpu_shares": 2,
        },
    ],
}


@pytest.fixture
def client(database):
    with TestClient(app) as c:
        yield c


@pytest.fixture
def harness_copy(tmp_path, monkeypatch):
    copy = tmp_path / "harness"
    shutil.copytree(tracks.HARNESS, copy)
    monkeypatch.setattr(tracks, "HARNESS", copy)
    _clear_shipped()
    yield copy
    _clear_shipped()


def _clear_shipped():
    for cached in (tracks.harness_version, tracks._shipped, tracks._template):
        cached.cache_clear()


def test_version_follows_files(harness_copy):
    versions = [tracks.harness_version()]
    for path, text in [("BRIEF.md", "Other instructions."), ("templates/sim.json", "{}")]:
        (harness_copy / path).write_text(text)
        _clear_shipped()
        versions.append(tracks.harness_version())
    assert len(versions[0]) == 64
    assert len(set(versions)) == 3  # the brief template and a template file each change it


def test_a_tracks_slice_holds_its_experiments_hypotheses_and_rules():
    piece = tracks.plan_slice(TWO_TRACKS, TWO_TRACKS["tracks"][1])
    assert [e["id"] for e in piece["experiments"]] == ["E2"]
    assert [h["id"] for h in piece["hypotheses"]] == ["H2"]
    assert [r["hypothesis"] for r in piece["pass_rules"]] == ["H2"]
    assert [t["id"] for t in piece["tracks"]] == ["T2"]
    # The workspace's gate checks the rules against the hash beside them, so a slice carries the
    # hash of its own rules.
    assert piece["rules_sha256"] == tracks.gate.verify.verdicts.rules_hash(piece["pass_rules"])
    assert piece["intent"] == TWO_TRACKS["intent"]


def test_approval_writes_each_planned_vm_and_track_with_its_own_token(client):
    add_run(status="starting", plan=TWO_TRACKS)
    with Session(get_engine()) as s:
        vms = s.scalars(select(VmRow)).all()
        rows = s.scalars(select(TrackRow).order_by(TrackRow.id)).all()
        assert [(v.id, v.state, v.size) for v in vms] == [("V1", "planned", "default")]
        assert [(t.id, t.gpu_shares, t.plan["experiments"][0]["id"]) for t in rows] == [
            ("T1", 2, "E1"),
            ("T2", 2, "E2"),
        ]
        assert rows[1].status == "planned" and len(rows[1].token) == 48
        assert rows[1].token != rows[0].token


def test_a_token_works_only_for_its_own_running_track(client):
    add_run(status="running", plan=TWO_TRACKS)
    add_run(status="running", ids=("p1", "s2", "r2"))
    add_source("p1", "S1", "# T\n\n## Abstract\n\nShort.")
    with Session(get_engine()) as s:
        ended = s.get(TrackRow, ("r1", "T2"))
        ended.status, ended.token = "ended", "u" * 48
        s.get(TrackRow, ("r2", "T1")).token = "v" * 48
        s.commit()
    routes = [
        ("/api/runs/r1/read", {"source": "S1"}),
        ("/api/runs/r1/web/search", {"query": "rank"}),
        ("/api/runs/r1/llm/anthropic/v1/messages", {"model": "m", "messages": []}),
        ("/api/runs/r1/gpu", {"experiment": "E1", "job": "J1"}),
    ]
    for path, body in routes:
        for token in ("u" * 48, "v" * 48, ""):
            r = client.post(path, json=body, headers={"Authorization": f"Bearer {token}"})
            assert r.status_code == 401, (path, token[:1])
    ok = client.post(
        "/api/runs/r1/read", json={"source": "S1"}, headers={"Authorization": f"Bearer {TOKEN}"}
    )
    assert ok.status_code == 200


def test_a_token_with_a_non_ascii_character_is_refused_not_an_error(client):
    add_run(status="running")
    r = client.post(
        "/api/runs/r1/read", json={"source": "S1"}, headers={"Authorization": b"Bearer t\xe9"}
    )
    assert r.status_code == 401


def test_each_track_has_its_own_read_of_a_section_another_track_read(client):
    add_run(status="running", plan=TWO_TRACKS)
    add_source("p1", "S1", "# T\n\n## Abstract\n\nShort.")
    with Session(get_engine()) as s:
        second = s.get(TrackRow, ("r1", "T2"))
        second.status, second.token = "running", "u" * 48
        s.commit()
    for token in (TOKEN, "u" * 48):
        r = client.post(
            "/api/runs/r1/read",
            json={"source": "S1", "section": 0},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r.status_code == 200
    with Session(get_engine()) as s:
        rows = s.execute(select(ReadRow.run_id, ReadRow.track_id).order_by(ReadRow.id)).all()
        assert rows == [("r1", "T1"), ("r1", "T2")]
        papers = {"S1": "# T\n\n## Abstract\n\nShort."}
        assert [(src, sec) for src, sec, _ in reading.served(s, "r1", papers, "T2")] == [("S1", 0)]


def _row(track_id: str = "T2", token: str = "w" * 48) -> TrackRow:
    plan = tracks.plan_slice(
        TWO_TRACKS, next(t for t in TWO_TRACKS["tracks"] if t["id"] == track_id)
    )
    return TrackRow(run_id="r1", id=track_id, title=plan["tracks"][0]["title"], vm="V1", cpus=1.5,
                    memory_gb=3, gpu_shares=2, harness="claude", model="claude-sonnet-5-5",
                    plan=plan, token=token)  # fmt: skip


def _files(data: bytes) -> dict[str, tarfile.TarInfo]:
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        return {m.name: m for m in tar.getmembers()}


def _read(data: bytes, name: str) -> bytes:
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        return tar.extractfile(name).read()


def test_the_agent_gets_its_tracks_token_the_gateway_and_no_provider_key(monkeypatch):
    key = "sk-ant-api03-" + "k" * 40
    monkeypatch.setenv("ANTHROPIC_API_KEY", key)
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://api.test")
    get_settings.cache_clear()
    run = RunRow(id="r1", question="q?", plan=TWO_TRACKS, gpu_budget_seconds=600)
    env = tracks.agent_env(run, _row())
    assert key not in env.values() and "ANTHROPIC_API_KEY" not in env
    assert env["ANTHROPIC_BASE_URL"] == "https://api.test/api/runs/r1/llm/anthropic"
    assert env["ANTHROPIC_AUTH_TOKEN"] == env["PH_RUN_TOKEN"] == "w" * 48
    assert (env["PH_TRACK"], env["PH_GPU_KEY"], env["HOME"]) == (
        "T2",
        "/opt/ph/gpu-key",
        "/home/ph",
    )
    assert {v for k, v in env.items() if k.endswith("_MODEL")} == {"claude-sonnet-5-5"}


def test_a_workspace_bundle_holds_the_harness_the_tracks_slice_and_no_paper_text(monkeypatch):
    monkeypatch.setenv("GPU_SSH_PRIVATE_KEY", "-----BEGIN KEY-----\nabc\n-----END KEY-----")
    get_settings.cache_clear()
    run = RunRow(id="r1", question="Does order matter?", plan=TWO_TRACKS, gpu_budget_seconds=600)
    sources = [{"id": "S1", "title": "T", "quote": "Verbatim paper text."}]
    data = tracks.bundle(run, _row(), sources, {"S1": "Only an abstract."})
    files = _files(data)
    for name in ("opt/atelier", "opt/run.sh", "opt/guard", "opt/settings.json",
                 "opt/verify/checks.py", "work/BRIEF.md", "work/templates/sim.sh"):  # fmt: skip
        assert name in files, name
    assert not any("test_" in n or "conftest" in n for n in files)
    assert files["env"].mode == files["opt/gpu-key"].mode == 0o600
    assert _read(data, "opt/gpu-key").endswith(b"-----END KEY-----\n")
    assert json.loads(_read(data, "work/plan.json"))["experiments"][0]["id"] == "E2"
    listed = json.loads(_read(data, "work/sources.json"))
    assert listed == [{"id": "S1", "title": "T", "sections": 1}]  # the quote is paper text
    assert _read(data, "work/.job_seq") == b"1000"  # T2's first job is J1001
    assert _read(data, "work/.web_seq") == b"1000"  # and its first web search W1001
    brief = _read(data, "work/BRIEF.md").decode()
    assert "Does order matter?" in brief and "T2, Order" in brief
    assert "PH_RUN_TOKEN=" + "w" * 48 in _read(data, "env").decode()


def test_no_member_of_a_bundle_holds_a_secret_the_api_holds(monkeypatch):
    secrets = {
        name: f"made-up-{name.lower()}-value"
        for name in (
            "JOB_TOKEN_SECRET",
            "BOAT_API_KEY",
            "VERDA_INFERENCE_KEY",
            "KEENABLE_API_KEY",
            "ANTHROPIC_API_KEY",
            "GPU_ADMIN_SSH_PRIVATE_KEY",
        )
    }
    for name, value in secrets.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("GPU_SSH_PRIVATE_KEY", "-----BEGIN KEY-----\nabc\n-----END KEY-----")
    get_settings.cache_clear()
    run = RunRow(id="r1", question="Does order matter?", plan=TWO_TRACKS, gpu_budget_seconds=600)
    data = tracks.bundle(run, _row(), [], {})
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        members = {m.name: tar.extractfile(m).read() for m in tar.getmembers() if m.isfile()}
    assert "opt/gpu-key" in members  # the one key a workspace holds
    for name, value in secrets.items():
        holders = [n for n, content in members.items() if value.encode() in content]
        assert holders == [], f"{name} is in {holders}"


def test_an_env_file_refuses_a_value_that_would_break_its_lines():
    with pytest.raises(ValueError, match="newline"):
        tracks.env_file({"PH_MODEL": "a\nANTHROPIC_BASE_URL=https://elsewhere"})


def test_gpu_key_file_ends_with_one_newline():
    pem = "-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----"
    assert (
        tracks.gpu_key_file(pem) == pem + "\n"
    )  # .env loaders drop it; ssh refuses the key without it
    assert tracks.gpu_key_file(pem + "\n\n") == pem + "\n"


def test_a_token_is_accepted_while_its_track_is_starting(client):
    from app.web_proxy import check_token

    add_run(status="running")
    with Session(get_engine()) as s:
        s.get(TrackRow, ("r1", "T1")).status = "starting"
        s.commit()
        assert check_token(s, "r1", TOKEN).id == "T1"


def test_a_pi_track_gets_models_json_for_the_gateway_and_no_key(monkeypatch):
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://api.test")
    monkeypatch.setenv("GPU_SSH_PRIVATE_KEY", "k")
    get_settings.cache_clear()
    run = RunRow(id="r1", question="q?", plan=TWO_TRACKS, gpu_budget_seconds=600)
    row = _row()
    row.harness, row.model = "pi", "glm-5-4"
    data = tracks.bundle(run, row, [], {})
    models = json.loads(_read(data, "opt/pi-models.json"))
    assert models == {"providers": {"atelier": {
        "baseUrl": "https://api.test/api/runs/r1/llm/openai/v1", "api": "openai-completions",
        "apiKey": "$PH_RUN_TOKEN", "models": [{"id": "glm-5-4"}]}}}  # fmt: skip
    env = _read(data, "env").decode()
    assert "PH_HARNESS=pi" in env
    assert row.token in env
    for secret in ("sk-", "ANTHROPIC_AUTH_TOKEN=sk"):
        assert secret not in env and secret.encode() not in _read(data, "opt/pi-models.json")
    assert "opt/pi-models.json" not in _files(tracks.bundle(run, _row(), [], {}))


def test_a_tracks_model_is_the_name_its_route_calls(monkeypatch):
    monkeypatch.setenv("AGENT_MODEL", "claude-sonnet-5-5")
    get_settings.cache_clear()
    assert tracks._agent_model({"harness": "pi", "model": "verda:glm-5-4"}) == "glm-5-4"
    assert tracks._agent_model({"harness": "claude", "model": None}) == "claude-sonnet-5-5"
