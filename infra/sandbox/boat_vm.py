"""A small Boat CLI for building and checking the sandbox image. Reads BOAT_API_KEY (and BOAT_API_BASE).

  uv run --with httpx infra/sandbox/boat_vm.py create [--ttl 3600]          prints the sandbox id
  uv run --with httpx infra/sandbox/boat_vm.py exec ID 'cmd' [--timeout 60] [--user root]
  uv run --with httpx infra/sandbox/boat_vm.py upload ID LOCAL REMOTE
  uv run --with httpx infra/sandbox/boat_vm.py run-detached ID 'cmd' LOG    starts cmd, output to LOG in the VM
  uv run --with httpx infra/sandbox/boat_vm.py get ID                      the sandbox as JSON
  uv run --with httpx infra/sandbox/boat_vm.py delete ID

Same endpoints as api/app/clients/boat.py, which the Boat spike verified.
"""

import argparse
import base64
import json
import os
import shlex
import sys
import time

import httpx

BASE = os.environ.get("BOAT_API_BASE", "https://boat.dev/api/v1")
UPLOAD_MAX = 3_500_000  # base64 grows it by a third; Boat caps stdin at 5 MB


def client() -> httpx.Client:
    return httpx.Client(base_url=BASE, headers={"Authorization": f"Bearer {os.environ['BOAT_API_KEY']}"},
                        timeout=httpx.Timeout(60, read=900))


def create(ttl: int, size: str = "default", from_: str | None = None) -> str:
    payload = {"ttlSeconds": ttl, "type": size, "noEnv": True,
               "labels": {"purpose": "atelier-sandbox-image"}}
    if from_:
        payload["from"] = from_
    with client() as c:
        r = c.post("/sandboxes", json=payload)
        r.raise_for_status()
        sid = r.json()["sandbox"]["id"]
        deadline = time.monotonic() + 300
        while time.monotonic() < deadline:
            state = c.get(f"/sandboxes/{sid}").json()["sandbox"]["state"]
            if state in ("ready", "idle", "running"):
                return sid
            time.sleep(2)
        raise TimeoutError(f"{sid} not ready after 300 s")


def exec_(sid: str, command: str, timeout: int, user: str, stdin: str | None = None) -> int:
    payload = {"command": command, "user": user, "timeoutSeconds": timeout}
    if stdin is not None:
        payload["stdin"] = stdin
    with client() as c:
        r = c.post(f"/sandboxes/{sid}/commands", json=payload)
        r.raise_for_status()
        out = r.json()
    sys.stdout.write(out.get("stdout", ""))
    sys.stderr.write(out.get("stderr", "") or "")
    return out.get("exitCode", 1)


def upload(sid: str, local: str, remote: str) -> int:
    data = open(local, "rb").read()
    if len(data) > UPLOAD_MAX:
        sys.exit(f"{local} is {len(data)} bytes; the limit is {UPLOAD_MAX}")
    p = shlex.quote(remote)
    return exec_(sid, f"mkdir -p $(dirname {p}) && base64 -d > {p} && chmod +x {p}", 60, "root",
                 stdin=base64.b64encode(data).decode())


def run_detached(sid: str, command: str, log: str) -> None:
    wrapped = f"bash -lc {shlex.quote(command)} > {shlex.quote(log)} 2>&1; echo \"exit $?\" >> {shlex.quote(log)}"
    with client() as c:
        r = c.post(f"/sandboxes/{sid}/commands", json={"command": wrapped, "user": "root", "detached": True})
        r.raise_for_status()
        print(r.json().get("processId", ""))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("create")
    p.add_argument("--ttl", type=int, default=3600)
    p = sub.add_parser("exec")
    p.add_argument("id")
    p.add_argument("command")
    p.add_argument("--timeout", type=int, default=60)
    p.add_argument("--user", default="root")
    p = sub.add_parser("upload")
    p.add_argument("id")
    p.add_argument("local")
    p.add_argument("remote")
    p = sub.add_parser("run-detached")
    p.add_argument("id")
    p.add_argument("command")
    p.add_argument("log")
    for name in ("get", "delete"):
        sub.add_parser(name).add_argument("id")
    a = ap.parse_args()
    if a.cmd == "create":
        print(create(a.ttl))
    elif a.cmd == "exec":
        sys.exit(exec_(a.id, a.command, a.timeout, a.user))
    elif a.cmd == "upload":
        sys.exit(upload(a.id, a.local, a.remote))
    elif a.cmd == "run-detached":
        run_detached(a.id, a.command, a.log)
    elif a.cmd == "get":
        with client() as c:
            print(json.dumps(c.get(f"/sandboxes/{a.id}").json(), indent=1))
    else:
        with client() as c:
            r = c.delete(f"/sandboxes/{a.id}", headers={"X-Ascii-Confirm-Delete": a.id})
            print(r.status_code)


if __name__ == "__main__":
    main()
