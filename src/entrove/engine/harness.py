"""One turn: interpret the workflow → agentic loop with the validator (unless the plan stops first) → enforce → commit → record.

Nothing runs before the loop: every tool is the loop's to call. An exception anywhere in a turn,
interpretation included, is recorded as a failed turn and raised as TurnFailed.
"""

import logging
import time
from collections.abc import Sequence

from pydantic_ai.models import Model

from ..types import Activity, ActivityStatus, MetadataScalar, ModelUsage, StepRef, ToolCall, WorkflowPrompt
from .loop import final_action_name, run_plan, run_validator
from .plan import ExecutionPlan, interpret
from .profile import AgentProfile, TurnFailed, TurnResult, error_frames
from .registry import EngineDeps, HarnessContext, call_step

logger = logging.getLogger(__name__)

MAX_TOOL_CALLS = 500  # the most an activity's `tools` takes


async def run_turn[DepsT: EngineDeps](
    workflow: WorkflowPrompt, deps: DepsT, *, external_id: str, profile: AgentProfile[DepsT], model: Model
) -> TurnResult:
    """Run one unit of work through the workflow the caller fetched, with the profile's tools, validator and hooks.

    `external_id` is the activity's; an invalid one raises `ValueError` before the turn starts.
    """
    result, started = _start(external_id, workflow), time.monotonic()
    try:
        plan = interpret(workflow, profile.registry)
        _note(result.activity, "workflow_notes", plan.notes)
    except Exception as e:
        raise await _failed(e, deps, result, started, profile) from e
    return await _run(plan, deps, result, started, profile=profile, model=model)


async def stop_turn[DepsT: EngineDeps](
    reason: str, deps: DepsT, *, external_id: str, profile: AgentProfile[DepsT]
) -> TurnResult:
    """End a unit of work that has no workflow to run (none chosen, or none servable) as `fallback_action(reason)`."""
    result, started = _start(external_id, None), time.monotonic()
    plan = ExecutionPlan(None, stop_reason=reason)
    return await _run(plan, deps, result, started, profile=profile, model=None)


def _start(external_id: str, workflow: WorkflowPrompt | None) -> TurnResult:
    activity = Activity(external_id=external_id, status=ActivityStatus.PENDING)
    if workflow is not None:
        activity.workflow = workflow.workflow_ref()
    return TurnResult(activity)


async def _run[DepsT: EngineDeps](
    plan: ExecutionPlan,
    deps: DepsT,
    result: TurnResult,
    started: float,
    *,
    profile: AgentProfile[DepsT],
    model: Model | None,
) -> TurnResult:
    """Run the loop and validator (or the plan's stop, validated once), enforce, commit and record.

    Once commit has returned the turn's writes are made, so a failure to record it is raised as it is, never as a
    failed turn.
    """
    activity, vetoes, usage = result.activity, list[str](), list[ModelUsage]()
    try:
        deps.plan = plan
        if plan.stop_reason is None:
            assert model is not None
            result.terminal = await run_plan(plan, deps, vetoes, usage, profile=profile, model=model)
            if usage:
                activity.usage = usage
            # Where the loop was when it ended: a fallback's mapped step may be one it never reached.
            name = final_action_name(profile, result.terminal)
            if step := _step_reached(deps) or _known_step(deps, plan.step_for_tool.get(name or "")):
                activity.step = StepRef(key=step)
        else:
            result.terminal = profile.fallback_action(plan.stop_reason)
            # No model to revise it: validated once.
            if failed := await run_validator(profile, HarnessContext(deps), plan, result.terminal, vetoes):
                result.terminal = profile.fallback_action(",".join(c.code or "" for c in failed))
        _note(activity, "vetoes", vetoes)
        await profile.enforce(deps, plan, result)
        # A final action the registry doesn't name (only enforce or fallback_action can return one) is no action.
        if name := final_action_name(profile, result.terminal):
            activity.action = name
        activity.status = profile.registry.statuses[name] if name else ActivityStatus.NO_ACTION
        await profile.commit(deps, plan, result)
        _finish(activity, deps, started)
    except Exception as e:
        raise await _failed(e, deps, result, started, profile, usage) from e
    try:
        await profile.record(deps, result)
    except Exception as e:
        logger.warning("turn record failed: %s", type(e).__name__)
        raise
    return result


async def _failed[DepsT: EngineDeps](
    error: Exception,
    deps: DepsT,
    result: TurnResult,
    started: float,
    profile: AgentProfile[DepsT],
    usage: list[ModelUsage] | None = None,
) -> TurnFailed:
    """Record the turn as failed (type, frames, the step reached, the usage so far; never the message).

    Return its TurnFailed.
    """
    activity = result.activity
    activity.status = ActivityStatus.FAILED
    if usage:
        activity.usage = usage
    if step := _step_reached(deps):
        activity.step = StepRef(key=step)
    _note(activity, "error_type", type(error).__name__)
    _note(activity, "error_frames", error_frames(error))
    _finish(activity, deps, started)
    try:
        await profile.record(deps, result)
    # The turn's own failure is the one raised; a failure to record it is only logged.
    except Exception as again:
        logger.warning("failed-turn record failed: %s", type(again).__name__)
    return TurnFailed(result)


def _note(activity: Activity, key: str, value: str | Sequence[str]) -> None:
    """Add `key` to the activity's metadata, unless `value` is empty."""
    if value:
        note = value if isinstance(value, str) else list[MetadataScalar](value)
        activity.metadata = {**(activity.metadata or {}), key: note}


def _finish(activity: Activity, deps: EngineDeps, started: float) -> None:
    """Set the activity's tool calls from the trace, and the turn's duration."""
    activity.tools = [ToolCall.model_validate(c.model_dump(exclude_unset=True)) for c in deps.trace[:MAX_TOOL_CALLS]]
    activity.duration_ms = int((time.monotonic() - started) * 1000)


def _step_reached(deps: EngineDeps) -> str | None:
    """Return the step of the newest traced call (a tool, or a check on the final action) in the workflow."""
    return _known_step(deps, next((s for c in reversed(deps.trace) if (s := call_step(c))), None))


def _known_step(deps: EngineDeps, step: str | None) -> str | None:
    """Return `step` if it is one of the workflow's step keys, else None."""
    workflow = deps.plan.workflow if deps.plan else None
    return step if workflow and step and workflow.graph.step(step) else None
