import json
import re
from pathlib import Path

import pytest
from conftest import OWNER, add_run
from fastapi.testclient import TestClient

from app import board, gpubox, llm_gateway, reading, web_proxy
from app.main import app
from app.owner import WORKSPACE_ROUTES

TRACK = {"Authorization": "Bearer " + "t" * 48}
BASE = "http://localhost:8000"
WORKSPACE_SAMPLES = [
    "/api/runs/r1/read",
    "/api/runs/r1/gpu",
    "/api/runs/r1/data",
    "/api/runs/r1/board",
    "/api/runs/r1/web/search",
    "/api/runs/r1/web/fetch",
    "/api/runs/r1/llm/anthropic/v1/messages",
    "/api/runs/r1/llm/anthropic/v1/messages/count_tokens",
    "/api/runs/r1/llm/openai/v1/chat/completions",
]


@pytest.fixture
def anon(database):
    with TestClient(app) as c:
        c.auth = None
        yield c


def test_an_owner_route_without_credentials_gets_401_and_a_prompt(anon):
    r = anon.get("/api/projects")
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == 'Basic realm="atelier", charset="UTF-8"'


def test_a_wrong_password_gets_401(anon):
    assert anon.get("/api/projects", auth=("owner", "nope")).status_code == 401
    assert anon.get("/api/projects", auth=("other", "test")).status_code == 401


def test_the_right_credentials_get_through_even_when_not_ascii(anon, monkeypatch):
    assert anon.get("/api/projects", auth=("owner", "test")).status_code == 200
    monkeypatch.setenv("OWNER_PASSWORD", "pässwörd")
    from app.config import get_settings

    get_settings.cache_clear()
    assert anon.get("/api/projects", auth=("owner", "pässwörd")).status_code == 200


def test_a_tracks_bearer_token_is_not_the_owner(anon):
    add_run()
    assert anon.get("/api/projects", headers=TRACK).status_code == 401


def test_a_track_cannot_approve_its_own_request(anon):
    add_run()
    r = anon.post("/api/runs/r1/requests/1", json={"approve": True}, headers=TRACK)
    assert r.status_code == 401


def test_a_workspace_route_needs_only_its_token(anon):
    add_run()
    r = anon.get("/api/runs/r1/board", headers=TRACK)
    assert r.status_code == 200


def test_health_is_public(anon):
    assert anon.get("/api/health").status_code == 200


def test_an_empty_owner_password_fails_closed(anon, monkeypatch):
    monkeypatch.setenv("OWNER_PASSWORD", "")
    from app.config import get_settings

    get_settings.cache_clear()
    r = anon.get("/api/projects", auth=("owner", ""))
    assert r.status_code == 503
    assert "OWNER_PASSWORD" in r.json()["detail"]


def test_a_cross_origin_post_with_valid_credentials_is_refused(anon):
    r = anon.post(
        "/api/projects", auth=OWNER, json={"name": "x"}, headers={"Origin": "https://evil.example"}
    )
    assert r.status_code == 403


def test_a_same_origin_or_originless_post_works(anon):
    assert (
        anon.post(
            "/api/projects", auth=OWNER, json={"name": "x"}, headers={"Origin": BASE}
        ).status_code
        == 201
    )
    assert anon.post("/api/projects", auth=OWNER, json={"name": "y"}).status_code == 201


def _web_origin(monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("WEB_ORIGINS", '["http://127.0.0.1:5173"]')
    get_settings.cache_clear()
    return "http://127.0.0.1:5173"


def test_a_web_origin_may_post_with_credentials_and_another_may_not(anon, monkeypatch):
    web = _web_origin(monkeypatch)
    r = anon.post("/api/projects", auth=OWNER, json={"name": "x"}, headers={"Origin": web})
    assert r.status_code == 201
    other = {"Origin": "http://127.0.0.1:5174"}
    assert (
        anon.post("/api/projects", auth=OWNER, json={"name": "y"}, headers=other).status_code == 403
    )


def test_the_preflight_from_a_web_origin_allows_credentials_and_the_login_header(
    database, monkeypatch
):
    from app.main import create_app

    web = _web_origin(monkeypatch)
    # CORS reads WEB_ORIGINS when the app is built, so this test builds its own.
    r = TestClient(create_app()).options(
        "/api/node/runs",
        headers={
            "Origin": web,
            "Access-Control-Request-Method": "PUT",
            "Access-Control-Request-Headers": "authorization,content-type",
        },
    )
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == web
    assert r.headers["access-control-allow-credentials"] == "true"
    assert "authorization" in r.headers["access-control-allow-headers"].lower()


def test_a_null_origin_is_refused_on_a_state_change(anon):
    r = anon.post("/api/projects", auth=OWNER, json={"name": "x"}, headers={"Origin": "null"})
    assert r.status_code == 403


def test_the_desktop_route_is_checked_as_a_state_change_though_it_is_a_get(anon):
    add_run()
    other = {"Origin": "https://evil.example"}
    assert anon.get("/api/runs/r1/desktop", auth=OWNER, headers=other).status_code == 403
    assert anon.get("/api/runs/r1/desktop", auth=OWNER).status_code == 404  # no live desktop


@pytest.mark.parametrize(
    "header", ["Basic", "Basic ", "Basic !!!!", "Basic Zm9v", "Bearer abc", "", b"Basic \xff"]
)
def test_a_malformed_authorization_header_gets_401_not_500(anon, header):
    assert anon.get("/api/projects", headers={"Authorization": header}).status_code == 401


def test_the_schema_pages_need_the_owner_too(anon):
    for path in ("/openapi.json", "/docs"):
        assert anon.get(path).status_code == 401
        assert anon.get(path, auth=OWNER).status_code == 200


def _bare_app():
    """The check around routes the real app does not have: unlisted ones must need the owner."""
    from fastapi import FastAPI, WebSocket

    from app.owner import OwnerCheck

    bare = FastAPI()
    bare.add_middleware(OwnerCheck)

    @bare.get("/api/runs/r1/not-a-workspace-route")
    def unlisted():
        return {}

    @bare.get("/elsewhere")
    def outside_api():
        return {}

    @bare.websocket("/api/socket")
    async def socket(ws: WebSocket):
        await ws.accept()
        await ws.close()

    return bare


@pytest.mark.parametrize("path", ["/api/runs/r1/not-a-workspace-route", "/elsewhere"])
def test_a_route_that_is_not_listed_needs_the_owner(path):
    client = TestClient(_bare_app())
    client.auth = None
    assert client.get(path).status_code == 401
    assert client.get(path, auth=OWNER).status_code == 200


def test_a_websocket_needs_the_owner():
    from starlette.websockets import WebSocketDisconnect

    client = TestClient(_bare_app())
    client.auth = None
    with pytest.raises(WebSocketDisconnect), client.websocket_connect("/api/socket"):
        pass
    with client.websocket_connect("/api/socket", headers={"Authorization": _basic(OWNER)}):
        pass


def _basic(login):
    import base64

    return "Basic " + base64.b64encode(":".join(login).encode()).decode()


def test_a_root_path_does_not_hide_a_route_from_the_check():
    client = TestClient(_bare_app(), root_path="/x")
    client.auth = None
    assert client.get("/x/elsewhere").status_code == 401
    assert client.get("/x/elsewhere", auth=OWNER).status_code == 200


def test_a_cross_origin_read_is_not_blocked(anon):
    r = anon.get("/api/projects", auth=OWNER, headers={"Origin": "https://evil.example"})
    assert r.status_code == 200


def test_a_registry_needs_no_credentials(registry):
    assert registry.get("/api/health", auth=None).status_code == 200
    assert registry.get("/api/runs", auth=None).status_code != 401


def test_caddy_admits_exactly_the_workspace_routes():
    caddyfile = (Path(__file__).parents[2] / "infra" / "Caddyfile").read_text()
    caddy = re.search(r"@vm path_regexp (\S+)", caddyfile).group(1)
    assert caddy == WORKSPACE_ROUTES.pattern


def test_the_exempt_pattern_admits_the_workspace_routes_and_nothing_near_them():
    assert all(WORKSPACE_ROUTES.match(p) for p in WORKSPACE_SAMPLES)
    for path in ("/api/runs/r1", "/api/runs/r1/events", "/api/runs/r1/read/x", "/api/runs/r1/web"):
        assert not WORKSPACE_ROUTES.match(path), path


def test_every_workspace_route_the_app_mounts_is_exempt():
    # The routers that serve a workspace (each is include_in_schema=False): all their routes.
    routers = [reading.router, web_proxy.router, board.router, gpubox.vm_router, llm_gateway.router]
    mounted = {re.sub(r"\{[^}]+\}", "r1", r.path) for router in routers for r in router.routes}
    assert mounted and all(WORKSPACE_ROUTES.match(p) for p in mounted), mounted


@pytest.mark.parametrize(
    "entry",
    [
        "*",
        "null",
        "http://x.example/",
        "http://x.example/p",
        "HTTP://X.example",
        "ftp://x",
        "http://u@x",
    ],
)
def test_a_web_origin_that_is_not_an_exact_origin_stops_the_start(monkeypatch, entry):
    from pydantic import ValidationError

    from app.config import Settings

    monkeypatch.setenv("WEB_ORIGINS", json.dumps([entry]))
    with pytest.raises(ValidationError):
        Settings()


def test_an_exact_web_origin_is_accepted(monkeypatch):
    from app.config import Settings

    monkeypatch.setenv("WEB_ORIGINS", '["http://127.0.0.1:5173", "https://r.example"]')
    assert len(Settings().web_origins) == 2


def test_a_cross_site_desktop_get_is_refused_though_it_names_no_origin(anon):
    add_run()
    for site, want in (
        ("cross-site", 403),
        ("same-site", 403),
        ("same-origin", 404),
        ("none", 404),
    ):
        r = anon.get("/api/runs/r1/desktop", auth=OWNER, headers={"Sec-Fetch-Site": site})
        assert r.status_code == want, site


def test_every_route_of_the_app_is_the_owners_unless_it_is_a_listed_workspace_route(anon):
    """Walks the real app, so an owner route added to the exempt list fails here."""
    from app.owner import PUBLIC_ROUTES

    workspace = {
        id(r.endpoint)
        for router in (reading.router, web_proxy.router, board.router, gpubox.vm_router)
        for r in router.routes
    } | {id(r.endpoint) for r in llm_gateway.router.routes}
    checked = 0
    for route in _walk(app.routes):
        path = re.sub(r"\{[^}]+\}", "r1", route.path)
        exempt = path in PUBLIC_ROUTES or id(route.endpoint) in workspace
        assert bool(WORKSPACE_ROUTES.match(path) or path in PUBLIC_ROUTES) == exempt, path
        if exempt:
            continue
        for method in route.methods - {"HEAD", "OPTIONS"}:
            assert anon.request(method, path).status_code == 401, (method, path)
        checked += 1
    assert checked > 25


def _walk(routes):
    for route in routes:
        if hasattr(route, "endpoint") and hasattr(route, "methods"):
            yield route
        elif hasattr(route, "routes"):
            yield from _walk(route.routes)
        elif hasattr(route, "original_router"):
            yield from _walk(route.original_router.routes)


def test_an_exempt_route_stays_reachable_under_a_root_path(database):
    client = TestClient(app, root_path="/x")
    client.auth = None
    assert client.get("/x/api/health").status_code == 200
    assert client.get("/x/api/projects").status_code == 401
