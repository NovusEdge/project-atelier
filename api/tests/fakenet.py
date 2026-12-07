"""A PLC directory and PDSes in memory, answered through httpx.MockTransport."""

import json
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from app.net import atproto, bundles

PLC = "https://plc.test"


class _Chunks(httpx.AsyncByteStream):
    def __init__(self, body: bytes) -> None:
        self.body = body

    async def __aiter__(self):
        for start in range(0, len(self.body), 1024):
            yield self.body[start : start + 1024]


class Transport(httpx.AsyncBaseTransport):
    """MockTransport hands the client a response that is already read, which aiter_raw refuses;
    this one streams the body in 1 KiB chunks, as a network does."""

    def __init__(self, handler) -> None:
        self.handler = handler

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        await request.aread()
        reply = self.handler(request)
        # The stream still holds the bytes as the handler gave them; reply.content is decoded.
        raw = b"".join(reply.stream)
        return httpx.Response(reply.status_code, headers=reply.headers, stream=_Chunks(raw))


@dataclass
class Account:
    did: str
    pds: str
    password: str = "app-password"
    records: dict[tuple[str, str], dict] = field(default_factory=dict)
    blobs: dict[str, bytes] = field(default_factory=dict)


class FakeNet:
    def __init__(self) -> None:
        self.accounts: dict[str, Account] = {}
        # A CID the PDS reports instead of the true one, by (did, collection, rkey).
        self.claimed: dict[tuple[str, str, str], str] = {}
        # Bytes a PDS appends to a blob when it serves it, by CID.
        self.extra_bytes: dict[str, bytes] = {}
        # JSON bodies POSTed to any host that is not a PDS, such as the appview.
        self.posted: list[tuple[str, dict]] = []
        # Text served at a URL on a host that is not a PDS, such as a handle's well-known file.
        self.web: dict[str, str] = {}
        # Hosts that answer 503, as a PDS that is down does.
        self.down: set[str] = set()
        # The CIDs of every blob fetched, in order.
        self.fetched_blobs: list[str] = []

    def account(self, did: str, pds: str = "https://pds.test") -> Account:
        self.accounts[did] = Account(did, pds)
        return self.accounts[did]

    def blob(self, did: str, data: bytes, mime: str) -> dict:
        cid = atproto.blob_cid(data)
        self.accounts[did].blobs[cid] = data
        return {"$type": "blob", "ref": {"$link": cid}, "mimeType": mime, "size": len(data)}

    def put(self, did: str, collection: str, rkey: str, value: dict) -> str:
        value = {"$type": collection} | value
        self.accounts[did].records[(collection, rkey)] = value
        return atproto.record_cid(value)

    def publish_run(self, did: str, run_dir: Path, **over) -> tuple[str, str]:
        """Uploads a bundle's files and writes its run record, as the web app does. Returns the
        record's AT-URI and CID."""
        bundle = json.loads((run_dir / "bundle.json").read_text())
        files = [
            {"path": p, "blob": self.blob(did, d, bundles.mime_type(p)), "bytes": len(d)}
            for p, d in bundles.files(run_dir).items()
        ]
        record = {
            "schemaVersion": 1,
            "kind": bundle["kind"],
            "license": bundle["license"],
            "node": bundle["node"],
            "files": files,
            "createdAt": "2026-12-05T10:00:00.000Z",
        }
        for field_name, key in (("fork_of", "forkOf"), ("reproduces", "reproduces")):
            if bundle.get(field_name):
                record[key] = bundle[field_name]
        rkey = atproto.blob_cid((run_dir / "bundle.json").read_bytes())
        return f"at://{did}/{atproto.RUN}/{rkey}", self.put(did, atproto.RUN, rkey, record | over)

    def attest_run(self, node: str, uri: str, cid: str) -> tuple[str, str]:
        """Writes the attestation a node writes for a run record."""
        rkey = atproto.parse_uri(uri).rkey
        value = {
            "schemaVersion": 1,
            "subject": {"uri": uri, "cid": cid},
            "checks": ["schema"],
            "harnessVersion": "atelier@example",
            "createdAt": "2026-12-05T10:01:00.000Z",
        }
        cid = self.put(node, atproto.ATTESTATION, rkey, value)
        return f"at://{node}/{atproto.ATTESTATION}/{rkey}", cid

    def _pds(self, host: str) -> list[Account]:
        return [a for a in self.accounts.values() if httpx.URL(a.pds).host == host]

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        if url.host in self.down:
            return httpx.Response(503, json={"error": "Unavailable"})
        if f"{url.scheme}://{url.host}" == PLC:
            return self._did_document(url.path.lstrip("/"))
        if not self._pds(url.host):
            return self._web(request)
        answer = {
            "com.atproto.repo.getRecord": self._get_record,
            "com.atproto.sync.getBlob": self._get_blob,
            "com.atproto.server.createSession": self._create_session,
            "com.atproto.repo.putRecord": self._put_record,
        }.get(url.path.removeprefix("/xrpc/"))
        if answer is None:
            return httpx.Response(501, json={"error": "MethodNotImplemented"})
        return answer(request)

    def _did_document(self, did: str) -> httpx.Response:
        account = self.accounts.get(did)
        if account is None:
            return httpx.Response(404, json={"message": "DID not registered"})
        service = {
            "id": "#atproto_pds",
            "type": "AtprotoPersonalDataServer",
            "serviceEndpoint": account.pds,
        }
        return httpx.Response(200, json={"id": account.did, "service": [service]})

    def _web(self, request: httpx.Request) -> httpx.Response:
        """A host that is not a PDS: text served by URL, and every POST recorded."""
        if request.method == "GET":
            text = self.web.get(str(request.url.copy_with(query=None)))
            return httpx.Response(404) if text is None else httpx.Response(200, text=text)
        self.posted.append((str(request.url), json.loads(request.content or b"{}")))
        return httpx.Response(202, json={})

    def _get_record(self, request: httpx.Request) -> httpx.Response:
        q = request.url.params
        account = self.accounts.get(q["repo"])
        value = account.records.get((q["collection"], q["rkey"])) if account else None
        if value is None:
            return httpx.Response(
                400, json={"error": "RecordNotFound", "message": "Could not locate record"}
            )
        cid = self.claimed.get((q["repo"], q["collection"], q["rkey"]), atproto.record_cid(value))
        uri = f"at://{q['repo']}/{q['collection']}/{q['rkey']}"
        return httpx.Response(200, json={"uri": uri, "cid": cid, "value": value})

    def _get_blob(self, request: httpx.Request) -> httpx.Response:
        q = request.url.params
        self.fetched_blobs.append(q["cid"])
        account = self.accounts.get(q["did"])
        data = account.blobs.get(q["cid"]) if account else None
        if data is None:
            return httpx.Response(400, json={"error": "BlobNotFound", "message": "Blob not found"})
        return httpx.Response(200, content=data + self.extra_bytes.get(q["cid"], b""))

    def _create_session(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        account = self.accounts.get(body.get("identifier"))
        if account is None or body.get("password") != account.password:
            return httpx.Response(
                401, json={"error": "AuthenticationRequired", "message": "Invalid password"}
            )
        return httpx.Response(200, json={"did": account.did, "accessJwt": f"token-{account.did}"})

    def _put_record(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        account = self.accounts[body["repo"]]
        if request.headers.get("authorization") != f"Bearer token-{account.did}":
            return httpx.Response(
                401, json={"error": "AuthenticationRequired", "message": "Bad token"}
            )
        cid = self.put(account.did, body["collection"], body["rkey"], body["record"])
        uri = f"at://{account.did}/{body['collection']}/{body['rkey']}"
        return httpx.Response(200, json={"uri": uri, "cid": cid})
