import asyncio
import subprocess
import sys

import pytest
from pydantic import BaseModel, ValidationError

from entrove.engine import ExecutionPlan, Refusal, ToolKind, ToolRegistry, traced_step


def test_the_manifest_breaks_on_agent_forges_limits():
    class Big(BaseModel):
        """Too long."""

    registry = ToolRegistry()
    registry.register_terminal("bad name!", Big)

    with pytest.raises(ValidationError, match="name"):
        registry.manifest()


def test_traced_step_traces_the_agents_own_steps_to_their_workflow_step(flow, deps):
    deps.plan = ExecutionPlan(flow, step_for_tool={"check": "find", "refuse": "act"})

    async def check(x):
        return x

    def refuse():
        raise Refusal("no", "No.")

    assert asyncio.run(traced_step(deps, ToolKind.DECISION, check, "a")) == "a"
    with pytest.raises(Refusal):
        asyncio.run(traced_step(deps, "intake", refuse))

    assert [(r.name, r.kind, r.actor, r.step, r.ok) for r in deps.trace] == [
        ("check", "decision", "harness", "find", True),
        ("refuse", "intake", "harness", "act", False),
    ]


def test_import_entrove_does_not_load_the_engine():
    code = "import sys, entrove; assert not [m for m in sys.modules if m.startswith(('entrove.engine', 'pydantic_ai'))]"
    subprocess.run([sys.executable, "-c", code], check=True)
