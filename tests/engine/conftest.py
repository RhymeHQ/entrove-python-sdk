"""A minimal synthetic agent: two async tools, two final actions, final-action checks and recording hooks."""

from dataclasses import dataclass, field
from datetime import datetime

import pytest
from pydantic import BaseModel, Field
from pydantic_ai import ModelResponse, RunContext, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import UsageLimits

from entrove import WorkflowPrompt
from entrove.engine import AgentProfile, Check, ExecutionPlan, Refusal, ToolRegistry


@dataclass
class Deps:
    plan: ExecutionPlan | None = None
    trace: list = field(default_factory=list)
    now: datetime | None = None
    calls: list = field(default_factory=list)
    found: str = "found"  # what `lookup` returns
    looked_up: list = field(default_factory=list)  # the refs `lookup` was called with


class Reply(BaseModel):
    """Send `body` to the requester.

    Returns: nothing; the turn ends.
    Side effects: ends the turn.
    Constraints: none.
    """

    body: str = Field(description="The reply text.")


class HandOff(BaseModel):
    """Hand the work to a person.

    Returns: nothing; the turn ends.
    Side effects: ends the turn.
    Constraints: `reason` is a snake_case code.
    """

    reason: str = Field(description="Why, as a snake_case code.")


REGISTRY: ToolRegistry[Deps] = ToolRegistry()


# Registered out of name order: the manifest and the model's tool list are sorted.
@REGISTRY.tool(retries=2)
async def send(ctx: RunContext[Deps], to: str) -> str:
    """Send a message.

    Returns: `sent`.
    Side effects: none.
    Constraints: `to` must be `ok`; anything else is refused with code `not_allowed`.

    Args:
        to: The recipient.
    """
    if to != "ok":
        raise Refusal("not_allowed", "Only `ok` may be sent to.")
    return "sent"


@REGISTRY.tool()
async def lookup(ctx: RunContext[Deps], ref: str) -> str:
    """Look up a reference.

    Returns: what was found.
    Side effects: none.
    Constraints: none.

    Args:
        ref: The reference to look up.
    """
    ctx.deps.looked_up.append(ref)
    return ctx.deps.found


REGISTRY.register_terminal("reply", Reply, status="done")
REGISTRY.register_terminal("hand_off", HandOff, status="handed_over")


async def validate(ctx, plan, output):
    if isinstance(output, Reply):
        refund = "refund" in output.body
        yield Check("no_refund", "refund:promised" if refund else None, "Don't promise a refund." if refund else "")


def _hook(name):
    async def hook(deps, *args):
        deps.calls.append(name)

    return hook


@pytest.fixture
def profile():
    return AgentProfile(
        name="test_agent",
        registry=REGISTRY,
        prompt=lambda deps: ["Help the requester."],
        final_action_checks=validate,
        enforce=_hook("enforce"),
        commit=_hook("commit"),
        record=_hook("record"),
        fallback_action=lambda code: HandOff(reason=code),
        usage_limits=UsageLimits(request_limit=5),
    )


def _step(key, position, tools, **extra):
    return {"key": key, "position": position, "systems": [], "rules": [], "tools": tools, "next": [], **extra}


@pytest.fixture
def flow():
    """A synthetic `get_workflow` response: find → act → a human review step."""
    steps = [
        _step("find", 1, ["lookup"]),
        _step("act", 2, ["send", "reply"]),
        _step("review", 3, ["hand_off"], handover="human_step", handoverRoles=["tier_2"]),
    ]
    return WorkflowPrompt.model_validate(
        {
            "requestId": "req-1",
            "intent": {"id": "intent-1", "name": "Intent"},
            "workflow": {"key": "wf", "version": 3, "versionId": "v-3", "status": "published"},
            "prompt": "# Workflow\nFollow the steps.",
            "promptFormat": "markdown",
            "promptVersion": "p1",
            "mappingVersion": "m1",
            "tools": ["lookup", "send", "reply", "hand_off"],
            "graph": {"entryStep": "find", "rules": [], "steps": steps},
            "warnings": [],
        }
    )


@pytest.fixture
def scripted():
    """Build a model that gives one scripted response per request (repeating the last) and records what it was offered.

    A response is a tool call `(name, args)`, a text reply, a list of them, or an exception the request raises.
    """

    def build(*calls):
        offered = []

        def respond(messages, info: AgentInfo) -> ModelResponse:
            offered.append([t.name for t in info.function_tools] + [t.name for t in info.output_tools])
            response = calls[min(len(offered), len(calls)) - 1]
            if isinstance(response, Exception):
                raise response
            parts = response if isinstance(response, list) else [response]
            return ModelResponse(parts=[TextPart(p) if isinstance(p, str) else ToolCallPart(*p) for p in parts])

        return FunctionModel(respond), offered

    return build


@pytest.fixture
def deps():
    return Deps()
