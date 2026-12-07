import json

import httpx
import pytest
from conftest import add_run
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import llm_gateway
from app.config import get_settings
from app.db import get_engine
from app.main import app
from app.models import LlmCallRow, RequestRow, RunRow, TrackRow

TOKEN = "t" * 48
MODEL = "claude-sonnet-5-5"
PATH = "/api/runs/r1/llm/anthropic/v1/messages"


def _sse(*events: dict) -> bytes:
    return b"".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n".encode() for e in events)


STREAM = _sse(
    {
        "type": "message_start",
        "message": {
            "id": "m1",
            "model": MODEL,
            "usage": {
                "input_tokens": 10,
                "cache_creation_input_tokens": 200,
                "cache_read_input_tokens": 3000,
                "output_tokens": 1,
            },
        },
    },
    {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "hi"}},
    {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 42}},
    {"type": "message_stop"},
)


@pytest.fixture
def upstream(monkeypatch):
    """Anthropic, faked. `answers` is a list of httpx.Response served in order."""
    seen: list[httpx.Request] = []
    answers: list[httpx.Response] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return answers.pop(0)

    monkeypatch.setattr(llm_gateway, "_transport", httpx.MockTransport(handler))
    return seen, answers


@pytest.fixture
def client(database, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-api03-" + "k" * 40)
    monkeypatch.setenv("AGENT_MODEL", MODEL)
    with TestClient(app) as c:
        add_run()
        yield c


def _calls() -> list[LlmCallRow]:
    with Session(get_engine()) as s:
        return list(s.scalars(select(LlmCallRow).order_by(LlmCallRow.id)))


def _post(client, body: dict, token: str = TOKEN, **headers):
    return client.post(
        PATH,
        content=json.dumps(body),
        headers={
            "Authorization": f"Bearer {token}",
            "anthropic-version": "2023-06-01",
            "anthropic-beta": "some-beta",
            "content-type": "application/json",
            **headers,
        },
    )


def test_a_stream_is_relayed_unchanged_and_its_usage_recorded(client, upstream):
    seen, answers = upstream
    answers.append(
        httpx.Response(200, headers={"content-type": "text/event-stream"}, content=STREAM)
    )
    r = _post(client, {"model": MODEL, "stream": True, "max_tokens": 5, "messages": []})
    assert r.status_code == 200, r.text
    assert r.content == STREAM
    assert r.headers["content-type"].startswith("text/event-stream")
    [call] = _calls()
    assert (call.run_id, call.model, call.status) == ("r1", MODEL, 200)
    assert (call.input_tokens, call.cache_write_tokens, call.cache_read_tokens) == (10, 200, 3000)
    assert call.output_tokens == 42


def test_the_api_key_replaces_the_run_token_upstream(client, upstream):
    seen, answers = upstream
    answers.append(httpx.Response(200, json={"usage": {"input_tokens": 1, "output_tokens": 1}}))
    _post(client, {"model": MODEL, "max_tokens": 5, "messages": []})
    [req] = seen
    assert str(req.url) == "https://api.anthropic.com/v1/messages"
    assert req.headers["x-api-key"] == "sk-ant-api03-" + "k" * 40
    assert "authorization" not in req.headers
    assert req.headers["anthropic-version"] == "2023-06-01"
    assert req.headers["anthropic-beta"] == "some-beta"
    assert TOKEN not in json.dumps(dict(req.headers))


def test_a_plain_answer_is_returned_and_recorded(client, upstream):
    _, answers = upstream
    body = {"id": "m2", "usage": {"input_tokens": 7, "output_tokens": 9}}
    answers.append(httpx.Response(200, json=body))
    r = _post(client, {"model": MODEL, "max_tokens": 5, "messages": []})
    assert r.status_code == 200 and r.json() == body
    [call] = _calls()
    assert (call.input_tokens, call.output_tokens) == (7, 9)
    assert call.track_id == "T1"


def test_an_upstream_error_is_passed_back_and_recorded_without_tokens(client, upstream):
    _, answers = upstream
    error = {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}
    answers.append(httpx.Response(529, json=error))
    r = _post(client, {"model": MODEL, "stream": True, "messages": []})
    assert r.status_code == 529 and r.json() == error
    [call] = _calls()
    assert (call.status, call.input_tokens, call.output_tokens) == (529, 0, 0)


def test_the_x_api_key_header_is_accepted_as_the_token(client, upstream):
    _, answers = upstream
    answers.append(httpx.Response(200, json={"usage": {"input_tokens": 1, "output_tokens": 1}}))
    r = client.post(
        PATH,
        content=json.dumps({"model": MODEL, "messages": []}),
        headers={"x-api-key": TOKEN},
    )
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("token", ["x" * 48])
def test_a_bad_token_is_refused_before_anything_is_sent(client, upstream, token):
    seen, _ = upstream
    r = _post(client, {"model": MODEL, "messages": []}, token=token)
    assert r.status_code == 401
    assert seen == [] and _calls() == []


def test_a_finished_run_is_refused(client, upstream):
    seen, _ = upstream
    with Session(get_engine()) as s:
        s.get(RunRow, "r1").status = "done"
        s.commit()
    assert _post(client, {"model": MODEL, "messages": []}).status_code == 401
    assert seen == []


def test_another_model_is_refused(client, upstream):
    seen, _ = upstream
    r = _post(client, {"model": "claude-opus-5-5", "messages": []})
    assert r.status_code == 403
    assert MODEL in r.json()["detail"]
    assert seen == []


def test_what_is_forwarded_is_the_body_that_was_checked(client, upstream):
    seen, answers = upstream
    answers.append(httpx.Response(200, json={"usage": {"input_tokens": 1, "output_tokens": 1}}))
    raw = f'{{"model": "claude-opus-5-5", "model": "{MODEL}", "messages": []}}'
    r = client.post(PATH, content=raw, headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 200, r.text
    assert seen[0].content.count(b'"model"') == 1
    assert json.loads(seen[0].content)["model"] == MODEL


@pytest.mark.parametrize("route", [PATH, "/api/runs/r1/llm/openai/v1/chat/completions"])
@pytest.mark.parametrize("stream", ["yes", 1, None])
def test_a_stream_flag_that_is_not_a_boolean_is_refused(client, upstream, route, stream):
    seen, _ = upstream
    r = client.post(
        route,
        json={"model": MODEL, "stream": stream, "messages": []},
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert r.status_code == 422
    assert seen == [] and _calls() == []


@pytest.mark.parametrize("raw", [b"not json", b"[1, 2]"])
def test_a_body_that_is_not_a_json_object_is_refused(client, upstream, raw):
    seen, _ = upstream
    r = client.post(PATH, content=raw, headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 422
    assert seen == []


def test_the_run_is_refused_once_its_tokens_are_spent(client, upstream, monkeypatch):
    seen, answers = upstream
    monkeypatch.setenv("AGENT_TOKEN_LIMIT", "250")
    from app.config import get_settings

    get_settings.cache_clear()
    answers.append(
        httpx.Response(200, headers={"content-type": "text/event-stream"}, content=STREAM)
    )
    # 10 input + 200 cache writes + 42 output = 252: over the limit only after this call.
    assert _post(client, {"model": MODEL, "stream": True, "messages": []}).status_code == 200
    r = _post(client, {"model": MODEL, "stream": True, "messages": []})
    assert r.status_code == 429
    assert "250" in r.json()["detail"]
    assert len(seen) == 1


def test_cache_reads_do_not_count_toward_the_limit(client, upstream, monkeypatch):
    _, answers = upstream
    monkeypatch.setenv("AGENT_TOKEN_LIMIT", "300")
    from app.config import get_settings

    get_settings.cache_clear()
    answers.append(
        httpx.Response(200, headers={"content-type": "text/event-stream"}, content=STREAM)
    )
    answers.append(httpx.Response(200, json={"usage": {"input_tokens": 1, "output_tokens": 1}}))
    assert _post(client, {"model": MODEL, "stream": True, "messages": []}).status_code == 200
    # 3000 cache reads were recorded, but only 252 tokens count.
    assert _post(client, {"model": MODEL, "messages": []}).status_code == 200


OPENAI = "/api/runs/r1/llm/openai/v1/chat/completions"
CHUNKS = (
    b'data: {"choices": [{"delta": {"content": "hi"}}]}\n\n'
    b'data: {"choices": [], "usage": {"prompt_tokens": 500, "completion_tokens": 40,'
    b' "prompt_tokens_details": {"cached_tokens": 300}}}\n\n'
    b"data: [DONE]\n\n"
)


@pytest.fixture
def pi(client, monkeypatch):
    """T1 of r1 as a pi track on a Verda model."""
    monkeypatch.setenv("VERDA_INFERENCE_KEY", "verda-key")
    get_settings.cache_clear()
    with Session(get_engine()) as s:
        t1 = s.get(TrackRow, ("r1", "T1"))
        t1.harness, t1.model = "pi", "glm-5-4"
        s.commit()
    return client


def _chat(client, body: dict, token: str = TOKEN):
    return client.post(OPENAI, json=body, headers={"Authorization": f"Bearer {token}"})


def test_a_pi_stream_goes_to_verda_with_the_apis_key_and_is_counted(pi, upstream):
    seen, answers = upstream
    answers.append(
        httpx.Response(200, content=CHUNKS, headers={"content-type": "text/event-stream"})
    )
    r = _chat(pi, {"model": "glm-5-4", "stream": True, "messages": []})
    assert r.status_code == 200 and r.content == CHUNKS
    (sent,) = seen
    assert str(sent.url) == "https://inference.verda.com/v1/chat/completions"
    assert sent.headers["authorization"] == "Bearer verda-key"
    assert "verda-key" not in r.text and "verda-key" not in str(r.headers)
    (call,) = _calls()
    counted = (call.track_id, call.model, call.input_tokens, call.output_tokens)
    assert counted == ("T1", "glm-5-4", 200, 40)
    assert call.cache_read_tokens == 300


def test_a_stream_is_counted_even_when_the_client_did_not_ask_for_usage(pi, upstream):
    seen, answers = upstream
    answers.append(
        httpx.Response(200, content=CHUNKS, headers={"content-type": "text/event-stream"})
    )
    _chat(pi, {"model": "glm-5-4", "stream": True, "stream_options": {"x": 1}, "messages": []})
    assert json.loads(seen[0].content)["stream_options"] == {"x": 1, "include_usage": True}


def test_a_track_may_call_only_its_own_model(pi, upstream):
    seen, _ = upstream
    assert _chat(pi, {"model": "kimi-k3-1-pro", "messages": []}).status_code == 403
    claude = _post(pi, {"model": MODEL, "messages": []})  # a pi track on the Anthropic route
    assert claude.status_code == 403 and "runs pi" in claude.json()["detail"]
    assert seen == [] and _calls() == []


def test_a_plain_completion_is_counted_from_its_body(pi, upstream):
    _, answers = upstream
    usage = {"prompt_tokens": 100, "completion_tokens": 7}
    answers.append(httpx.Response(200, json={"choices": [], "usage": usage}))
    assert _chat(pi, {"model": "glm-5-4", "messages": []}).status_code == 200
    assert (_calls()[0].input_tokens, _calls()[0].output_tokens) == (100, 7)


def test_a_stream_cut_before_its_usage_chunk_is_counted_by_estimate(pi, upstream):
    _, answers = upstream
    cut = b'data: {"choices": [{"delta": {"content": "' + b"x" * 400 + b'"}}]}\n\n'
    answers.append(httpx.Response(200, content=cut, headers={"content-type": "text/event-stream"}))
    messages = [{"role": "user", "content": "y" * 800}]
    _chat(pi, {"model": "glm-5-4", "stream": True, "messages": messages})
    (call,) = _calls()
    assert call.output_tokens == 100
    assert 200 <= call.input_tokens < 300


def test_the_input_estimate_counts_the_whole_body_including_tools(pi, upstream):
    _, answers = upstream
    answers.append(httpx.Response(200, content=b"", headers={"content-type": "text/event-stream"}))
    tools = [{"type": "function", "function": {"name": "t", "description": "d" * 4000}}]
    _chat(pi, {"model": "glm-5-4", "stream": True, "messages": [], "tools": tools})
    assert _calls()[0].input_tokens >= 1000


def test_an_upstream_error_never_carries_the_verda_key(pi, upstream):
    _, answers = upstream
    answers.append(httpx.Response(401, json={"error": "bad key verda-key"}))
    r = _chat(pi, {"model": "glm-5-4", "messages": []})
    assert r.status_code == 401
    assert "verda-key" not in r.text and "***" in r.text


def test_count_tokens_is_forwarded_and_not_recorded(client, upstream):
    seen, answers = upstream
    answers.append(httpx.Response(200, json={"input_tokens": 12}))
    r = client.post(
        PATH + "/count_tokens",
        content=json.dumps({"model": MODEL, "messages": []}),
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert r.status_code == 200 and r.json() == {"input_tokens": 12}
    assert str(seen[0].url) == "https://api.anthropic.com/v1/messages/count_tokens"
    assert _calls() == []


def test_a_pi_run_may_spend_the_tokens_the_owner_added(pi, upstream, monkeypatch):
    _, answers = upstream
    monkeypatch.setenv("AGENT_TOKEN_LIMIT", "100")
    get_settings.cache_clear()
    body = {"model": "glm-5-4", "messages": []}
    answers.append(
        httpx.Response(200, json={"usage": {"prompt_tokens": 150, "completion_tokens": 1}})
    )
    assert _chat(pi, body).status_code == 200
    assert _chat(pi, body).status_code == 429
    with Session(get_engine()) as s:
        s.add(RequestRow(run_id="r1", kind="model_tokens", detail={"amount": 1000}, reason="More.",
                         status="approved"))  # fmt: skip
        s.commit()
    answers.append(
        httpx.Response(200, json={"usage": {"prompt_tokens": 1, "completion_tokens": 1}})
    )
    assert _chat(pi, body).status_code == 200
