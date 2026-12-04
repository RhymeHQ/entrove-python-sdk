"""A `Vault` at the model boundary: what a model is sent is encoded, what it asks a tool or a final action to do decoded.

`vault_model` wraps a model so every request's prompt, instructions, tool results and retry prompts reach it with
dummies in place of PII; the model's own earlier responses already hold dummies and are sent as they are. Media and
files can't be encoded, so a request holding one fails. The engine decodes tool arguments before a tool runs and the
final action before its checks, and refuses (`unknown_value`) an argument with a PII-shaped value the model was never
given.
"""

import dataclasses
from collections.abc import AsyncGenerator, Callable, Mapping
from contextlib import asynccontextmanager
from typing import Any, NoReturn

from pydantic import BaseModel
from pydantic_ai import RunContext
from pydantic_ai.messages import CachePoint, ModelMessage, ModelRequest
from pydantic_ai.models import Model, ModelRequestParameters, StreamedResponse
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.settings import ModelSettings
from pydantic_ai.toolsets import ToolsetTool, WrapperToolset
from pydantic_ai.usage import RequestUsage
from pydantic_core import to_jsonable_python

from ..redaction import Vault, VaultError
from .registry import Refusal

UNKNOWN_VALUE = "unknown_value"
_UNKNOWN_MESSAGE = "An argument holds a value that isn't in the conversation. Use only the values you were given."


def _walk(value: Any, swap: Callable[[str], str]) -> Any:
    """`value` with `swap` applied to every string in it, at any depth, mapping keys and plain values kept."""
    if isinstance(value, str):
        return swap(value)
    if value is None or isinstance(value, bool | int | float | CachePoint):
        return value
    if isinstance(value, Mapping):
        return {k: _walk(v, swap) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return type(value)(_walk(v, swap) for v in value)
    if dataclasses.is_dataclass(value) and not isinstance(value, type) and hasattr(value, "content"):
        return _part(value, swap)
    if getattr(value, "kind", None) in (
        "image-url",
        "audio-url",
        "document-url",
        "video-url",
        "binary",
        "uploaded-file",
    ):
        raise VaultError("a model input holds a file or media, which can't be encoded")
    return _walk(to_jsonable_python(value), swap)


def _part(part: Any, swap: Callable[[str], str]) -> Any:
    """A message part with its `content` (and a baseline's `instructions`) swapped."""
    changes = {f: _walk(getattr(part, f), swap) for f in ("content", "instructions") if hasattr(part, f)}
    return dataclasses.replace(part, **changes)


def _encoded(
    vault: Vault, messages: list[ModelMessage], params: ModelRequestParameters
) -> tuple[list[ModelMessage], ModelRequestParameters]:
    out: list[ModelMessage] = []
    for message in messages:
        if isinstance(message, ModelRequest):
            instructions = vault.encode(message.instructions) if message.instructions else message.instructions
            parts = [_part(p, vault.encode) for p in message.parts]
            message = dataclasses.replace(message, parts=parts, instructions=instructions)
        out.append(message)
    if params.instruction_parts:
        params = dataclasses.replace(
            params, instruction_parts=[_part(p, vault.encode) for p in params.instruction_parts]
        )
    return out, params


class _VaultModel(WrapperModel):
    def __init__(self, wrapped: Model, vault: Vault) -> None:
        super().__init__(wrapped)
        self._vault = vault

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> Any:
        messages, model_request_parameters = _encoded(self._vault, messages, model_request_parameters)
        return await self.wrapped.request(messages, model_settings, model_request_parameters)

    @asynccontextmanager
    async def request_stream(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
        run_context: RunContext[Any] | None = None,
    ) -> AsyncGenerator[StreamedResponse]:
        messages, model_request_parameters = _encoded(self._vault, messages, model_request_parameters)
        async with self.wrapped.request_stream(
            messages, model_settings, model_request_parameters, run_context
        ) as stream:
            yield stream

    async def count_tokens(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> RequestUsage:
        messages, model_request_parameters = _encoded(self._vault, messages, model_request_parameters)
        return await self.wrapped.count_tokens(messages, model_settings, model_request_parameters)

    # Paths that would send messages without the encoding above.
    def batch_encode(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise VaultError("batch requests aren't encoded")

    async def compact_messages(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise VaultError("compaction requests aren't encoded")


def vault_model(model: Model, vault: Vault) -> Model:
    """Wrap `model` so everything it is sent goes through `vault.encode` first.

    The engine does this for the loop and the summary model when `run_turn` is given a vault; wrap any model an agent
    calls itself (a classifier, a model-backed tool) the same way, with the run's vault.
    """
    return _VaultModel(model, vault)


def decoded_args(vault: Vault, args: dict[str, Any]) -> dict[str, Any]:
    """Tool arguments with dummies swapped back; a value the model was never given is refused as `unknown_value`."""
    try:
        return _walk(args, vault.decode)
    except VaultError:
        raise Refusal(UNKNOWN_VALUE, _UNKNOWN_MESSAGE) from None


def decoded_output[OutputT: BaseModel](vault: Vault, output: OutputT) -> OutputT:
    """A final action with dummies swapped back; refused as `decoded_args` refuses."""
    return type(output).model_validate(decoded_args(vault, output.model_dump()))


@dataclasses.dataclass
class DecodingToolset[DepsT](WrapperToolset[DepsT]):
    """Decodes each tool call's arguments before the tool runs."""

    vault: Vault

    async def call_tool(
        self, name: str, tool_args: dict[str, Any], ctx: RunContext[DepsT], tool: ToolsetTool[DepsT]
    ) -> Any:
        return await self.wrapped.call_tool(name, decoded_args(self.vault, tool_args), ctx, tool)
