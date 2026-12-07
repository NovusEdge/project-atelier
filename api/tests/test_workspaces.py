import json

import httpx
import pytest

from app import workspaces
from app.clients import boat
from app.config import get_settings
from app.workspaces import Workspace

WS = Workspace("bx_1", "T1")


@pytest.fixture
def vm(monkeypatch):
    """Boat, faked: every command is recorded; `codes` answers a command containing a key with
    that exit code, `outputs` with that stdout."""
    commands: list[dict] = []
    codes: dict[str, int] = {}
    outputs: dict[str, str] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content) if req.content else {}
        if req.url.path.endswith("/commands"):
            commands.append(body)
            command = body["command"]
            code = next((c for k, c in codes.items() if k in command), 0)
            out = next((o for k, o in outputs.items() if k in command), "")
            return httpx.Response(200, json={"exitCode": code, "stdout": out})
        if req.method == "GET" and req.url.path.endswith("/sandboxes"):
            return httpx.Response(200, json={"sandboxes": [{"id": "bx_1"}, {"id": "bx_9"}]})
        if req.method == "DELETE":
            commands.append({"deleted": req.url.path.rsplit("/", 1)[-1]})
            return httpx.Response(200, json={})
        return httpx.Response(404, json={})

    monkeypatch.setattr(boat, "_transport", httpx.MockTransport(handler))
    monkeypatch.setenv("BOAT_BASE_SNAPSHOT", "atelier-ws-0123456789ab")
    monkeypatch.setenv("WORKSPACE_IMAGE", "atelier/workspace:0123456789ab")
    get_settings.cache_clear()
    return commands, codes, outputs


def test_a_workspace_is_a_capped_container_on_a_network_of_its_own():
    command = workspaces.start_command(WS, cpus=1.5, memory_gb=3, image="atelier/workspace:x")
    run = next(part for part in command.split("; ") if part.startswith("docker run"))
    for flag in (
        "--pull never",
        "--cpus 1.5",
        "--memory 3g",
        "--memory-swap 3g",
        "--network ws-T1",
        "--env-file /srv/atelier/T1/env",
        "-v /srv/atelier/T1/work:/work",
        "-v /srv/atelier/T1/opt:/opt/ph:ro",
        "atelier/workspace:x sleep infinity",
    ):
        assert flag in run, flag
    assert "docker network create ws-T1" in command
    assert command.endswith("docker exec -d -u ph ws-T1 /opt/ph/run.sh")
    assert command.startswith("set -e; ")
    # The token's file is root's alone on the VM; the agent's files are the agent's.
    assert "chmod 600 /srv/atelier/T1/env /srv/atelier/T1/opt/gpu-key" in command


async def test_start_uploads_the_bundle_and_starts_the_agent_once(vm):
    commands, codes, _ = vm
    codes["test -e /work/agent.jsonl"] = 1
    await workspaces.start(WS, b"bundle", cpus=1.5, memory_gb=3)
    assert "base64 -d > /srv/atelier/T1.tgz" in commands[1]["command"]
    assert commands[2]["command"].endswith("docker exec -d -u ph ws-T1 /opt/ph/run.sh")
    codes["test -e /work/agent.jsonl"] = 0  # the agent has written its first line
    await workspaces.start(WS, b"bundle", cpus=1.5, memory_gb=3)
    assert len(commands) == 4  # only the check ran again


async def test_a_tracks_files_are_read_inside_its_container_as_the_agent(vm):
    commands, _, outputs = vm
    outputs["tail -c"] = '{"type": "step"}\n'
    assert await workspaces.read_file(WS, "/work/events.jsonl", 10) == b'{"type": "step"}\n'
    (sent,) = commands
    # A symlink in the workspace then reaches only what the agent could: never the VM's env files
    # or another track's folder, which are not in this container.
    assert sent["user"] == "root"
    assert sent["command"].startswith("docker exec -u ph ws-T1 sh -c ")
    assert "tail -c +11 /work/events.jsonl" in sent["command"]


async def test_a_vm_opens_from_the_snapshot_with_none_of_the_accounts_secrets(monkeypatch):
    sent = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "POST":
            sent.append(json.loads(req.content))
            return httpx.Response(202, json={"sandbox": {"id": "bx_2"}})
        return httpx.Response(200, json={"sandbox": {"state": "ready"}})

    monkeypatch.setattr(boat, "_transport", httpx.MockTransport(handler))
    monkeypatch.setenv("BOAT_BASE_SNAPSHOT", "atelier-ws-0123456789ab")
    monkeypatch.setenv("WORKSPACE_IMAGE", "atelier/workspace:0123456789ab")
    get_settings.cache_clear()
    assert await workspaces.create_vm("r1", "V1", "large") == "bx_2"
    assert sent == [
        {
            "ttlSeconds": 3600,
            "type": "large",
            "noEnv": True,
            "from": "atelier-ws-0123456789ab",
            "labels": {"atelier-run": "r1", "atelier-vm": "V1"},
        }
    ]


async def test_no_vm_opens_without_the_snapshot_and_the_image(monkeypatch):
    monkeypatch.setenv("BOAT_BASE_SNAPSHOT", "")
    get_settings.cache_clear()
    with pytest.raises(workspaces.WorkspaceError, match="BOAT_BASE_SNAPSHOT"):
        await workspaces.create_vm("r1", "V1", "default")


async def test_bringing_up_a_vm_sends_the_script_to_root_with_the_image(vm):
    commands, _, _ = vm
    await workspaces.bring_up_vm("bx_1")
    sent = commands[0]
    assert sent["command"] == "bash -s -- atelier/workspace:0123456789ab"
    assert sent["user"] == "root"
    assert sent["timeoutSeconds"] == 180
    assert sent["stdin"] == workspaces.VM_UP.read_text()


async def test_a_failed_bring_up_raises_and_starts_nothing(vm):
    commands, codes, _ = vm
    codes["bash -s"] = 1
    with pytest.raises(workspaces.WorkspaceError, match="bringing up the VM failed"):
        await workspaces.bring_up_vm("bx_1")
    assert [c["command"] for c in commands] == ["bash -s -- atelier/workspace:0123456789ab"]


async def test_a_vm_without_the_image_is_refused(vm):
    _, codes, _ = vm
    codes["docker image inspect"] = 1
    with pytest.raises(workspaces.WorkspaceError, match="not on the VM"):
        await workspaces.bring_up_vm("bx_1")


async def test_sweep_deletes_every_sandbox_labelled_with_the_run(vm):
    commands, _, _ = vm
    assert await workspaces.sweep("r1") == ["bx_1", "bx_9"]
    assert commands == [{"deleted": "bx_1"}, {"deleted": "bx_9"}]


async def test_sweep_goes_on_past_a_sandbox_that_will_not_delete(vm, monkeypatch):
    commands, _, _ = vm
    real_stop = boat.stop

    async def stop(sandbox_id):
        if sandbox_id == "bx_1":
            raise RuntimeError("409: already being deleted")
        await real_stop(sandbox_id)

    monkeypatch.setattr(boat, "stop", stop)
    assert await workspaces.sweep("r1") == ["bx_9"]
    assert commands == [{"deleted": "bx_9"}]


async def test_stopping_an_agent_keeps_its_container_for_the_reads(vm):
    commands, _, _ = vm
    await workspaces.stop_agent(WS)
    (sent,) = commands
    assert sent["command"].startswith("docker exec ws-T1 sh -c ")
    assert "pkill -TERM -u ph" in sent["command"] and "docker rm" not in sent["command"]


async def test_reading_from_a_container_that_is_gone_is_an_error(vm):
    _, codes, _ = vm
    codes["docker exec -u ph"] = 1
    with pytest.raises(workspaces.WorkspaceError, match="cannot read in workspace T1"):
        await workspaces.read_file(WS, "/work/events.jsonl", 0)
