"""What an agent plugs into the engine (its tools, final-action checks, prompt and hooks) and what a turn returns."""

import traceback
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from pathlib import PurePath
from typing import Any

from pydantic import BaseModel
from pydantic_ai import UserContent
from pydantic_ai.models import Model
from pydantic_ai.usage import UsageLimits

from ..types import Activity
from .plan import ExecutionPlan
from .registry import EngineDeps, ToolRegistry


@dataclass(frozen=True)
class Check:
    """One final-action check on a proposed final action: passes when `code` is None."""

    name: str
    # The failure's code: `code` or `code:detail`, recorded as a veto without the detail.
    code: str | None = None
    reason: str = ""  # what the model is told to revise; never text beyond what the model wrote


# The innermost frames kept of a failed turn's traceback: within the activity's metadata limit, with the agent's own.
MAX_FRAMES = 20


# Packages the loop runs inside: their frames would crowd the agent's own out of the kept ones.
_LIBRARY_PACKAGES = frozenset(
    {"pydantic_ai", "pydantic_graph", "pydantic", "pydantic_core", "httpx", "httpcore", "anyio", "asyncio"}
)


def error_frames(error: BaseException) -> list[str]:
    """Return the exception's stack frames as `file:line:function`; never its message, locals or arguments.

    `file` is package-relative (after site-packages/ or src/), else the basename. Library frames the loop runs
    inside are dropped, except the one that raised, and the innermost `MAX_FRAMES` of the rest are kept.
    """
    frames: list[str] = []
    extracted = traceback.extract_tb(error.__traceback__)
    for i, f in enumerate(extracted):
        parts = PurePath(f.filename).parts
        anchor = next(
            (len(parts) - i for i, p in enumerate(reversed(parts)) if p in ("site-packages", "src")),
            None,
        )
        rel = parts[anchor:] if anchor and anchor < len(parts) else (PurePath(f.filename).name,)
        # The stdlib's own machinery around a tool: asyncio, and the thread `asyncio.to_thread` runs it in; and
        # traced_model's wrapper, as a library's.
        library = (
            rel[0] in _LIBRARY_PACKAGES
            or (len(parts) > 1 and parts[-2] == "asyncio")
            or tuple(parts[-3:-1]) == ("concurrent", "futures")
            or tuple(rel[-3:]) == ("entrove", "engine", "_traced_model.py")
        )
        if library and i < len(extracted) - 1:
            continue
        frames.append(f"{'/'.join(rel)}:{f.lineno or 0}:{f.name}")
    return frames[-MAX_FRAMES:]


@dataclass
class TurnResult:
    """A turn's activity, for the agent to complete and post, and the final action it ended on.

    The engine fills in the activity's `external_id`, `run_id`, `status`, `action`, `workflow`, `step`, `tools`,
    `usage` and `duration_ms`, and these `metadata` keys when they apply: `vetoes` and `workflow_notes` (codes), and
    for a failed turn `error_type` and `error_frames`. The step's `completed` is True once commit has returned for a
    final action the loop chose, with that action's registered `stop_reason`; False for a fallback (`stop_reason`
    `step_cap`, `content_filter`, `output_token_limit`, `output_retries`, `refused` or `checks_failed`), for a final
    action enforce put in place of the loop's (`checks_failed`), and for a turn that raised (`error`). This overwrites
    what enforce or commit set on the step; the `record` hook may still adjust `activity.step` before it posts it.
    """

    activity: Activity
    terminal: BaseModel | None = None  # the final action that passed its checks; enforce may replace it


class TurnFailed(Exception):
    """A turn raised after it started; `result` was recorded with its activity `failed`."""

    def __init__(self, result: TurnResult) -> None:
        metadata = result.activity.metadata or {}
        super().__init__(metadata.get("error_type"))  # the type only: the cause's message may quote the unit
        self.result = result


@dataclass(frozen=True)
class AgentProfile[DepsT: EngineDeps]:
    """What an agent plugs into the engine. The hooks that may do I/O (final_action_checks, enforce, commit, record) are async."""

    name: str
    registry: ToolRegistry[DepsT]  # its tools and final actions
    prompt: Callable[[DepsT], list[UserContent]]
    # The agent's own checks on a proposed final action, an async generator (`ctx.deps` is the turn's deps): they
    # gate the final action before anything is committed, not the plan (plan problems are interpret's notes and
    # stop_turn). Any failure is retried.
    final_action_checks: Callable[[Any, ExecutionPlan, BaseModel], AsyncIterator[Check]]
    # What can't reject, after the checks; may replace `result.terminal`.
    enforce: Callable[[DepsT, ExecutionPlan, TurnResult], Awaitable[None]]
    # Makes the writes.
    commit: Callable[[DepsT, ExecutionPlan, TurnResult], Awaitable[None]]
    # Also runs for a turn that raised before commit returned, with the activity `failed`.
    record: Callable[[DepsT, TurnResult], Awaitable[None]]
    # The final action when the run can't end on its own, given why: "step_cap", "content_filter",
    # "output_token_limit", "output_retries" (no final action the model proposed could be read), a Refusal's code,
    # or the last rejected response's failed checks' codes.
    fallback_action: Callable[[str], BaseModel]
    usage_limits: UsageLimits
    # Opt-in: the model that writes the activity's `step_summaries` after commit, within these limits. Its failure
    # never fails the turn.
    summary_model: Model | None = None
    summary_timeout: float = 20.0  # seconds
    summary_failure_timeout: float = 5.0  # seconds, on a failed turn, so recording it isn't held up
    summary_max_tokens: int = 1024

    def __post_init__(self) -> None:
        if not self.registry.final_actions:
            raise ValueError(f"profile {self.name} has no final action: register one with register_terminal")
