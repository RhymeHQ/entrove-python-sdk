"""`traced_model`: times an agent's own model requests, made inside a traced call, as that call's nested bars.

Its frames are left out of a failed turn's `error_frames`, as a library's are.
"""

import re
from contextvars import ContextVar
from dataclasses import dataclass

from pydantic_ai import ModelResponse
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models import Model, ModelRequestParameters
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.settings import ModelSettings

from .._trace import ToolTrace


@dataclass(frozen=True)
class CurrentCall:
    """The traced call running in this context: the turn's clock, the call's id and its step."""

    clock: ToolTrace
    id: str
    step: str | None


# Set by the engine's traced calls for their duration; each asyncio task runs in its own copy.
current_call: ContextVar[CurrentCall | None] = ContextVar("entrove_current_call", default=None)


def model_name(name: str) -> str:
    """Return `name` made one the SDK accepts: a model's name must not fail a finished turn."""
    return re.sub(r"[^A-Za-z0-9._:/@-]", "_", name).lstrip("._:/@-")[:100] or "unknown"


class _TracedModel(WrapperModel):
    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        call = current_call.get()
        if call is None:
            return await self.wrapped.request(messages, model_settings, model_request_parameters)
        with call.clock.model_call(model_name(self.model_name), step=call.step, parent_id=call.id) as span:
            response = await self.wrapped.request(messages, model_settings, model_request_parameters)
            span.model = model_name(response.model_name or self.model_name)
            span.input_tokens, span.output_tokens = response.usage.input_tokens, response.usage.output_tokens
            span.cached_input_tokens = response.usage.cache_read_tokens
        return response


def traced_model(model: Model) -> Model:
    """Wrap `model` so each request made inside a traced call is one of the turn's `model_calls`, nested under it.

    Use it for the agent's own model calls inside `traced_step` or a tool (a classifier, a summary, a model-backed
    tool). Each request is timed on the turn's clock with its tokens, `parent_id` set to the call's `id` and the call's
    step. Outside a traced call it passes requests through and records nothing, so it is safe anywhere.
    """
    return _TracedModel(model)
