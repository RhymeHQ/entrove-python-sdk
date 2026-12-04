import asyncio
import dataclasses
import gc
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError
from pydantic_ai import ModelRequest, ModelResponse, RunContext, TextPart
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.models.function import FunctionModel

from entrove.engine import ExecutionPlan, Refusal, ToolRegistry, traced_model, traced_step
from entrove.engine import registry as engine_registry
from entrove.engine.registry import call_step, turn_model_calls, turn_trace


def test_final_actions_and_the_manifest_break_on_agent_forges_limits(profile):
    class Reply(BaseModel):
        pass

    registry = ToolRegistry()
    with pytest.raises(ValidationError):
        registry.register_terminal("Reply", Reply, status="done")  # not an activity's action
    registry.register_terminal("reply", Reply, status="done")

    async def big(ctx: RunContext[None]) -> str:
        return ""

    big.__doc__ = "x" * 2001
    registry.tool()(big)
    with pytest.raises(ValidationError, match="description"):
        registry.manifest()
    assert "reply" not in {t.name for t in ToolRegistry().manifest()}  # final actions are never in it
    with pytest.raises(ValueError, match="no final action"):  # a run could never end
        dataclasses.replace(profile, registry=ToolRegistry())


class ModelDeps(BaseModel):
    plan: Any = None
    trace: list = []


class SlotDeps:
    __slots__ = ("plan", "trace", "__weakref__")

    def __init__(self) -> None:
        self.plan, self.trace = None, []


@dataclass(slots=True)
class BareDeps:  # takes neither an attribute nor a weak reference
    plan: Any = None
    trace: list = field(default_factory=list)


# The turn's clock is kept privately: as an attribute (left out of a pydantic model's dump and repr), by a weak
# reference for deps that take no attribute (dropped once the deps are collected), else in the task's context.
@pytest.mark.parametrize(
    "make", [None, ModelDeps, SlotDeps, BareDeps], ids=["dataclass", "basemodel", "slots", "no_weakref"]
)
def test_traced_step_traces_the_agents_own_steps_to_their_workflow_step(flow, deps, make):
    deps = make() if make else deps
    deps.plan = ExecutionPlan(flow, steps=(("find", frozenset({"check"})), ("act", frozenset({"refuse"}))))

    async def check(x):
        return x

    def refuse():
        raise Refusal("no", "No.")

    async def ask():
        return await traced_model(FunctionModel(lambda m, i: ModelResponse(parts=[TextPart("ok")]))).request(
            [ModelRequest.user_text_prompt("q")], None, ModelRequestParameters()
        )

    async def turn(d):  # one task, as a turn runs
        assert await traced_step(d, check, "a") == "a"
        with pytest.raises(Refusal):
            await traced_step(d, refuse)
        await traced_step(d, lambda: None)  # named as the SDK accepts: a traced name never fails a turn
        await ask()  # outside any traced call: passed through, not recorded
        await asyncio.gather(traced_step(d, ask), traced_step(d, ask))
        assert turn_trace(d) is turn_trace(d)
        return turn_model_calls(d)

    model_calls = asyncio.run(turn(deps))

    assert [(c.name, call_step(c), c.ok) for c in deps.trace[:3]] == [
        ("check", "find", True),
        ("refuse", "act", False),
        ("_lambda_", None, True),
    ]
    # Each concurrent call's model request is nested under it, on the turn's clock.
    asks = {c.id: c for c in deps.trace[3:]}
    assert len({c.id for c in deps.trace}) == len(deps.trace)  # ids unique in the turn
    assert sorted(m.parent_id or "" for m in model_calls) == sorted(asks) and len(asks) == 2
    assert all((m.offset_ms or 0) >= (asks[m.parent_id or ""].offset_ms or 0) for m in model_calls)
    assert "_entrove" not in repr(deps)
    if isinstance(deps, BaseModel):
        assert set(deps.model_dump()) == {"plan", "trace"} and "_entrove" not in deps.model_dump_json()
    del deps
    gc.collect()
    assert not engine_registry._turns


@pytest.mark.parametrize(
    ("module", "not_loaded"),
    [
        ("entrove", ("entrove.engine", "entrove.bench", "pydantic_ai")),
        ("entrove.engine", ("entrove.bench", "starlette", "uvicorn", "dotenv")),
    ],
)
def test_import_does_not_load_the_optional_extras(module, not_loaded):
    code = f"import sys, {module}; assert not [m for m in sys.modules if m.startswith({not_loaded!r})]"
    subprocess.run([sys.executable, "-c", code], check=True)
