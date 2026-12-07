import pytest
from conftest import add_run
from fastapi.testclient import TestClient
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_research import PAPER, URL

from app import lead
from app.clients import keenable
from app.config import get_settings
from app.db import get_engine
from app.main import app
from app.models import InboxRow, PlanRow, ProjectRow, ReadRow, RunRow, SessionRow, TurnRow

MODEL = "verda:glm-5-4"
PROPOSAL = {
    "kind": "explore",
    "intent": "Find whether rank 16 matches rank 64, by exact match.",
    "hypotheses": [{"id": "H1", "text": "Rank 16 matches rank 64 [S1]."}],
    "experiments": [
        {
            "id": "E1",
            "hypothesis_id": "H1",
            "title": "ranks 16 and 64",
            "measures": "exact_match",
            "est_gpu_minutes": 3,
        }
    ],
}


def call(tool: str, **args) -> ModelResponse:
    return ModelResponse(parts=[ToolCallPart(tool, args)])


def say(text: str) -> ModelResponse:
    return ModelResponse(parts=[TextPart(text)])


def scripted(*steps):
    """A model that gives these answers in order, whatever it is asked, and keeps what it saw."""
    queue, seen = list(steps), []

    def answer(messages, info: AgentInfo) -> ModelResponse:
        seen.append((messages, info))
        return queue.pop(0)

    model = FunctionModel(answer)
    model.seen = seen
    return model


def agents(model) -> dict:
    return {MODEL: lead.build(model)}


@pytest.fixture
def client(database, monkeypatch):
    monkeypatch.setenv("VERDA_INFERENCE_KEY", "v")
    get_settings.cache_clear()

    async def search(query, n=8, as_of=None):
        return [{"url": URL, "title": "On rank", "snippet": "rank", "published_at": None}]

    async def fetch(url, prompt, schema):
        found = {"claim": "c", "method": "m", "key_numbers": "k", "quote": "We study rank."}
        return {"content": PAPER, "title": "On rank", "structured": found}

    monkeypatch.setattr(keenable, "search", search)
    monkeypatch.setattr(keenable, "fetch", fetch)
    with TestClient(app) as c:
        with Session(get_engine()) as s:
            s.add(ProjectRow(id="p1", name="On rank"))
            s.add(SessionRow(id="s1", project_id="p1", title="", model=MODEL))
            s.commit()
        yield c


def write(client, text: str) -> dict:
    r = client.post("/api/sessions/s1/messages", json={"text": text})
    assert r.status_code == 202, r.text
    return r.json()


async def test_a_turn_reads_and_proposes_and_nothing_runs(client):
    write(client, "Does rank 16 match rank 64?")
    model = scripted(
        call("search", query="lora rank"),
        call("read", source=URL),
        call("read", source="S1", section=2),
        call("propose_plan", plan=PROPOSAL),
        say("Plan version 1 tests whether rank 16 matches rank 64 [S1]."),
    )
    assert await lead.run(1, agents(model)) is None
    with Session(get_engine()) as s:
        turn = s.get(TurnRow, 1)
        assert (turn.status, turn.tool_calls) == ("done", 4) and turn.input_tokens > 0
        assert s.get(SessionRow, "s1").working_turn is None
        plan = s.scalars(select(PlanRow)).one()
        assert (plan.version, plan.author, plan.status) == (1, "lead", "proposed")
        reads = s.execute(select(ReadRow.run_id, ReadRow.session_id, ReadRow.section)).all()
        assert reads == [(None, "s1", 0), (None, "s1", 2)]
        assert s.scalars(select(RunRow)).all() == []
    body = client.get("/api/sessions/s1").json()
    assert body["title"] == "Does rank 16 match rank 64?" and body["working"] is False
    kinds = [(x["kind"], x["text"][:24]) for x in body["conversation"]]
    assert kinds[0] == ("owner", "Does rank 16 match rank ")
    assert ("tool", "search(query='lora rank'") in kinds and kinds[-1][0] == "lead"
    assert body["plan"]["version"] == 1 and body["tokens_used"] > 0


async def test_the_next_turn_sees_the_conversation_and_the_reading_list(client):
    write(client, "Does rank 16 match rank 64?")
    await lead.run(1, agents(scripted(call("read", source=URL), say("I read S1."))))
    write(client, "And rank 8?")
    model = scripted(say("Not yet read."))
    await lead.run(2, agents(model))
    messages, _ = model.seen[0]
    assert "I read S1." in str(messages) and "And rank 8?" in str(messages[-1])
    assert "[S1] On rank (full text" in str(messages[-1].instructions)


async def test_a_refused_plan_comes_back_with_its_reason_and_nothing_is_saved(client):
    write(client, "Plan it.")
    model = scripted(
        call("read", source=URL),
        call("propose_plan", plan=PROPOSAL),  # S1 read only to its abstract
        say("I need to read S1's method first."),
    )
    await lead.run(1, agents(model))
    retry = str(model.seen[2][0][-1])
    assert "no lead of this project has read past its abstract" in retry
    with Session(get_engine()) as s:
        assert s.scalars(select(PlanRow)).all() == []
    notes = [
        x for x in client.get("/api/sessions/s1").json()["conversation"] if x["kind"] == "note"
    ]
    assert notes and "read past its abstract" in notes[0]["text"]


async def test_at_its_cap_the_turn_gets_no_tools_and_has_to_answer(client, monkeypatch):
    monkeypatch.setenv("LEAD_TOOL_CALLS_PER_TURN", "2")
    get_settings.cache_clear()
    write(client, "Search a lot.")

    def answer(messages, info: AgentInfo) -> ModelResponse:
        return call("search", query="more") if info.function_tools else say("Out of tool calls.")

    await lead.run(1, agents(FunctionModel(answer)))
    with Session(get_engine()) as s:
        turn = s.get(TurnRow, 1)
        assert (turn.status, turn.tool_calls) == ("capped", 2)
    said = client.get("/api/sessions/s1").json()["conversation"]
    assert said[-2]["text"] == "Out of tool calls." and "cap of 2 tool calls" in said[-1]["text"]


async def test_a_message_sent_during_a_turn_waits_and_opens_the_next(client):
    write(client, "First.")

    def answer(messages, info):
        with Session(get_engine()) as s:
            s.add(InboxRow(session_id="s1", kind="owner", text="Second."))
            s.commit()
        assert lead.claim("s1") is None  # the session is busy
        return say("Answering the first.")

    assert await lead.run(1, agents(FunctionModel(answer))) == 2
    with Session(get_engine()) as s:
        assert s.get(SessionRow, "s1").working_turn == 2
        assert s.scalars(select(InboxRow.turn_id).order_by(InboxRow.id)).all() == [1, None]


def test_two_claims_open_one_turn_and_an_empty_inbox_opens_none(client):
    assert lead.claim("s1") is None
    with Session(get_engine()) as s:
        s.add(InboxRow(session_id="s1", kind="owner", text="hi"))
        s.commit()
    assert lead.claim("s1") == 1 and lead.claim("s1") is None


async def test_a_model_no_longer_offered_fails_the_turn_by_name(client):
    write(client, "Hello?")
    await lead.run(1, {})
    with Session(get_engine()) as s:
        assert "verda:glm-5-4 is not offered" in s.get(TurnRow, 1).error
        assert s.get(SessionRow, "s1").working_turn is None


async def test_a_failing_model_fails_the_turn_and_frees_the_session(client):
    write(client, "Hello?")

    def answer(messages, info):
        raise RuntimeError("upstream said no")

    await lead.run(1, agents(FunctionModel(answer)))
    body = client.get("/api/sessions/s1").json()
    assert body["working"] is False and "upstream said no" in body["conversation"][-1]["text"]


async def test_a_turn_that_passes_the_token_limit_is_counted_and_closes_the_session(
    client, monkeypatch
):
    monkeypatch.setenv("LEAD_TOKEN_LIMIT", "300")
    get_settings.cache_clear()
    write(client, "Search a lot.")
    big = "word " * 200
    model = scripted(call("search", query=big), call("search", query=big), say("never"))
    await lead.run(1, agents(model))
    with Session(get_engine()) as s:
        turn = s.get(TurnRow, 1)
        assert turn.status == "failed" and "UsageLimitExceeded" in turn.error
        assert turn.input_tokens + turn.output_tokens > 0
    write(client, "Again?")
    after = scripted()
    await lead.run(2, agents(after))
    with Session(get_engine()) as s:
        assert "used its 300 tokens" in s.get(TurnRow, 2).error
    assert after.seen == []


async def test_a_turn_whose_body_raises_is_failed_and_frees_the_session(client, monkeypatch):
    write(client, "Hello?")

    def broken(turn_id):
        raise RuntimeError("database went away")

    monkeypatch.setattr(lead, "begin", broken)
    # begin fails every time: one failed turn, and no next turn that would fail the same way.
    assert await lead.run(1, agents(scripted())) is None
    with Session(get_engine()) as s:
        turn = s.get(TurnRow, 1)
        assert turn.status == "failed" and "database went away" in turn.error
        assert s.scalars(select(TurnRow)).all() == [turn]
        assert s.get(SessionRow, "s1").working_turn is None
        assert s.scalars(select(InboxRow.turn_id)).all() == [None]  # the message still waits
    monkeypatch.undo()
    assert lead.claim("s1") == 2  # the next message or event opens a turn that reads it


async def test_repeating_begin_and_end_changes_nothing(client):
    write(client, "Hello?")
    first = lead.begin(1)
    assert lead.begin(1)["prompt"] == first["prompt"] == "Hello?"
    done = {"status": "done", "messages": [], "input_tokens": 3, "output_tokens": 4,
            "tool_calls": 0, "error": None}  # fmt: skip
    assert lead.end(1, done) is None
    assert lead.end(1, {**done, "status": "failed", "error": "late"}) is None
    with Session(get_engine()) as s:
        turn = s.get(TurnRow, 1)
        assert (turn.status, turn.error, turn.input_tokens) == ("done", None, 3)


def test_messages_are_refused_in_an_archived_session(client):
    client.patch("/api/sessions/s1", json={"archived": True})
    assert client.post("/api/sessions/s1/messages", json={"text": "hi"}).status_code == 409


def test_the_lead_has_fourteen_tools_and_no_other(client):
    assert sorted(lead.build(scripted())._function_toolset.tools) == [
        "answer_proposal", "close_vm", "finish_run", "open_vm", "post_to_board", "propose_plan",
        "raise_limit", "read", "read_board", "search", "set_gpu_shares", "start_agent",
        "stop_agent", "wait_for_events",
    ]  # fmt: skip


def test_a_run_that_ends_tells_its_session_and_opens_a_turn(client):
    _, sid, rid = add_run(status="done", ids=("p1", "s1", "r1"))
    with Session(get_engine()) as s:
        verdict = {"id": "H1", "verdict": "supported", "evidence": "gain 0.06", "computed": True}
        s.get(RunRow, rid).findings = {
            "hypotheses": [verdict],
            "experiments": [],
            "report_md": "",
            "next_directions": [],
        }
        s.commit()
    assert lead.report(rid) == 1
    with Session(get_engine()) as s:
        text = s.scalars(select(InboxRow.text)).one()
    assert text == "Run r1 ended: done.\nH1: supported (computed from its pass rule). gain 0.06"


def test_a_failed_run_reports_why(client):
    _, _, rid = add_run(status="failed")
    with Session(get_engine()) as s:
        s.get(RunRow, rid).failure = {
            "stage": "gate",
            "service": "verify",
            "message": "E1 has no metric",
        }
        s.commit()
    lead.report(rid)
    with Session(get_engine()) as s:
        assert (
            s.scalars(select(InboxRow.text)).one() == "Run r1 ended: failed. gate: E1 has no metric"
        )


async def test_a_turn_claimed_but_never_started_is_started_at_boot(client, monkeypatch):
    add_run(status="done")
    started = []

    async def fake_start(turn_id):
        started.append(turn_id)

    monkeypatch.setattr(lead, "start_workflow", fake_start)
    assert lead.report("r1") == 1  # claimed; the crash came before the workflow started
    assert await lead.resume_stuck_turns() == [1]
    assert started == [1]


async def test_a_turn_whose_workflow_died_is_failed_and_frees_the_session(client, monkeypatch):
    add_run(status="done")
    started = []

    async def fake_start(turn_id):
        started.append(turn_id)

    async def died(turn_id):
        return "ERROR"

    monkeypatch.setattr(lead, "start_workflow", fake_start)
    monkeypatch.setattr(lead, "_workflow_status", died)
    assert lead.report("r1") == 1
    lead.report("r1")  # a second event waits in the inbox; it must not open a turn here
    await lead.resume_stuck_turns()
    assert started == []
    with Session(get_engine()) as s:
        turn = s.get(TurnRow, 1)
        assert turn.status == "failed" and "ERROR" in turn.error
        assert s.get(SessionRow, "s1").working_turn is None
        assert s.scalars(select(TurnRow)).all() == [turn]


async def test_the_plan_waiting_for_approval_is_in_the_lead_context(client):
    with Session(get_engine()) as s:
        s.add(PlanRow(session_id="s1", version=2, body=PROPOSAL, author="owner", status="proposed"))
        s.commit()
        text = lead.context(s, s.get(SessionRow, "s1"))
    assert "version 2, by the owner, status proposed" in text
    assert "Rank 16 matches rank 64" in text and '"est_gpu_minutes":3' in text


async def test_a_failed_turns_message_reaches_the_next_prompt(client):
    write(client, "Does rank 16 match rank 64?")

    def answer(messages, info):
        raise RuntimeError("upstream said no")

    await lead.run(1, agents(FunctionModel(answer)))
    write(client, "Hello?")
    model = scripted(say("Yes."), say("Fine."))
    await lead.run(2, agents(model))
    prompt = str(model.seen[0][0][-1])
    assert "did not answer" in prompt and "Does rank 16 match rank 64?" in prompt
    assert prompt.index("Does rank 16") < prompt.index("Hello?")
    write(client, "Again?")
    await lead.run(3, agents(model))  # turn 2 finished, so the failed message is not repeated
    assert "Does rank 16" not in str(model.seen[1][0][-1].parts[0].content)
