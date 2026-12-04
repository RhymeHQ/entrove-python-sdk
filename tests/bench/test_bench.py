"""The bench end to end on the example toolset (examples/hello_toolset, found by its entry point), offline: the fake
platform, its recorded workflows and scripted models. Plus one test for each thing the bench guarantees."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from contextlib import asynccontextmanager

import httpx2
import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from entrove.bench import ModelSpec, Toolset, Unsupported, cli, get_toolset
from entrove.bench.chat import Chat
from entrove.bench.datasets import load_dataset, open_data
from entrove.bench.pipeline import Runtime
from entrove.bench.runtime import runtime
from entrove.bench.tickets import TicketStore
from entrove.bench.web import create_app
from entrove.testing import AsyncFakeEntrove

PAGE = "http://127.0.0.1:8765"
ADA = "ada.reed@example.com"


def intake(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    if info.output_tools:  # classify: a Literal output
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"response": "renew-loan"})])
    return ModelResponse(parts=[TextPart("The member asks to renew a loan.")])


def loop(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    if not any(isinstance(p, ToolCallPart) and p.tool_name == "loans_renew" for m in messages for p in m.parts):
        loan = re.search(r"L-\d+", str(messages[0]))
        return ModelResponse(parts=[ToolCallPart("loans_renew", {"loan_id": loan.group() if loan else "?"})])
    return ModelResponse(parts=[ToolCallPart("reply_to_customer", {"message": "Done."})])


def hello_app(tmp_path, model=loop):
    """The web app on the hello toolset (discovered through its entry point), offline with scripted models."""
    hello = get_toolset("hello")
    intents, workflows = hello.recordings("librarian") or ([], {})
    fake = AsyncFakeEntrove(intents=intents, workflows=workflows)
    data = load_dataset(hello, "hello").model_copy(deep=True)
    data.tickets[1].url = "https://help.example.com/tickets/2?email=ben.cole@example.com"  # PII in a ticket's URL
    rt = Runtime(
        toolset=hello,
        agent="librarian",
        client=fake,
        model=FunctionModel(model),
        intake_model=FunctionModel(intake),
        data=open_data(hello, data),
        dataset=data,
        store=TicketStore(tmp_path),
    )

    @asynccontextmanager
    async def make_runtime(toolset, agent, dataset):
        yield rt

    return create_app(make_runtime), fake, rt


def post_turns(app, *bodies, headers=None) -> list[httpx2.Response]:
    async def go() -> list[httpx2.Response]:
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=PAGE) as client:
            out = []
            for body in bodies:
                body = {"session": "tab-1", "toolset": "hello", "agent": "librarian", "email": ADA, **body}
                out.append(await client.post("/api/turn", json=body, headers=headers or {"Origin": PAGE}))
            out.append(await client.get("/api/config"))
            return out

    return asyncio.run(go())


def events(res: httpx2.Response) -> list[tuple[str, dict]]:
    chunks = res.text.strip().split("\n\n")
    return [
        (c.split("\n")[0].removeprefix("event: "), json.loads(c.split("\n")[1].removeprefix("data: "))) for c in chunks
    ]


def test_a_toolset_runs_through_the_web_chat_with_writes_dry_run_and_activities_redacted(tmp_path):
    """A typed message and a replayed dataset ticket: the renewal within the tool's rule goes to the dry-run sink,
    the one past it is refused and nothing is written. Every activity is posted through redaction."""
    app, fake, rt = hello_app(tmp_path)
    typed, replay, _ = post_turns(
        app, {"message": f"Please renew L-1, it's Ada ({ADA}, +44 20 7946 0958)"}, {"message": "/ticket 2"}
    )

    first = events(typed)
    kinds = [k for k, _ in first]
    assert kinds[:3] == ["runtime", "say", "claim"] and kinds[-2:] == ["ticket", "say"]
    data = dict(first)
    assert data["intent"]["intent"] == "renew-loan" and data["workflow"]["key"] == "hello-renew"
    assert data["final"]["final_action"] == "reply_to_customer"
    assert data["final"]["show"] == [{"kind": "message", "tag": "Reply to customer", "text": "Done."}]
    second = dict(events(replay))
    assert second["identity"]["email"] == "ben.cole@example.com"  # a replay speaks as the ticket's requester
    refused = [d for k, d in events(replay) if k == "call" and d["name"] == "loans_renew"]
    assert refused and not refused[0]["ok"]

    writes = [json.loads(line) for line in (tmp_path / "writes.jsonl").read_text().splitlines()]
    assert [(w["action"], w["loan_id"]) for w in writes] == [("renew", "L-1")]
    assert [a["status"] for a in fake.posted] == ["done", "done"]
    assert {rt.store.tickets[n].status for n in rt.store.tickets} == {"solved"}
    sent = json.dumps([fake.claims, fake.posted])  # the claims' requests and the activities
    assert ADA not in sent and "7946" not in sent and "ben.cole@example.com" not in sent and "[email]" in sent


@pytest.mark.parametrize("status", ["open", "hold"])
def test_the_agent_never_replies_on_a_ticket_a_person_holds(tmp_path, status):
    """Loop prevention: a customer's message on a handed-over or held ticket is added for the person, never answered."""
    _, fake, rt = hello_app(tmp_path)
    chat = Chat(rt, ADA, "Ada Reed")
    chat.open = rt.store.create(
        url_base="https://help.example.com/tickets/", email=ADA, name="Ada", subject="s", body="Hi"
    ).number
    rt.store.update(chat.open, status=status)
    asyncio.run(chat.handle("Any news?"))
    assert fake.claims == [] and [c.author for c in rt.store.tickets[chat.open].comments] == ["customer", "customer"]


def test_keys_never_reach_the_page_the_trace_or_the_logs(tmp_path, monkeypatch, caplog, capsys):
    key = "sk-or-v1-0123456789abcdef"
    monkeypatch.setenv("OPENROUTER_API_KEY", key)

    def leaky(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise RuntimeError(f"provider refused key {key}")

    app, fake, _ = hello_app(tmp_path, leaky)
    with caplog.at_level(logging.DEBUG):
        turn, config = post_turns(app, {"message": "Renew L-1 please"})
    assert fake.posted[-1]["status"] == "failed"
    seen = turn.text + config.text + caplog.text + "".join(capsys.readouterr()) + json.dumps(fake.posted)
    assert key not in seen


def test_only_the_local_page_can_start_a_turn(tmp_path):
    """A turn spends model credit and posts activities: another website must not be able to start one."""
    app, fake, _ = hello_app(tmp_path)
    body = {"message": "Renew L-1"}

    async def go() -> list[int]:
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=PAGE) as client:
            full = {"session": "s", "toolset": "hello", "agent": "librarian", "email": ADA, **body}
            sent = [
                ({"Content-Type": "text/plain", "Origin": "https://evil.example"}, json.dumps(full)),
                ({"Content-Type": "application/json", "Origin": "https://evil.example"}, json.dumps(full)),
                ({"Content-Type": "application/json", "Origin": "http://localhost:3000"}, json.dumps(full)),
                ({"Content-Type": "application/json", "Host": "evil.example:8765"}, json.dumps(full)),
            ]
            posts = [(await client.post("/api/turn", content=c, headers=h)).status_code for h, c in sent]
            rebound = await client.get("/api/config", headers={"Host": "evil.example:8765"})  # DNS rebinding
            return [*posts, rebound.status_code]

    assert asyncio.run(go()) == [415, 403, 403, 403, 403]
    assert fake.claims == []


def test_the_web_chat_binds_loopback_only(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    served = {}
    monkeypatch.setattr("uvicorn.run", lambda app, **kw: served.update(kw))
    cli.main(["--port", "9999"])
    assert (served["host"], served["port"]) == ("127.0.0.1", 9999)
    with pytest.raises(SystemExit):  # there is no option to bind anything else
        cli.main(["web", "--host", "0.0.0.0"])


def _strict(**change) -> Toolset:
    hello = get_toolset("hello")
    return type("Strict", (type(hello),), change)()


def test_a_toolset_that_does_not_declare_dry_run_is_refused():
    async def go():
        async with runtime(_strict(supports_dry_run=False), "librarian"):
            pass

    with pytest.raises(Unsupported, match="does not declare supports_dry_run"):
        asyncio.run(go())


@pytest.mark.parametrize(
    ("spec", "refusal"),
    [
        (ModelSpec(provider="vertex"), "needs vertex;"),
        (ModelSpec(provider="openrouter", region="eu"), "needs openrouter in eu"),
    ],
)
def test_a_toolset_needing_a_model_the_bench_cannot_build_is_refused(spec, refusal):
    async def go():
        async with runtime(_strict(models=spec), "librarian"):
            pass

    with pytest.raises(Unsupported, match=refusal):
        asyncio.run(go())
