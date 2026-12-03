"""Every string an activity can send is either a redaction slot or on an allowlist, so no field skips redaction."""

from __future__ import annotations

import types
import typing
from enum import Enum
from typing import Any

from pydantic import BaseModel

from entrove import Activity, ToolDefinition
from entrove.redaction._activity import text_slots

# Every string in a request body that is sent as given, and why. Anything else must be a redaction slot, so a new
# field can never skip redaction silently: add it to `text_slots` or, if it is an id or an enum, here.
ALLOWED: dict[str, str] = {
    "Activity.external_id": "id: refused if it holds PII",
    "Activity.action": "machine name, ^[a-z][a-z0-9_]*$",
    "Activity.intent": "id: refused if it holds PII",
    "Activity.request.source": "machine name, ^[a-z0-9-]*$",
    "Activity.request.id": "id: refused if it holds PII",
    "Activity.workflow.key": "id: refused if it holds PII",
    "Activity.workflow.id": "id: refused if it holds PII",
    "Activity.step.key": "id: refused if it holds PII",
    "Activity.step.id": "id: refused if it holds PII",
    "Activity.references.*.system": "system name, such as Zendesk",
    "Activity.usage.*.model": "model name",
    "Activity.tools.*.name": "id: refused if it holds PII",
    "ToolDefinition.name": "the agent's own tool, written by its developer",
    "ToolDefinition.description": "the agent's own tool, written by its developer",
}


def _strings(annotation: Any, path: str) -> list[str]:
    """The paths of the plain `str` values a field holds; enums and literals are not free text."""
    origin = typing.get_origin(annotation)
    if origin is typing.Annotated:
        return _strings(typing.get_args(annotation)[0], path)
    if origin in (typing.Union, types.UnionType):
        return [p for arg in typing.get_args(annotation) for p in _strings(arg, path)]
    if origin is list:
        return _strings(typing.get_args(annotation)[0], f"{path}.*")
    if origin is dict:
        return _strings(typing.get_args(annotation)[1], f"{path}.*")
    if isinstance(annotation, typing.TypeAliasType):
        return _strings(annotation.__value__, path)
    if annotation is str:
        return [path]
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return [p for name, f in annotation.model_fields.items() for p in _strings(f.annotation, f"{path}.{name}")]
    assert annotation is None or origin is typing.Literal or isinstance(annotation, type), annotation
    assert not (isinstance(annotation, type) and issubclass(annotation, str) and not issubclass(annotation, Enum))
    return []


def _slot_paths() -> set[str]:
    """The slots of an activity with every field set, as `Activity.<path>` with indexes and keys as `*`."""
    texts = {f: "x" for f in ["requester", "ask", "summary", "outcome", "escalation_reason", "output", "input_text"]}
    data = Activity.model_validate(
        {
            "external_id": "a0",
            "status": "done",
            **texts,
            "request": {"source": "zendesk", "id": "1", "url": "https://x.example/?a=b"},
            "references": [{"system": "Zendesk", "ref": "t", "url": "https://x.example/?a=b"}],
            "metadata": {"k": "v", "l": ["v"]},
        }
    ).model_dump(by_alias=False, exclude_unset=True)
    paths = set()
    for slot in text_slots(data):
        parts = [
            "*" if isinstance(p, int) or slot.path[0] == "metadata" and i > 0 else str(p)
            for i, p in enumerate(slot.path)
        ]
        paths.add(".".join(["Activity", *parts]))
    return paths


def test_every_outbound_string_is_redacted_or_allowed():
    strings = _strings(Activity, "Activity") + _strings(ToolDefinition, "ToolDefinition")
    slots = _slot_paths()

    unaccounted = [p for p in strings if p not in slots and p not in ALLOWED]
    assert unaccounted == [], "redact these in text_slots, or allow them as ids or enums"
    assert sorted(p for p in ALLOWED if p in slots) == []
    assert sorted(p for p in slots | set(ALLOWED) if p not in strings) == []
    # Metadata keys aren't fields, so they're redacted separately; see test_metadata_keys_are_redacted...
