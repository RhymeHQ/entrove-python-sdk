"""One turn: interpret the workflow → agentic loop with the validator (unless the plan stops first) → enforce → commit → record.

Nothing runs before the loop: every tool is the loop's to call. An exception anywhere in a turn,
interpretation included, is recorded as a failed turn and raised as TurnFailed.
"""

import logging

from pydantic_ai.models import Model

from ..types import WorkflowPrompt
from .loop import final_action_name, run_plan, run_validator
from .plan import ExecutionPlan, interpret
from .profile import AgentProfile, TurnError, TurnFailed, TurnResult, error_frames
from .registry import EngineDeps, HarnessContext

logger = logging.getLogger(__name__)


async def run_turn[DepsT: EngineDeps](
    workflow: WorkflowPrompt, deps: DepsT, *, profile: AgentProfile[DepsT], model: Model
) -> TurnResult:
    """Run one unit of work through the workflow the caller fetched, with the profile's tools, validator and hooks."""
    result = TurnResult(workflow)
    try:
        plan = interpret(workflow, profile.registry)
        result.workflow_notes = list(plan.notes)
    except Exception as e:
        raise await _failed(e, deps, result, profile) from e
    return await _run(plan, deps, result, profile=profile, model=model)


async def stop_turn[DepsT: EngineDeps](reason: str, deps: DepsT, *, profile: AgentProfile[DepsT]) -> TurnResult:
    """End a unit of work that has no workflow to run (none chosen, or none servable) as `fallback_action(reason)`."""
    return await _run(ExecutionPlan(None, stop_reason=reason), deps, TurnResult(None), profile=profile, model=None)


async def _run[DepsT: EngineDeps](
    plan: ExecutionPlan,
    deps: DepsT,
    result: TurnResult,
    *,
    profile: AgentProfile[DepsT],
    model: Model | None,
) -> TurnResult:
    """Run the loop and validator (or the plan's stop, validated once), enforce, commit and record."""
    try:
        deps.plan = plan
        if plan.stop_reason is None:
            assert model is not None
            loop = await run_plan(plan, deps, profile=profile, model=model)
            result.terminal, result.usage, result.vetoes = loop.terminal, loop.usage, loop.vetoes
            # Where the loop was when it ended: a fallback's mapped step may be one it never reached.
            name = final_action_name(profile, loop.terminal)
            result.step = _step_reached(deps) or _known_step(deps, plan.step_for_tool.get(name or ""))
        else:
            result.terminal = profile.fallback_action(plan.stop_reason)
            # No model to revise it: validated once.
            if failed := await run_validator(profile, HarnessContext(deps), plan, result.terminal, result.vetoes):
                result.terminal = profile.fallback_action(",".join(c.code or "" for c in failed))
        await profile.enforce(deps, plan, result)
        result.final_action = final_action_name(profile, result.terminal)
        await profile.commit(deps, plan, result)
        result.trace = list(deps.trace)
        await profile.record(deps, result)
    except Exception as e:
        raise await _failed(e, deps, result, profile) from e
    return result


async def _failed[DepsT: EngineDeps](
    error: Exception, deps: DepsT, result: TurnResult, profile: AgentProfile[DepsT]
) -> TurnFailed:
    """Record the turn as failed (type, frames, the step reached) and return its TurnFailed."""
    result.step = _step_reached(deps)
    result.error = TurnError(type(error).__name__, error_frames(error), result.step)
    result.trace = list(deps.trace)
    try:
        await profile.record(deps, result)
    # The turn's own failure is the one raised; a failure to record it is only logged.
    except Exception as again:
        logger.warning("failed-turn record failed: %s", type(again).__name__)
    return TurnFailed(result)


def _step_reached(deps: EngineDeps) -> str | None:
    """Return the step of the newest traced call (a tool, or a check on the final action) in the workflow."""
    return _known_step(deps, next((r.step for r in reversed(deps.trace) if r.step), None))


def _known_step(deps: EngineDeps, step: str | None) -> str | None:
    """Return `step` if it is one of the workflow's step keys, else None."""
    workflow = deps.plan.workflow if deps.plan else None
    return step if workflow and step and workflow.graph.step(step) else None
