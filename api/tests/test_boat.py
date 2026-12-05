import base64
import json

import httpx
import pytest

from app.clients import boat


@pytest.fixture
def calls(monkeypatch):
    """Install a MockTransport; `answers` maps (method, path) to (status, body) served in order."""
    log: list[httpx.Request] = []
    answers: dict[tuple[str, str], list] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        log.append(req)
        queue = answers.get((req.method, req.url.path))
        if queue is None:
            return httpx.Response(404, json={"ok": False})
        status, body = queue.pop(0) if len(queue) > 1 else queue[0]
        return httpx.Response(status, json=body)

    monkeypatch.setattr(boat, "_transport", httpx.MockTransport(handler))
    monkeypatch.setattr(boat, "_POLL_SLEEP", 0)
    monkeypatch.setenv("BOAT_API_KEY", "k-secret")
    monkeypatch.setenv("BOAT_API_BASE", "https://boat.test/api/v1")
    return log, answers


def body(req: httpx.Request) -> dict:
    return json.loads(req.content)


async def test_create_posts_labels_then_polls_until_ready(calls):
    log, answers = calls
    answers[("POST", "/api/v1/sandboxes")] = [
        (202, {"sandbox": {"id": "bx_1", "state": "provisioning"}})
    ]
    answers[("GET", "/api/v1/sandboxes/bx_1")] = [
        (200, {"sandbox": {"state": "provisioning"}}),
        (200, {"sandbox": {"state": "idle"}}),
    ]
    assert await boat.create({"project": "p1"}) == "bx_1"
    assert [(r.method, r.url.path) for r in log] == [
        ("POST", "/api/v1/sandboxes"),
        ("GET", "/api/v1/sandboxes/bx_1"),
        ("GET", "/api/v1/sandboxes/bx_1"),
    ]
    assert body(log[0]) == {"ttlSeconds": 3600, "labels": {"project": "p1"}}
    assert log[0].headers["authorization"] == "Bearer k-secret"


async def test_create_gives_up_when_never_ready(calls, monkeypatch):
    log, answers = calls
    monkeypatch.setattr(boat, "_READY_TIMEOUT", 0)
    answers[("POST", "/api/v1/sandboxes")] = [(202, {"sandbox": {"id": "bx_1"}})]
    answers[("GET", "/api/v1/sandboxes/bx_1")] = [(200, {"sandbox": {"state": "provisioning"}})]
    with pytest.raises(TimeoutError):
        await boat.create({})


async def test_exec_sends_command_fields_and_returns_exit_and_stdout(calls):
    log, answers = calls
    answers[("POST", "/api/v1/sandboxes/bx_1/commands")] = [
        (200, {"exitCode": 3, "stdout": "hi\n"})
    ]
    out = await boat.exec("bx_1", "echo hi", env={"A": "1"}, stdin="in", timeout=9)
    assert out == (3, "hi\n")
    assert body(log[0]) == {
        "command": "echo hi",
        "user": "root",
        "timeoutSeconds": 9,
        "env": {"A": "1"},
        "stdin": "in",
    }


async def test_exec_omits_unset_env_and_stdin(calls):
    log, answers = calls
    answers[("POST", "/api/v1/sandboxes/bx_1/commands")] = [(200, {"exitCode": 0, "stdout": ""})]
    await boat.exec("bx_1", "true")
    assert body(log[0]) == {"command": "true", "user": "root", "timeoutSeconds": 30}


async def test_start_detached_returns_process_id(calls):
    log, answers = calls
    answers[("POST", "/api/v1/sandboxes/bx_1/commands")] = [
        (200, {"type": "command.started", "processId": "proc_9"})
    ]
    assert await boat.start_detached("bx_1", "sleep 5", user="ph", env={"K": "v"}) == "proc_9"
    assert body(log[0]) == {"command": "sleep 5", "user": "ph", "detached": True, "env": {"K": "v"}}


async def test_read_file_runs_tail_head_as_root_and_returns_bytes(calls):
    log, answers = calls
    answers[("POST", "/api/v1/sandboxes/bx_1/commands")] = [
        (200, {"exitCode": 0, "stdout": "héllo"})
    ]
    assert await boat.read_file("bx_1", "/work/events.jsonl", 10, 100) == "héllo".encode()
    sent = body(log[0])
    assert sent["command"] == "tail -c +11 /work/events.jsonl 2>/dev/null | head -c 100"
    assert sent["user"] == "root"


async def test_upload_pipes_base64_through_stdin(calls):
    log, answers = calls
    answers[("POST", "/api/v1/sandboxes/bx_1/commands")] = [(200, {"exitCode": 0, "stdout": ""})]
    await boat.upload("bx_1", "/work/a/plan.json", b"\x00\xffdata")
    sent = body(log[0])
    assert (
        sent["command"] == "mkdir -p $(dirname /work/a/plan.json) && base64 -d > /work/a/plan.json"
    )
    assert base64.b64decode(sent["stdin"]) == b"\x00\xffdata"
    assert sent["user"] == "root"


async def test_upload_rejects_over_3_5_mb(calls):
    with pytest.raises(ValueError):
        await boat.upload("bx_1", "/work/big", b"x" * 3_500_001)


async def test_upload_raises_when_the_command_fails(calls):
    log, answers = calls
    answers[("POST", "/api/v1/sandboxes/bx_1/commands")] = [(200, {"exitCode": 1, "stdout": ""})]
    with pytest.raises(RuntimeError):
        await boat.upload("bx_1", "/work/x", b"x")


async def test_desktop_url_retries_while_provisioning(calls):
    log, answers = calls
    answers[("POST", "/api/v1/sandboxes/bx_1/desktop")] = [
        (200, {"type": "desktop.provisioning", "provisioning": True}),
        (200, {"type": "desktop.url", "desktopUrl": "https://vnc.test/x"}),
    ]
    assert await boat.desktop_url("bx_1") == "https://vnc.test/x"
    assert [r.url.query for r in log] == [b"vnc=1", b"vnc=1"]


async def test_desktop_url_none_after_five_tries(calls):
    log, answers = calls
    answers[("POST", "/api/v1/sandboxes/bx_1/desktop")] = [(200, {"provisioning": True})]
    assert await boat.desktop_url("bx_1") is None
    assert len(log) == 5


async def test_stop_deletes_with_confirm_header_and_ignores_404(calls):
    log, answers = calls
    answers[("DELETE", "/api/v1/sandboxes/bx_1")] = [(202, {"type": "sandbox.deleting"})]
    await boat.stop("bx_1")
    assert log[0].headers["x-ascii-confirm-delete"] == "bx_1"
    await boat.stop("bx_gone")  # unmocked path answers 404
