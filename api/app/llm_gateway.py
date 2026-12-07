"""The model gateway: a track's agent calls its model through the API, which holds the keys.
Claude Code calls the Anthropic-shaped route; pi the OpenAI-shaped one, which the API forwards
to Verda Inference.

A workspace holds its track's token, sent by Claude Code as ANTHROPIC_AUTH_TOKEN. Like atelier
web, the route is outside the owner's login (app/owner.py) and works only while that track runs.
"""

import json
from collections.abc import AsyncIterator

import httpx
from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import approvals
from app.config import get_settings
from app.db import get_engine
from app.models import LlmCallRow
from app.web_proxy import check_token

router = APIRouter(prefix="/api/runs", include_in_schema=False)
UPSTREAM = "https://api.anthropic.com"
_transport: httpx.AsyncBaseTransport | None = None  # tests inject a MockTransport
# Headers Claude Code needs back: retry advice, rate-limit state and the request id.
_RETURNED = ("content-type", "request-id", "retry-after", "x-should-retry")


def _token(authorization: str | None, x_api_key: str | None) -> str:
    """Claude Code sends ANTHROPIC_AUTH_TOKEN as a bearer and ANTHROPIC_API_KEY as x-api-key."""
    return (authorization or "").removeprefix("Bearer ").strip() or (x_api_key or "").strip()


def _payload(raw: bytes) -> dict:
    try:
        body = json.loads(raw)
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise HTTPException(422, "the body must be a JSON object")
    if not isinstance(body.get("stream", False), bool):
        raise HTTPException(422, "stream must be true or false")
    return body


def _spent(s: Session, run_id: str) -> int:
    counted = LlmCallRow.input_tokens + LlmCallRow.cache_write_tokens + LlmCallRow.output_tokens
    total = s.scalar(select(func.sum(counted)).where(LlmCallRow.run_id == run_id))
    return total or 0


def _admit(run_id: str, token: str, model: object, *, count: bool, harness: str = "claude") -> str:
    """The track's own token, its agent's route, its model, and, for a call that spends, tokens
    left in the run. Returns the track."""
    st = get_settings()
    with Session(get_engine()) as s:
        track = check_token(s, run_id, token)
        if track.harness != harness:
            raise HTTPException(
                403, f"track {track.id} runs {track.harness}, which calls its own route"
            )
        if model != track.model:
            raise HTTPException(403, f"this track may call only {track.model}")
        # ponytail: checked before the call, so parallel calls can each pass at the limit and
        # overshoot it by one call's worth; a reservation per call fixes that if it matters.
        limit = st.agent_token_limit + approvals.raised_in(s, run_id, "model_tokens")
        if count and _spent(s, run_id) >= limit:
            raise HTTPException(429, f"this run has spent its {limit} tokens")
        return track.id


def _upstream_headers(request: Request) -> dict[str, str]:
    """Every anthropic-* header unchanged, the API's key in place of the track token, and no
    accept-encoding, so the stream arrives as text the gateway can read usage from."""
    headers = {k: v for k, v in request.headers.items() if k.startswith("anthropic-")}
    headers["content-type"] = "application/json"
    headers["x-api-key"] = get_settings().anthropic_api_key.get_secret_value()
    return headers


def _returned_headers(resp: httpx.Response) -> dict[str, str]:
    return {
        k: v
        for k, v in resp.headers.items()
        if k in _RETURNED or k.startswith(("anthropic-ratelimit-", "x-ratelimit-"))
    }


class _Usage:
    """Token counts read from an answer: the whole JSON body, or a stream's events as they pass."""

    def __init__(self) -> None:
        self.counts = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
        self._pending = b""

    def take(self, usage: dict) -> None:
        # message_start carries input and cache counts; message_delta carries the final output.
        pairs = {
            "input": "input_tokens",
            "output": "output_tokens",
            "cache_read": "cache_read_input_tokens",
            "cache_write": "cache_creation_input_tokens",
        }
        for ours, theirs in pairs.items():
            value = usage.get(theirs)
            if isinstance(value, int) and not isinstance(value, bool):
                self.counts[ours] = max(self.counts[ours], value)

    def see(self, event: dict) -> None:
        """Hook for a subclass to read a stream event beyond its usage."""

    def feed(self, chunk: bytes) -> None:
        *lines, self._pending = (self._pending + chunk).split(b"\n")
        for line in lines:
            if not line.startswith(b"data:"):
                continue
            try:
                event = json.loads(line[5:])
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            self.see(event)
            message = event.get("message")
            if isinstance(message, dict) and isinstance(message.get("usage"), dict):
                self.take(message["usage"])
            if isinstance(event.get("usage"), dict):
                self.take(event["usage"])


class _OpenAIUsage(_Usage):
    """A chat completion's usage: in its body, or in a stream's last chunk when the request set
    stream_options.include_usage. Input counts the uncached prompt, as Anthropic's does.

    Counts start as an estimate (about 4 characters a token) so a stream that ends before its
    usage chunk still spends against the run's limit; real usage replaces the estimate."""

    def __init__(self, prompt_chars: int = 0) -> None:
        super().__init__()
        self.counts["input"] = prompt_chars // 4
        self._reply_chars = 0
        self._real = False

    def see(self, event: dict) -> None:
        if self._real:
            return
        for choice in event.get("choices") or []:
            delta = choice.get("delta") if isinstance(choice, dict) else None
            if not isinstance(delta, dict):
                continue
            for field in ("content", "reasoning_content"):
                if isinstance(delta.get(field), str):
                    self._reply_chars += len(delta[field])
        self.counts["output"] = (self._reply_chars + 3) // 4

    def take(self, usage: dict) -> None:
        details = usage.get("prompt_tokens_details")
        cached = (details.get("cached_tokens") if isinstance(details, dict) else None) or 0
        prompt, completion = usage.get("prompt_tokens"), usage.get("completion_tokens")
        numbers = (prompt, completion, cached)
        if not all(isinstance(n, int) and not isinstance(n, bool) for n in numbers):
            return
        self._real = True
        self.counts.update(input=prompt - cached, output=completion, cache_read=cached)


def _record(run_id: str, track_id: str, model: str, status: int, usage: _Usage) -> None:
    c = usage.counts
    with Session(get_engine()) as s:
        s.add(
            LlmCallRow(
                run_id=run_id,
                track_id=track_id,
                model=model,
                status=status,
                input_tokens=c["input"],
                output_tokens=c["output"],
                cache_read_tokens=c["cache_read"],
                cache_write_tokens=c["cache_write"],
            )
        )
        s.commit()


def _client() -> httpx.AsyncClient:
    # A long read timeout: a stream can pause while the model thinks.
    timeout = httpx.Timeout(600, connect=10)
    return httpx.AsyncClient(base_url=UPSTREAM, timeout=timeout, transport=_transport)


async def _relay(
    client: httpx.AsyncClient,
    resp: httpx.Response,
    run_id: str,
    track_id: str,
    model: str,
    usage: _Usage,
) -> AsyncIterator[bytes]:
    try:
        async for chunk in resp.aiter_bytes():
            usage.feed(chunk)
            yield chunk
    finally:
        # Recorded even when the agent hangs up mid-stream: the tokens were spent upstream.
        await resp.aclose()
        await client.aclose()
        _record(run_id, track_id, model, resp.status_code, usage)


@router.post("/{run_id}/llm/anthropic/v1/messages")
async def messages(
    run_id: str,
    request: Request,
    authorization: str | None = Header(None),
    x_api_key: str | None = Header(None),
) -> Response:
    body = _payload(await request.body())
    model = body.get("model")
    track = _admit(run_id, _token(authorization, x_api_key), model, count=True)
    client = _client()
    # The parsed body, not the raw bytes: with a duplicate "model" key the checked value and
    # the one upstream reads could differ.
    upstream = client.build_request(
        "POST",
        "/v1/messages",
        params=request.query_params,
        json=body,
        headers=_upstream_headers(request),
    )
    return await _forward(
        client, upstream, run_id, track, model, _Usage(), body.get("stream") is True
    )


async def _forward(
    client: httpx.AsyncClient,
    upstream: httpx.Request,
    run_id: str,
    track_id: str,
    model: str,
    usage: _Usage,
    streamed: bool,
) -> Response:
    resp = await client.send(upstream, stream=True)
    if resp.status_code == 200 and streamed:
        return StreamingResponse(
            _relay(client, resp, run_id, track_id, model, usage),
            status_code=200,
            headers=_returned_headers(resp),
        )
    data = await resp.aread()
    await resp.aclose()
    await client.aclose()
    # An upstream error can echo the request's credentials; none may reach a workspace.
    st = get_settings()
    for secret in (st.verda_inference_key, st.anthropic_api_key):
        if secret.get_secret_value():
            data = data.replace(secret.get_secret_value().encode(), b"***")
    if resp.status_code == 200:
        answer = json.loads(data)
        if isinstance(answer, dict) and isinstance(answer.get("usage"), dict):
            usage.take(answer["usage"])
    _record(run_id, track_id, model, resp.status_code, usage)
    return Response(data, status_code=resp.status_code, headers=_returned_headers(resp))


def _verda_client() -> httpx.AsyncClient:
    timeout = httpx.Timeout(600, connect=10)
    base = get_settings().verda_inference_base_url
    return httpx.AsyncClient(base_url=base, timeout=timeout, transport=_transport)


@router.post("/{run_id}/llm/openai/v1/chat/completions")
async def chat_completions(
    run_id: str, request: Request, authorization: str | None = Header(None)
) -> Response:
    body = _payload(await request.body())
    model = body.get("model")
    track = _admit(run_id, _token(authorization, None), model, count=True, harness="pi")
    streamed = body.get("stream") is True
    if streamed:
        # A stream reports its usage only in a last chunk the client asks for; without it the
        # call would spend tokens the run's limit never sees.
        body["stream_options"] = {**(body.get("stream_options") or {}), "include_usage": True}
    key = get_settings().verda_inference_key.get_secret_value()
    client = _verda_client()
    upstream = client.build_request(
        "POST",
        "/chat/completions",
        json=body,
        headers={"authorization": f"Bearer {key}", "content-type": "application/json"},
    )
    usage = _OpenAIUsage(len(json.dumps(body)))
    return await _forward(client, upstream, run_id, track, model, usage, streamed)


@router.post("/{run_id}/llm/anthropic/v1/messages/count_tokens")
async def count_tokens(
    run_id: str,
    request: Request,
    authorization: str | None = Header(None),
    x_api_key: str | None = Header(None),
) -> Response:
    """Spends nothing, so it is neither counted nor refused at the limit."""
    body = _payload(await request.body())
    _admit(run_id, _token(authorization, x_api_key), body.get("model"), count=False)
    async with _client() as client:
        resp = await client.post(
            "/v1/messages/count_tokens",
            params=request.query_params,
            json=body,
            headers=_upstream_headers(request),
        )
    return Response(resp.content, status_code=resp.status_code, headers=_returned_headers(resp))
