"""An agent's tool registry (tools and final actions), the tracing around its tools and steps, and its manifest."""

import inspect
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from pydantic import BaseModel, PrivateAttr, TypeAdapter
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


class _TracedCall(sdk.ToolCall):
    """A traced call, with the workflow step it served: the engine's own, never sent."""

    _step: str | None = PrivateAttr(default=None)


class EngineDeps(Protocol):
    """What the engine reads and writes on an agent's per-turn deps."""

    plan: ExecutionPlan | None
    trace: list[sdk.ToolCall]  # the turn's calls in order, the activity's `tools`; never arguments or errors


@dataclass
class HarnessContext:
    """What a tool or the validator reads outside a model run: the deps."""

    deps: Any


def trace_call(deps: EngineDeps, name: str, step: str | None, start: float, ok: bool) -> None:
    """Append one call to the trace, its name made one the SDK accepts: a traced name must not fail a turn."""
    name = re.sub(r"[^A-Za-z0-9._:/-]", "_", name).lstrip(".:/-")[:100] or "_"
    call = _TracedCall(name=name, ok=ok, duration_ms=int((time.monotonic() - start) * 1000))
    call._step = step
    deps.trace.append(call)


def call_step(call: sdk.ToolCall) -> str | None:
    """Return the workflow step a traced call served, if the engine traced it."""
    return call._step if isinstance(call, _TracedCall) else None


def _record(deps: EngineDeps, name: str, start: float, ok: bool) -> None:
    trace_call(deps, name, deps.plan.step_for_tool.get(name) if deps.plan else None, start, ok)


@dataclass
class _TracingToolset[DepsT: EngineDeps](WrapperToolset[DepsT]):
    """Traces each model tool call to the step it served."""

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
            _record(ctx.deps, name, start, ok=False)
            raise
        _record(ctx.deps, name, start, ok=True)
        return result


async def traced_step(deps: EngineDeps, func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Run one of the agent's own steps (sync or async) outside the model's tool calls and trace it.

    To run a registered tool this way, pass `HarnessContext(deps)` as its `ctx`.
    """
    start = time.monotonic()
    try:
        result = func(*args, **kwargs)
        if inspect.isawaitable(result):
            result = await result
    except Exception:
        _record(deps, func.__name__, start, ok=False)
        raise
    _record(deps, func.__name__, start, ok=True)
    return result


_ACTION_NAME: TypeAdapter[str] = TypeAdapter(sdk.ActionName)


class ToolRegistry[DepsT: EngineDeps]:
    """One agent's tools and final actions: the toolset the model is offered and the manifest, sorted by name."""

    def __init__(self) -> None:
        self.final_actions: dict[str, type[BaseModel]] = {}
        self.statuses: dict[str, sdk.ActivityStatus] = {}  # each final action's activity status
        self._toolset: FunctionToolset[DepsT] = FunctionToolset(require_parameter_descriptions=True)

    def tool(self, *, retries: int | None = None) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        """Register a tool. Every tool takes `ctx: RunContext[DepsT]` and reads only `ctx.deps`."""

        def register(func: Callable[..., Any]) -> Callable[..., Any]:
            self._check_new(func.__name__)
            self._toolset.add_function(func, retries=retries)
            # The model's tool list is in name order, as the manifest is.
            self._toolset.tools = dict(sorted(self._toolset.tools.items()))
            return func

        return register

    def register_terminal(
        self, name: str, output: type[BaseModel], *, status: sdk.ActivityStatus | sdk.ActivityStatusName
    ) -> None:
        """Register a final action: an output tool the model fills in to end the run, and the activity's `action`.

        `status` is the activity's status when the turn ends on it.
        """
        self._check_new(_ACTION_NAME.validate_python(name))
        self.final_actions[name] = output
        self.statuses[name] = sdk.ActivityStatus(status)

    def _check_new(self, name: str) -> None:
        if name in self._toolset.tools or name in self.final_actions:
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
        return frozenset(self._toolset.tools)

    def toolset(self) -> AbstractToolset[DepsT]:
        """The model's tools, limited to the turn's plan and traced."""

        def allowed(ctx: RunContext[DepsT], tool_def: ToolDefinition) -> bool:
            plan = ctx.deps.plan
            return plan is None or tool_def.name in plan.tools

        return _TracingToolset(self._toolset.filtered(allowed))
