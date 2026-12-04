"""One turn: interpret the workflow → agentic loop with the final-action checks (unless the plan stops first) → enforce → commit → record.

Nothing runs before the loop: every tool is the loop's to call. An exception anywhere in a turn,
interpretation included, is recorded as a failed turn and raised as TurnFailed.
"""

import asyncio
import dataclasses
import logging
from collections.abc import Sequence

from pydantic_ai.models import Model

from ..types import Activity, ActivityStatus, MetadataScalar, ModelCall, ModelUsage, StepRef, ToolCall, WorkflowPrompt
from .loop import final_action_name, model_usage, run_final_action_checks, run_plan
from .plan import ExecutionPlan, interpret
from .profile import AgentProfile, TurnFailed, TurnResult, error_frames
from .registry import (
    EngineDeps,
    HarnessContext,
    _Traced,
    end_turn,
    step_reached,
    turn_model_calls,
    turn_trace,
    without_orphans,
)
from .resume import Resume, start_point
from .summary import summarize, summary_input, visited_steps

logger = logging.getLogger(__name__)

MAX_TOOL_CALLS = 500  # the most an activity's `tools` takes


async def run_turn[DepsT: EngineDeps](
    workflow: WorkflowPrompt,
    deps: DepsT,
    *,
    external_id: str,
    profile: AgentProfile[DepsT],
    model: Model,
    resume: Resume | None = None,
) -> TurnResult:
    """Run one unit of work through the workflow the caller fetched, with the profile's tools, final-action checks and hooks.

    `external_id` is the activity's. Without `resume`, or with a fresh one, it is also the `run_id`: the turn starts a
    new run from the entry step, told about `resume.earlier` if set. A resume that continues a run (`decide_resume`)
    starts after the earlier turn's end step or re-enters it, takes its `run_id` and sets `resumed_from`; `workflow`
    must then be the version the run is pinned to. An invalid id or such a mismatch raises `ValueError` before the
    turn starts. The activity's
    `occurred_at` is the turn's start: `deps.now` if the deps have it, else the first `traced_step` or this call,
    whichever came first. Every call's `offset_ms`, the `model_calls` and `duration_ms` count from it.
    """
    start = start_point(resume, workflow, profile.registry.model_tools)
    result = _start(external_id, workflow, deps, resume)
    try:
        plan = dataclasses.replace(interpret(workflow, profile.registry), **dataclasses.asdict(start))
        _note(result.activity, "workflow_notes", plan.notes)
    except Exception as e:
        raise await _failed(e, deps, result, profile) from e
    return await _run(plan, deps, result, profile=profile, model=model)


async def stop_turn[DepsT: EngineDeps](
    reason: str, deps: DepsT, *, external_id: str, profile: AgentProfile[DepsT]
) -> TurnResult:
    """End a unit of work that has no workflow to run (none chosen, or none servable) as `fallback_action(reason)`."""
    plan = ExecutionPlan(None, stop_reason=reason)
    return await _run(plan, deps, _start(external_id, None, deps), profile=profile, model=None)


def _start(
    external_id: str, workflow: WorkflowPrompt | None, deps: EngineDeps, resume: Resume | None = None
) -> TurnResult:
    activity = Activity(external_id=external_id, status=ActivityStatus.PENDING, run_id=external_id)
    if resume is not None and resume.resumes:
        activity.run_id, activity.resumed_from = resume.run_id, resume.resumed_from
    turn_trace(deps)  # the turn's clock starts here unless the deps' `now` or a traced_step started it
    if workflow is not None:
        activity.workflow = workflow.workflow_ref()
    return TurnResult(activity)


async def _run[DepsT: EngineDeps](
    plan: ExecutionPlan,
    deps: DepsT,
    result: TurnResult,
    *,
    profile: AgentProfile[DepsT],
    model: Model | None,
) -> TurnResult:
    """Run the loop and final-action checks (or the plan's stop, checked once), enforce, commit and record.

    Once commit has returned the turn's writes are made: nothing after it makes the turn failed. A failure to
    build the timing is logged and the turn recorded without it; a failure to record it is raised as it is.

    A turn of the loop with a step records whether it finished it: once commit returns, `completed` with the stop
    reason of the final action the loop chose, or not `completed` with why the run couldn't end (a fallback), or
    `checks_failed` when enforce replaced the loop's choice. It overwrites what enforce or commit set there.
    """
    activity, vetoes, usage = result.activity, list[str](), list[ModelUsage]()
    stopped: str | None = None  # why the loop couldn't end, when its final action is the fallback
    chosen: str | None = None  # the final action the loop chose, which passed its checks
    try:
        deps.plan = plan
        if plan.stop_reason is None:
            assert model is not None
            result.terminal, stopped = await run_plan(plan, deps, vetoes, usage, profile=profile, model=model)
            if usage:
                activity.usage = usage
            # Where the loop was when it ended. A fallback's mapped step may be one it never reached, so a turn that
            # stopped before any stepped call is at its start (the entry step, or where it resumed).
            name = final_action_name(profile, result.terminal)
            chosen = None if stopped else name
            if step := step_reached(deps) or (plan.entry if stopped else plan.step_for(name or "", None)):
                activity.step = StepRef(key=step)
        else:
            result.terminal = profile.fallback_action(plan.stop_reason)
            # No model to revise it: checked once.
            if failed := await run_final_action_checks(profile, HarnessContext(deps), plan, result.terminal, vetoes):
                result.terminal = profile.fallback_action(",".join(c.code or "" for c in failed))
        _note(activity, "vetoes", vetoes)
        await profile.enforce(deps, plan, result)
        # A final action the registry doesn't name (only enforce or fallback_action can return one) is no action.
        if name := final_action_name(profile, result.terminal):
            activity.action = name
        activity.status = profile.registry.statuses[name] if name else ActivityStatus.NO_ACTION
        # The step's (completed, stop_reason), or None to set neither (stop_turn). Worked out before commit, so that
        # setting it after can't fail the turn. By name, not identity: enforce may rebuild the same action.
        end: tuple[bool, str | None] | None = None
        if activity.step is None and plan.carried is not None:
            # Still after the earlier turn's completed step, so the next turn chooses again, but with why THIS turn
            # stopped (the fallback's reason, checks_failed for enforce's swap, or the chosen action's own, none when
            # it registers none), so Entrove's resumable list applies to this turn, never to the earlier one's reason.
            if stopped or (chosen and name != chosen):
                own = stopped or "checks_failed"
            else:
                own = profile.registry.stop_reasons.get(chosen or "")
            reason = {"stop_reason": own} if own else {}
            activity.step = StepRef(key=plan.carried.key, completed=True, **reason)
        elif stopped:
            end = (False, stopped)
        elif chosen:
            end = (True, profile.registry.stop_reasons.get(chosen)) if name == chosen else (False, "checks_failed")
        # Traced as `commit`, with no step: the writes, and any traced calls inside them as its children. The last
        # statement that can fail the turn.
        async with _Traced(deps, "commit", None):
            await profile.commit(deps, plan, result)
    except Exception as e:
        raise await _failed(e, deps, result, profile, usage) from e
    if end is not None:
        _end_step(activity, *end)
    duration_ms = turn_trace(deps).elapsed_ms()  # the turn, up to the summary: that is timed on its own
    await _summarize(deps, activity, profile, profile.summary_timeout)  # never raises
    _finish(result, deps, duration_ms)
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
    if step := step_reached(deps):
        activity.step = StepRef(key=step)
        _end_step(activity, False, "error")
    elif deps.plan is not None and deps.plan.carried is not None:
        activity.step = deps.plan.carried.model_copy()  # failed before settling a path: the run is where it was
    _note(activity, "error_type", type(error).__name__)
    _note(activity, "error_frames", error_frames(error))
    duration_ms = turn_trace(deps).elapsed_ms()
    await _summarize(deps, activity, profile, profile.summary_failure_timeout)
    _finish(result, deps, duration_ms)
    try:
        await profile.record(deps, result)
    # The turn's own failure is the one raised; a failure to record it is only logged.
    except Exception as again:
        logger.warning("failed-turn record failed: %s", type(again).__name__)
    return TurnFailed(result)


async def _summarize[DepsT: EngineDeps](
    deps: DepsT, activity: Activity, profile: AgentProfile[DepsT], timeout: float
) -> None:
    """Set the activity's `step_summaries` from the profile's `summary_model`, if any; never raises.

    Once per turn, when it visited a workflow step. Traced as `summarize_steps` with no step, its requests nested
    under it; a failure or timeout leaves that call failed and the activity without summaries.
    """
    steps = visited_steps(deps.plan, deps.trace)
    model = profile.summary_model
    if model is None or not steps or any(c.name == "summarize_steps" for c in deps.trace):
        return
    async with _Traced(deps, "summarize_steps", None) as call:
        try:
            assert deps.plan is not None
            prompt = summary_input(deps.plan, deps.trace, turn_trace(deps).messages, steps)
            summaries, responses = await asyncio.wait_for(
                summarize(model, prompt, steps, max_tokens=profile.summary_max_tokens), timeout
            )
        except Exception as e:
            call.ok = False
            logger.warning("step summary failed: %s", type(e).__name__)
            return
    if summaries:
        activity.step_summaries = summaries
    if responses:
        activity.usage = model_usage(list(responses), activity.usage)


def _end_step(activity: Activity, completed: bool, stop_reason: str | None) -> None:
    """Set whether the activity's step, if it has one, was completed, and why the turn stopped there."""
    if (step := activity.step) is not None:
        step.completed = completed
        if stop_reason is not None:
            step.stop_reason = stop_reason


def _note(activity: Activity, key: str, value: str | Sequence[str]) -> None:
    """Add `key` to the activity's metadata, unless `value` is empty."""
    if value:
        note = value if isinstance(value, str) else list[MetadataScalar](value)
        activity.metadata = {**(activity.metadata or {}), key: note}


def _finish(result: TurnResult, deps: EngineDeps, duration_ms: int) -> None:
    """Set the activity's start, tool calls (in start order), model requests and `duration_ms`; never raises.

    As the server checks them: ids unique across both lists (a repeat loses its id) and every parent among them. A
    failure is logged by type and the activity kept without them: it must not fail a turn, nor hide its error.
    """
    activity, clock = result.activity, turn_trace(deps)
    try:
        calls = [ToolCall.model_validate(c.model_dump(exclude_unset=True)) for c in deps.trace[:MAX_TOOL_CALLS]]
        seen = set[str | None]()

        def unique[CallT: (ToolCall, ModelCall)](c: CallT) -> CallT:
            if c.id is not None and c.id in seen:
                return type(c)(**c.model_dump(exclude={"id"}, exclude_unset=True))
            seen.add(c.id)
            return c

        calls, model_calls = [unique(c) for c in calls], [unique(m) for m in turn_model_calls(deps)]
        ids = {c.id for c in [*calls, *model_calls]}
        calls, model_calls = without_orphans(calls, ids), without_orphans(model_calls, ids)
        activity.occurred_at, activity.duration_ms = clock.started_at, duration_ms
        activity.tools = calls
        if model_calls:
            activity.model_calls = model_calls
    except Exception as e:
        logger.warning("turn timing failed: %s", type(e).__name__)
    finally:
        end_turn(deps)
