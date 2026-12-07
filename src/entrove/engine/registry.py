"""An agent's tool registry (tools and final actions), the tracing around its tools and steps, and its manifest."""

import inspect
import itertools
import re
import weakref
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from pydantic import BaseModel, TypeAdapter
from pydantic_ai import ModelRetry, RunContext, ToolOutput
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import AbstractToolset, FunctionToolset, ToolsetTool, WrapperToolset

from .. import types as sdk
from .._trace import ToolTrace, without_orphans
from ._traced_model import CurrentCall, current_call
from .plan import ExecutionPlan


class Refusal(ModelRetry):
    """A tool refusing a call that breaks its declared rules; once its retries run out, `code` ends the turn."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class EngineDeps(Protocol):
    """What the engine reads and writes on an agent's per-turn deps."""

    plan: ExecutionPlan | None
    trace: list[sdk.ToolCall]  # the turn's calls, the activity's `tools`; never arguments or errors


@dataclass
class HarnessContext:
    """What a tool or a final-action check reads outside a model run: the deps."""

    deps: Any


class _TurnClock(ToolTrace):
    """A turn's clock, which also numbers its traced calls."""

    def __init__(self, *, started_at: datetime | None) -> None:
        super().__init__(started_at=started_at)
        self.ids = itertools.count(1)
        self.messages: list[Any] = []  # the loop's messages, once it runs
        self.vetoed: set[str] = set()  # the ids of `validate` spans whose checks failed: they don't move the turn


_TURN_ATTR = "_entrove_turn_trace"
# For deps that take no new attribute but can be weakly referenced: by id, checked against the live object, and
# dropped when it is collected, so a reused id never gets another turn's clock.
_turns: dict[int, tuple[weakref.ref[Any], _TurnClock]] = {}
# For deps that take neither (`slots=True`, no `__weakref__`): in the task's context, which the turn's `traced_step`
# and `run_turn` share, against the deps themselves.
_held: ContextVar[tuple[Any, _TurnClock] | None] = ContextVar("entrove_turn_clock", default=None)


def _clock(deps: Any) -> _TurnClock | None:
    """Return the turn's clock if one was made, without making one."""
    trace = getattr(deps, _TURN_ATTR, None)
    if trace is None and (kept := _turns.get(id(deps))) and kept[0]() is deps:
        trace = kept[1]
    if trace is None and (held := _held.get()) and held[0] is deps:
        trace = held[1]
    return trace


def turn_trace(deps: Any) -> _TurnClock:
    """Return the turn's clock, made on first use and kept privately on the deps.

    It starts at `deps.now` when the deps have that aware datetime (such as ticket pickup), else now: the first
    `traced_step` or the start of `run_turn`, whichever is first. Deps that take neither an attribute nor a weak
    reference keep it in the task's context instead.
    """
    trace = _clock(deps)
    if trace is None:
        now = getattr(deps, "now", None)
        trace = _TurnClock(started_at=now if isinstance(now, datetime) and now.tzinfo else None)
        try:
            object.__setattr__(deps, _TURN_ATTR, trace)
        except (AttributeError, TypeError):
            try:
                key = id(deps)
                _turns[key] = (weakref.ref(deps, lambda _, key=key: _turns.pop(key, None)), trace)
            except TypeError:
                _held.set((deps, trace))
    return trace


def turn_model_calls(deps: Any) -> list[sdk.ModelCall]:
    """Return the model calls recorded so far for this deps' turn, in start order (at most 500), without ending it.

    For an agent that builds its own activity, such as when intake fails before `run_turn`: the loop's requests and
    those made through `traced_model`, with `parent_id` dropped where the parent is not in `deps.trace`'s first 500.
    `[]` when nothing started the turn's clock.
    """
    clock = _clock(deps)
    if clock is None:
        return []
    return without_orphans(clock._model_calls(), {c.id for c in deps.trace[: sdk.MAX_TOOL_CALLS]})


def end_turn(deps: Any) -> None:
    """Forget the turn's clock: the next traced call on these deps starts a new one."""
    if (kept := _turns.get(id(deps))) and kept[0]() is deps:
        del _turns[id(deps)]
    if (held := _held.get()) and held[0] is deps:
        _held.set(None)
    if getattr(deps, _TURN_ATTR, None) is not None:
        object.__delattr__(deps, _TURN_ATTR)


class _Traced:
    """Times one call on the turn's clock: in `deps.trace` from its start, completed when it ends, failed or not.

    A call made while another traced call runs (in the same task, or a task it started) is nested under it.
    """

    def __init__(self, deps: EngineDeps, name: str, step: str | None) -> None:
        self.deps, self.name, self.step, self.ok = deps, name, step, True
        self.discard = False  # set inside the block to leave the call out

    def __enter__(self) -> "_Traced":
        self.clock = turn_trace(self.deps)
        self.id = f"t{next(self.clock.ids)}"
        self.offset = self.clock.elapsed_ms()
        # Model calls made through `traced_model` while this runs are nested under it.
        outer = current_call.get()
        self.keys: dict[str, Any] = {"id": self.id} | ({"step": self.step} if self.step else {})
        if outer is not None and outer.clock is self.clock:
            self.keys["parent_id"] = outer.id
        self.token = current_call.set(CurrentCall(self.clock, self.id, self.step))
        self.entry = sdk.ToolCall(name=self._name(), offset_ms=self.offset, **self.keys)
        self.deps.trace.append(self.entry)
        return self

    def __exit__(self, exc_type: type[BaseException] | None, *_: Any) -> None:
        current_call.reset(self.token)
        trace = self.deps.trace
        i = next((i for i, c in enumerate(trace) if c is self.entry), None)
        if self.discard:
            if i is not None:
                del trace[i]
            return
        call = sdk.ToolCall(
            name=self._name(),
            ok=self.ok and exc_type is None,
            offset_ms=self.offset,
            duration_ms=max(0, self.clock.elapsed_ms() - self.offset),
            **self.keys,
        )
        if i is None:
            trace.append(call)
        else:
            trace[i] = call

    def _name(self) -> str:
        return re.sub(r"[^A-Za-z0-9._:/-]", "_", self.name).lstrip(".:/-")[:100] or "_"

    async def __aenter__(self) -> "_Traced":
        return self.__enter__()

    async def __aexit__(self, exc_type: type[BaseException] | None, *rest: Any) -> None:
        self.__exit__(exc_type, *rest)


def traced(deps: EngineDeps, name: str, step: str | None = None) -> _Traced:
    """Trace a call to `name` (under `step`, else the plan's step for it); a traced name must not fail a turn."""
    return _Traced(deps, name, step or (deps.plan.step_for(name, step_reached(deps)) if deps.plan else None))


def call_step(call: sdk.ToolCall) -> str | None:
    """Return the workflow step a traced call served, if any (kept for callers from before `ToolCall.step`)."""
    return call.step


def step_reached(deps: EngineDeps) -> str | None:
    """Return the step of the turn's most recent stepped call (a tool, or a check on the final action), if any.

    The most recent, not the furthest: a turn that loops back to an earlier step is at that step again. A final action
    the checks refused doesn't move it (its `validate` span and checks are traced at its step all the same). A resumed turn
    never goes before its start (`ExecutionPlan.in_reach`): a call in an earlier step is traced there but doesn't move
    it. Before any call that does, a resumed turn is at the step its plan settled (`ExecutionPlan.at`).
    """
    plan, clock = deps.plan, _clock(deps)
    vetoed = clock.vetoed if clock else set[str]()
    return next(
        (
            c.step
            for c in reversed(deps.trace)
            if c.step
            and (plan is None or plan.in_reach(c.step))
            and not ({c.id, c.parent_id} & vetoed)  # a proposal the checks refused, or one of its checks
        ),
        plan.at if plan else None,
    )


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
        async with traced(ctx.deps, name):
            return await self.wrapped.call_tool(name, tool_args, ctx, tool)


async def traced_step(deps: EngineDeps, func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Run one of the agent's own steps (sync or async) outside the model's tool calls and trace it.

    To run a registered tool this way, pass `HarnessContext(deps)` as its `ctx`. The first one starts the turn's clock
    unless the deps have `now`.
    """
    async with traced(deps, func.__name__):
        result = func(*args, **kwargs)
        if inspect.isawaitable(result):
            result = await result
    return result


_ACTION_NAME: TypeAdapter[str] = TypeAdapter(sdk.ActionName)
_STOP_REASON: TypeAdapter[str] = TypeAdapter(sdk.StopReason)


def _output_tool_defs(final_actions: dict[str, type[BaseModel]]) -> list[ToolDefinition]:
    """The final actions' tool definitions as Pydantic AI offers them to the model (see `run_plan`)."""
    if not final_actions:
        return []
    # Private to Pydantic AI (the same shape from 2.32.2 to 2.77): imported here, so a change breaks only `manifest()`.
    from pydantic_ai._output import OutputToolset  # pyright: ignore[reportPrivateUsage]

    toolset = OutputToolset.build([ToolOutput(output, name=name) for name, output in final_actions.items()])
    return list(toolset._tool_defs) if toolset else []  # pyright: ignore[reportPrivateUsage]


class ToolRegistry[DepsT: EngineDeps]:
    """One agent's tools and final actions: the toolset the model is offered and the manifest, sorted by name."""

    def __init__(self) -> None:
        self.final_actions: dict[str, type[BaseModel]] = {}
        self.statuses: dict[str, sdk.ActivityStatus] = {}  # each final action's activity status
        self.stop_reasons: dict[str, str] = {}  # each final action's step stop reason, where it has one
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
        self,
        name: str,
        output: type[BaseModel],
        *,
        status: sdk.ActivityStatus | sdk.ActivityStatusName,
        stop_reason: str | None = None,
    ) -> None:
        """Register a final action: an output tool the model fills in to end the run, and the activity's `action`.

        `status` is the activity's status when the turn ends on it. `stop_reason` (snake_case, e.g. `awaiting_reply`) is
        the step's `stop_reason` once the turn commits it; left out, it is `handed_over` for a `handed_over` status (so a
        handover always has a stop reason) and none otherwise.
        """
        self._check_new(_ACTION_NAME.validate_python(name))
        status = sdk.ActivityStatus(sdk.check_postable_status(status))
        if stop_reason is None and status == sdk.ActivityStatus.HANDED_OVER:
            stop_reason = "handed_over"
        if stop_reason is not None:
            self.stop_reasons[name] = _STOP_REASON.validate_python(stop_reason)
        self.final_actions[name] = output
        self.statuses[name] = status

    def _check_new(self, name: str) -> None:
        if name in self._toolset.tools or name in self.final_actions:
            raise ValueError(f"tool {name} registered twice")

    def manifest(self, *, final_actions: bool = True) -> list[sdk.ToolDefinition]:
        """The tools for `get_workflow`, sorted by name: the model's tools, and the final actions with `final=True`.

        A final action is described as the model sees it: its output model's docstring and JSON schema. Entrove places
        final actions on steps (so a turn that only asks, replies or hands over is recorded at a step) but they stay
        always offered. `final_actions=False` leaves them out, for a server without that placement (agent-forge #295),
        which would map them as work tools.
        """
        defs = [t.tool_def for t in self._toolset.tools.values()]
        if final_actions:
            defs += _output_tool_defs(self.final_actions)
        return [
            sdk.ToolDefinition(
                name=d.name,
                description=d.description or "",
                parameters=d.parameters_json_schema,
                final=d.name in self.final_actions,
            )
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
