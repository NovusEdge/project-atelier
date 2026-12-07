import asyncio
import gzip
import json
import socket

import httpx
import pytest
from fakenet import Transport

from app.config import get_settings
from app.net import atproto

DID = "did:plc:z5qvcre3wfdd3sq5mhojbhhm"
EVENTS_CID = "bafkreienxwzmorrpz2v74nvhg62e2vu7iell37wsbjyfagiy3nvwwsvyay"
BUNDLE_CID = "bafkreihdizbsainqif4vddmwctzvmdgnoe2uutxbaho4xcj5nfm2tvrqdq"
# A record and its CID exactly as the reference PDS (@atproto/dev-env 0.8.3) stored and reported it.
PDS_RECORD = {
    "kind": "test",
    "node": DID,
    "$type": "dev.khimani.atelier.run",
    "files": [
        {
            "blob": {
                "ref": {"$link": EVENTS_CID},
                "size": 8,
                "$type": "blob",
                "mimeType": "text/plain",
            },
            "path": "events.jsonl",
            "bytes": 8,
        },
        {
            "blob": {
                "ref": {"$link": BUNDLE_CID},
                "size": 8,
                "$type": "blob",
                "mimeType": "application/json",
            },
            "path": "bundle.json",
            "bytes": 8,
        },
    ],
    "license": "CC-BY-4.0",
    "createdAt": "2026-12-05T10:00:00.000Z",
    "schemaVersion": 1,
}
PDS_RECORD_CID = "bafyreidkjtvnkamj2t3fyt5j7jbvsufjmh5vc4ljsiyxyo75yfay27vhja"


def test_a_blob_cid_matches_the_one_the_reference_pds_gave():
    assert atproto.blob_cid(b"atelier\n") == EVENTS_CID
    assert atproto.blob_cid(b'{"a":1}\n') == BUNDLE_CID


def test_a_record_cid_matches_the_one_the_reference_pds_gave():
    assert atproto.record_cid(PDS_RECORD) == PDS_RECORD_CID


@pytest.mark.parametrize(
    "bad",
    [
        f"at://{DID}/{atproto.RUN}/..",
        "at://alice.test/x/y",
    ],
)
def test_anything_else_is_not_an_at_uri(bad):
    with pytest.raises(ValueError):
        atproto.parse_uri(bad)


async def test_a_pds_that_misstates_a_record_cid_is_caught(net):
    net.account(DID)
    net.put(DID, atproto.RUN, BUNDLE_CID, PDS_RECORD)
    net.claimed[(DID, atproto.RUN, BUNDLE_CID)] = PDS_RECORD_CID.replace("a", "b", 1)
    uri = atproto.parse_uri(f"at://{DID}/{atproto.RUN}/{BUNDLE_CID}")
    with pytest.raises(atproto.MismatchError):
        await atproto.get_record("https://pds.test", uri)


async def test_a_missing_record_and_a_missing_did_are_not_found(net):
    net.account(DID)
    uri = atproto.parse_uri(f"at://{DID}/{atproto.RUN}/{BUNDLE_CID}")
    with pytest.raises(atproto.NotFoundError):
        await atproto.get_record("https://pds.test", uri)
    with pytest.raises(atproto.NotFoundError):
        await atproto.pds_for("did:plc:nobody")


async def test_a_blob_longer_than_declared_is_cut_off_and_refused(net):
    net.account(DID)
    ref = net.blob(DID, b"atelier\n", "text/plain")
    net.extra_bytes[ref["ref"]["$link"]] = b"x" * 100_000
    with pytest.raises(atproto.MismatchError, match="longer than"):
        await atproto.get_blob("https://pds.test", DID, ref["ref"]["$link"], 8)


async def test_a_blob_that_does_not_match_its_cid_is_refused(net):
    net.account(DID)
    net.accounts[DID].blobs[EVENTS_CID] = b"altered\n"
    with pytest.raises(atproto.MismatchError, match="CID"):
        await atproto.get_blob("https://pds.test", DID, EVENTS_CID, 8)


@pytest.fixture
def public_only(monkeypatch):
    monkeypatch.setenv("ALLOW_PRIVATE_NETWORK", "false")
    get_settings.cache_clear()

    def resolve(host, *args, **kwargs):
        # getaddrinfo returns an IP literal as it is.
        address = {"pds.example.com": "93.184.216.34", "internal.example.com": "10.0.0.5"}.get(
            host, host
        )
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)


@pytest.mark.parametrize(
    "url",
    [
        "http://pds.example.com",
        "https://internal.example.com",
        "https://169.254.169.254",
        "https://[::1]",
    ],
)
async def test_a_private_or_plain_http_endpoint_is_refused(public_only, url):
    with pytest.raises(atproto.UnsafeError) as refused:
        await atproto.check_public(url)
    assert "internal.example.com" not in str(refused.value)
    assert "127.0.0.1" not in str(refused.value)


async def test_the_name_resolved_is_the_name_httpx_connects_to(public_only, monkeypatch):
    seen = []

    def resolve(host, *args, **kwargs):
        seen.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    await atproto.check_public("https://faß.de/")
    assert seen == ["xn--fa-hia.de"]


async def test_a_refusal_does_not_say_whether_the_host_resolves(public_only, monkeypatch):
    def fail(*args, **kwargs):
        raise socket.gaierror("no such host")

    monkeypatch.setattr(socket, "getaddrinfo", fail)
    with pytest.raises(atproto.UnsafeError) as refused:
        await atproto.check_public("https://nowhere.example.com")
    assert "nowhere" not in str(refused.value)
    assert "resolve" not in str(refused.value)


def serve(monkeypatch, handler):
    monkeypatch.setattr(atproto, "_transport", Transport(handler))


URI = atproto.parse_uri(f"at://{DID}/{atproto.RUN}/{BUNDLE_CID}")


async def test_a_compressed_response_is_refused_without_being_decoded(net, monkeypatch):
    seen = []

    def handler(request):
        seen.append(request.headers["accept-encoding"])
        bomb = gzip.compress(b"\0" * 10_000_000)
        return httpx.Response(200, content=bomb, headers={"content-encoding": "gzip"})

    serve(monkeypatch, handler)
    with pytest.raises(atproto.MismatchError, match="Content-Encoding"):
        await atproto.get_blob("https://pds.test", DID, EVENTS_CID, 8)
    assert seen == ["identity"]


async def test_a_missing_small_blob_is_not_found_not_oversized(net):
    net.account(DID)
    with pytest.raises(atproto.NotFoundError):
        await atproto.get_blob("https://pds.test", DID, EVENTS_CID, 4)


async def test_a_pds_that_is_down_is_an_http_error_even_for_a_small_blob(net):
    net.account(DID)
    net.down.add("pds.test")
    with pytest.raises(httpx.HTTPStatusError, match=f"{EVENTS_CID}: HTTP 503"):
        await atproto.get_blob("https://pds.test", DID, EVENTS_CID, 4)
    with pytest.raises(httpx.HTTPStatusError, match=f"{URI}: HTTP 503"):
        await atproto.get_record("https://pds.test", URI)


async def test_a_blob_shorter_than_declared_is_refused(net):
    net.account(DID)
    ref = net.blob(DID, b"atelier\n", "text/plain")
    with pytest.raises(atproto.MismatchError, match="not the 9 declared"):
        await atproto.get_blob("https://pds.test", DID, ref["ref"]["$link"], 9)


class Stalled(httpx.AsyncBaseTransport):
    async def handle_async_request(self, request):
        await asyncio.sleep(3600)


async def test_a_fetch_that_never_finishes_times_out_as_an_http_error(monkeypatch):
    monkeypatch.setattr(atproto, "_transport", Stalled())
    monkeypatch.setattr(atproto, "FETCH_DEADLINE", 0.05)
    with pytest.raises(httpx.ReadTimeout):
        await atproto.get_blob("https://pds.test", DID, EVENTS_CID, 8)


@pytest.mark.parametrize(
    "body", [b"not json", b'["a"]', b'{"value": {"x": {"$link": "nope"}}, "cid": "x"}']
)
async def test_a_malformed_record_reply_is_a_mismatch(net, monkeypatch, body):
    serve(monkeypatch, lambda request: httpx.Response(200, content=body))
    with pytest.raises(atproto.MismatchError):
        await atproto.get_record("https://pds.test", URI)


@pytest.mark.parametrize("body", [b'{"id": "other"}'])
async def test_a_malformed_did_document_is_a_mismatch(net, monkeypatch, body):
    serve(monkeypatch, lambda request: httpx.Response(200, content=body))
    with pytest.raises(atproto.MismatchError):
        await atproto.pds_for(DID)


@pytest.mark.parametrize("service", ["x", ["x"], [{"id": "#atproto_pds", "type": "Other"}]])
def test_a_did_document_that_names_no_pds_is_not_found(service):
    with pytest.raises(atproto.NotFoundError):
        atproto.pds_endpoint({"id": DID, "service": service})


async def test_a_did_web_document_names_the_pds(net):
    did = "did:web:example.test"
    doc = {
        "id": did,
        "service": [
            {
                "id": "#atproto_pds",
                "type": "AtprotoPersonalDataServer",
                "serviceEndpoint": "https://pds.example.test/",
            }
        ],
    }
    net.web["https://example.test/.well-known/did.json"] = json.dumps(doc)
    assert await atproto.pds_for(did) == "https://pds.example.test"
    with pytest.raises(atproto.NotFoundError):
        await atproto.pds_for("did:web:example.test:path")


def test_bytes_with_characters_outside_base64_are_refused():
    with pytest.raises(ValueError):
        atproto.record_cid({"b": {"$bytes": "aGk!"}})


async def test_a_put_that_the_pds_reports_under_another_cid_is_caught(net, monkeypatch):
    uri = atproto.parse_uri(f"at://{DID}/{atproto.NODE}/self")
    reply = {"uri": str(uri), "cid": PDS_RECORD_CID}
    serve(monkeypatch, lambda request: httpx.Response(200, json=reply))
    with pytest.raises(atproto.MismatchError):
        await atproto.put_record(
            "https://pds.test", "t", uri, {"$type": atproto.NODE, "schemaVersion": 1}
        )


async def test_a_record_nested_past_the_recursion_limit_is_a_mismatch(net, monkeypatch):
    value = {"$type": atproto.RUN}
    for _ in range(1_500):
        value = {"n": value}
    body = json.dumps({"value": value, "cid": PDS_RECORD_CID}).encode()
    serve(monkeypatch, lambda request: httpx.Response(200, content=body))
    with pytest.raises(atproto.MismatchError):
        await atproto.get_record("https://pds.test", URI)


@pytest.mark.parametrize("endpoint", ["https://☃.com", "https://pds.test:99999", "https://"])
def test_an_endpoint_httpx_cannot_use_is_not_a_pds(endpoint):
    service = {"id": "#atproto_pds", "type": "AtprotoPersonalDataServer"}
    with pytest.raises(atproto.NotFoundError):
        atproto.pds_endpoint({"id": DID, "service": [service | {"serviceEndpoint": endpoint}]})


async def test_a_failed_post_is_an_http_error(net, monkeypatch):
    serve(monkeypatch, lambda request: httpx.Response(503))
    with pytest.raises(httpx.HTTPStatusError, match="HTTP 503"):
        await atproto.post_json("https://registry.test/x", {"a": 1})


async def test_a_did_document_error_names_its_url(net):
    net.down.add("plc.test")
    with pytest.raises(httpx.HTTPStatusError, match=f"https://plc.test/{DID}: HTTP 503"):
        await atproto.did_document(DID)


@pytest.mark.parametrize("host", ["a..b.com"])
async def test_a_host_the_idna_codec_refuses_is_unsafe_not_a_unicode_error(host, monkeypatch):
    monkeypatch.setenv("ALLOW_PRIVATE_NETWORK", "false")
    get_settings.cache_clear()
    # The real getaddrinfo: the codec fails before any DNS query, so no network is touched.
    with pytest.raises(atproto.UnsafeError):
        await atproto.check_public(f"https://{host}")
    with pytest.raises(atproto.UnsafeError):
        await atproto.did_document(f"did:web:{host}")
