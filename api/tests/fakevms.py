"""Boat VMs and workspaces, faked at the functions of app.workspaces. Files are bytes by
(track, path); a test writes them where the agent would."""

import base64
import json
import re

from app import workspaces

NAMES = ("create_vm", "bring_up_vm", "close_vm", "sweep", "start", "stop_agent", "remove", "exec",
         "read_file", "read_all")  # fmt: skip
# What media.read_bytes and workspaces.read_file send: an offset, a path, a length, maybe base64.
READ = re.compile(r"tail -c \+(\d+) (\S+) 2>/dev/null \| head -c (\d+)( \| base64 -w0)?")


class FakeVms:
    def __init__(self) -> None:
        self.created: list[tuple[str, str, str]] = []
        self.started: list[tuple[str, str, float, int]] = []
        self.stopped: list[str] = []
        self.removed: list[str] = []
        self.closed: list[str] = []
        self.labelled: list[str] = []
        self.files: dict[tuple[str, str], bytes] = {}
        self.fail_check = False

    def install(self, monkeypatch) -> None:
        for name in NAMES:
            monkeypatch.setattr(workspaces, name, getattr(self, name))

    def write(self, track: str, name: str, *records: dict) -> None:
        key = (track, f"/work/{name}")
        lines = "".join(json.dumps(r) + "\n" for r in records).encode()
        self.files[key] = self.files.get(key, b"") + lines

    async def create_vm(self, run_id: str, vm_id: str, size: str) -> str:
        self.created.append((run_id, vm_id, size))
        self.labelled.append(f"bx_{vm_id}")
        return f"bx_{vm_id}"

    async def bring_up_vm(self, sandbox_id: str) -> None:
        if self.fail_check:
            raise workspaces.WorkspaceError("atelier/workspace:x is not on the VM")

    async def close_vm(self, sandbox_id: str) -> None:
        self.closed.append(sandbox_id)

    async def sweep(self, run_id: str) -> list[str]:
        left = [s for s in self.labelled if s not in self.closed]
        self.closed += left
        return left

    async def start(self, ws, bundle: bytes, *, cpus: float, memory_gb: int) -> None:
        self.started.append((ws.track, ws.sandbox_id, cpus, memory_gb))

    async def stop_agent(self, ws) -> None:
        self.stopped.append(ws.track)

    async def remove(self, ws) -> None:
        self.removed.append(ws.track)

    async def exec(self, ws, command: str, timeout: int = 30) -> tuple[int, str]:
        m = READ.search(command)
        if m is None:
            return 0, ""
        data = self.files.get((ws.track, m[2]), b"")[int(m[1]) - 1 :][: int(m[3])]
        return 0, base64.b64encode(data).decode() if m[4] else data.decode()

    async def read_file(self, ws, path: str, offset: int, limit: int = 262144) -> bytes:
        return self.files.get((ws.track, path), b"")[offset : offset + limit]

    async def read_all(self, ws, path: str) -> bytes:
        return self.files.get((ws.track, path), b"")
