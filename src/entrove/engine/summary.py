"""Step summaries: once per turn, the profile's `summary_model` notes what the agent did at each workflow step."""

import json
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, Field
from pydantic_ai import (
    Agent,
    ModelMessage,
    ModelResponse,
    RetryPromptPart,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models import Model
from pydantic_ai.settings import ModelSettings
from pydantic_ai.usage import UsageLimits

from ..types import MAX_STEP_SUMMARIES, MAX_STEP_SUMMARY_LENGTH, StepSummary, ToolCall
from ._traced_model import traced_model
from .plan import ExecutionPlan

INSTRUCTIONS = """\
You write the step notes a reviewer reads beside a support agent's timeline. For each workflow step in the input, \
say what the agent did at that step and why, judging only from that step's calls, results and messages. Describe \
the agent's actions and reasons in plain words. Never quote the customer, and never copy names, email addresses, \
phone numbers, order or card numbers or any other identifier: say "the order" or "the customer" instead. Don't add \
anything the input doesn't show."""

_LINE = 1000  # characters kept of one message or result
_STEP = 6000  # characters kept of one step's messages


# The model's output: the class docstring and field descriptions are sent to it.
class _Note(BaseModel):
    """A note on one workflow step."""

    step: str = Field(description="The step's key, exactly as given in the input.")
    text: str = Field(
        description=(
            "One or two plain sentences, at most 300 characters: what the agent did at this step and why. No quotes "
            "from the customer and no names, emails, phone numbers, order numbers or other identifiers."
        )
    )


class _Notes(BaseModel):
    """The notes on the turn's workflow steps."""

    steps: list[_Note] = Field(description="One note per step in the input, in the same order.")


def visited_steps(plan: ExecutionPlan | None, trace: list[ToolCall]) -> list[str]:
    """Return the workflow steps the turn's calls ran in, in first-visit order."""
    graph = plan.workflow.graph if plan and plan.workflow else None
    return list(dict.fromkeys(c.step for c in trace if c.step and graph and graph.step(c.step)))


def _cut(text: str, limit: int = _LINE) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _content(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, default=str, ensure_ascii=False)


def summary_input(
    plan: ExecutionPlan,
    trace: list[ToolCall],
    messages: list[ModelMessage],
    steps: list[str],
    encode: Callable[[Any], Any] = lambda value: value,
) -> str:
    """Return what the summary model reads: the request, then each visited step's description, calls and messages.

    `encode` rewrites each message's content before it is cut to length, so no value is cut in part: a vault's.
    """
    assert plan.workflow is not None
    graph = plan.workflow.graph
    request: list[str] = []
    lines: dict[str, list[str]] = {s: [] for s in steps}
    # Each call's step as the engine attributed it: from where the turn was at that point in the messages. A result
    # goes with its call, and the agent's text with the step it was at.
    reached: str | None = None
    call_steps: dict[str, str | None] = {}
    for message in messages:
        for part in message.parts:
            if isinstance(part, UserPromptPart):
                request.append(_content(encode(part.content)))
                continue
            if isinstance(part, ToolCallPart):
                reached = call_steps[part.tool_call_id] = plan.step_for(part.tool_name, reached) or reached
            current = reached or graph.entry_step or steps[0]
            if isinstance(part, ToolReturnPart):
                current = call_steps.get(part.tool_call_id) or current
            if isinstance(part, ToolCallPart):
                line = f"called {part.tool_name} {_content(encode(part.args))}"
            elif isinstance(part, ToolReturnPart):
                line = f"{part.tool_name} returned {_content(encode(part.content))}"
            elif isinstance(part, TextPart) and isinstance(message, ModelResponse):
                line = f"agent: {encode(part.content)}"
            elif isinstance(part, RetryPromptPart):
                line = f"sent back to the agent: {_content(encode(part.content))}"
            else:
                continue
            if current in lines:
                lines[current].append(_cut(line))
    out = [f"Request:\n{_cut(' '.join(request), 2 * _LINE)}"]
    for n, key in enumerate(steps, 1):
        step = graph.step(key)
        calls = "; ".join(
            f"{c.name} ({'ok' if c.ok is not False else 'failed'}, {c.duration_ms or 0} ms)"
            for c in trace
            if c.step == key
        )
        transcript = _cut("\n".join(f"- {line}" for line in lines[key]), _STEP)
        out.append(
            f"Step {n}: {key}\nDescription: {(step.description if step else None) or '-'}\n"
            f"Calls: {calls or '-'}\nMessages:\n{transcript or '-'}"
        )
    return "\n\n".join(out)


async def summarize(
    model: Model, prompt: str, steps: list[str], *, max_tokens: int, scrub: Callable[[str], str] | None = None
) -> tuple[list[StepSummary], list[ModelResponse]]:
    """Ask the model for one note per visited step; return the kept notes and the model's responses (for usage).

    `scrub` rewrites each note before it is cut to length: a vault's `placeholders`, under one.
    """
    agent = Agent(output_type=_Notes, instructions=INSTRUCTIONS, defer_model_check=True)
    run = await agent.run(
        prompt,
        model=traced_model(model),
        model_settings=ModelSettings(max_tokens=max_tokens),
        usage_limits=UsageLimits(request_limit=3),
    )
    notes: dict[str, str] = {}
    for note in run.output.steps:
        text = " ".join((scrub(note.text) if scrub else note.text).split())
        if note.step in steps and note.step not in notes and text:
            notes[note.step] = _cut(text, MAX_STEP_SUMMARY_LENGTH)
    summaries = [StepSummary(step=s, text=notes[s]) for s in steps if s in notes][:MAX_STEP_SUMMARIES]
    return summaries, [m for m in run.all_messages() if isinstance(m, ModelResponse)]
