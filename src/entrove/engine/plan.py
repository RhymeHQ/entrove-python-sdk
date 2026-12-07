"""The interpretation layer: the SDK's `WorkflowPrompt` → an execution plan for the loop.

agent-forge renders the instructions and maps the tools; the plan takes them as they are:
the prompt is the workflow's instructions, the mapped tools the agent has are the subset in play, and the
graph gives the steps, in order, with the tools each lists.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from functools import cached_property
from typing import TYPE_CHECKING, Any

from ..types import StepRef, WorkflowGraph, WorkflowPrompt

if TYPE_CHECKING:
    from .registry import ToolRegistry


@dataclass(frozen=True)
class ExecutionPlan:
    """What the loop runs: the workflow, the tools in play, the steps and the final actions.

    `steps` are the graph's steps in graph order, each with the tools in play it lists. A tool may be listed by
    several steps, so a call's step depends on where the turn is: see `step_for`.
    """

    workflow: WorkflowPrompt | None  # None when no workflow runs (stop_turn)
    tools: frozenset[str] = frozenset()
    steps: tuple[tuple[str, frozenset[str]], ...] = ()
    terminal: tuple[str, ...] = ()
    # Codes: tool_missing:<step> (agent-forge found no tool for it), unknown_tool:<name> (mapped, not ours).
    notes: tuple[str, ...] = ()
    # A snake_case reason code that ends the turn before the loop (stop_turn; the profile's fallback_action), or None.
    stop_reason: str | None = None
    # A resumed turn's start (see `entrove.engine.Resume`): the steps it may start at, in graph order, and `at`, the
    # step it is at before any stepped call when that is settled (None while the model chooses among several). Empty
    # for a fresh turn, which starts at the entry step.
    start: tuple[str, ...] = ()
    at: str | None = None
    # While a resumed turn chooses among several next steps: the earlier turn's completed end step. A turn that settles
    # on none records its key again, completed, with the turn's own stop reason; one that raised, as it was.
    carried: StepRef | None = None
    # The SDK's own text on the earlier turn, added to the workflow's instructions; ids and codes only.
    context: str = ""

    @property
    def entry(self) -> str | None:
        """The step a turn is at before any stepped call: the entry step, or a resumed turn's `at`."""
        if self.start:
            return self.at
        return self.workflow.graph.entry_step if self.workflow else None

    @cached_property
    def _reach(self) -> frozenset[str]:
        """A resumed turn's start steps and every step reachable from them along the graph's edges."""
        graph = self.workflow.graph if self.workflow else None
        return frozenset(self.start) | (reachable(graph, self.start) if graph else frozenset())

    def in_reach(self, step: str) -> bool:
        """Whether a call in `step` moves where the turn is: always for a fresh turn; for a resumed one, unless the step
        is before its floor, neither a start step nor reachable from one (a loop back the graph has still counts)."""
        return not self.start or step in self._reach

    def step_for(self, tool: str, reached: str | None) -> str | None:
        """Return the step a call to `tool` serves, given `reached`, where the turn is (`step_reached`).

        Of the steps listing `tool`, the first at or after `reached`; else the last before it; with nothing
        reached, the first. So a tool listed by the current step and an earlier one stays in the current step
        rather than jumping back, repeated calls stay where they are, and after a loop back to an earlier step
        the turn's calls resolve from there. None when no step lists `tool`. A resumed turn with nothing reached
        takes the first of its `start` steps that lists `tool`, else resolves from its first `start` step.

        A final action (one of `terminal`) never goes back: the first step listing it at or after `reached`, else None
        (the turn stays where it is); see `_final_step`.
        """
        listing = [i for i, (_, tools) in enumerate(self.steps) if tool in tools]
        if not listing:
            return None
        if tool in self.terminal:
            return self._final_step(listing, reached)
        if reached is None and self.start:
            first = next((i for i in listing if self.steps[i][0] in self.start), None)
            if first is not None:
                return self.steps[first][0]
            reached = self.start[0]
        at = next((i for i, (key, _) in enumerate(self.steps) if key == reached), 0)
        i = next((i for i in listing if i >= at), listing[-1])
        return self.steps[i][0]

    def _final_step(self, listing: list[int], reached: str | None) -> str | None:
        """A final action's step: never back. The first step listing it at or after `reached`; with nothing reached,
        the first listing it (a fresh turn) or the first start step listing it (a resumed turn choosing its path);
        else None, so the turn stays where it is (a choosing turn keeps its carried step)."""
        if reached is None:
            if not self.start:
                return self.steps[listing[0]][0]
            return next((self.steps[i][0] for i in listing if self.steps[i][0] in self.start), None)
        at = next((i for i, (key, _) in enumerate(self.steps) if key == reached), 0)
        return next((self.steps[i][0] for i in listing if i >= at), None)


def reachable(graph: WorkflowGraph, starts: Iterable[str]) -> frozenset[str]:
    """The steps reachable from `starts` along the graph's edges, in one or more steps (a start only through a loop)."""
    seen: set[str] = set()
    todo = list(starts)
    while todo:
        node = graph.step(todo.pop())
        for edge in node.next if node else ():
            if edge.to not in seen:
                seen.add(edge.to)
                todo.append(edge.to)
    return frozenset(seen)


def interpret(workflow: WorkflowPrompt, registry: ToolRegistry[Any]) -> ExecutionPlan:
    """Plan a turn: the workflow's mapped tools the agent has, the steps with their tools, and every final action."""
    known = registry.model_tools | set(registry.final_actions)
    mapped = [t for t in workflow.tools if t in known]
    notes = [f"unknown_tool:{t}" for t in workflow.tools if t not in known]
    notes += [f"tool_missing:{s.key}" for s in workflow.graph.handovers if s.handover == "tool_missing"]

    return ExecutionPlan(
        workflow=workflow,
        tools=frozenset(t for t in mapped if t in registry.model_tools),
        steps=tuple((s.key, frozenset(t for t in s.tools if t in mapped)) for s in workflow.graph.steps),
        # The final actions are how a turn ends, not workflow tools: always in play, whatever was mapped.
        terminal=tuple(sorted(registry.final_actions)),
        notes=tuple(notes),
    )
