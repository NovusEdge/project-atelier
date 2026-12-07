"""Rules about bundles that the node and the registry apply alike."""

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

from app import gate
from app.net import atproto

BUNDLE_DIR = Path(__file__).resolve().parents[3] / "bundle"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(
        f"atelier_bundle_{name}", BUNDLE_DIR / f"{name}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# bundle/ is plain Python that CI and the converter also run, not a package the API installs.
validate = _load("validate")
index = _load("index")

RUN_ID = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}-[a-z0-9-]{1,80}")
FILE_PATH = re.compile(
    r"bundle\.json|events\.jsonl|media/[A-Za-z0-9._-]+\.(?:mp4|webm|png|jpg|jpeg|gif|json|csv|txt)"
    r"|code/[A-Za-z0-9_-][A-Za-z0-9._-]*(?:/[A-Za-z0-9_-][A-Za-z0-9._-]*)*"
)
_TYPES = {
    ".json": "application/json",
    ".jsonl": "text/plain",
    ".txt": "text/plain",
    ".csv": "text/csv",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
}
CODE_PATH_MAX = 240
# What the node checks before it attests: the bundle's own rules, then the evidence gate's.
CHECKS = [
    "schema",
    "size",
    "secret-scan",
    "origin",
    "finished",
    "license",
    "files",
    *gate.verify.BUNDLE_CHECKS,
]


def mime_type(path: str) -> str | None:
    """The one content type a bundle file is uploaded and served with, or None for a path a bundle
    cannot hold. Taking it from the path keeps the mirror from serving HTML on the appview's
    origin."""
    # Mirrors the path patterns of bundle.v1.schema.json, including code/'s 240-character limit.
    if not FILE_PATH.fullmatch(path):
        return None
    if path.startswith("code/"):
        return "text/plain" if len(path) <= CODE_PATH_MAX else None
    return _TYPES.get(PurePosixPath(path).suffix)


def files(run_dir: Path) -> dict[str, bytes]:
    """Every file of a bundle by its path inside the bundle, in path order. A symlink is skipped,
    so a link in a run folder cannot make the node read or upload a file from outside it."""
    return {
        p.relative_to(run_dir).as_posix(): p.read_bytes()
        for p in sorted(run_dir.rglob("*"))
        if p.is_file() and not p.is_symlink()
    }


SUMMARY_PROBLEMS = 5
# The registry runs the evidence gate on bundles from any account, so the gate gets a child
# process with limits: input shaped to cost it without bound then ends it and nothing else.
GATE_SECONDS = 10
GATE_MEMORY_BYTES = 1 << 30
_GATE_ENV = {"PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"}


class GateError(Exception):
    """The evidence gate's child process died or said something that is not a list of problems."""


class GateTimeoutError(Exception):
    """The evidence gate's child process did not finish in GATE_SECONDS."""


def summary(problems: list[str], more: int = 0) -> str:
    """The first problems, joined for a reply or a stored reason, and how many more there are.
    `more` counts problems that are not in the list."""
    text = "; ".join(problems[:SUMMARY_PROBLEMS])
    left = max(0, len(problems) - SUMMARY_PROBLEMS) + more
    return f"{text}; and {left} more" if left > 0 else text


def bundle_problems(run_dir: Path) -> list[str]:
    """The bundle validator, then the rules about origin and status."""
    problems = validate.check_bundle(run_dir)
    if problems:
        return problems
    bundle = json.loads((run_dir / "bundle.json").read_text())
    if bundle["origin"] == "hackathon":
        problems.append("runs from the hackathon are never published")
    if bundle["status"] != "done":
        problems.append("the run did not finish")
    return problems


def evidence_problems(run_dir: Path) -> list[str]:
    """The evidence gate's problems with a bundle the rules above accepted, found in this
    process."""
    return gate.verify.check(run_dir)


def _limit_memory() -> None:
    import resource  # not on every platform: only the registry's child needs it

    resource.setrlimit(resource.RLIMIT_AS, (GATE_MEMORY_BYTES, GATE_MEMORY_BYTES))


def evidence_problems_bounded(run_dir: Path) -> tuple[list[str], int]:
    """What evidence_problems finds, found in a child process that is stopped after GATE_SECONDS
    and cannot hold more than GATE_MEMORY_BYTES of address space. The child reports the first
    problems and how many more there are."""
    # The package is found from the working directory: -I would drop that, and the gate reads only
    # the folder it is given.
    command = [sys.executable, "-m", "verify", "--json", str(run_dir)]
    try:
        done = subprocess.run(
            command,
            cwd=gate.VERIFY_DIR.parent,
            env=_GATE_ENV,
            capture_output=True,
            timeout=GATE_SECONDS,
            preexec_fn=_limit_memory,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise GateTimeoutError from None
    except (subprocess.SubprocessError, OSError) as e:
        raise GateError(f"the evidence gate's process could not run: {e}") from None
    try:
        reply = json.loads(done.stdout) if done.returncode == 0 else None
    except ValueError:
        reply = None
    if not _is_reply(reply):
        raise GateError(f"the evidence gate's process ended with status {done.returncode}")
    return reply["problems"], reply["left_out"]


def _is_reply(reply) -> bool:
    if not (isinstance(reply, dict) and set(reply) == {"problems", "left_out"}):
        return False
    left_out = reply["left_out"]
    return (
        isinstance(reply["problems"], list)
        and all(isinstance(p, str) for p in reply["problems"])
        and isinstance(left_out, int)
        and not isinstance(left_out, bool)
        and left_out >= 0
    )


def check(run_dir: Path) -> list[str]:
    """The gate a run passes before it is published, on the node: the bundle validator, the rules
    about origin and status, then the evidence gate. The evidence gate reads only a bundle those
    have accepted."""
    return bundle_problems(run_dir) or evidence_problems(run_dir)


def publishing_problems(bundle: dict) -> list[str]:
    problems = []
    if not bundle.get("license"):
        problems.append("the bundle has no licence")
    if not bundle.get("node"):
        problems.append("the bundle names no node")
    return problems


def _ref(value: dict | None) -> dict | None:
    return None if value is None else {"uri": value.get("uri"), "cid": value.get("cid")}


def agreement(record: dict, bundle: dict) -> list[str]:
    """The fields a run record repeats from its bundle, where the two differ. The record must
    already pass the lexicon's validation."""
    pairs = {
        "license": (record.get("license"), bundle.get("license")),
        "node": (record.get("node"), bundle.get("node")),
        "kind": (record.get("kind"), bundle.get("kind")),
        "forkOf": (_ref(record.get("forkOf")), bundle.get("fork_of")),
        "reproduces": (_ref(record.get("reproduces")), bundle.get("reproduces")),
    }
    return [
        f"the record and bundle.json disagree on {name}" for name, (a, b) in pairs.items() if a != b
    ]


def _entry_problems(path: str, entry: dict, data: bytes) -> list[str]:
    blob = entry["blob"]
    problems = []
    if blob["ref"]["$link"] != atproto.blob_cid(data):
        problems.append(f"{path}: the uploaded file differs from the node's")
    if blob["mimeType"] != mime_type(path):
        problems.append(f"{path}: uploaded as {blob['mimeType']}, not {mime_type(path)}")
    if entry["bytes"] != len(data):
        problems.append(f"{path}: the record says {entry['bytes']} bytes, the file is {len(data)}")
    return problems


def file_problems(record: dict, local: dict[str, bytes]) -> list[str]:
    """How the files a run record names differ from the bundle files a node holds. The record
    must already pass the lexicon's validation."""
    paths = [f["path"] for f in record["files"]]
    named = {f["path"]: f for f in record["files"]}
    problems = [
        f"{p}: the record names it twice" for p in dict.fromkeys(paths) if paths.count(p) > 1
    ]
    problems += [f"{p}: the record does not name it" for p in local if p not in named]
    problems += [f"{p}: the node holds no such file" for p in named if p not in local]
    for path, data in local.items():
        if path in named:
            problems += _entry_problems(path, named[path], data)
    return problems


def stub(b: dict) -> dict:
    """What the registry keeps of a withdrawn run.

    It keeps the question, the plan and its frozen pass rules, the jobs' commands and input hashes,
    code/, the sources as URLs and hashes, the harness and models, and the metrics and verdicts. The
    result is still a valid bundle, so the run page renders it with the dropped parts empty.
    """
    return {
        "schema_version": b["schema_version"],
        "id": b["id"],
        "origin": b["origin"],
        "kind": b["kind"],
        "project": b["project"],
        "question": b["question"],
        "status": b["status"],
        "created_at": b["created_at"],
        "started_at": b["started_at"],
        "ended_at": b["ended_at"],
        "failure": b["failure"],
        "models": b["models"],
        "harness_version": b["harness_version"],
        "sources": [
            {
                "id": s["id"],
                "url": s["url"],
                "title": "",
                "quote": "",
                "quote_verified": False,
                "chars": s["chars"],
                "sha256": s["sha256"],
                "read_depth": s["read_depth"],
            }
            for s in b["sources"]
        ],
        "plan": b["plan"],
        "tracks": b["tracks"],
        "experiments": b["experiments"],
        "jobs": [j | {"log_tail": []} for j in b["jobs"]],
        "metrics": b["metrics"],
        "verdicts": b["verdicts"],
        "report_md": "",
        "next_directions": [],
        "board": [],
        "decisions": [],
        "samples": [],
        "usage": b["usage"],
        "media": [],
        "license": b["license"],
        "node": b["node"],
        "fork_of": b["fork_of"],
        "reproduces": b["reproduces"],
        "reproduction": b["reproduction"],
        "code": b["code"],
    }
