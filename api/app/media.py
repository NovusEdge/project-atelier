"""Videos a run rendered (exp/<id>/out/*.mp4), copied off the workspace at settle and served."""

import base64
import hashlib
import re
import shlex
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app import workspaces
from app.models import MediaRow
from app.schemas import Media
from app.workspaces import Workspace

MAX_FILES = 12
MAX_BYTES = 25_000_000
# Boat returns command output as text, so binary comes back base64-encoded in chunks.
_CHUNK = 3 * 262144
_EXPERIMENT_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_NAME_MAX = MediaRow.name.type.length
# The row id is "<run>/<experiment>/<name>": two slashes around the longest run id.
_ID_MAX = MediaRow.id.type.length - MediaRow.run_id.type.length - 2


def _fits_the_table(experiment_id: str, name: str) -> bool:
    """A video the agent named too long for its columns would fail the commit that settles the
    run, so it is skipped here."""
    return (
        _EXPERIMENT_ID.fullmatch(experiment_id) is not None
        and len(name) <= _NAME_MAX
        and len(experiment_id) + 1 + len(name) <= _ID_MAX
    )


@dataclass
class Video:
    experiment_id: str
    name: str
    sha256: str
    job_id: str | None
    content: bytes


async def read_bytes(ws: Workspace, rel: str, limit: int = MAX_BYTES) -> bytes:
    """A file under /work, byte for byte, or nothing when it is not there. It is read inside the
    track's container as the agent's user, so a symlink in the workspace cannot reach a file the
    agent could not. It stops once it holds more than `limit` bytes: the caller refuses a file
    that large and need not have it all."""
    out, path = b"", shlex.quote(f"/work/{rel}")
    while True:
        cmd = f"tail -c +{len(out) + 1} {path} 2>/dev/null | head -c {_CHUNK} | base64 -w0"
        code, text = await workspaces.exec(ws, cmd, timeout=60)
        workspaces.check_exec(ws, code, text)
        chunk = base64.b64decode(text.strip())
        out += chunk
        if len(chunk) < _CHUNK or len(out) > limit:
            return out


async def collect(ws: Workspace, jobs: list[dict]) -> list[Video]:
    """Each rendered video with the first job whose outputs list its sha256, if any.

    jobs are jobs.jsonl lines as runlog.parse returns them. A job lists the files it created or
    changed, so a video rewritten by a later job appears under it too; the first one wrote it.
    """
    # find exits 1 when the run made no exp/ folder, which is not an error.
    code, listing = await workspaces.exec(
        ws,
        "cd /work && { find exp -mindepth 3 -maxdepth 3 -path 'exp/*/out/*.mp4' -type f"
        " 2>/dev/null || true; }",
    )
    workspaces.check_exec(ws, code, listing)
    by_sha: dict[str, str] = {}
    for j in jobs:
        for o in j.get("outputs") or []:
            if o.get("sha256"):
                by_sha.setdefault(o["sha256"], j["job_id"])
    videos = []
    for rel in sorted(listing.splitlines())[:MAX_FILES]:
        _, experiment_id, _, name = rel.split("/", 3)
        if not _fits_the_table(experiment_id, name):
            continue
        content = await read_bytes(ws, rel)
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
        url = f"/api/runs/{run_id}/media/{v.experiment_id}/{v.name}"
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
