"""A `Vault` at the model boundary: what a model is sent is encoded, what it asks a tool or a final action to do decoded.

`vault_model` wraps a model so every request's prompt, instructions, tool results and retry prompts reach it with
dummies in place of PII; the model's own earlier responses already hold dummies and are sent as they are. Media and
files can't be encoded, so a request holding one fails. The engine decodes tool arguments before a tool runs and the
final action before its checks, and refuses (`unknown_value`) an argument with a PII-shaped value the model was never
given.
"""

import dataclasses
import json
import re
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from datetime import date, datetime, time
from decimal import Decimal
from enum import Enum
from typing import Any, NoReturn
from uuid import UUID

from pydantic import BaseModel
from pydantic_ai import RunContext
from pydantic_ai.messages import (
    AudioUrl,
    BinaryContent,
    CachePoint,
    DocumentUrl,
    ImageUrl,
    InstructionPart,
    ModelMessage,
    ModelRequest,
    RetryPromptPart,
    SystemPromptPart,
    ToolReturnPart,
    UploadedFile,
    UserPromptPart,
    VideoUrl,
)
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


_MEDIA = (ImageUrl, AudioUrl, DocumentUrl, VideoUrl, BinaryContent, UploadedFile)
# The request parts the loop sends, each with only `content` to encode; any other part fails the request rather than
# be sent unread.
_PARTS = (UserPromptPart, SystemPromptPart, ToolReturnPart, RetryPromptPart, InstructionPart)


def encoded_value(vault: Vault, value: Any, key: str | None = None) -> Any:
    """`value` with every string, mapping key and number in it encoded, at any depth.

    A value under a mapping key is encoded with the key in front as its label ("date of birth: …"), so a field name
    gives the cue a sentence would. A string holding a JSON object or array is encoded as that structure. Media can't be
    encoded and fails; any other object is encoded as its JSON form.
    """
    if isinstance(value, str):
        return _encoded_str(vault, value, key)
    if value is None or isinstance(value, bool | CachePoint):
        return value
    if isinstance(value, int | float):
        written = str(value)
        encoded = _encoded_str(vault, written, key)
        return value if encoded == written else encoded
    if isinstance(value, Mapping):
        return {
            (vault.encode(k) if isinstance(k, str) else k): encoded_value(vault, v, k if isinstance(k, str) else key)
            for k, v in value.items()
        }
    if isinstance(value, list | tuple):
        return type(value)(encoded_value(vault, v, key) for v in value)
    if isinstance(value, _MEDIA):
        raise VaultError("a model input holds a file or media, which can't be encoded")
    return encoded_value(vault, to_jsonable_python(value), key)


def _encoded_str(vault: Vault, text: str, key: str | None) -> str:
    if text.lstrip()[:1] in ("{", "["):
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict | list):
            return json.dumps(encoded_value(vault, parsed), ensure_ascii=False)
    label = re.sub(r"[\W_]+", " ", key or "").strip()
    if label:
        encoded = vault.encode(f"{label}: {text}")
        if encoded.startswith(f"{label}: "):
            return encoded[len(label) + 2 :]
    return vault.encode(text)


def _decoded(vault: Vault, value: Any) -> Any:
    """`value` with every string, mapping key, number, date and model or dataclass field in it decoded, without
    validating again. A type it can't look inside fails as an unknown value, rather than reach a tool unread."""
    if isinstance(value, Enum) or isinstance(value, bool) or value is None:
        return value  # an enum's values are the tool's own
    if isinstance(value, str):
        return vault.decode(value)
    if isinstance(value, int | float):
        decoded = vault.decode(str(value))
        return value if decoded == str(value) else (int(decoded) if decoded.isdigit() else decoded)
    if isinstance(value, datetime):
        real = vault.decode_date(value.date())
        return value if real is None else datetime.combine(real, value.timetz())
    if isinstance(value, date):
        return vault.decode_date(value) or value
    if isinstance(value, time):
        return value
    if isinstance(value, Mapping):
        return {_decoded(vault, k): _decoded(vault, v) for k, v in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        return type(value)(_decoded(vault, v) for v in value)
    if isinstance(value, BaseModel):
        return value.model_copy(update={f: _decoded(vault, getattr(value, f)) for f in type(value).model_fields})
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        fields = {f.name: _decoded(vault, getattr(value, f.name)) for f in dataclasses.fields(value) if f.init}
        return dataclasses.replace(value, **fields)
    if isinstance(value, Decimal | UUID | bytes):
        if vault.decode(str(value)) != str(value):
            raise VaultError("a value the vault can't swap back in place")
        return value
    raise VaultError(f"an argument of type {type(value).__name__}, which the vault can't read")


def _part(vault: Vault, part: Any) -> Any:
    if not isinstance(part, _PARTS):
        raise VaultError(f"a model request holds a {type(part).__name__}, which the vault doesn't encode")
    return dataclasses.replace(part, content=encoded_value(vault, part.content))


def _encoded(
    vault: Vault, messages: list[ModelMessage], params: ModelRequestParameters
) -> tuple[list[ModelMessage], ModelRequestParameters]:
    out: list[ModelMessage] = []
    for message in messages:
        if isinstance(message, ModelRequest):
            instructions = vault.encode(message.instructions) if message.instructions else message.instructions
            parts = [_part(vault, p) for p in message.parts]
            message = dataclasses.replace(message, parts=parts, instructions=instructions)
        out.append(message)
    if params.instruction_parts:
        params = dataclasses.replace(params, instruction_parts=[_part(vault, p) for p in params.instruction_parts])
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


def decoded_args[ValueT](vault: Vault, args: ValueT) -> ValueT:
    """Tool arguments or a final action with dummies swapped back, keys and numbers too; a value the model was never
    given is refused as `unknown_value`."""
    try:
        return _decoded(vault, args)
    except VaultError:
        raise Refusal(UNKNOWN_VALUE, _UNKNOWN_MESSAGE) from None


@dataclasses.dataclass
class DecodingToolset[DepsT](WrapperToolset[DepsT]):
    """Decodes each tool call's arguments before the tool runs."""

    vault: Vault

    async def call_tool(
        self, name: str, tool_args: dict[str, Any], ctx: RunContext[DepsT], tool: ToolsetTool[DepsT]
    ) -> Any:
        return await self.wrapped.call_tool(name, decoded_args(self.vault, tool_args), ctx, tool)
