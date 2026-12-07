"""Checks a record against the lexicons in lexicons/.

It covers the parts of the lexicon language Atelier's lexicons use. A lexicon that uses another
part raises LexiconError, so a new kind of field cannot pass unchecked.
"""

import json
import re
from collections.abc import Iterator
from datetime import datetime
from functools import cache
from pathlib import Path

LEXICONS = Path(__file__).resolve().parents[3] / "lexicons"

FORMATS = {
    "did": re.compile(r"did:[a-z]+:[A-Za-z0-9._:%-]*[A-Za-z0-9._-]"),
    "at-uri": re.compile(
        r"at://did:[a-z]+:[A-Za-z0-9._:%-]+/[A-Za-z0-9.-]+/[A-Za-z0-9._:~-]{1,512}"
    ),
    "cid": re.compile(r"b[a-z2-7]{50,}"),
    "datetime": re.compile(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?(Z|[+-][0-9]{2}:[0-9]{2})"
    ),
}
# The constraints each type may carry. Anything else in a lexicon raises LexiconError.
ALLOWED = {
    "ref": {"ref"},
    "object": {"required", "properties"},
    "string": {"maxLength", "minLength", "enum", "const", "format", "knownValues"},
    "integer": {"minimum", "maximum", "enum", "const"},
    "boolean": {"const"},
    "array": {"items", "minLength", "maxLength"},
    "blob": {"accept", "maxSize"},
}


class LexiconError(Exception):
    """A lexicon uses a part of the language this validator does not check."""


@cache
def _doc(nsid: str) -> dict:
    return json.loads((LEXICONS / f"{nsid.replace('.', '/')}.json").read_text())


def _resolve(ref: str, nsid: str) -> tuple[dict, str]:
    target, _, name = (nsid + ref if ref.startswith("#") else ref).partition("#")
    return _doc(target)["defs"][name or "main"], target


def validate_record(nsid: str, value: object) -> list[str]:
    """Every way `value` differs from the record lexicon `nsid`, or an empty list."""
    main = _doc(nsid)["defs"]["main"]
    if main["type"] != "record":
        raise LexiconError(f"{nsid} is not a record lexicon")
    if not isinstance(value, dict) or value.get("$type") != nsid:
        return [f"$type: expected {nsid}"]
    problems: list[str] = []
    _check(main["record"], value, nsid, "", problems)
    return problems


def _check(schema: dict, value: object, nsid: str, where: str, problems: list[str]) -> None:
    kind = schema["type"]
    extra = set(schema) - ALLOWED.get(kind, set()) - {"type", "description"}
    if kind not in ALLOWED or extra:
        raise LexiconError(f"{nsid}{where}: {kind} with {sorted(extra)}")
    if kind == "ref":
        target, target_nsid = _resolve(schema["ref"], nsid)
        _check(target, value, target_nsid, where, problems)
        return
    at = where.lstrip("/") or "record"
    # A plain loop, not extend(): the checker appends nested problems to `problems` as it runs.
    for message in _BY_TYPE[kind](schema, value, nsid, where, problems):
        problems.append(f"{at}: {message}")


# Each checker yields its own problems and passes `problems` on to the parts it contains.
def _object(
    schema: dict, value: object, nsid: str, where: str, problems: list[str]
) -> Iterator[str]:
    if not isinstance(value, dict):
        yield "expected an object"
        return
    prefix = f"{where.lstrip('/')}/" if where else ""
    problems.extend(
        f"{prefix}{name}: required" for name in schema.get("required", []) if name not in value
    )
    for name, sub in schema.get("properties", {}).items():
        if name in value:
            _check(sub, value[name], nsid, f"{where}/{name}", problems)


def _choices(schema: dict, value: object) -> Iterator[str]:
    if "enum" in schema and value not in schema["enum"]:
        yield f"expected one of {schema['enum']}"
    if "const" in schema and value != schema["const"]:
        yield f"expected {schema['const']}"


def _valid_format(fmt: str, value: str) -> bool:
    if not FORMATS[fmt].fullmatch(value):
        return False
    if fmt != "datetime":
        return True
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


def _string(
    schema: dict, value: object, nsid: str, where: str, problems: list[str]
) -> Iterator[str]:
    if not isinstance(value, str):
        yield "expected a string"
        return
    size = len(value.encode())
    if size > schema.get("maxLength", size):
        yield f"longer than {schema['maxLength']} bytes"
    if size < schema.get("minLength", 0):
        yield f"shorter than {schema['minLength']} bytes"
    yield from _choices(schema, value)
    fmt = schema.get("format")
    if fmt is not None and fmt not in FORMATS:
        raise LexiconError(f"{nsid}{where}: string format {fmt}")
    if fmt is not None and not _valid_format(fmt, value):
        yield f"not a valid {fmt}"


def _integer(
    schema: dict, value: object, nsid: str, where: str, problems: list[str]
) -> Iterator[str]:
    if not isinstance(value, int) or isinstance(value, bool):
        yield "expected an integer"
        return
    yield from _choices(schema, value)
    if value < schema.get("minimum", value):
        yield f"less than {schema['minimum']}"
    if value > schema.get("maximum", value):
        yield f"more than {schema['maximum']}"


def _boolean(
    schema: dict, value: object, nsid: str, where: str, problems: list[str]
) -> Iterator[str]:
    if not isinstance(value, bool):
        yield "expected a boolean"
        return
    yield from _choices(schema, value)


def _array(
    schema: dict, value: object, nsid: str, where: str, problems: list[str]
) -> Iterator[str]:
    if not isinstance(value, list):
        yield "expected an array"
        return
    if len(value) < schema.get("minLength", 0):
        yield f"fewer than {schema['minLength']} items"
    if len(value) > schema.get("maxLength", len(value)):
        yield f"more than {schema['maxLength']} items"
    for n, item in enumerate(value):
        _check(schema["items"], item, nsid, f"{where}/{n}", problems)


def _is_blob(value: object) -> bool:
    ref = value.get("ref") if isinstance(value, dict) else None
    link = ref.get("$link") if isinstance(ref, dict) else None
    return (
        isinstance(value, dict)
        and value.get("$type") == "blob"
        and isinstance(link, str)
        and FORMATS["cid"].fullmatch(link) is not None
        and isinstance(value.get("mimeType"), str)
        and isinstance(value.get("size"), int)
    )


def _blob(schema: dict, value: object, nsid: str, where: str, problems: list[str]) -> Iterator[str]:
    if not _is_blob(value):
        yield "expected a blob"
        return
    mime = value["mimeType"]
    if not any(
        a in ("*/*", mime, f"{mime.split('/')[0]}/*") for a in schema.get("accept", ["*/*"])
    ):
        yield f"a {mime} blob is not accepted"
    if value["size"] > schema.get("maxSize", value["size"]):
        yield f"larger than {schema['maxSize']} bytes"


_BY_TYPE = {
    "object": _object,
    "string": _string,
    "integer": _integer,
    "boolean": _boolean,
    "array": _array,
    "blob": _blob,
}
