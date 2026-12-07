"""The AT Protocol calls the node and the registry make: identity, records and blobs.

CIDs are computed here and never taken from a server's word, on reads and on writes. A record's
CID is the sha-256 of its DAG-CBOR encoding, and it is what an attestation and a strong reference
pin.
"""

import asyncio
import base64
import hashlib
import ipaddress
import json
import re
import socket
from dataclasses import dataclass

import dns.asyncresolver
import dns.exception
import httpx
import libipld
import structlog

from app.config import get_settings

logger = structlog.get_logger()
_NOT_PUBLIC = "the address is not a public internet address"

RUN = "dev.khimani.atelier.run"
ATTESTATION = "dev.khimani.atelier.attestation"
NODE = "dev.khimani.atelier.node"

_transport: httpx.AsyncBaseTransport | None = None  # tests replace it with a fake network
TIMEOUT = 15  # per read; FETCH_DEADLINE bounds the whole fetch
FETCH_DEADLINE = 120
HANDLE_DEADLINE = 5  # a handle lookup for the unauthenticated resolveHandle route
ERROR_BODY_MAX = 64 * 1024
RECORD_MAX = 1_000_000

_RAW, _DAG_CBOR = 0x55, 0x71
_AT_URI = re.compile(
    r"at://(did:[a-z]+:[A-Za-z0-9._:%-]+)/([A-Za-z0-9.-]+)/([A-Za-z0-9._:~-]{1,512})"
)


class NotFoundError(Exception):
    """A DID, record or blob that does not exist."""


class MismatchError(Exception):
    """Data that is not what its CID, size or document says it is."""


class UnsafeError(Exception):
    """An address the API will not fetch."""


def _cid(codec: int, data: bytes) -> str:
    digest = hashlib.sha256(data).digest()
    return "b" + base64.b32encode(bytes([1, codec, 0x12, 0x20]) + digest).decode().lower().rstrip(
        "="
    )


def blob_cid(data: bytes) -> str:
    return _cid(_RAW, data)


def _ipld(value):
    if isinstance(value, dict):
        if set(value) == {"$link"}:
            return libipld.CID.decode(value["$link"])
        if set(value) == {"$bytes"}:
            text = value["$bytes"]
            return base64.b64decode(text + "=" * (-len(text) % 4), validate=True)
        return {k: _ipld(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_ipld(v) for v in value]
    return value


def record_cid(value: dict) -> str:
    """The CID of a record given as JSON, in the form getRecord returns it."""
    return _cid(_DAG_CBOR, libipld.encode_dag_cbor(_ipld(value)))


@dataclass(frozen=True)
class AtUri:
    did: str
    collection: str
    rkey: str

    def __str__(self) -> str:
        return f"at://{self.did}/{self.collection}/{self.rkey}"

    @property
    def key(self) -> str:
        """The run's address in the web app and the mirror."""
        return f"{self.did}/{self.rkey}"


def parse_uri(uri: str) -> AtUri:
    m = _AT_URI.fullmatch(uri)
    if m is None or m[3] in (".", ".."):
        raise ValueError(f"not the AT-URI of a record: {uri!r}")
    return AtUri(m[1], m[2], m[3])


@dataclass(frozen=True)
class Record:
    uri: str
    cid: str
    value: dict


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=TIMEOUT, transport=_transport, follow_redirects=False)


async def check_public(url: str) -> None:
    """Refuses a URL that is not https or that resolves to a private, loopback or link-local
    address. PDS endpoints come from DID documents that anyone can write."""
    if get_settings().allow_private_network:
        return
    parts = httpx.URL(url)
    if parts.scheme != "https":
        raise UnsafeError("only https is fetched")
    # raw_host is the punycode name httpx connects to; host is the Unicode form, which getaddrinfo
    # may encode to a different name (faß.de becomes fass.de under IDNA 2003).
    name = parts.raw_host.decode("ascii")
    try:
        infos = await asyncio.to_thread(
            socket.getaddrinfo, name, parts.port or 443, proto=socket.IPPROTO_TCP
        )
    except (socket.gaierror, UnicodeError) as e:
        # UnicodeError: the idna codec refuses an empty or over-long label before any DNS query.
        # The reason reaches public run pages, so it must not tell a prober which names resolve.
        logger.info("name does not resolve", url=url, name=name)
        raise UnsafeError(_NOT_PUBLIC) from e
    # ponytail: DNS can change between this check and the request; pin the checked address in the
    # transport if an endpoint is ever seen doing that.
    for info in infos:
        if not ipaddress.ip_address(info[4][0]).is_global:
            logger.info("name is not a public address", url=url, name=name)
            raise UnsafeError(_NOT_PUBLIC)


async def _get(url: str, params: dict, limit: int) -> tuple[int, bytes]:
    return await _request("GET", url, limit, params=params)


async def _request(method: str, url: str, limit: int, **kwargs) -> tuple[int, bytes]:
    """The status and body of a request. A 2xx body may not pass `limit` bytes; any other status is
    read up to ERROR_BODY_MAX and truncated, so an error page is never taken for an oversized blob.
    The whole exchange, not only each read, must finish within FETCH_DEADLINE."""
    try:
        async with asyncio.timeout(FETCH_DEADLINE):
            return await _read(method, url, limit, **kwargs)
    except TimeoutError as e:
        raise httpx.ReadTimeout(f"{url}: not finished within {FETCH_DEADLINE} s") from e


async def _read(
    method: str, url: str, limit: int, headers: dict | None = None, **kwargs
) -> tuple[int, bytes]:
    # httpx inflates gzip and deflate without a cap, so a few hundred bytes can expand to hundreds
    # of megabytes before any length check. Identity coding makes the counted bytes the sent bytes,
    # which is also what the CID covers.
    headers = {**(headers or {}), "Accept-Encoding": "identity"}
    async with _client() as c, c.stream(method, url, headers=headers, **kwargs) as r:
        encoding = r.headers.get("content-encoding", "identity").strip().lower()
        if encoding not in ("", "identity"):
            raise MismatchError(f"{url}: sent Content-Encoding {encoding}, which was not asked for")
        ok = r.is_success
        cap = limit if ok else ERROR_BODY_MAX
        body = bytearray()
        async for chunk in r.aiter_raw():
            body += chunk
            if len(body) > cap:
                if ok:
                    raise MismatchError(f"{url}: longer than the {limit} bytes expected")
                break
        return r.status_code, bytes(body[:cap])


def _json_object(body: bytes, what: str) -> dict:
    try:
        value = json.loads(body)
    except (ValueError, RecursionError) as e:
        raise MismatchError(f"{what}: not JSON") from e
    if not isinstance(value, dict):
        raise MismatchError(f"{what}: not a JSON object")
    return value


def _error(status: int, body: bytes) -> str | None:
    if status != 400:
        return None
    try:
        return _json_object(body, "error body").get("error")
    except MismatchError:
        return None


class TokenRejectedError(httpx.HTTPStatusError):
    """The PDS refused the access token as expired, revoked or malformed."""


# A PDS answers an expired access token with 400 ExpiredToken and others with 401.
_TOKEN_ERRORS = {"ExpiredToken", "InvalidToken", "AuthenticationRequired"}


def _error_name(body: bytes) -> object:
    try:
        reply = json.loads(body)
    except ValueError:
        return None
    return reply.get("error") if isinstance(reply, dict) else None


def _http_error(
    label: str, url: str, status: int, cls: type[httpx.HTTPStatusError] = httpx.HTTPStatusError
) -> httpx.HTTPStatusError:
    return cls(
        f"{label}: HTTP {status}",
        request=httpx.Request("GET", url),
        response=httpx.Response(status),
    )


def _checked_cid(value: dict, what: str) -> str:
    try:
        return record_cid(value)
    except (ValueError, TypeError, OverflowError, RecursionError) as e:
        raise MismatchError(f"{what}: the record cannot be encoded: {e}") from e


async def did_document(did: str) -> dict:
    if did.startswith("did:plc:"):
        url = f"{get_settings().plc_url}/{did}"
    elif did.startswith("did:web:") and ":" not in did.removeprefix("did:web:"):
        url = f"https://{did.removeprefix('did:web:')}/.well-known/did.json"
        await check_public(url)
    else:
        raise NotFoundError(f"{did}: not a DID this API resolves")
    status, body = await _get(url, {}, RECORD_MAX)
    if status in (404, 410):
        raise NotFoundError(f"{did}: no DID document")
    if status != 200:
        raise _http_error(url, url, status)
    doc = _json_object(body, f"{did}: DID document")
    if doc.get("id") != did:
        raise MismatchError(f"{did}: the DID document is for {doc.get('id')!r}")
    return doc


def _is_fetchable(endpoint: str) -> bool:
    """A DID document is written by its owner, so its endpoint can be a string httpx rejects or
    a port no socket has, and either would fail later outside this module's exceptions."""
    try:
        url = httpx.URL(endpoint)
        return bool(url.host) and (url.port or 0) <= 65535
    except (httpx.InvalidURL, ValueError):
        return False


def pds_endpoint(doc: dict) -> str:
    services = doc.get("service")
    for service in services if isinstance(services, list) else []:
        if not isinstance(service, dict):
            continue
        is_pds = service.get("id") in ("#atproto_pds", f"{doc.get('id')}#atproto_pds")
        endpoint = service.get("serviceEndpoint")
        if (
            is_pds
            and service.get("type") == "AtprotoPersonalDataServer"
            and isinstance(endpoint, str)
            and _is_fetchable(endpoint.rstrip("/"))
        ):
            return endpoint.rstrip("/")
    raise NotFoundError(f"{doc.get('id')}: the DID document names no PDS")


async def pds_for(did: str) -> str:
    pds = pds_endpoint(await did_document(did))
    await check_public(pds)
    return pds


async def get_record(pds: str, uri: AtUri) -> Record:
    params = {"repo": uri.did, "collection": uri.collection, "rkey": uri.rkey}
    status, body = await _get(f"{pds}/xrpc/com.atproto.repo.getRecord", params, RECORD_MAX)
    if _error(status, body) == "RecordNotFound":
        raise NotFoundError(f"{uri}: no such record")
    if status != 200:
        raise _http_error(str(uri), pds, status)
    reply = _json_object(body, f"{uri}: getRecord reply")
    value = reply.get("value")
    if not isinstance(value, dict):
        raise MismatchError(f"{uri}: the PDS sent no record")
    cid = _checked_cid(value, str(uri))
    if reply.get("cid") != cid:
        raise MismatchError(
            f"{uri}: the PDS says its CID is {reply.get('cid')}, but it hashes to {cid}"
        )
    return Record(str(uri), cid, value)


async def get_blob(pds: str, did: str, cid: str, size: int) -> bytes:
    """The blob's bytes, refused when they pass `size` or do not match `cid`."""
    status, body = await _get(
        f"{pds}/xrpc/com.atproto.sync.getBlob", {"did": did, "cid": cid}, size
    )
    if _error(status, body) == "BlobNotFound":
        raise NotFoundError(f"{did}: no blob {cid}")
    if status != 200:
        raise _http_error(cid, pds, status)
    if blob_cid(body) != cid:
        raise MismatchError(f"blob {cid} does not match its CID")
    if len(body) != size:
        raise MismatchError(f"blob {cid} is {len(body)} bytes, not the {size} declared")
    return body


async def create_session(pds: str, did: str, password: str) -> str:
    url = f"{pds}/xrpc/com.atproto.server.createSession"
    status, reply = await _request(
        "POST", url, RECORD_MAX, json={"identifier": did, "password": password}
    )
    if status != 200:
        raise _http_error(pds, url, status)
    token = _json_object(reply, "createSession reply").get("accessJwt")
    if not isinstance(token, str):
        raise MismatchError("createSession reply: no accessJwt")
    return token


async def put_record(pds: str, token: str, uri: AtUri, record: dict) -> Record:
    body = {"repo": uri.did, "collection": uri.collection, "rkey": uri.rkey, "record": record}
    headers = {"Authorization": f"Bearer {token}"}
    url = f"{pds}/xrpc/com.atproto.repo.putRecord"
    status, content = await _request("POST", url, RECORD_MAX, headers=headers, json=body)
    if status in (400, 401) and _error_name(content) in _TOKEN_ERRORS:
        raise _http_error(str(uri), url, status, TokenRejectedError)
    if status != 200:
        raise _http_error(str(uri), url, status)
    reply = _json_object(content, f"{uri}: putRecord reply")
    cid = _checked_cid(record, str(uri))
    if reply.get("cid") != cid or reply.get("uri") != str(uri):
        raise MismatchError(
            f"{uri}: the PDS stored {reply.get('uri')} as {reply.get('cid')}, not {cid}"
        )
    return Record(str(uri), cid, record)


async def post_json(url: str, body: dict) -> None:
    status, _ = await _request("POST", url, RECORD_MAX, json=body)
    if not 200 <= status < 300:
        raise _http_error(url, url, status)


_HANDLE = re.compile(r"([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]([a-z0-9-]{0,61}[a-z0-9])?")
_RESOLVED_DID = re.compile(r"did:(plc:[a-z0-9]{1,64}|web:[A-Za-z0-9.-]+)")


async def _dns_txt(name: str) -> list[str]:
    try:
        answer = await dns.asyncresolver.resolve(name, "TXT", lifetime=HANDLE_DEADLINE)
    except dns.exception.DNSException:
        return []
    return [b"".join(r.strings).decode(errors="replace") for r in answer]


async def resolve_handle(handle: str) -> str | None:
    """The DID a handle names through its DNS TXT record or its HTTPS well-known file, or None.
    Only did:plc: and did:web: results count, the DIDs did_document can read. The caller picks
    the domain and the endpoint is unauthenticated, so the whole lookup has a short deadline."""
    handle = handle.lower()
    if len(handle) > 253 or not _HANDLE.fullmatch(handle):
        return None
    try:
        async with asyncio.timeout(HANDLE_DEADLINE):
            return await _lookup(handle)
    except TimeoutError:
        return None


async def _lookup(handle: str) -> str | None:
    records = [t for t in await _dns_txt(f"_atproto.{handle}") if t.startswith("did=")]
    if len(records) == 1 and _RESOLVED_DID.fullmatch(records[0].removeprefix("did=")):
        return records[0].removeprefix("did=")
    url = f"https://{handle}/.well-known/atproto-did"
    try:
        await check_public(url)
        status, body = await _get(url, {}, 2048)
    except (UnsafeError, MismatchError, httpx.HTTPError):
        return None
    text = body.decode(errors="replace").strip()
    return text if status == 200 and _RESOLVED_DID.fullmatch(text) else None
