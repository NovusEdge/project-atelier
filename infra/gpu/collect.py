"""Copy one artifact from the GPU box to the artifact store on the CPU host.

  PH_FETCH_TOKEN=... python collect.py HOST KEY model RUN EXP DEST   the experiment's out/ (weights, metrics), via run-job fetch
  PH_FETCH_TOKEN=... python collect.py HOST KEY dataset RUN NAME DEST   a dataset a track put in /data/shared, via run-job get (a get token)

KEY is the private key of the GPU box's forced-command user ph. DEST (for example /srv/artifacts/<run_id>/<exp_id>)
gets artifact.tar and artifact.json {kind, run, name, size, sha256}. The copy streams to a temporary file and
is refused past the size cap (PH_ARTIFACT_CAP_BYTES, default 500 MB) or on any ssh or run-job error, so DEST
never holds a partial artifact. Prints artifact.json and exits 0 on success.

The API's collect_artifacts step can call collect() directly.
"""

import hashlib
import json
import os
import pathlib
import subprocess
import sys
import tarfile

CAP_BYTES = int(os.environ.get("PH_ARTIFACT_CAP_BYTES", str(500 * 1024 * 1024)))
VERB = {"model": "fetch", "dataset": "get"}


class CollectError(Exception):
    pass


def collect(host: str, key: str, kind: str, run: str, name: str, dest: str | pathlib.Path,
            cap: int = CAP_BYTES, timeout: int = 900, known_hosts: str | None = None,
            token: str = "") -> dict:
    if kind not in VERB:
        raise CollectError(f"kind must be one of {sorted(VERB)}")
    if not token:
        raise CollectError("a copy needs a fetch or get token")
    command = f"{VERB[kind]} {token}"
    dest = pathlib.Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    final, part = dest / "artifact.tar", dest / f".artifact.tar.{os.getpid()}"
    # A box the API created comes with its host key, pinned in a file of its own: the next box may
    # get this one's address. A fixed box at GPU_HOST has none, and its first connection records it.
    checking = (["-o", f"UserKnownHostsFile={known_hosts}", "-o", "StrictHostKeyChecking=yes"]
                if known_hosts else ["-o", "StrictHostKeyChecking=accept-new"])
    ssh = ["ssh", "-i", key, "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
           *checking,
           # The read loop below has no timeout of its own: a box that goes silent mid-copy would
           # hang collect_step, and the run's VM with it.
           "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4",
           f"ph@{host}", command]
    sha, size = hashlib.sha256(), 0
    proc = subprocess.Popen(ssh, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        with open(part, "wb") as f:
            while chunk := proc.stdout.read(1 << 20):
                size += len(chunk)
                if size > cap:
                    raise CollectError(f"artifact exceeds the {cap} byte cap")
                sha.update(chunk)
                f.write(chunk)
        code = proc.wait(timeout=timeout)
        if code != 0:
            raise CollectError(f"run-job {VERB[kind]} exited {code}: {proc.stderr.read().decode(errors='replace').strip()}")
        # run-job tars an empty out/ to 10 KB of headers, so the byte count cannot tell.
        try:
            with tarfile.open(part) as t:
                empty = not any(m.isfile() for m in t)
        except tarfile.TarError:
            empty = True
        if empty:
            raise CollectError("empty artifact")
        part.rename(final)
    except BaseException:
        proc.kill()
        part.unlink(missing_ok=True)
        raise
    finally:
        proc.wait()
    meta = {"kind": kind, "run": run, "name": name, "size": size, "sha256": sha.hexdigest()}
    (dest / "artifact.json").write_text(json.dumps(meta))
    return meta


def main() -> int:
    if len(sys.argv) != 7:
        print(__doc__, file=sys.stderr)
        return 2
    host, key, kind, run, name, dest = sys.argv[1:]
    try:
        token = os.environ.get("PH_FETCH_TOKEN", "")
        print(json.dumps(collect(host, key, kind, run, name, dest, token=token)))
    except CollectError as e:
        print(f"collect refused: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
