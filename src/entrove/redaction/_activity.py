"""Redact the free-text fields of an activity, as agreed with agent-forge."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from ..types import Activity
from ._pii import redact_text

# Agent-forge's limits, in UTF-16 code units as JavaScript counts them. `input_text` has no limit there yet: it is
# redacted but never cut.
TEXT_LIMITS: dict[str, int | None] = {
    "requester": 200,
    "ask": 300,
    "summary": 500,
    "outcome": 200,
    "escalation_reason": 500,
    "output": 4000,
    "input_text": None,
}

# Every placeholder either layer writes, so a cut never leaves half of one.
_PLACEHOLDER = re.compile(r"\[(?:email|phone|card|iban|name|address|dob|ip|id|url|code)\]")


def _utf16_len(char: str) -> int:
    return 2 if ord(char) > 0xFFFF else 1


def _cut(text: str, limit: int | None) -> str:
    """Cut text that is over `limit` UTF-16 units to fit it, ending in `…`, never inside a placeholder."""
    if limit is None or sum(_utf16_len(c) for c in text) <= limit:
        return text
    end, units = 0, 0
    # Room for the ellipsis; stopping on whole characters never splits a surrogate pair.
    while units + _utf16_len(text[end]) <= limit - 1:
        units += _utf16_len(text[end])
        end += 1
    for match in _PLACEHOLDER.finditer(text):
        if match.start() < end < match.end():
            end = match.start()
    return text[:end] + "…"


# Free text a redactor must have masked before it is sent: when the redactor fails, these are left out of the activity.
FREE_TEXT = ("requester", "ask", "output", "input_text")

type _Path = tuple[str | int, ...]


@dataclass(frozen=True)
class TextSlot:
    """One redactable string in an activity: where it is, its limit, and whether it is left out if redaction fails."""

    path: _Path
    limit: int | None = None
    free_text: bool = False


def text_slots(data: dict[str, Any]) -> list[TextSlot]:
    """Every redactable string in `data` (an activity dumped by field name), in a fixed order.

    The one list both the patterns and the redactor go over, and that the limits are applied from. A new text field
    is one more entry here.
    """
    slots = [
        TextSlot((field,), limit, field in FREE_TEXT)
        for field, limit in TEXT_LIMITS.items()
        if isinstance(data.get(field), str)
    ]
    slots += [TextSlot(("references", i, "ref")) for i, _ in enumerate(data.get("references") or [])]
    for key, value in (data.get("metadata") or {}).items():
        if isinstance(value, str):
            slots.append(TextSlot(("metadata", key)))
        elif isinstance(value, list):
            slots += [TextSlot(("metadata", key, i)) for i, v in enumerate(value) if isinstance(v, str)]
    return slots


def _get(data: Any, path: _Path) -> str:
    for key in path:
        data = data[key]
    return data


def _set(data: Any, path: _Path, value: str) -> None:
    for key in path[:-1]:
        data = data[key]
    data[path[-1]] = value


@dataclass
class ActivityText:
    """An activity taken apart for redaction: its fields, its text slots and their pattern-redacted text."""

    data: dict[str, Any]
    slots: list[TextSlot]
    texts: list[str]

    @classmethod
    def of(cls, activity: Activity) -> ActivityText:
        # By field name and unset fields left out, so `build` sets exactly the fields the activity set.
        data = activity.model_dump(by_alias=False, exclude_unset=True)
        slots = text_slots(data)
        return cls(data, slots, [redact_text(_get(data, slot.path)).text for slot in slots])

    def build(self, *, free_text: bool = True) -> Activity:
        """The activity with each slot's text cut to its limit; without the free-text fields if `free_text` is False.

        A free-text field is left out, not cleared: a null would clear the stored value.
        """
        data = self.data
        for slot, text in zip(self.slots, self.texts, strict=True):
            _set(data, slot.path, _cut(text, slot.limit))
        if not free_text:
            for slot in self.slots:
                if slot.free_text:
                    data.pop(str(slot.path[0]), None)
        return Activity.model_validate(data)


def redact_activity(activity: Activity) -> Activity:
    """A copy with every free-text field redacted by pattern, then cut to the server's limits.

    The text fields (`requester`, `ask`, `summary`, `outcome`, `escalation_reason`, `output`, `input_text`), each
    reference's `ref` and every string in `metadata` are redacted. Only fields already set are touched, so an unset
    field stays unset rather than becoming an explicit null, which the API would read as "clear it".
    """
    return ActivityText.of(activity).build()
