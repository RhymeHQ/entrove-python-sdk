"""An agent's tool registry (read, decision, action), the tracing around its tools and steps, and its manifest."""

import inspect
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from pydantic import BaseModel
from pydantic_ai import ModelRetry, RunContext
from pydantic_ai._output import ObjectOutputProcessor
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import AbstractToolset, FunctionToolset, ToolsetTool, WrapperToolset

from .. import types as sdk
from .plan import ExecutionPlan


class Refusal(ModelRetry):
    """A tool refusing a call that breaks its declared rules; once its retries run out, `code` ends the turn."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class ToolKind(StrEnum):
    """What a tool does: reads data, decides something, or proposes an action."""

    READ = "read"
    DECISION = "decision"
    ACTION = "action"


@dataclass
class ToolCallRecord:
    """One traced call: a tool, a validator check or one of the agent's own steps. Never its arguments or error."""

    name: str
    kind: str
    actor: str  # "model" for the loop's calls, "harness" for the agent's own checks and steps
    step: str | None
    ok: bool
    duration_ms: int


class EngineDeps(Protocol):
    """What the engine reads and writes on an agent's per-turn deps."""

    plan: ExecutionPlan | None
    trace: list[ToolCallRecord]


@dataclass
class HarnessContext:
    """What a tool or the validator reads outside a model run: the deps."""

    deps: Any


def _record(deps: EngineDeps, name: str, kind: str, actor: str, start: float, ok: bool) -> None:
    step = deps.plan.step_for_tool.get(name) if deps.plan else None
    deps.trace.append(ToolCallRecord(name, kind, actor, step, ok, int((time.monotonic() - start) * 1000)))


@dataclass
class _TracingToolset[DepsT: EngineDeps](WrapperToolset[DepsT]):
    """Traces each model tool call to the step it served."""

    kinds: dict[str, ToolKind]

    async def call_tool(
        self,
        name: str,
        tool_args: dict[str, Any],
        ctx: RunContext[DepsT],
        tool: ToolsetTool[DepsT],
    ) -> Any:
        """Call the tool and trace it, failed or not."""
        start = time.monotonic()
        try:
            result = await self.wrapped.call_tool(name, tool_args, ctx, tool)
        except Exception:
            _record(ctx.deps, name, self.kinds[name], "model", start, ok=False)
            raise
        _record(ctx.deps, name, self.kinds[name], "model", start, ok=True)
        return result


async def traced_step(deps: EngineDeps, kind: str, func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Run one of the agent's own steps (sync or async) outside the model's tool calls and trace it as `kind`.

    To run a registered tool this way, pass `HarnessContext(deps)` as its `ctx`.
    """
    start = time.monotonic()
    try:
        result = func(*args, **kwargs)
        if inspect.isawaitable(result):
            result = await result
    except Exception:
        _record(deps, func.__name__, kind, "harness", start, ok=False)
        raise
    _record(deps, func.__name__, kind, "harness", start, ok=True)
    return result


class ToolRegistry[DepsT: EngineDeps]:
    """One agent's tools and final actions: the toolset the model is offered and the manifest, sorted by name."""

    def __init__(self) -> None:
        self.kinds: dict[str, ToolKind] = {}
        self.final_actions: dict[str, type[BaseModel]] = {}
        self._toolset: FunctionToolset[DepsT] = FunctionToolset(require_parameter_descriptions=True)

    def tool(self, kind: ToolKind, *, retries: int | None = None) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        """Register a tool. Every tool takes `ctx: RunContext[DepsT]` and reads only `ctx.deps`."""

        def register(func: Callable[..., Any]) -> Callable[..., Any]:
            self._check_new(func.__name__)
            self.kinds[func.__name__] = kind
            self._toolset.add_function(func, retries=retries)
            # The model's tool list is in name order, as the manifest is.
            self._toolset.tools = dict(sorted(self._toolset.tools.items()))
            return func

        return register

    def register_terminal(self, name: str, output: type[BaseModel]) -> None:
        """Register a final action: an output tool the model fills in to end the run."""
        self._check_new(name)
        self.final_actions[name] = output

    def _check_new(self, name: str) -> None:
        if name in self.kinds or name in self.final_actions:
            raise ValueError(f"tool {name} registered twice")

    def manifest(self) -> list[sdk.ToolDefinition]:
        """Every tool and final action, sorted by name, for `get_workflow`; the SDK's validation enforces the limits."""
        defs = [t.tool_def for t in self._toolset.tools.values()]
        for name, output in self.final_actions.items():
            # As the loop's ToolOutput(output, name=name) builds the output tool.
            obj = ObjectOutputProcessor(output=output).object_def
            defs.append(ToolDefinition(name=name, parameters_json_schema=obj.json_schema, description=obj.description))
        return [
            sdk.ToolDefinition(name=d.name, description=d.description or "", parameters=d.parameters_json_schema)
            for d in sorted(defs, key=lambda d: d.name)
        ]

    @property
    def model_tools(self) -> frozenset[str]:
        """The tools the model can call: every registered tool but the final actions."""
        return frozenset(self.kinds)

    def toolset(self) -> AbstractToolset[DepsT]:
        """The model's tools, limited to the turn's plan and traced."""

        def allowed(ctx: RunContext[DepsT], tool_def: ToolDefinition) -> bool:
            plan = ctx.deps.plan
            return plan is None or tool_def.name in plan.tools

        return _TracingToolset(self._toolset.filtered(allowed), self.kinds)
