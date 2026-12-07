"""Workspaces: one container per track on a sandbox VM.

A VM is a Boat sandbox made from BOAT_BASE_SNAPSHOT, which holds Docker and the workspace image as
a file. A track's workspace is a container from WORKSPACE_IMAGE with its own CPU and memory limit
and a bridge network of its own, so workspaces on one VM cannot reach each other. Its files sit on
the VM under /srv/atelier/<track>/: work/ is the container's /work, opt/ its /opt/ph (read only),
and env the track's environment, token included, which only root on the VM reads.

The container's first process is `sleep infinity`; the agent runs beside it as ph through `docker
exec`. The container outlives its agent, so the API reads a track's files from inside it, as ph,
after the agent has ended: a symlink in the workspace then reaches only what the agent could,
never the env files on the VM or another track's folder.
"""

import shlex
from dataclasses import dataclass
from pathlib import Path

import structlog

from app.clients import boat
from app.config import get_settings

log = structlog.get_logger()

ROOT = "/srv/atelier"
AGENT_UID = 1001  # ph in infra/sandbox/workspace/Dockerfile
READ_CHUNK = 262144
STOP_GRACE_S = 10
VM_UP = Path(__file__).resolve().parents[2] / "infra" / "sandbox" / "vm-up.sh"
VM_UP_TIMEOUT_S = 180  # loading the image takes 20 to 35 s


@dataclass(frozen=True)
class Workspace:
    sandbox_id: str
    track: str

    @property
    def container(self) -> str:
        return f"ws-{self.track}"

    @property
    def folder(self) -> str:
        return f"{ROOT}/{self.track}"


class WorkspaceError(Exception):
    pass


def _names() -> tuple[str, str]:
    st = get_settings()
    if not (st.boat_base_snapshot and st.workspace_image):
        raise WorkspaceError(
            "BOAT_BASE_SNAPSHOT and WORKSPACE_IMAGE must both be set; "
            "infra/sandbox/snapshot.py build makes them"
        )
    return st.boat_base_snapshot, st.workspace_image


async def create_vm(run_id: str, vm_id: str, size: str) -> str:
    snapshot, _ = _names()
    labels = {"atelier-run": run_id, "atelier-vm": vm_id}
    return await boat.create(labels, snapshot=snapshot, size=size)


async def bring_up_vm(sandbox_id: str) -> None:
    """Prepares a new VM: loads the image from the snapshot's file and shuts containers out of the
    VM itself (infra/sandbox/vm-up.sh, run as root). No container starts on a VM before this
    returns. Safe to repeat."""
    _, image = _names()
    code, out = await boat.exec(
        sandbox_id,
        f"bash -s -- {shlex.quote(image)}",
        stdin=VM_UP.read_text(),
        timeout=VM_UP_TIMEOUT_S,
    )
    if code != 0:
        raise WorkspaceError(f"bringing up the VM failed (exit {code}): {out[-300:]}")
    code, out = await boat.exec(
        sandbox_id, f"docker image inspect {shlex.quote(image)} >/dev/null", timeout=60
    )
    if code != 0:
        raise WorkspaceError(f"{image} is not on the VM: {out[-200:]}")


async def close_vm(sandbox_id: str) -> None:
    await boat.stop(sandbox_id)


async def sweep(run_id: str) -> list[str]:
    """Deletes every sandbox labelled with the run, one that a crash left unrecorded included.
    Returns the ids it deleted. A sandbox Boat refuses to delete, such as one already being
    deleted, is logged and skipped so it cannot keep the sweep from the ones after it."""
    deleted = []
    for sandbox_id in await boat.labelled(f"atelier-run={run_id}"):
        try:
            await boat.stop(sandbox_id)
        except Exception:  # noqa: BLE001 - Boat's TTL deletes it within the hour
            log.warning("deleting a sandbox failed", sandbox=sandbox_id, exc_info=True)
            continue
        deleted.append(sandbox_id)
    return deleted


def start_command(ws: Workspace, *, cpus: float, memory_gb: int, image: str) -> str:
    """Unpacks the track's bundle, uploaded beside its folder, and starts its container and agent.
    A container or network left by an attempt that died part way is removed first."""
    d, c = ws.folder, ws.container
    return "; ".join(
        [
            "set -e",
            f"docker rm -f {c} >/dev/null 2>&1 || true",
            f"docker network rm {c} >/dev/null 2>&1 || true",
            f"rm -rf {d}",
            f"mkdir -p {d}",
            f"tar -xzf {d}.tgz -C {d}",
            f"rm -f {d}.tgz",
            f"chown -R {AGENT_UID}:{AGENT_UID} {d}/work {d}/opt/gpu-key",
            f"chmod 600 {d}/env {d}/opt/gpu-key",
            f"docker network create {c} >/dev/null",
            f"docker run -d --init --pull never --name {c} --network {c} --cpus {cpus:g}"
            f" --memory {memory_gb}g --memory-swap {memory_gb}g --pids-limit 4096"
            f" --env-file {d}/env -v {d}/work:/work -v {d}/opt:/opt/ph:ro"
            f" {shlex.quote(image)} sleep infinity >/dev/null",
            f"docker exec -d -u ph {c} /opt/ph/run.sh",
        ]
    )


async def start(ws: Workspace, bundle: bytes, *, cpus: float, memory_gb: int) -> None:
    """Starts the track's agent. Safe to repeat: run.sh's first line creates /work/agent.jsonl, and
    a repeat that finds it changes nothing."""
    _, image = _names()
    code, _ = await boat.exec(
        ws.sandbox_id, f"docker exec {ws.container} test -e /work/agent.jsonl", timeout=30
    )
    if code == 0:
        return
    await boat.upload(ws.sandbox_id, f"{ws.folder}.tgz", bundle)
    command = start_command(ws, cpus=cpus, memory_gb=memory_gb, image=image)
    code, out = await boat.exec(ws.sandbox_id, command, timeout=120)
    if code != 0:
        raise WorkspaceError(f"workspace {ws.track} did not start (exit {code}): {out[-300:]}")


async def stop_agent(ws: Workspace) -> None:
    """Ends every process of the agent's user and keeps the container, so its files can still be
    read from inside it. run.sh's exit trap writes the run's done line as it goes."""
    script = f"pkill -TERM -u ph || true; sleep {STOP_GRACE_S}; pkill -KILL -u ph || true"
    await boat.exec(
        ws.sandbox_id,
        f"docker exec {ws.container} sh -c {shlex.quote(script)}",
        timeout=STOP_GRACE_S + 30,
    )


async def remove(ws: Workspace) -> None:
    """Frees the track's CPU and memory on its VM. Its folder stays until the VM is deleted."""
    c = ws.container
    await boat.exec(
        ws.sandbox_id,
        f"docker rm -f {c} >/dev/null 2>&1; docker network rm {c} >/dev/null 2>&1; true",
        timeout=60,
    )


async def exec(ws: Workspace, command: str, timeout: int = 30) -> tuple[int, str]:
    """Runs `command` inside the track's container as the agent's user."""
    return await boat.exec(
        ws.sandbox_id,
        f"docker exec -u ph {ws.container} sh -c {shlex.quote(command)}",
        timeout=timeout,
    )


def check_exec(ws: Workspace, code: int, out: str) -> None:
    """A read inside the container exits 0 even when the file is missing, so a nonzero code means
    docker could not run it: the container is stopped or gone."""
    if code != 0:
        raise WorkspaceError(f"cannot read in workspace {ws.track} (exit {code}): {out[-200:]}")


async def read_file(ws: Workspace, path: str, offset: int, limit: int = READ_CHUNK) -> bytes:
    code, out = await exec(
        ws, f"tail -c +{offset + 1} {shlex.quote(path)} 2>/dev/null | head -c {limit}"
    )
    check_exec(ws, code, out)
    return out.encode()


async def read_all(ws: Workspace, path: str) -> bytes:
    out = b""
    while True:
        chunk = await read_file(ws, path, len(out))
        out += chunk
        if len(chunk) < READ_CHUNK:
            return out
