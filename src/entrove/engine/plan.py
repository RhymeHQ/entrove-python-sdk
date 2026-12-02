"""The interpretation layer: the SDK's `WorkflowPrompt` → an execution plan for the loop.

agent-forge renders the instructions and maps the tools; the plan takes them as they are:
the prompt is the workflow's instructions, the mapped tools the agent has are the subset in play, and the
graph gives each tool's step and the final actions in play.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ..types import WorkflowPrompt

if TYPE_CHECKING:
    from .registry import ToolRegistry


@dataclass(frozen=True)
class ExecutionPlan:
    """What the loop runs: the workflow, the tools in play, their steps and the final actions."""

    workflow: WorkflowPrompt | None  # None when no workflow runs (stop_turn)
    tools: frozenset[str] = frozenset()
    step_for_tool: dict[str, str] = field(default_factory=dict)
    terminal: tuple[str, ...] = ()
    # Codes: tool_missing:<step> (agent-forge found no tool for it), unknown_tool:<name> (mapped, not ours).
    notes: tuple[str, ...] = ()
    # A snake_case reason code that ends the turn before the loop (the profile's fallback_action), or None.
    stop_reason: str | None = None


def interpret(workflow: WorkflowPrompt, registry: ToolRegistry[Any]) -> ExecutionPlan:
    """Plan a turn: the workflow's mapped tools the agent has, each tool's step and the final actions in play."""
    known = registry.model_tools | set(registry.final_actions)
    mapped = [t for t in workflow.tools if t in known]
    notes = [f"unknown_tool:{t}" for t in workflow.tools if t not in known]
    notes += [f"tool_missing:{s.key}" for s in workflow.graph.handovers if s.handover == "tool_missing"]

    step_for_tool: dict[str, str] = {}
    for step in workflow.graph.steps:
        for name in step.tools:
            if name in mapped:
                step_for_tool.setdefault(name, step.key)

    terminal = tuple(sorted(t for t in registry.final_actions if t in mapped))
    return ExecutionPlan(
        workflow=workflow,
        tools=frozenset(t for t in mapped if t in registry.model_tools),
        step_for_tool=step_for_tool,
        terminal=terminal,
        notes=tuple(notes),
        # Nothing implied: with no mapped tool the agent has, or no final action to end on, there is no loop.
        stop_reason="no_tool_bound" if not mapped else None if terminal else "no_final_action",
    )
