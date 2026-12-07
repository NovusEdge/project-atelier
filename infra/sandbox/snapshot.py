"""Builds the workspace image on a Boat VM and saves that VM as the snapshot every sandbox VM
starts from, or checks a VM made from it. Reads BOAT_API_KEY (and BOAT_API_BASE).

  uv run --with httpx infra/sandbox/snapshot.py build    prints BOAT_BASE_SNAPSHOT=... and WORKSPACE_IMAGE=...
  uv run --with httpx infra/sandbox/snapshot.py check SNAPSHOT IMAGE    times a VM from it and runs workspace-check.sh

The snapshot holds the image as /opt/atelier-ws/image.tar.gz, not in Docker's own store: a saved
snapshot keeps files under /opt but not what Docker wrote to /var/lib/docker or /var/lib/containerd
(measured), and Docker cannot run overlay on /opt after a restore. A VM made from it runs
`docker load` on that file before its first container; vm-up.sh does that and installs the
firewall.

The image's tag and the snapshot's name carry the same 12 hex digits of the definition folder, so
a changed Dockerfile never reuses an old snapshot.
"""

import base64
import hashlib
import io
import json
import pathlib
import sys
import tarfile
import time

import boat_vm  # beside this file

HERE = pathlib.Path(__file__).resolve().parent
DEFINITION = HERE / "workspace"


def digest() -> str:
    h = hashlib.sha256()
    for f in sorted(p for p in DEFINITION.rglob("*") if p.is_file()):
        h.update(str(f.relative_to(DEFINITION)).encode() + b"\0" + f.read_bytes())
    return h.hexdigest()[:12]


def _run(sid: str, command: str, timeout: int = 600, stdin: str | None = None) -> tuple[int, str]:
    payload = {"command": command, "user": "root", "timeoutSeconds": timeout}
    if stdin is not None:
        payload["stdin"] = stdin
    with boat_vm.client() as c:
        r = c.post(f"/sandboxes/{sid}/commands", json=payload)
        r.raise_for_status()
        out = r.json()
    return out.get("exitCode", 1), out.get("stdout", "") + (out.get("stderr") or "")


def _detached(sid: str, command: str, log: str, timeout_s: int) -> str:
    """Runs a command past the API's 600-second limit and waits for its last line, `exit N`."""
    boat_vm.run_detached(sid, command, log)
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        _, tail = _run(sid, f"tail -3 {log}", 30)
        lines = tail.strip().splitlines()
        if lines and lines[-1].startswith("exit "):
            return tail
        time.sleep(15)
    raise TimeoutError(f"{command!r} did not end within {timeout_s} s")


def _context() -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        tar.add(DEFINITION, arcname=".")
    return buf.getvalue()


def _save(sid: str, name: str) -> None:
    with boat_vm.client() as c:
        r = c.post("/saved-snapshots", json={"sandboxId": sid, "name": name})
        r.raise_for_status()
        deadline = time.monotonic() + 1800
        while time.monotonic() < deadline:
            status = c.get(f"/saved-snapshots/{name}").json()["snapshot"]["status"]
            if status == "ready":
                return
            if status == "failed":
                raise RuntimeError(f"saving {name} failed")
            time.sleep(15)
    raise TimeoutError(f"{name} was not saved within 30 minutes")


def build() -> None:
    tag = digest()
    image, name = f"atelier/workspace:{tag}", f"atelier-ws-{tag}"
    started = time.monotonic()
    sid = boat_vm.create(3600, size="large")
    print(f"vm {sid} ready after {time.monotonic() - started:.0f} s", file=sys.stderr)
    try:
        code, out = _run(sid, "mkdir -p /opt/ws-build/ctx && base64 -d > /opt/ws-build/ctx.tgz"
                              " && tar -xzf /opt/ws-build/ctx.tgz -C /opt/ws-build/ctx",
                         120, base64.b64encode(_context()).decode())
        if code != 0:
            raise RuntimeError(f"the build context did not unpack: {out[-300:]}")
        t = time.monotonic()
        tail = _detached(sid, f"DOCKER_BUILDKIT=1 docker build -q -t {image} /opt/ws-build/ctx",
                         "/opt/ws-build/build.log", 3000)
        print(f"build: {time.monotonic() - t:.0f} s, {tail.strip().splitlines()[-1]}", file=sys.stderr)
        code, out = _run(sid, f"docker image inspect -f '{{{{.Size}}}}' {image}"
                              f" && docker run --rm -u ph {image} sh -c"
                              " 'claude --version && pi --version && godot --headless --version"
                              " && python3 --version && xvfb-run --help >/dev/null && ffmpeg -version | head -1'"
                              f" && mkdir -p /opt/atelier-ws && docker save {image} | gzip -1 > /opt/atelier-ws/image.tar.gz"
                              " && rm -rf /opt/ws-build && sync", 600)
        print(out, file=sys.stderr)
        if code != 0:
            raise RuntimeError(f"the image does not run its tools (exit {code})")
        t = time.monotonic()
        _save(sid, name)
        print(f"saved {name} in {time.monotonic() - t:.0f} s", file=sys.stderr)
    finally:
        _delete(sid)
    print(f"BOAT_BASE_SNAPSHOT={name}\nWORKSPACE_IMAGE={image}")


def _delete(*sids: str) -> None:
    with boat_vm.client() as c:
        for sid in sids:
            c.delete(f"/sandboxes/{sid}", headers={"X-Ascii-Confirm-Delete": sid})


def check(snapshot: str, image: str) -> None:
    started = time.monotonic()
    sid = boat_vm.create(1800, size="default", from_=snapshot)
    print(json.dumps({"check": "ready_from_snapshot_s", "value": round(time.monotonic() - started)}))
    other = boat_vm.create(1800, size="default", from_=snapshot)
    try:
        _run(sid, "true", 60)
        print(json.dumps({"check": "exec_answers_after_create_s", "value": round(time.monotonic() - started, 1)}))
        _, addrs = _run(other, "ip -o addr show scope global | awk '{sub(/\\/.*/, \"\", $4); print $4}'", 30)
        _run(sid, "cat > /root/vm-up.sh", 60, (HERE / "vm-up.sh").read_text())
        script = (HERE / "workspace-check.sh").read_text()
        _, out = _run(sid, f"cat > /root/check.sh && bash /root/check.sh {image} {addrs.replace(chr(10), ' ')}",
                      300, script)
        print(out)
        with boat_vm.client() as c:
            listed = c.get("/sandboxes", params={"label": "purpose=atelier-sandbox-image"}).json()
        print(json.dumps({"check": "list_by_label_keys", "value": sorted(listed),
                          "item_keys": sorted(listed["sandboxes"][0]) if listed.get("sandboxes") else []}))
    finally:
        _delete(sid, other)


if __name__ == "__main__":
    if sys.argv[1:2] == ["build"]:
        build()
    elif sys.argv[1:2] == ["check"] and len(sys.argv) == 4:
        check(sys.argv[2], sys.argv[3])
    else:
        sys.exit(__doc__)
