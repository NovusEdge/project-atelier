import asyncio
import base64
import hashlib
import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app import media
from app.clients import boat
from app.db import get_engine
from app.main import app
from app.models import MediaRow
from app.schemas import Job

VIDEO = bytes(range(256)) * 3  # 768 bytes, several chunks at the test chunk size
FILES = {"exp/E1/out/angle_only.mp4": VIDEO, "exp/E2/out/full_state.mp4": b"\x00mp4"}


def _job(job_id: str, exp: str, path: str, data: bytes) -> dict:
    # finish_step hands over runlog.parse's dicts, not Job models: the first sim run's videos
    # were lost to "'dict' object has no attribute 'outputs'".
    return Job.model_validate(
        {
            "job_id": job_id,
            "experiment_id": exp,
            "kind": "cpu",
            "command": "bash sim.sh --render",
            "inputs": [],
            "started_at": "2026-12-03T14:00:00Z",
            "ended_at": "2026-12-03T14:01:00Z",
            "exit_code": 0,
            "gpu_seconds": 0,
            "log_path": f"logs/{job_id}.log",
            "outputs": [
                {"path": path, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
            ],
        }
    ).model_dump(mode="json")


@pytest.fixture
def vm(monkeypatch):
    async def exec_(sid, command, **kw):
        if "find exp" in command:
            return 0, "".join(f"{p}\n" for p in FILES)
        m = re.search(r"tail -c \+(\d+) /work/(\S+) \| head -c (\d+)", command)
        data = FILES[m[2]][int(m[1]) - 1 :][: int(m[3])]
        return 0, base64.b64encode(data).decode() + "\n"

    monkeypatch.setattr(boat, "exec", exec_)
    monkeypatch.setattr(media, "_CHUNK", 300)


def test_collect_copies_each_video_and_names_the_job_that_wrote_it(vm):
    # A later job of the same experiment lists every file in out/, its predecessor's video too.
    jobs = [
        _job("J4", "E1", "out/angle_only.mp4", VIDEO),
        _job("J5", "E1", "out/angle_only.mp4", VIDEO),
    ]
    videos = asyncio.run(media.collect("sid", jobs))
    by_name = {v.name: v for v in videos}
    assert by_name["angle_only.mp4"].content == VIDEO
    assert by_name["angle_only.mp4"].experiment_id == "E1"
    assert by_name["angle_only.mp4"].job_id == "J4"
    # A video no job lists as an output is kept, but without a job to cite.
    assert by_name["full_state.mp4"].job_id is None


def test_store_is_idempotent_and_lists_each_video_for_the_findings(database):
    videos = [media.Video("E1", "angle_only.mp4", "ab" * 32, "J4", VIDEO)]
    with TestClient(app):  # creates the tables
        for _ in range(2):  # DBOS replays a step that crashed after writing
            with Session(get_engine()) as s:
                listed = media.store(s, "p1", "r1", videos)
                s.commit()
        with Session(get_engine()) as s:
            assert s.query(MediaRow).count() == 1
    assert [m.model_dump() for m in listed] == [
        {
            "experiment_id": "E1",
            "name": "angle_only.mp4",
            "url": "/api/projects/p1/media/E1/angle_only.mp4",
            "sha256": "ab" * 32,
            "bytes": len(VIDEO),
            "job_id": "J4",
        }
    ]


@pytest.fixture
def client(database):
    with TestClient(app) as c:
        with Session(get_engine()) as s:
            s.add(
                MediaRow(
                    id="r1/E1/angle_only.mp4",
                    project_id="p1",
                    run_id="r1",
                    experiment_id="E1",
                    name="angle_only.mp4",
                    sha256=hashlib.sha256(VIDEO).hexdigest(),
                    job_id="J4",
                    content=VIDEO,
                )
            )
            s.commit()
        yield c


def test_video_is_served_whole_and_by_range(client):
    url = "/api/projects/p1/media/E1/angle_only.mp4"
    whole = client.get(url)
    assert whole.status_code == 200 and whole.content == VIDEO
    assert whole.headers["content-type"] == "video/mp4"
    part = client.get(url, headers={"Range": "bytes=10-19"})
    assert part.status_code == 206 and part.content == VIDEO[10:20]
    assert part.headers["content-range"] == f"bytes 10-19/{len(VIDEO)}"
    tail = client.get(url, headers={"Range": "bytes=700-"})
    assert tail.status_code == 206 and tail.content == VIDEO[700:]
    assert client.get(url, headers={"Range": "bytes=5000-"}).status_code == 416
    assert client.get("/api/projects/p1/media/E1/other.mp4").status_code == 404
