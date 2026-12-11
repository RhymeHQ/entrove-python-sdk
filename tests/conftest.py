from __future__ import annotations

import asyncio
import inspect
import json
from collections import deque
from typing import Any

import httpx2
import pytest

from entrove import AsyncEntrove, Entrove, Intent, WorkflowPrompt, WorkflowText

BASE_URL = "https://api.example.test/api/agent/v1"
API_KEY = "rhyme_ak1_00000000_secret"


def respond(status_code: int, body: Any = None, headers: dict[str, str] | None = None) -> httpx2.Response:
    if body is None:
        return httpx2.Response(status_code, headers=headers)
    return httpx2.Response(status_code, json=body, headers=headers)


class Transport:
    """Replays scripted responses (or raises scripted exceptions) and records each request."""

    def __init__(self, *responses: httpx2.Response | Exception):
        self.responses = deque(responses)
        self.calls: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.calls.append(request)
        nxt = self.responses.popleft()
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    def body(self, i: int = 0) -> Any:
        return json.loads(self.calls[i].content)


class Blocking:
    """Runs an `AsyncEntrove`'s coroutine methods to completion, so one test body covers both clients.

    Every call runs on the same event loop, as in real use: an `httpx2.AsyncClient` must not move between loops.
    """

    def __init__(self, client: AsyncEntrove, runner: asyncio.Runner):
        self._client = client
        self._runner = runner

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._client, name)
        if inspect.iscoroutinefunction(attr):
            return lambda *args, **kwargs: self._runner.run(attr(*args, **kwargs))
        return attr


def batch_body(*results: str) -> dict[str, Any]:
    return {
        "requestId": "req_1",
        "counts": {
            "received": len(results),
            "created": results.count("created"),
            "updated": results.count("updated"),
            "stale": results.count("stale"),
            "rejected": results.count("rejected"),
        },
        "results": [
            {
                "index": i,
                "externalId": f"a{i}",
                "result": r,
                "activityId": None,
                "resolved": None,
                "warnings": [],
                "error": None,
            }
            for i, r in enumerate(results)
        ],
    }


def intent(intent_id: str = "gift-card-not-received") -> Intent:
    return Intent(id=intent_id, name=intent_id.replace("-", " ").capitalize())


def workflow_body() -> dict[str, Any]:
    return {
        "requestId": "req_w",
        "intent": {"id": "gift-card-not-received", "name": "Gift card not received"},
        "workflow": {
            "key": "gift-card-not-received",
            "version": 3,
            "versionId": "v3",
            "name": "Gift card not received",
            "status": "published",
        },
        "prompt": "# Gift card not received",
        "promptFormat": "markdown",
        "promptVersion": "v1",
        "mappingVersion": "m1",
        "tools": ["get_order"],
        "graph": {
            "entryStep": "find-order",
            "rules": [{"text": "Never share another customer's order", "type": "guardrail", "appliesWhen": "always"}],
            "slots": [
                {"key": "order_status", "type": "enum", "values": ["pending", "delivered"], "description": "Status"}
            ],
            "steps": [
                {
                    "key": "find-order",
                    "position": 1,
                    "description": "Look up the order",
                    "executor": "agent",
                    "mode": "agent",
                    "stage": "Triage",
                    "systems": [{"name": "Orders", "access": "read"}],
                    "rules": [{"text": "Check the email matches", "strength": "should", "condition": None}],
                    "tools": ["get_order"],
                    "handover": None,
                    "handoverRoles": [],
                    "missingAction": None,
                    "next": [
                        {"to": "reply", "kind": "conditional", "condition": "delivered"},
                        {"to": "escalate", "kind": "otherwise"},
                        {"to": "reply", "kind": "parallel", "condition": None},
                    ],
                },
                {
                    "key": "escalate",
                    "position": 2,
                    "description": "Reissue the card",
                    "executor": "human",
                    "mode": "review",
                    "stage": None,
                    "systems": [],
                    "rules": [],
                    "tools": [],
                    "handover": "human_step",
                    "handoverRoles": ["Tier 2 support"],
                    "missingAction": None,
                    "next": [],
                },
            ],
        },
        "warnings": [{"code": "tool_missing", "field": "graph.steps[2]", "message": "No refund tool"}],
    }


def workflow_prompt() -> WorkflowPrompt:
    """The scripted workflow for the fakes: find the order, then hand over to a human at `escalate`."""
    return WorkflowPrompt.model_validate(workflow_body())


def workflow_text_body(
    agent_prompt: str = "## Rules for every workflow\n- GUARDRAIL: Never share another customer's order details.\n",
) -> dict[str, Any]:
    head = {k: workflow_body()[k] for k in ("intent", "workflow")}
    return {
        "requestId": "req_t",
        **head,
        "prompt": "# Gift card not received (v3)\n",
        "agentPrompt": agent_prompt,
        "promptFormat": "markdown",
        "promptVersion": "v3",
    }


def workflow_text() -> WorkflowText:
    """The scripted workflow text for the fakes."""
    return WorkflowText.model_validate(workflow_text_body())


@pytest.fixture
def sleeps() -> list[float]:
    return []


@pytest.fixture(params=["sync", "async"])
def make_client(request, sleeps):
    """Builds a `Entrove`, or an `AsyncEntrove` wrapped in `Blocking`, over a scripted transport."""

    async def async_sleep(delay: float) -> None:
        sleeps.append(delay)

    runner = asyncio.Runner()
    request.addfinalizer(runner.close)

    def _make(*responses: httpx2.Response | Exception, **kwargs: Any) -> tuple[Any, Transport]:
        transport = Transport(*responses)
        mock = httpx2.MockTransport(transport)
        if request.param == "sync":
            http = httpx2.Client(transport=mock)
            return Entrove(
                api_key=API_KEY, base_url=BASE_URL, http_client=http, sleep=sleeps.append, **kwargs
            ), transport
        http = httpx2.AsyncClient(transport=mock)
        client = AsyncEntrove(api_key=API_KEY, base_url=BASE_URL, http_client=http, sleep=async_sleep, **kwargs)
        return Blocking(client, runner), transport

    return _make
