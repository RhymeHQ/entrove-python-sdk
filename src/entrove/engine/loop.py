"""The agentic loop: a Pydantic AI agent that follows one execution plan using a profile's tools and final-action checks."""

import re
import time
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel
from pydantic_ai import (
    Agent,
    ModelAPIError,
    ModelMessage,
    ModelResponse,
    ModelRetry,
    RunContext,
    ToolOutput,
    UnexpectedModelBehavior,
    UsageLimitExceeded,
    capture_run_messages,
)
from pydantic_ai import exceptions as _pai_exceptions
from pydantic_ai.models import Model
from pydantic_ai.usage import RequestUsage

from ..types import ModelUsage
from .plan import ExecutionPlan
from .profile import AgentProfile, Check
from .registry import EngineDeps, Refusal, step_reached, trace_call

OUTPUT_RETRIES = 2  # across all final actions, not per output tool as Pydantic AI counts them


class _RetriesExhausted(Exception):
    """The final-action checks failed once more after OUTPUT_RETRIES retries."""


def final_action_name(profile: AgentProfile[Any], output: BaseModel | None) -> str | None:
    """Return the name of the final action `output` is, if any."""
    return next((n for n, cls in profile.registry.final_actions.items() if isinstance(output, cls)), None)


async def run_final_action_checks[DepsT: EngineDeps](
    profile: AgentProfile[DepsT],
    ctx: Any,
    plan: ExecutionPlan,
    output: BaseModel,
    vetoes: list[str],
) -> list[Check]:
    """Run the profile's final-action checks on a proposed final action, tracing each; return the failed checks.

    They gate the final action before anything is committed; they don't validate the plan. Each failed check's
    code, without any `:detail`, is added to `vetoes`. The traced spans keep their names for continuity: each
    check's own name, `validator` when a check raises, and `validate` for the loop's output validator.
    """
    deps = ctx.deps
    name = final_action_name(profile, output)
    reached = step_reached(deps)
    # A final action no step lists (they're always offered) is checked at the step the turn is at.
    step = (plan.step_for(name, reached) if name else None) or reached

    def trace(check: str, start: float, ok: bool) -> None:
        trace_call(deps, check, step, start, ok)

    failed: list[Check] = []
    checks = profile.final_action_checks(ctx, plan, output)
    while True:
        start = time.monotonic()
        try:
            check = await anext(checks)
        except StopAsyncIteration:
            break
        except Exception:
            trace("validator", start, False)
            raise
        trace(check.name, start, check.code is None)
        if check.code is not None:
            vetoes.append(check.code.split(":", 1)[0])
            failed.append(check)
    return failed


async def run_plan[DepsT: EngineDeps](
    plan: ExecutionPlan,
    deps: DepsT,
    vetoes: list[str],
    usage: list[ModelUsage],
    *,
    profile: AgentProfile[DepsT],
    model: Model,
) -> BaseModel:
    """Run the agent under `plan` until a proposed final action passes the final-action checks or the run can't end.

    Return the final action. Vetoes go in `vetoes`, and the usage, one entry per model that served a request, in
    `usage`, also when the run raises.
    """
    assert plan.workflow is not None
    final_actions = profile.registry.final_actions
    agent = Agent(
        name=profile.name,
        deps_type=type(deps),
        output_type=[ToolOutput(final_actions[n], name=n) for n in plan.terminal],
        instructions=plan.workflow.prompt,
        toolsets=[profile.registry.toolset()],
        retries={"output": OUTPUT_RETRIES},
        # Once a final action passes, nothing else the model asked for in that response runs.
        end_strategy="early",
        defer_model_check=True,
    )
    # The failed checks of each rejected response, by its run step: two final actions in one response are one try.
    rejected: dict[int, list[Check]] = {}
    veto: list[ModelRetry] = []  # the final-action checks' latest ModelRetry

    @agent.output_validator
    async def validate(ctx: RunContext[DepsT], output: BaseModel) -> BaseModel:
        codes: list[str] = []
        failed = await run_final_action_checks(profile, ctx, plan, output, codes)
        if failed:
            checks = rejected.setdefault(ctx.run_step, [])
            seen = {c.code.split(":", 1)[0] for c in checks if c.code}
            vetoes.extend(c for c in dict.fromkeys(codes) if c not in seen)  # each response's vetoes once
            checks.extend(failed)
            if len(rejected) > OUTPUT_RETRIES:
                raise _RetriesExhausted
            veto[:] = [ModelRetry("\n".join(c.reason or c.code or "" for c in failed))]
            raise veto[0]
        return output

    def last_codes() -> str:
        return ",".join(dict.fromkeys(c.code or "" for c in list(rejected.values())[-1]))

    with capture_run_messages() as messages:
        try:
            run = await agent.run(profile.prompt(deps), deps=deps, model=model, usage_limits=profile.usage_limits)
            terminal = run.output
        except UsageLimitExceeded:
            terminal = profile.fallback_action("step_cap")
        except _RetriesExhausted:
            terminal = profile.fallback_action(last_codes())
        except UnexpectedModelBehavior as e:
            # Pydantic AI raises this when the model can't end the run: a provider's own failure still fails the turn.
            if isinstance(e, ModelAPIError):
                raise
            terminal = profile.fallback_action(_stop_code(e, veto[0] if veto else None, last_codes))
        finally:
            usage[:] = model_usage(messages)
    return terminal


# Stop causes by Pydantic AI's exception class name. Looked up by name, since older releases within the
# supported range (pydantic-ai-slim>=2.32.2) don't define every class, e.g. OutputTokenLimitExceeded.
_STOP_CAUSES = tuple(
    (cls, code)
    for name, code in (("ContentFilterError", "content_filter"), ("OutputTokenLimitExceeded", "output_token_limit"))
    if isinstance(cls := getattr(_pai_exceptions, name, None), type)
)


def _stop_code(error: UnexpectedModelBehavior, veto: ModelRetry | None, last_codes: Callable[[], str]) -> str:
    """The fallback's code for a run the model couldn't end: the real cause, not an older veto."""
    cause = error.__cause__
    if isinstance(cause, Refusal):
        return cause.code
    for cls, code in _STOP_CAUSES:
        if isinstance(error, cls):
            return code
    if veto is not None and cause is veto:  # the run stopped right after a final-action check's veto
        return last_codes()
    return "output_retries"  # plain text, or arguments no final action accepts, until the retries ran out


def model_usage(messages: list[ModelMessage]) -> list[ModelUsage]:
    """The usage of the responses in `messages`, one entry per model."""
    by_model: dict[str, RequestUsage] = {}
    for m in messages:
        if isinstance(m, ModelResponse):
            by_model.setdefault(m.model_name or "unknown", RequestUsage()).incr(m.usage)
    return [
        ModelUsage(
            # The SDK only accepts names matching its pattern; any model name must not fail a finished turn.
            model=re.sub(r"[^A-Za-z0-9._:/@-]", "_", model_name).lstrip("._:/@-")[:100] or "unknown",
            input_tokens=u.input_tokens,
            output_tokens=u.output_tokens,
            cached_input_tokens=u.cache_read_tokens,
        )
        for model_name, u in by_model.items()
    ]
