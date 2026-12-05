"""Videos a run rendered (exp/<id>/out/*.mp4), copied off the VM at settle and served."""

import base64
import hashlib
import shlex
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.clients import boat
from app.models import MediaRow
from app.schemas import Media

MAX_FILES = 12
MAX_BYTES = 25_000_000
# Boat returns command output as text, so binary comes back base64-encoded in chunks.
_CHUNK = 3 * 262144


@dataclass
class Video:
    experiment_id: str
    name: str
    sha256: str
    job_id: str | None
    content: bytes


async def _read(sid: str, rel: str) -> bytes:
    out, path = b"", shlex.quote(f"/work/{rel}")
    while True:
        cmd = f"tail -c +{len(out) + 1} {path} | head -c {_CHUNK} | base64 -w0"
        _, text = await boat.exec(sid, cmd, timeout=60)
        chunk = base64.b64decode(text.strip())
        out += chunk
        if len(chunk) < _CHUNK or len(out) > MAX_BYTES:
            return out


async def collect(sid: str, jobs: list[dict]) -> list[Video]:
    """Each rendered video with the first job whose outputs list its sha256, if any.

    jobs are jobs.jsonl lines as runlog.parse returns them. Every job lists all of out/, so a
    video also appears under later jobs of its experiment; the first one wrote it.
    """
    _, listing = await boat.exec(
        sid, "cd /work && find exp -mindepth 3 -maxdepth 3 -path 'exp/*/out/*.mp4' -type f"
    )
    by_sha: dict[str, str] = {}
    for j in jobs:
        for o in j.get("outputs") or []:
            if o.get("sha256"):
                by_sha.setdefault(o["sha256"], j["job_id"])
    videos = []
    for rel in sorted(listing.splitlines())[:MAX_FILES]:
        _, experiment_id, _, name = rel.split("/", 3)
        content = await _read(sid, rel)
        if len(content) > MAX_BYTES:
            continue
        sha = hashlib.sha256(content).hexdigest()
        videos.append(Video(experiment_id, name, sha, by_sha.get(sha), content))
    return videos


def store(s: Session, project_id: str, run_id: str, videos: list[Video]) -> list[Media]:
    """Upserts by run, experiment and name, so a replayed settle step writes each video once."""
    listed = []
    for v in videos:
        s.merge(
            MediaRow(
                id=f"{run_id}/{v.experiment_id}/{v.name}",
                project_id=project_id,
                run_id=run_id,
                experiment_id=v.experiment_id,
                name=v.name,
                sha256=v.sha256,
                job_id=v.job_id,
                content=v.content,
            )
        )
        url = f"/api/projects/{project_id}/media/{v.experiment_id}/{v.name}"
        listed.append(
            Media(
                experiment_id=v.experiment_id,
                name=v.name,
                url=url,
                sha256=v.sha256,
                bytes=len(v.content),
                job_id=v.job_id,
            )
        )
    return listed
