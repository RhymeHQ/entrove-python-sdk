import asyncio
import dataclasses
import subprocess
import sys

import pytest
from pydantic import BaseModel, ValidationError
from pydantic_ai import RunContext

from entrove.engine import ExecutionPlan, Refusal, ToolRegistry, traced_step
from entrove.engine.registry import call_step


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


def test_traced_step_traces_the_agents_own_steps_to_their_workflow_step(flow, deps):
    deps.plan = ExecutionPlan(flow, steps=(("find", frozenset({"check"})), ("act", frozenset({"refuse"}))))

    async def check(x):
        return x

    def refuse():
        raise Refusal("no", "No.")

    assert asyncio.run(traced_step(deps, check, "a")) == "a"
    with pytest.raises(Refusal):
        asyncio.run(traced_step(deps, refuse))
    asyncio.run(traced_step(deps, lambda: None))  # named as the SDK accepts: a traced name never fails a turn

    assert [(c.name, call_step(c), c.ok) for c in deps.trace] == [
        ("check", "find", True),
        ("refuse", "act", False),
        ("_lambda_", None, True),
    ]


def test_import_entrove_does_not_load_the_engine():
    code = "import sys, entrove; assert not [m for m in sys.modules if m.startswith(('entrove.engine', 'pydantic_ai'))]"
    subprocess.run([sys.executable, "-c", code], check=True)
