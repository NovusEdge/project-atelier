"""Checks a run bundle folder against the bundle format. The tests, CI and the examples recipe share it.

    python bundle/validate.py RUN_DIR [RUN_DIR ...]
"""

import hashlib
import json
import re
import sys
from datetime import datetime
from pathlib import Path

from jsonschema import Draft202012Validator

SCHEMA_DIR = Path(__file__).parent / "schema"
SUPPORTED = (1,)
MAX_BYTES = 20 * 1024 * 1024
TEXT_MEDIA = {".txt", ".json", ".csv"}
CODE_MAX = 5 * 1024 * 1024
# Bundles are public. This is a heuristic for the common key shapes (Anthropic, OpenAI, Hugging Face,
# GitHub, AWS, bearer tokens, private keys), not a scanner: a key in another shape gets through.
_KEYS = (
    r"(?:sk-ant-[A-Za-z0-9_-]{8,}|sk-proj-[A-Za-z0-9_-]{20,}|sk-svcacct-[A-Za-z0-9_-]{20,}|sk-[A-Za-z0-9]{20,}"
    r"|hf_[A-Za-z0-9]{20,}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{22,}|AKIA[A-Z0-9]{16}"
    r"|Bearer [A-Za-z0-9._~+/=-]{16,})"
)
# A block runs to its END line, or to the end of the string when the END line is missing.
_PRIVATE_KEY = r"-----BEGIN [A-Z ]*PRIVATE KEY-----(?:.*?-----END [A-Z ]*PRIVATE KEY-----|.*\Z)"
# Detection tests decoded strings, with a lookbehind so a prefix inside a longer word, as in
# "task-<hex>", is not a hit. A key right after a percent-encoded byte or a literal backslash
# escape (a log line quoting "\n") is still a hit: those end in a letter or digit the plain
# lookbehind would take for part of a word.
_WORD_START = r"(?:(?<![A-Za-z0-9_])|(?<=\\[nrt])|(?<=%[0-9A-Fa-f]{2}))"
SECRETS = re.compile(rf"{_WORD_START}{_KEYS}|{_PRIVATE_KEY}", re.DOTALL)
# Redaction has no lookbehind: in an error message a key can follow any character, and a missed
# key costs more than a redacted harmless word.
REDACT = re.compile(rf"{_KEYS}|{_PRIVATE_KEY}", re.DOTALL)


class _NotStrict(ValueError):
    pass


def _reject_constant(name: str):
    raise _NotStrict(f"{name} is not strict JSON; strict JSON readers reject NaN, Infinity and -Infinity")


def _loads(text: str):
    return json.loads(text, parse_constant=_reject_constant)


def _strings(value):
    """Every string in a parsed JSON value, object keys included."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)
    elif isinstance(value, dict):
        for k, v in value.items():
            yield k
            yield from _strings(v)


def _has_secret(value) -> bool:
    return any(SECRETS.search(s) for s in _strings(value))


def _schema(name: str, version: int) -> dict:
    return json.loads((SCHEMA_DIR / f"{name}.v{version}.schema.json").read_text())


def _errors(schema: dict, value, where: str) -> list[str]:
    found = sorted(Draft202012Validator(schema).iter_errors(value), key=lambda e: [str(p) for p in e.absolute_path])
    out = []
    for e in found:
        path = "/".join(str(p) for p in e.absolute_path)
        out.append(f"{where}{'/' + path if path else ''}: {e.message}")
    return out


TIME_FIELDS = {"created_at", "started_at", "ended_at", "approved_at", "ts"}


def _time_problems(value, where: str) -> list[str]:
    """The schema's time pattern admits 2026-02-30, hour 25 and +99:99; readers that sort by time
    parse them and fail, so a value fromisoformat refuses is a problem here."""
    problems = []
    items = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ()
    for key, child in items:
        path = f"{where}/{key}"
        if key in TIME_FIELDS and isinstance(child, str):
            try:
                datetime.fromisoformat(child)
            except ValueError:
                problems.append(f"{path}: {child!r} is not a time")
        else:
            problems += _time_problems(child, path)
    return problems


def _event_problems(events_path: Path, version: int) -> list[str]:
    problems = []
    schema = _schema("event", version)
    for n, line in enumerate(events_path.read_text().splitlines(), 1):
        secret = f"events.jsonl line {n}: looks like it contains a secret"
        try:
            event = _loads(line)
        except _NotStrict as e:
            problems.append(f"events.jsonl line {n}: {e}")
            if SECRETS.search(line):
                problems.append(secret)
            continue
        except json.JSONDecodeError as e:
            problems.append(f"events.jsonl line {n}: not JSON ({e.msg})")
            if SECRETS.search(line):
                problems.append(secret)
            continue
        if _has_secret(event):
            problems.append(secret)
        problems += _errors(schema, event, f"events.jsonl line {n}")
        problems += _time_problems(event, f"events.jsonl line {n}")
        if isinstance(event, dict) and event.get("seq") != n:
            problems.append(f"events.jsonl line {n}: seq is {event.get('seq')!r}, expected {n}")
    return problems


def _read_listed(run_dir: Path, kind: str, listed: str) -> tuple[bytes | None, str | None]:
    """A listed file's bytes, or the problem that stops it being read."""
    f = (run_dir / listed).resolve()
    # A contributed bundle must not make the validator read a file outside its own folder.
    if not f.is_relative_to(run_dir.resolve()):
        return None, f"{kind}: {listed!r} points outside the bundle"
    if not f.is_file():
        return None, f"{kind}: {listed!r} is listed but the file is missing"
    return f.read_bytes(), None


def _media_problems(run_dir: Path, media: list) -> list[str]:
    problems = []
    for m in media:
        if not isinstance(m, dict):
            continue
        listed = str(m.get("path", ""))
        data, problem = _read_listed(run_dir, "media", listed)
        if data is None:
            problems.append(problem)
            continue
        if hashlib.sha256(data).hexdigest() != m.get("sha256"):
            problems.append(f"media: {listed!r} does not match its sha256")
        if Path(listed).suffix.lower() in TEXT_MEDIA and SECRETS.search(data.decode("utf-8", errors="replace")):
            problems.append(f"media: {listed!r} looks like it contains a secret")
    return problems


def _code_problems(run_dir: Path, code: list) -> list[str]:
    problems = []
    total = 0
    for c in code:
        if not isinstance(c, dict):
            continue
        listed = str(c.get("path", ""))
        data, problem = _read_listed(run_dir, "code", listed)
        if data is None:
            problems.append(problem)
            continue
        total += len(data)
        if hashlib.sha256(data).hexdigest() != c.get("sha256"):
            problems.append(f"code: {listed!r} does not match its sha256")
        if len(data) != c.get("bytes"):
            problems.append(f"code: {listed!r} is {len(data)} bytes, not the {c.get('bytes')} listed")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            problems.append(f"code: {listed!r} is not UTF-8 text")
            continue
        if SECRETS.search(text):
            problems.append(f"code: {listed!r} looks like it contains a secret")
    if total > CODE_MAX:
        problems.append(f"code/ holds {total} bytes; the limit is {CODE_MAX}")
    return problems


def check_bundle(run_dir: Path) -> list[str]:
    """Every problem with the bundle in run_dir, or an empty list when it is valid.

    No problem contains any part of a secret: a schema error can quote the offending value, so
    every message is scrubbed on the way out.
    """
    return [REDACT.sub("[redacted]", p) for p in _check(run_dir)]


def _check(run_dir: Path) -> list[str]:
    if run_dir.is_symlink():
        return [f"{run_dir.name}: is a symlink, which a bundle may not contain"]
    files = sorted(run_dir.rglob("*"))
    # A symlink would make the validator read, and a bundle publish, a file from outside the folder.
    links = [f"{f.relative_to(run_dir).as_posix()}: is a symlink, which a bundle may not contain" for f in files if f.is_symlink()]
    if links:
        return links
    bundle_path = run_dir / "bundle.json"
    if not bundle_path.is_file():
        return [f"{run_dir.name}: bundle.json is missing"]
    try:
        bundle_text = bundle_path.read_text()
        bundle = _loads(bundle_text)
    except _NotStrict as e:
        return [f"bundle.json: {e}"] + (["bundle.json: looks like it contains a secret"] if SECRETS.search(bundle_text) else [])
    except json.JSONDecodeError as e:
        found = ["bundle.json: looks like it contains a secret"] if SECRETS.search(bundle_text) else []
        return [f"{run_dir.name}: bundle.json is not JSON ({e.msg})"] + found
    version = bundle.get("schema_version") if isinstance(bundle, dict) else None
    if version not in SUPPORTED:
        return [f"bundle.json has schema_version {version!r}; this validator reads {list(SUPPORTED)}"]

    problems = _errors(_schema("bundle", version), bundle, "bundle.json")
    problems += _time_problems(bundle, "bundle.json")
    if bundle.get("id") != run_dir.name:
        problems.append(f"bundle.json: id {bundle.get('id')!r} does not match the folder name {run_dir.name!r}")

    events_path = run_dir / "events.jsonl"
    if events_path.is_file():
        problems += _event_problems(events_path, version)
    else:
        problems.append("events.jsonl is missing")

    media = bundle.get("media")
    problems += _media_problems(run_dir, media if isinstance(media, list) else [])

    code = bundle.get("code")
    code = code if isinstance(code, list) else []
    problems += _code_problems(run_dir, code)

    listed = [m for m in media or [] if isinstance(m, dict)] + [c for c in code if isinstance(c, dict)]
    allowed = {"bundle.json", "events.jsonl"} | {m["path"] for m in listed if "path" in m}
    present = [f for f in files if f.is_file()]
    for f in present:
        rel = f.relative_to(run_dir).as_posix()
        if rel not in allowed:
            problems.append(f"{rel}: is not listed in bundle.json media or code, and a bundle holds nothing else")
    total = sum(f.stat().st_size for f in present)
    if total > MAX_BYTES:
        problems.append(f"the bundle is {total} bytes; the limit is {MAX_BYTES}")
    if _has_secret(bundle):
        problems.append("bundle.json: looks like it contains a secret")
    return problems


def main(argv: list[str]) -> int:
    bad = 0
    for arg in argv:
        for problem in check_bundle(Path(arg)):
            print(f"{arg}: {problem}")
            bad += 1
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
