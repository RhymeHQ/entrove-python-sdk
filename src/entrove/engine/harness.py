"""One turn: interpret the workflow → agentic loop with the final-action checks (unless the plan stops first) → enforce → commit → record.

Nothing runs before the loop: every tool is the loop's to call. An exception anywhere in a turn,
interpretation included, is recorded as a failed turn and raised as TurnFailed.

A turn stopped from outside (its task cancelled, as a claim's heartbeat does when the run is cancelled from the
platform) is recorded with `metadata.cancelled` and the step reached, and the cancel goes on. Commit is protected: a
heartbeat's cancel waits for it to return, so the turn's writes are never cut in half.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence

from pydantic_ai.models import Model

from .._claim import claim_stopped, protected
from .._exceptions import ClaimCancelled, ClaimLost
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
from .summary import summarize, summary_input, visited_steps

logger = logging.getLogger(__name__)

MAX_TOOL_CALLS = 500  # the most an activity's `tools` takes


async def run_turn[DepsT: EngineDeps](
    workflow: WorkflowPrompt, deps: DepsT, *, external_id: str, profile: AgentProfile[DepsT], model: Model
) -> TurnResult:
    """Run one unit of work through the workflow the caller fetched, with the profile's tools, final-action checks and hooks.

    `external_id` is the activity's; an invalid one raises `ValueError` before the turn starts. The activity's
    `occurred_at` is the turn's start: `deps.now` if the deps have it, else the first `traced_step` or this call,
    whichever came first. Every call's `offset_ms`, the `model_calls` and `duration_ms` count from it.
    """
    result = _start(external_id, workflow, deps)
    try:
        plan = interpret(workflow, profile.registry)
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


def _start(external_id: str, workflow: WorkflowPrompt | None, deps: EngineDeps) -> TurnResult:
    activity = Activity(external_id=external_id, status=ActivityStatus.PENDING)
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
    A cancel is recorded as `_stopped` and goes on; so do a stop the sync heartbeat flagged, checked before commit, and
    a `ClaimCancelled` raised before commit returned. A cancel that lands inside `record` waits for it to return and
    doesn't record again: that record is the run's one post, and it may be the turn's `done`.
    """
    activity, vetoes, usage = result.activity, list[str](), list[ModelUsage]()
    committed, stop, recorded = False, None, False

    async def record() -> None:
        nonlocal recorded
        recorded = True
        task = asyncio.ensure_future(profile.record(deps, result))
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            await asyncio.wait([task])  # let the record land, then the cancel goes on
            if not task.cancelled() and (err := task.exception()) and not isinstance(err, ClaimLost):
                logger.warning("turn record failed: %s", type(err).__name__)
            raise

    try:
        try:
            deps.plan = plan
            if plan.stop_reason is None:
                assert model is not None
                result.terminal = await run_plan(plan, deps, vetoes, usage, profile=profile, model=model)
                if usage:
                    activity.usage = usage
                # Where the loop was when it ended: a fallback's mapped step may be one it never reached.
                name = final_action_name(profile, result.terminal)
                if step := step_reached(deps) or plan.step_for(name or "", None):
                    activity.step = StepRef(key=step)
            else:
                result.terminal = profile.fallback_action(plan.stop_reason)
                # No model to revise it: checked once.
                if failed := await run_final_action_checks(
                    profile, HarnessContext(deps), plan, result.terminal, vetoes
                ):
                    result.terminal = profile.fallback_action(",".join(c.code or "" for c in failed))
            _note(activity, "vetoes", vetoes)
            await profile.enforce(deps, plan, result)
            # A final action the registry doesn't name (only enforce or fallback_action can return one) is no action.
            if name := final_action_name(profile, result.terminal):
                activity.action = name
            activity.status = profile.registry.statuses[name] if name else ActivityStatus.NO_ACTION
            # The sync heartbeat can't interrupt the turn, only flag a stop: no writes after one.
            if (stop := claim_stopped()) is None:
                # Protected from the heartbeat's cancel, which waits for the writes to return. Traced as `commit`,
                # with no step: the writes, and any traced calls inside them as its children. The last statement
                # that can fail the turn.
                async with protected():
                    async with _Traced(deps, "commit", None):
                        await profile.commit(deps, plan, result)
                    committed = True
        except ClaimCancelled as e:  # the agent's own `renew()` found the stop before the heartbeat did
            stop = e
        except Exception as e:
            raise await _failed(e, deps, result, profile, usage, record) from e
        if stop is not None:
            await _stopped(deps, result, record, usage, committed=False)
            raise stop
        duration_ms = turn_trace(deps).elapsed_ms()  # the turn, up to the summary: that is timed on its own
        await _summarize(deps, activity, profile, profile.summary_timeout)  # never raises
        _finish(result, deps, duration_ms)
        try:
            await record()
        except Exception as e:
            logger.warning("turn record failed: %s", type(e).__name__)
            raise
        return result
    except asyncio.CancelledError:
        if not recorded:
            await _stopped(deps, result, record, usage, committed=committed)
        raise


async def _stopped(
    deps: EngineDeps,
    result: TurnResult,
    record: Callable[[], Awaitable[None]],
    usage: list[ModelUsage],
    *,
    committed: bool,
) -> None:
    """Record a turn stopped before it ended, with `metadata.cancelled` and, before commit returned, the step reached.

    Its status is `failed` unless commit had returned and made its writes. No step summary, so the stop isn't held up.
    The record's `ClaimCancelled` (or `ClaimLost`) is expected: that post is how the platform learns the run saw the
    stop. Any other failure to record is logged.
    """
    activity = result.activity
    if not committed:
        activity.status = ActivityStatus.FAILED
        if usage:
            activity.usage = usage
        if step := step_reached(deps):
            activity.step = StepRef(key=step)
    activity.metadata = {**(activity.metadata or {}), "cancelled": True}
    if activity.duration_ms is None:  # stopped before `_finish` timed it
        _finish(result, deps, turn_trace(deps).elapsed_ms())
    try:
        await record()
    except ClaimLost:
        pass
    except Exception as e:
        logger.warning("stopped-turn record failed: %s", type(e).__name__)


async def _failed[DepsT: EngineDeps](
    error: Exception,
    deps: DepsT,
    result: TurnResult,
    profile: AgentProfile[DepsT],
    usage: list[ModelUsage] | None = None,
    record: Callable[[], Awaitable[None]] | None = None,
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
    _note(activity, "error_type", type(error).__name__)
    _note(activity, "error_frames", error_frames(error))
    duration_ms = turn_trace(deps).elapsed_ms()
    await _summarize(deps, activity, profile, profile.summary_failure_timeout)
    _finish(result, deps, duration_ms)
    try:
        await (record() if record is not None else profile.record(deps, result))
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
