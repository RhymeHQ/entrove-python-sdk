"""What an agent plugs into the engine (its tools, validator, prompt and hooks) and what a turn returns."""

import traceback
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import PurePath
from typing import Any

from pydantic import BaseModel
from pydantic_ai import UserContent
from pydantic_ai.usage import UsageLimits

from ..types import ModelUsage, WorkflowPrompt
from .plan import ExecutionPlan
from .registry import EngineDeps, ToolCallRecord, ToolRegistry


@dataclass(frozen=True)
class Check:
    """One validator check on a proposed final action: passes when `code` is None."""

    name: str
    code: str | None = None  # the failure's code, recorded as a veto
    reason: str = ""  # what the model is told to revise; never text beyond what the model wrote


MAX_FRAMES = 64  # the innermost frames kept of a failed turn's traceback


@dataclass(frozen=True)
class ErrorFrame:
    """One stack frame of a failure: where, never the message, locals or arguments."""

    file: str  # package-relative (after site-packages/ or src/), else the basename
    line: int
    function: str


def error_frames(error: BaseException) -> tuple[ErrorFrame, ...]:
    """Return the exception's innermost stack frames, as file, line and function only."""
    frames = []
    for f in traceback.extract_tb(error.__traceback__)[-MAX_FRAMES:]:
        parts = PurePath(f.filename).parts
        anchor = next(
            (len(parts) - i for i, p in enumerate(reversed(parts)) if p in ("site-packages", "src")),
            None,
        )
        file = "/".join(parts[anchor:]) if anchor and anchor < len(parts) else PurePath(f.filename).name
        frames.append(ErrorFrame(file, f.lineno or 0, f.name))
    return tuple(frames)


@dataclass(frozen=True)
class TurnError:
    """Why a turn failed: the exception's type, its frames and the step it failed on; never its message."""

    error_type: str
    frames: tuple[ErrorFrame, ...]
    failed_step: str | None  # the step the turn failed at: TurnResult.step


@dataclass
class TurnResult:
    """What the engine decided in a turn, filled in as it runs. The agent keeps its own state on its deps."""

    workflow: WorkflowPrompt | None  # None when no workflow ran (stop_turn); `workflow_ref()` is the activity's
    workflow_notes: list[str] = field(default_factory=list)  # the plan's notes
    terminal: BaseModel | None = None  # the validated final action; enforce may replace it
    final_action: str | None = None  # the final action's name, after enforce
    # The workflow step the turn stopped at (one of the graph's step keys); None before the loop.
    step: str | None = None
    vetoes: list[str] = field(default_factory=list)  # codes of the validator checks that failed
    trace: list[ToolCallRecord] = field(default_factory=list)
    usage: list[ModelUsage] = field(default_factory=list)  # the loop's, one entry per model
    error: TurnError | None = None  # the turn raised; record ran with this marker


class TurnFailed(Exception):
    """A turn raised after it started; `result` was recorded with `result.error` set."""

    def __init__(self, result: TurnResult) -> None:
        assert result.error is not None
        super().__init__(result.error.error_type)  # the type only: the cause's message may quote the unit
        self.result = result


@dataclass(frozen=True)
class AgentProfile[DepsT: EngineDeps]:
    """What an agent plugs into the engine. The hooks that may do I/O (validator, enforce, commit, record) are async."""

    name: str
    registry: ToolRegistry[DepsT]  # its tools and final actions
    prompt: Callable[[DepsT], list[UserContent]]
    # The agent's own checks on a proposed final action, an async generator (`ctx.deps` is the turn's deps);
    # any failure is retried.
    validator: Callable[[Any, ExecutionPlan, BaseModel], AsyncIterator[Check]]
    # What can't reject, after validation; may replace `result.terminal`.
    enforce: Callable[[DepsT, ExecutionPlan, TurnResult], Awaitable[None]]
    # Makes the writes.
    commit: Callable[[DepsT, ExecutionPlan, TurnResult], Awaitable[None]]
    # Also runs for a turn that raised, with `result.error` set.
    record: Callable[[DepsT, TurnResult], Awaitable[None]]
    # The final action when the run can't end on its own, given why: "step_cap", or the failed checks' codes.
    fallback_action: Callable[[str], BaseModel]
    usage_limits: UsageLimits
