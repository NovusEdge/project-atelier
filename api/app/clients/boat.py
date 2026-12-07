"""Boat sandbox calls. Paths and fields are the ones the Boat spike verified."""

import asyncio
import base64
import shlex
import time

import httpx

from app.config import get_settings

_transport: httpx.AsyncBaseTransport | None = None  # tests inject a MockTransport
_POLL_SLEEP = 2
# A VM made from the workspace snapshot answered its first exec 2.9 to 3.5 s after create, over
# three runs. Three times that is under the 60 s floor, which a fresh VM needs.
_READY_TIMEOUT = 60
_UPLOAD_MAX = 3_500_000  # base64 grows it by a third; Boat caps stdin at 5 MB


def _client() -> httpx.AsyncClient:
    st = get_settings()
    return httpx.AsyncClient(
        base_url=st.boat_api_base,
        headers={"Authorization": f"Bearer {st.boat_api_key.get_secret_value()}"},
        timeout=40,
        transport=_transport,
    )


async def create(labels: dict[str, str], *, snapshot: str = "", size: str = "default") -> str:
    """A sandbox of Boat's `size`, from the saved `snapshot` when one is named. noEnv keeps every
    secret attached to the Boat account out of it."""
    payload: dict = {"ttlSeconds": 3600, "labels": labels, "type": size, "noEnv": True}
    if snapshot:
        payload["from"] = snapshot
    async with _client() as c:
        r = await c.post("/sandboxes", json=payload)
        r.raise_for_status()
        sid = r.json()["sandbox"]["id"]
        deadline = time.monotonic() + _READY_TIMEOUT
        while True:
            r = await c.get(f"/sandboxes/{sid}")
            r.raise_for_status()
            if r.json()["sandbox"]["state"] in ("ready", "idle", "running"):
                return sid
            if time.monotonic() >= deadline:
                raise TimeoutError(f"sandbox {sid} not ready after {_READY_TIMEOUT}s")
            await asyncio.sleep(_POLL_SLEEP)


async def labelled(label: str) -> list[str]:
    """The ids of the sandboxes that carry `label`, written key=value."""
    async with _client() as c:
        r = await c.get("/sandboxes", params={"label": label, "limit": 200})
        r.raise_for_status()
        return [box["id"] for box in r.json()["sandboxes"]]


async def _command(sid: str, payload: dict) -> dict:
    async with _client() as c:
        # The client's 40 s would cut off a command that is allowed longer; the margin covers
        # Boat's own overhead around the command.
        wait = payload.get("timeoutSeconds", 30) + 15
        r = await c.post(f"/sandboxes/{sid}/commands", json=payload, timeout=max(wait, 40))
        r.raise_for_status()
        return r.json()


async def exec(
    sid: str,
    command: str,
    *,
    user: str = "root",
    env: dict | None = None,
    stdin: str | None = None,
    timeout: int = 30,
) -> tuple[int, str]:
    payload: dict = {"command": command, "user": user, "timeoutSeconds": timeout}
    if env:
        payload["env"] = env
    if stdin is not None:
        payload["stdin"] = stdin
    out = await _command(sid, payload)
    return out["exitCode"], out.get("stdout", "")


async def upload(sid: str, path: str, data: bytes) -> None:
    if len(data) > _UPLOAD_MAX:
        raise ValueError(f"{len(data)} bytes exceeds the {_UPLOAD_MAX} byte upload limit")
    p = shlex.quote(path)
    code, _ = await exec(
        sid, f"mkdir -p $(dirname {p}) && base64 -d > {p}", stdin=base64.b64encode(data).decode()
    )
    if code != 0:
        raise RuntimeError(f"upload to {path} failed with exit code {code}")


async def desktop_url(sid: str) -> str | None:
    async with _client() as c:
        for attempt in range(5):
            r = await c.post(f"/sandboxes/{sid}/desktop", params={"vnc": 1})
            r.raise_for_status()
            if url := r.json().get("desktopUrl"):
                return url
            if attempt < 4:
                await asyncio.sleep(_POLL_SLEEP)
    return None


async def stop(sid: str) -> None:
    async with _client() as c:
        r = await c.delete(f"/sandboxes/{sid}", headers={"X-Ascii-Confirm-Delete": sid})
        if r.status_code != 404:
            r.raise_for_status()
