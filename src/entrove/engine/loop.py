"""The agentic loop: a Pydantic AI agent that follows one execution plan using a profile's tools and validator."""

import re
import time
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel
from pydantic_ai import (
    Agent,
    ModelResponse,
    ModelRetry,
    RunContext,
    ToolOutput,
    UnexpectedModelBehavior,
    UsageLimitExceeded,
    capture_run_messages,
)
from pydantic_ai.models import Model
from pydantic_ai.usage import RequestUsage

from ..types import ModelUsage
from .plan import ExecutionPlan
from .profile import AgentProfile, Check
from .registry import EngineDeps, Refusal, ToolCallRecord

OUTPUT_RETRIES = 2  # across all final actions, not per output tool as Pydantic AI counts them


class _RetriesExhausted(Exception):
    """The validator failed once more after OUTPUT_RETRIES retries."""


@dataclass
class LoopResult:
    """The final action the loop ended on, the model usage by model, and the codes of the failed checks."""

    terminal: BaseModel
    usage: list[ModelUsage]  # one entry per model that served a request
    vetoes: list[str] = field(default_factory=list)


def final_action_name(profile: AgentProfile[Any], output: BaseModel | None) -> str | None:
    """Return the name of the final action `output` is, if any."""
    return next((n for n, cls in profile.registry.final_actions.items() if isinstance(output, cls)), None)


async def run_validator[DepsT: EngineDeps](
    profile: AgentProfile[DepsT],
    ctx: Any,
    plan: ExecutionPlan,
    output: BaseModel,
    vetoes: list[str],
) -> list[Check]:
    """Run the profile's validator on a proposed final action, tracing each check; return the failed checks."""
    deps = ctx.deps
    name = final_action_name(profile, output)
    step = plan.step_for_tool.get(name) if name else None

    def trace(check: str, start: float, ok: bool) -> None:
        duration_ms = int((time.monotonic() - start) * 1000)
        deps.trace.append(ToolCallRecord(check, "validator", "harness", step, ok, duration_ms))

    failed: list[Check] = []
    checks = profile.validator(ctx, plan, output)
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
            vetoes.append(check.code)
            failed.append(check)
    return failed


async def run_plan[DepsT: EngineDeps](
    plan: ExecutionPlan, deps: DepsT, *, profile: AgentProfile[DepsT], model: Model
) -> LoopResult:
    """Run the agent under `plan` until a proposed final action passes the validator or the run can't end."""
    assert plan.workflow is not None
    final_actions = profile.registry.final_actions
    agent = Agent(
        name=profile.name,
        deps_type=type(deps),
        output_type=[ToolOutput(final_actions[n], name=n) for n in plan.terminal],
        instructions=plan.workflow.prompt,
        toolsets=[profile.registry.toolset()],
        retries={"output": OUTPUT_RETRIES},
        defer_model_check=True,
    )
    vetoes: list[str] = []
    attempts: list[list[Check]] = []  # the failed checks of each rejected final action

    @agent.output_validator
    async def validate(ctx: RunContext[DepsT], output: BaseModel) -> BaseModel:
        failed = await run_validator(profile, ctx, plan, output, vetoes)
        if failed:
            attempts.append(failed)
            if len(attempts) > OUTPUT_RETRIES:
                raise _RetriesExhausted
            raise ModelRetry("\n".join(c.reason or c.code or "" for c in failed))
        return output

    with capture_run_messages() as messages:
        try:
            run = await agent.run(profile.prompt(deps), deps=deps, model=model, usage_limits=profile.usage_limits)
            terminal = run.output
        except UsageLimitExceeded:
            terminal = profile.fallback_action("step_cap")
        except UnexpectedModelBehavior as e:
            # Pydantic AI raises this from the last retry when a tool's retries run out.
            if isinstance(e.__cause__, Refusal):
                terminal = profile.fallback_action(e.__cause__.code)
            elif attempts:
                # An output tool's own retries running out counts only after a validator failure.
                terminal = profile.fallback_action(",".join(c.code or "" for c in attempts[-1]))
            else:
                raise
        except _RetriesExhausted:
            terminal = profile.fallback_action(",".join(c.code or "" for c in attempts[-1]))
    by_model: dict[str, RequestUsage] = {}
    for m in messages:
        if isinstance(m, ModelResponse):
            by_model.setdefault(m.model_name or "unknown", RequestUsage()).incr(m.usage)
    usage = [
        ModelUsage(
            # The SDK only accepts names matching its pattern; any model name must not fail a finished turn.
            model=re.sub(r"[^A-Za-z0-9._:/@-]", "_", model_name).lstrip("._:/@-")[:100] or "unknown",
            input_tokens=u.input_tokens,
            output_tokens=u.output_tokens,
            cached_input_tokens=u.cache_read_tokens,
        )
        for model_name, u in by_model.items()
    ]
    return LoopResult(terminal, usage, vetoes)
