"""Tokens for the GPU box: what the API lets one track do there, signed so that run-job can check
it without asking the API. A token is `<payload>.<sig>`: payload is base64url JSON of its claims,
sig the base64url HMAC-SHA256 of the payload string under the job secret (JOB_TOKEN_SECRET in the
API, /opt/ph/job.secret on the box). Standard library only: run-job imports it on the box, and
the API loads this file rather than keep a second copy of the format.

  job    {"use": "job", "run", "track", "exp", "job", "shares", "cap", "timeout", "exp_at"}
  fetch  {"use": "fetch", "run", "exp", "exp_at"}
  put, get  {"use", "run", "name", "exp_at"}
"""

import base64
import hashlib
import hmac
import json
import re
import time

SAFE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
# Each id becomes part of a path on the box.
IDS = {"job": ("run", "track", "exp", "job"), "fetch": ("run", "exp"),
       "put": ("run", "name"), "get": ("run", "name")}


def _b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64d(text: str) -> bytes:
    # validate: urlsafe_b64decode skips stray characters, so one token would have many spellings.
    return base64.b64decode(text + "=" * (-len(text) % 4), altchars=b"-_", validate=True)


def _sign(secret: bytes, payload: str) -> bytes:
    return hmac.new(secret, payload.encode(), hashlib.sha256).digest()


def mint(secret: bytes, claims: dict) -> str:
    payload = _b64e(json.dumps(claims, sort_keys=True).encode())
    return payload + "." + _b64e(_sign(secret, payload))


def _claims(secret: bytes, token: str) -> dict | None:
    try:
        payload, sig = token.split(".")
        if not hmac.compare_digest(_sign(secret, payload), _b64d(sig)):
            return None
        claims = json.loads(_b64d(payload))
    except ValueError:  # a bad split, bad base64 or bad JSON
        return None
    return claims if isinstance(claims, dict) else None


def verify(secret: bytes, token: str, use: str, now: float | None = None) -> dict | None:
    """The claims of a token signed with `secret` for `use`, not expired, whose ids are safe as
    path parts; None for anything else, and for every token when the secret is empty."""
    claims = _claims(secret, token) if secret else None
    if claims is None or claims.get("use") != use:
        return None
    if not all(isinstance(claims.get(k), str) and SAFE.match(claims[k]) for k in IDS[use]):
        return None
    exp_at = claims.get("exp_at")
    if isinstance(exp_at, bool) or not isinstance(exp_at, (int, float)):
        return None
    return claims if (time.time() if now is None else now) <= exp_at else None
