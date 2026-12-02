import asyncio
import subprocess
import sys

import pytest
from pydantic import BaseModel, ValidationError

from entrove.engine import ExecutionPlan, Refusal, ToolRegistry, traced_step
from entrove.engine.registry import call_step


def test_final_actions_and_the_manifest_break_on_agent_forges_limits():
    class Big(BaseModel):
        pass

    Big.__doc__ = "x" * 2001
    registry = ToolRegistry()
    with pytest.raises(ValidationError):
        registry.register_terminal("Reply", Big, status="done")  # not an activity's action
    registry.register_terminal("reply", Big, status="done")

    with pytest.raises(ValidationError, match="description"):
        registry.manifest()


def test_traced_step_traces_the_agents_own_steps_to_their_workflow_step(flow, deps):
    deps.plan = ExecutionPlan(flow, step_for_tool={"check": "find", "refuse": "act"})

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
