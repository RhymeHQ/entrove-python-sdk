"""Web chat, a local testing tool: chat with any installed toolset's agents in a browser, with a live trace of each turn.

Usage: entrove-bench [web] [--env <name>] [--port 8765]
Serves one static page at http://127.0.0.1:<port>, bound to 127.0.0.1 only. Each browser tab is one session holding
one `Chat` (chat.py), so a message runs exactly what the chat CLI runs: `Chat.handle` → `run_ticket`. `POST /api/turn`
answers with the turn's events as a server-sent event stream: the ticket, claim, intake, workflow, each call, the final
action and the posted activity. Only the page itself may start a turn (`_from_page`).
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from .chat import Chat
from .datasets import find_datasets, load_dataset
from .env import Unsupported, describe_error
from .models import model_ids
from .pipeline import Runtime
from .runtime import runtime
from .toolset import Toolset, toolsets

STATIC = Path(__file__).parent / "static"
# (toolset, agent, dataset) -> the agent's runtime
RuntimeFactory = Callable[[Toolset, str, str], AbstractAsyncContextManager[Runtime]]


def app_url() -> str | None:
    """The Entrove app to link activities to: ENTROVE_APP_URL, if set."""
    url = os.environ.get("ENTROVE_APP_URL")
    return url.rstrip("/") if url else None


def event_data(kind: str, d: dict[str, Any], rt: Runtime) -> dict[str, Any]:
    """A turn event as JSON for the page; never a stack trace."""
    if kind == "call":
        c = d["call"]
        return {
            "name": c.name,
            "step": c.step,
            "ms": c.duration_ms,
            "ok": c.ok is not False,
            "nested": c.parent_id is not None,
        }
    if kind == "posted":
        base = app_url()
        url = f"{base}/agents/{rt.agent_id}/live-activity" if base and rt.agent_id else None
        return {"activity_id": d["activity_id"], "result": d["result"], "ms": d.get("ms"), "url": url}
    if kind == "failed":
        return {"text": describe_error(d["error"])}
    if kind == "final":
        o = d["outcome"]
        terminal = o.terminal.model_dump(mode="json") if o.terminal is not None else None
        return {
            "final_action": o.final_action,
            "status": o.status,
            "step": o.step,
            "ms": o.duration_ms,
            "error": o.error,
            "terminal": terminal,
            "show": rt.toolset.present(o.final_action, terminal),
        }
    return {k: v for k, v in d.items() if isinstance(v, str | int | float | bool | list | type(None))}


def _local(netloc: str) -> bool:
    return netloc.rsplit(":", 1)[0] in ("127.0.0.1", "localhost", "[::1]")


class _LocalHostOnly:
    """Every request must name a local host: a page on another site that rebinds its DNS to 127.0.0.1 reads nothing."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and not _local(Headers(scope=scope).get("host", "")):
            await JSONResponse({"error": "the bench answers only on 127.0.0.1"}, status_code=403)(scope, receive, send)
            return
        await self.app(scope, receive, send)


def _from_page(request: Request) -> tuple[int, str] | None:
    """The status and reason a turn request is refused with, or None when it comes from the bench's own page.

    A JSON body (another site can't send one without a CORS preflight, which this server never answers), from this
    server's own origin (not another local port), to a local host (`_LocalHostOnly`). A turn spends model credit and
    posts activities with agent keys.
    """
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
        return 415, "send application/json"
    origin = request.headers.get("origin")
    if origin is not None and urlparse(origin).netloc != request.headers.get("host", ""):
        return 403, "only the local bench page may start a turn"
    return None


def _sse(kind: str, data: dict[str, Any]) -> str:
    return f"event: {kind}\ndata: {json.dumps(data, default=str)}\n\n"


@dataclass
class Session:
    chat: Chat | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class WebChat:
    """The app's state: one runtime per agent (opened on first use), one session per browser tab."""

    def __init__(
        self, make_runtime: RuntimeFactory = runtime, env: str = "local", found: dict[str, Toolset] | None = None
    ) -> None:
        self.make_runtime, self.env = make_runtime, env
        self.toolsets = toolsets() if found is None else found
        self.stack = AsyncExitStack()
        self.runtimes: dict[tuple[str, str, str], Runtime] = {}
        self.sessions: dict[str, Session] = {}
        self._opening = asyncio.Lock()

    async def runtime_for(self, toolset: str, agent: str, dataset: str) -> Runtime:
        async with self._opening:
            key = (toolset, agent, dataset)
            if key not in self.runtimes:
                self.runtimes[key] = await self.stack.enter_async_context(
                    self.make_runtime(self.toolsets[toolset], agent, dataset)
                )
            return self.runtimes[key]

    async def chat_for(self, session: Session, toolset: str, agent: str, dataset: str, email: str) -> Chat:
        """The session's Chat for this agent, dataset and customer. Called under the session's lock, so a switch never
        lands in the middle of another turn of the same session (a duplicated tab shares its session id)."""
        rt = await self.runtime_for(toolset, agent, dataset)
        name = next(c["name"] for c in rt.toolset.customers(rt.dataset, agent) if c["email"] == email)
        chat = session.chat
        if chat is None or chat.rt is not rt:
            chat = session.chat = Chat(rt, email, name)
        elif chat.email != email:  # another customer: their own conversation
            chat.email, chat.name, chat.open = email, name, None
        return chat

    async def turn(
        self, sid: str, toolset: str, agent: str, dataset: str, email: str, message: str
    ) -> AsyncIterator[str]:
        queue: asyncio.Queue[str | None] = asyncio.Queue()

        async def work() -> None:
            try:
                session = self.sessions.setdefault(sid, Session())
                async with session.lock:  # one turn at a time per session
                    chat = await self.chat_for(session, toolset, agent, dataset, email)
                    rt = chat.rt
                    queue.put_nowait(
                        _sse(
                            "runtime",
                            {"toolset": toolset, "agent": agent, "data": rt.data_label, "instance": rt.instance},
                        )
                    )
                    chat.on_event = lambda kind, **d: queue.put_nowait(_sse(kind, event_data(kind, d, rt)))
                    chat.say = lambda line: queue.put_nowait(_sse("say", {"text": line}))
                    before = chat.email
                    await chat.handle(message)
                    if chat.email != before:  # a replayed ticket speaks as its own customer
                        queue.put_nowait(_sse("identity", {"email": chat.email, "name": chat.name}))
            # SystemExit too: a plug-in refusing in a task must not stop the server for every tab.
            except (Exception, SystemExit) as e:  # noqa: BLE001  (shown as one line in the trace, never a stack trace)
                queue.put_nowait(_sse("error", {"text": describe_error(e)}))
            finally:
                queue.put_nowait(None)

        task = asyncio.create_task(work())
        while (item := await queue.get()) is not None:
            yield item
        await task


def create_app(
    make_runtime: RuntimeFactory = runtime, env: str = "local", found: dict[str, Toolset] | None = None
) -> Starlette:
    web = WebChat(make_runtime, env, found)

    def resolve(toolset: str | None, agent: str | None, dataset: str | None) -> tuple[Toolset, str, str] | str:
        """The toolset, agent and dataset asked for, or why not."""
        if not all(isinstance(v, str | None) for v in (toolset, agent, dataset)):
            return "toolset, agent and data must be strings"
        ts = web.toolsets.get(toolset or "")
        if ts is None or agent not in ts.agents:
            return f"unknown toolset or agent: {toolset}/{agent}"
        dataset = dataset or ts.agents[agent].dataset
        try:
            load_dataset(ts, dataset)  # loaded once (cached): a malformed one is refused here as one line
        except Unsupported as e:
            return describe_error(e)
        return ts, agent, dataset

    async def index(_: Request) -> Response:
        return FileResponse(STATIC / "index.html")

    async def config(_: Request) -> Response:
        listed = [
            {
                "name": ts.name,
                "title": ts.title or ts.name,
                "description": ts.description,
                "models": dict(zip(("loop", "intake"), model_ids(ts), strict=True)),
                "datasets": list(find_datasets(ts)),
                "agents": [
                    {"name": a, "dataset": s.dataset, "offline": s.key_env is None, "description": s.description}
                    for a, s in ts.agents.items()
                ],
            }
            for ts in web.toolsets.values()
        ]
        return JSONResponse(
            {
                "env": web.env,
                "entrove_base_url": os.environ.get("ENTROVE_BASE_URL"),
                "app_url": app_url(),
                "toolsets": listed,
            }
        )

    async def agent_info(request: Request) -> Response:
        found = resolve(request.path_params["toolset"], request.path_params["agent"], request.query_params.get("data"))
        if isinstance(found, str):
            return JSONResponse({"error": found}, status_code=404)
        ts, agent, name = found
        dataset = load_dataset(ts, name)
        tickets = [
            {"number": t.number, "subject": t.subject, "email": t.requester_email, "expect": t.expect}
            for t in dataset.for_agent(agent)
        ]
        return JSONResponse({"dataset": name, "customers": ts.customers(dataset, agent), "tickets": tickets})

    async def turn(request: Request) -> Response:
        if refused := _from_page(request):
            return JSONResponse({"error": refused[1]}, status_code=refused[0])
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return JSONResponse({"error": "send a JSON object"}, status_code=400)
        email, message = body.get("email") or "", body.get("message") or ""
        if not isinstance(email, str) or not isinstance(message, str):
            return JSONResponse({"error": "email and message must be strings"}, status_code=400)
        sid, message = str(body.get("session") or ""), message.strip()
        found = resolve(body.get("toolset"), body.get("agent"), body.get("data"))
        if not sid or not message or isinstance(found, str):
            return JSONResponse(
                {"error": found if isinstance(found, str) else "session and message are required"}, status_code=400
            )
        ts, agent, dataset = found
        if email not in {c["email"] for c in ts.customers(load_dataset(ts, dataset), agent)}:
            return JSONResponse({"error": f"{email or 'no customer'} is not a customer in {dataset}"}, status_code=400)
        return StreamingResponse(
            web.turn(sid, ts.name, agent, dataset, email, message),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache"},
        )

    @asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        yield
        await web.stack.aclose()

    return Starlette(
        routes=[
            Route("/", index),
            Route("/api/config", config),
            Route("/api/toolsets/{toolset}/agents/{agent}", agent_info),
            Route("/api/turn", turn, methods=["POST"]),
        ],
        lifespan=lifespan,
        middleware=[Middleware(_LocalHostOnly)],
    )
