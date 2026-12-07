import asyncio
import socket

import pytest

from app.config import get_settings
from app.net import atproto

RESOLVE = "/xrpc/com.atproto.identity.resolveHandle"


def no_dns(monkeypatch, answers: dict[str, list[str]] | None = None):
    async def txt(name: str) -> list[str]:
        return (answers or {}).get(name, [])

    monkeypatch.setattr(atproto, "_dns_txt", txt)


def test_the_client_metadata_asks_to_write_run_records_and_upload_blobs(registry):
    body = registry.get("/oauth-client-metadata.json").json()
    assert body["client_id"] == "http://localhost:8000/oauth-client-metadata.json"
    assert body["redirect_uris"] == ["http://localhost:8000/oauth/callback"]
    assert body["scope"] == "atproto repo:dev.khimani.atelier.run blob:*/*"
    assert (
        body["token_endpoint_auth_method"],
        body["application_type"],
        body["dpop_bound_access_tokens"],
    ) == ("none", "web", True)


def test_a_handle_resolves_through_dns(registry, monkeypatch):
    no_dns(monkeypatch, {"_atproto.alice.example.com": ["did=did:plc:abc123"]})
    answer = registry.get(RESOLVE, params={"handle": "Alice.Example.com"}).json()
    assert answer == {"did": "did:plc:abc123"}


def test_a_handle_resolves_through_https_when_dns_has_no_answer(registry, net, monkeypatch):
    no_dns(monkeypatch)
    net.web["https://bob.example.com/.well-known/atproto-did"] = "did:plc:bob123\n"
    answer = registry.get(RESOLVE, params={"handle": "bob.example.com"}).json()
    assert answer == {"did": "did:plc:bob123"}


@pytest.mark.parametrize("handle", ["not a handle", "nobody.example.com"])
def test_an_unknown_or_malformed_handle_is_not_found(registry, monkeypatch, handle):
    no_dns(monkeypatch)
    r = registry.get(RESOLVE, params={"handle": handle})
    assert (r.status_code, r.json()["error"]) == (400, "HandleNotFound")


def test_a_malformed_handle_is_not_looked_up(monkeypatch):
    async def txt(name: str) -> list[str]:
        raise AssertionError("DNS was queried")

    monkeypatch.setattr(atproto, "_dns_txt", txt)

    assert asyncio.run(atproto.resolve_handle("a b.example.com")) is None


@pytest.mark.parametrize(
    "records",
    [
        ["did:plc:abc123"],
        ["did=did:plc:abc123", "did=did:plc:def456"],
    ],
)
def test_only_one_valid_did_record_counts(net, monkeypatch, records):
    no_dns(monkeypatch, {"_atproto.carol.example.com": records})
    assert asyncio.run(atproto.resolve_handle("carol.example.com")) is None


def test_a_stalled_https_answer_resolves_to_none_within_the_deadline(net, monkeypatch):
    no_dns(monkeypatch)

    async def stalled(url, params, limit):
        await asyncio.sleep(30)

    monkeypatch.setattr(atproto, "_get", stalled)
    monkeypatch.setattr(atproto, "HANDLE_DEADLINE", 0.05)
    assert asyncio.run(atproto.resolve_handle("slow.example.com")) is None


def test_the_https_step_refuses_a_private_address(net, monkeypatch):
    no_dns(monkeypatch)
    net.web["https://inside.example.com/.well-known/atproto-did"] = "did:plc:abc123"
    monkeypatch.setenv("ALLOW_PRIVATE_NETWORK", "false")
    get_settings.cache_clear()
    private = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", 443))]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: private)
    assert asyncio.run(atproto.resolve_handle("inside.example.com")) is None


def test_a_well_known_file_over_the_cap_resolves_to_none(net, monkeypatch):
    no_dns(monkeypatch)
    # strip() would turn this into a valid DID, so only the body cap refuses it.
    net.web["https://big.example.com/.well-known/atproto-did"] = "did:plc:abc123" + " " * 3000
    assert asyncio.run(atproto.resolve_handle("big.example.com")) is None


def test_a_well_known_file_with_an_error_status_resolves_to_none(net, monkeypatch):
    no_dns(monkeypatch)

    async def not_found(url, params, limit):
        return 404, b"did:plc:abc123"

    monkeypatch.setattr(atproto, "_get", not_found)
    assert asyncio.run(atproto.resolve_handle("gone.example.com")) is None


def test_a_did_the_module_does_not_accept_is_not_a_resolution(registry, net, monkeypatch):
    no_dns(monkeypatch, {"_atproto.eve.example.com": ["did=did:key:zabc"]})
    net.web["https://eve.example.com/.well-known/atproto-did"] = "did:key:zabc"
    r = registry.get(RESOLVE, params={"handle": "eve.example.com"})
    assert r.status_code == 400


@pytest.fixture
def served_registry(tmp_path, monkeypatch):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html>")
    monkeypatch.setenv("WEB_DIST_DIR", str(dist))


def test_the_routes_answer_ahead_of_the_web_app_catch_all(served_registry, registry, monkeypatch):
    no_dns(monkeypatch, {"_atproto.alice.example.com": ["did=did:plc:abc123"]})
    assert registry.get("/oauth-client-metadata.json").json()["client_name"] == "Atelier"
    answer = registry.get(RESOLVE, params={"handle": "alice.example.com"}).json()
    assert answer == {"did": "did:plc:abc123"}
