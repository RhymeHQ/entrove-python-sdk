"""The agentic loop: a Pydantic AI agent that follows one execution plan using a profile's tools and final-action checks."""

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
from ._traced_model import model_name as _model_name
from .plan import ExecutionPlan
from .profile import AgentProfile, Check
from .registry import EngineDeps, Refusal, _Traced, step_reached, turn_trace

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
    name = final_action_name(profile, output)
    reached = step_reached(ctx.deps)
    # A final action no step lists (they're always offered) is checked at the step the turn is at. The `validate`
    # pass and its checks all take this step.
    step = (plan.step_for(name, reached) if name else None) or reached
    failed: list[Check] = []
    checks = profile.final_action_checks(ctx, plan, output)
    # One `validate` call per pass, failed if any check failed, with each check nested under it.
    with _Traced(ctx.deps, "validate", step) as validate:
        while True:
            # Named for the check once it yields; an exception is traced as a failed `validator`.
            with _Traced(ctx.deps, "validator", step) as call:
                try:
                    check = await anext(checks)
                except StopAsyncIteration:
                    call.discard = True
                    break
                call.name, call.ok = check.name, check.code is None
            if check.code is not None:
                vetoes.append(check.code.split(":", 1)[0])
                failed.append(check)
        validate.ok = not failed
        if failed:
            turn_trace(ctx.deps).vetoed.add(validate.id)
    return failed


async def run_plan[DepsT: EngineDeps](
    plan: ExecutionPlan,
    deps: DepsT,
    vetoes: list[str],
    usage: list[ModelUsage],
    *,
    profile: AgentProfile[DepsT],
    model: Model,
) -> tuple[BaseModel, str | None]:
    """Run the agent under `plan` until a proposed final action passes the final-action checks or the run can't end.

    Return the final action, and None if it passed the checks, else why the run couldn't end (the step's stop reason:
    `step_cap`, `content_filter`, `output_token_limit`, `output_retries`, `refused` or `checks_failed`), its action
    the profile's fallback. Vetoes go in `vetoes`, and the usage, one entry per model that served a request, in
    `usage`, also when the run raises.
    """
    assert plan.workflow is not None
    final_actions = profile.registry.final_actions
    agent = Agent(
        name=profile.name,
        deps_type=type(deps),
        output_type=[ToolOutput(final_actions[n], name=n) for n in plan.terminal],
        instructions="\n\n".join(p for p in (plan.workflow.prompt, plan.context) if p),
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

    clock = turn_trace(deps)
    with capture_run_messages() as messages:
        clock.messages = messages  # for the step summary, also of a turn that fails
        try:
            # As `agent.run` does, node by node, to time each model request on the turn's clock. Inline, so a failed
            # turn's error_frames stay `run_plan` then the agent's own.
            async with agent.iter(
                profile.prompt(deps), deps=deps, model=model, usage_limits=profile.usage_limits
            ) as run:
                node = run.next_node
                while not Agent.is_end_node(node) and run.result is None:
                    if not Agent.is_model_request_node(node):
                        node = await run.next(node)
                        continue
                    step = step_reached(deps) or plan.entry
                    with clock.model_call(_model_name(model.model_name), step=step) as span:
                        try:
                            node = await run.next(node)
                        except UsageLimitExceeded:
                            span.discard()  # refused before any request was made
                            raise
                        if Agent.is_call_tools_node(node):
                            response = node.model_response
                            span.model = _model_name(response.model_name or model.model_name)
                            span.input_tokens = response.usage.input_tokens
                            span.output_tokens = response.usage.output_tokens
                            span.cached_input_tokens = response.usage.cache_read_tokens
                assert run.result is not None
                terminal, stop = run.result.output, None
        except UsageLimitExceeded:
            terminal, stop = profile.fallback_action("step_cap"), "step_cap"
        except _RetriesExhausted:
            terminal, stop = profile.fallback_action(last_codes()), "checks_failed"
        except UnexpectedModelBehavior as e:
            # Pydantic AI raises this when the model can't end the run: a provider's own failure still fails the turn.
            if isinstance(e, ModelAPIError):
                raise
            code, stop = _stop_code(e, veto[0] if veto else None, last_codes)
            terminal = profile.fallback_action(code)
        finally:
            usage[:] = model_usage(messages)
    return terminal, stop


# Stop causes by Pydantic AI's exception class name. Looked up by name, since older releases within the
# supported range (pydantic-ai-slim>=2.32.2) don't define every class, e.g. OutputTokenLimitExceeded.
_STOP_CAUSES = tuple(
    (cls, code)
    for name, code in (("ContentFilterError", "content_filter"), ("OutputTokenLimitExceeded", "output_token_limit"))
    if isinstance(cls := getattr(_pai_exceptions, name, None), type)
)


def _stop_code(
    error: UnexpectedModelBehavior, veto: ModelRetry | None, last_codes: Callable[[], str]
) -> tuple[str, str]:
    """The fallback's code for a run the model couldn't end, the real cause and not an older veto, and its kind (the
    step's stop reason): a Refusal's code and a check's code are otherwise alike."""
    cause = error.__cause__
    if isinstance(cause, Refusal):
        return cause.code, "refused"
    for cls, code in _STOP_CAUSES:
        if isinstance(error, cls):
            return code, code
    if veto is not None and cause is veto:  # the run stopped right after a final-action check's veto
        return last_codes(), "checks_failed"
    # Plain text, or arguments no final action accepts, until the retries ran out.
    return "output_retries", "output_retries"


def model_usage(messages: list[ModelMessage], usage: list[ModelUsage] | None = None) -> list[ModelUsage]:
    """Return `usage` with the tokens of every response in `messages` added, one entry per model.

    The loop's usage, and the step summary's added to it. Model names are made ones the SDK accepts: any model name
    must not fail a finished turn.
    """
    by_model: dict[str, RequestUsage] = {}
    for u in usage or []:
        by_model[u.model] = RequestUsage(
            input_tokens=u.input_tokens, output_tokens=u.output_tokens, cache_read_tokens=u.cached_input_tokens or 0
        )
    for m in messages:
        if isinstance(m, ModelResponse):
            by_model.setdefault(_model_name(m.model_name or "unknown"), RequestUsage()).incr(m.usage)
    return [
        ModelUsage(
            model=model_name,
            input_tokens=u.input_tokens,
            output_tokens=u.output_tokens,
            cached_input_tokens=u.cache_read_tokens,
        )
        for model_name, u in by_model.items()
    ]
