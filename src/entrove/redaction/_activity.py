"""Redact the free-text fields of an activity, as agreed with agent-forge."""

import re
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
_PLACEHOLDER = re.compile(r"\[(?:email|phone|card|iban|name|address|dob|ip|id|url)\]")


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


def _redact_value[V](value: V) -> V | str:
    return redact_text(value).text if isinstance(value, str) else value


def redact_activity(activity: Activity) -> Activity:
    """A copy with every free-text field redacted, then cut to the server's limits.

    The text fields (`requester`, `ask`, `summary`, `outcome`, `escalation_reason`, `output`, `input_text`), each
    reference's `ref` and every string in `metadata` are redacted. Only fields already set are touched, so an unset
    field stays unset rather than becoming an explicit null, which the API would read as "clear it".
    """
    update: dict[str, Any] = {}
    for field, limit in TEXT_LIMITS.items():
        value = getattr(activity, field)
        if field in activity.model_fields_set and value is not None:
            update[field] = _cut(redact_text(value).text, limit)
    if activity.references:
        update["references"] = [r.model_copy(update={"ref": redact_text(r.ref).text}) for r in activity.references]
    if activity.metadata:
        update["metadata"] = {
            key: [_redact_value(v) for v in value] if isinstance(value, list) else _redact_value(value)
            for key, value in activity.metadata.items()
        }
    return activity.model_copy(update=update)
