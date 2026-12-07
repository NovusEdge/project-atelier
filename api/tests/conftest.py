import json
import shutil
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, event
from sqlalchemy.orm import Session
from starlette.testclient import httpx  # whichever of httpx and httpx2 the TestClient uses

from app import tracks
from app.config import get_settings
from app.db import Base, get_engine
from app.models import ProjectRow, RunRow, SessionRow, SourceRow, TrackRow
from app.schemas import Hypothesis, Limits, Plan, PlannedExperiment, PlannedTrack, PlannedVm
from app.webcache import store_text


@event.listens_for(Engine, "connect")
def _enforce_foreign_keys(dbapi_connection, _record):
    """SQLite ignores foreign keys unless asked; Postgres refuses a child inserted before its
    parent, and only enforcement here catches that."""
    if isinstance(dbapi_connection, sqlite3.Connection):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")


OWNER = ("owner", "test")


class _OwnerLogin(httpx.Auth):
    """The owner's Basic login on a request with no Authorization or x-api-key of its own, so a
    test that sends a track's token reaches the route as that track."""

    def auth_flow(self, request):
        if "authorization" not in request.headers and "x-api-key" not in request.headers:
            request.headers["Authorization"] = httpx.BasicAuth(*OWNER)._auth_header
        yield request


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path, monkeypatch):
    """Keep a developer's .env and shell out of every test.

    Settings reads `.env` relative to the working directory, so each test runs
    from an empty one. Tests that need a setting use `monkeypatch.setenv`.
    """
    monkeypatch.chdir(tmp_path)
    for name in ("APP_ENV", "DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DBOS_ENABLED", "false")
    monkeypatch.setenv("OWNER_PASSWORD", OWNER[1])
    # Every TestClient is the owner unless a test says otherwise (`auth=None`).
    plain_init = TestClient.__init__

    def logged_in_init(self, *args, **kwargs):
        plain_init(self, *args, **kwargs)
        self.auth = _OwnerLogin()

    monkeypatch.setattr(TestClient, "__init__", logged_in_init)
    get_settings.cache_clear()
    get_engine.cache_clear()
    yield
    get_settings.cache_clear()
    get_engine.cache_clear()


@pytest.fixture
def database(tmp_path, monkeypatch):
    """A SQLite file, so the CLI, the API's worker threads and the test see one database."""
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'kit.db'}")


@pytest.fixture
def net(monkeypatch):
    """A fake PLC directory and PDSes behind every AT Protocol call the API makes."""
    from fakenet import PLC, FakeNet, Transport

    from app.net import atproto

    fake = FakeNet()
    monkeypatch.setattr(atproto, "_transport", Transport(fake.handler))
    monkeypatch.setenv("PLC_URL", PLC)
    monkeypatch.setenv("ALLOW_PRIVATE_NETWORK", "true")
    get_settings.cache_clear()
    return fake


FIXTURE_RUNS = Path(__file__).resolve().parents[2] / "fixtures" / "runs"
TEST_RUN = "2026-12-01-example-test"
NODE_DID = "did:plc:node0000000000000000000000"
PUBLISHER = "did:plc:publisher00000000000000000"


@pytest.fixture
def licensed_run(tmp_path) -> Path:
    """The example test run with a licence and NODE_DID, as a node holds it once licensed."""
    dest = tmp_path / "runs" / TEST_RUN
    shutil.copytree(FIXTURE_RUNS / TEST_RUN, dest)
    bundle = json.loads((dest / "bundle.json").read_text())
    (dest / "bundle.json").write_text(
        json.dumps(bundle | {"license": "CC-BY-4.0", "node": NODE_DID}, indent=1) + "\n"
    )
    return dest


@pytest.fixture
def registry(tmp_path, monkeypatch, database, net):
    """The API in registry mode, with a mirror folder and a trusted list naming NODE_DID."""
    from fastapi.testclient import TestClient

    from app.main import create_app
    from app.net import registry as registry_module

    registry_module._index_hits.clear()
    trusted = tmp_path / "trusted-nodes.json"
    trusted.write_text(
        json.dumps({"schema_version": 1, "nodes": [{"did": NODE_DID, "name": "Test node"}]})
    )
    monkeypatch.setenv("MODE", "registry")
    monkeypatch.setenv("MIRROR_DIR", str(tmp_path / "mirror"))
    monkeypatch.setenv("TRUSTED_NODES_FILE", str(trusted))
    get_settings.cache_clear()
    with TestClient(create_app()) as client:
        yield client


def publish_and_index(registry, net, run_dir: Path, attest: bool = True, **over):
    """Publishes a run into the fake network, attests it from NODE_DID, and indexes it."""
    from app.net import atproto

    for did in (PUBLISHER, NODE_DID):
        if did not in net.accounts:
            net.account(did)
    uri, cid = net.publish_run(PUBLISHER, run_dir, **over)
    if attest:
        net.attest_run(NODE_DID, uri, cid)
    assert registry.post("/api/index", json={"uri": uri, "cid": cid}).json() == {
        "state": "accepted"
    }
    return atproto.parse_uri(uri)


PLAN = Plan(
    intent="Find whether fine-tuning beats the base model, by exact match.",
    hypotheses=[Hypothesis(id="H1", text="Fine-tuning beats the base model.")],
    experiments=[
        PlannedExperiment(
            id="E1", hypothesis_id="H1", title="rank 16", measures="exact_match", est_gpu_minutes=3
        )
    ],
    vms=[PlannedVm(id="V1", reason="One VM.")],
    tracks=[
        PlannedTrack(
            id="T1", title="The whole plan", brief="Run every experiment of the plan.",
            experiments=["E1"], vm="V1", cpus=3, memory_gb=6, gpu_shares=4, reason="One track.",
        )
    ],
    limits=Limits(gpu_budget_seconds=276),
)  # fmt: skip


def add_run(
    status: str = "running", plan: dict | None = None, ids=("p1", "s1", "r1")
) -> tuple[str, str, str]:
    """A project with one session and one run, written straight to the database."""
    pid, sid, rid = ids
    plan = plan or PLAN.model_dump(mode="json")
    Base.metadata.create_all(get_engine())  # a test with only `database` has no tables yet
    with Session(get_engine()) as s:
        if s.get(ProjectRow, pid) is None:
            s.add(ProjectRow(id=pid, name="On rank"))
        if s.get(SessionRow, sid) is None:
            s.add(SessionRow(id=sid, project_id=pid, title="", model="verda:glm-5-4"))
        s.flush()
        s.add(
            RunRow(
                id=rid,
                project_id=pid,
                session_id=sid,
                question=plan["intent"],
                plan=plan,
                status=status,
                gpu_budget_seconds=plan["limits"]["gpu_budget_seconds"],
                started_at=datetime.now(UTC),
            )
        )
        s.flush()
        tracks.create_compute(s, rid, plan)
        s.flush()
        first = s.get(TrackRow, (rid, "T1"))
        if first is not None:
            first.token = "t" * 48
            first.status = "running" if status in ("starting", "running") else "ended"
        s.commit()
    return pid, sid, rid


def add_source(project_id: str, sid: str, text: str, depth: str = "full") -> None:
    info = {"id": sid, "url": f"https://example.org/{sid}", "title": sid, "claim": "", "method": "",
            "key_numbers": "", "quote": "", "read_depth": depth}  # fmt: skip
    with Session(get_engine()) as s:
        digest = store_text(s, text)
        s.add(
            SourceRow(project_id=project_id, id=sid, url=info["url"], info=info, text_sha256=digest)
        )
        s.commit()
