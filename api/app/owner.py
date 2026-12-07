import base64
import hmac
import re
from urllib.parse import urlsplit

import structlog
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.websockets import WebSocketClose

from app.config import get_settings

log = structlog.get_logger()

# The routes a workspace calls with its track token, which each route checks itself. Every other
# route, /docs and /openapi.json included, is the owner's. infra/Caddyfile's `@vm` regex must be
# the same pattern (a test compares the strings), so a new workspace route goes in both places.
WORKSPACE_ROUTES = re.compile(
    r"^/api/runs/[^/]+/(read|gpu|data|board"
    r"|web/(search|fetch)"
    r"|llm/anthropic/v1/messages(/count_tokens)?"
    r"|llm/openai/v1/chat/completions)$"
)
PUBLIC_ROUTES = frozenset({"/api/health"})
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# A GET that opens a Boat desktop, so a cross-site <img> must not be able to send it.
GET_WITH_EFFECT = re.compile(r"^/api/runs/[^/]+/desktop$")


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}".lower()


def _credentials_match(header: str, user: str, password: str) -> bool:
    scheme, _, encoded = header.partition(" ")
    if scheme.lower() != "basic":
        return False
    try:
        given = base64.b64decode(encoded.strip(), validate=True)
    except ValueError:
        return False
    # Compare whole bytes, not the split halves, so the answer takes the same time for a
    # wrong user and a wrong password.
    return hmac.compare_digest(given, f"{user}:{password}".encode())


class OwnerCheck:
    """Deny by default: every request needs the owner's HTTP Basic credentials unless it is a
    workspace route (its own bearer token is the credential) or the health check."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        # The router matches without the root path, so this check must too.
        path = scope["path"].removeprefix(scope.get("root_path", ""))
        if scope["type"] == "http" and (path in PUBLIC_ROUTES or WORKSPACE_ROUTES.match(path)):
            await self.app(scope, receive, send)
            return
        denied = self._denied(scope, path)
        if denied is None:
            await self.app(scope, receive, send)
            return
        client = scope.get("client")
        log.warning(
            "owner_check_failed",
            path=path,
            status=denied.status_code,
            client=client[0] if client else None,
        )
        if scope["type"] == "websocket":
            await WebSocketClose(code=1008)(scope, receive, send)
            return
        await denied(scope, receive, send)

    def _denied(self, scope: Scope, path: str) -> Response | None:
        st = get_settings()
        password = st.owner_password.get_secret_value()
        if not password:
            return JSONResponse({"detail": "set OWNER_PASSWORD"}, status_code=503)
        headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope["headers"]}
        if not _credentials_match(headers.get("authorization", ""), st.owner_user, password):
            return JSONResponse(
                {"detail": "owner credentials required"},
                status_code=401,
                headers={"WWW-Authenticate": 'Basic realm="atelier", charset="UTF-8"'},
            )
        if GET_WITH_EFFECT.match(path) and headers.get("sec-fetch-site", "none") not in (
            "same-origin",
            "none",
        ):
            # A cross-site <img> sends the cached login and no Origin, but does name its site.
            return JSONResponse({"detail": "cross-site request refused"}, status_code=403)
        origin = headers.get("origin")
        changes_state = scope.get("method") not in SAFE_METHODS or GET_WITH_EFFECT.match(path)
        if origin is not None and changes_state:
            allowed = {_origin(st.public_base_url), *map(_origin, st.web_origins)}
            if origin.lower() not in allowed:
                return JSONResponse({"detail": "cross-origin request refused"}, status_code=403)
        return None
