"""Redact the free-text fields of an activity, as agreed with agent-forge."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, unquote, unquote_plus

from ..types import Activity
from ._pii import holds_unmaskable_pii, redact_text

logger = logging.getLogger("entrove.redaction")

# Agent-forge's limit on a URL; a redacted one over it is sent without its query and fragment.
URL_LIMIT = 2048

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
    is one more entry here. A URL slot (`request.url`, a reference's `url`) is redacted in its query values and
    fragment only.
    """
    slots = [
        TextSlot((field,), limit, field in FREE_TEXT)
        for field, limit in TEXT_LIMITS.items()
        if isinstance(data.get(field), str)
    ]
    if isinstance((data.get("request") or {}).get("url"), str):
        slots.append(TextSlot(("request", "url")))
    for i, reference in enumerate(data.get("references") or []):
        slots.append(TextSlot(("references", i, "ref")))
        if isinstance(reference.get("url"), str):
            slots.append(TextSlot(("references", i, "url")))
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


type _Rebuild = Callable[[list[str]], str]


def _plain(text: str) -> tuple[list[str], _Rebuild]:
    return [text], lambda parts: parts[0]


def _url(url: str) -> tuple[list[str], _Rebuild]:
    """A URL's query values and fragment, decoded, and how to put the URL back together from them.

    Scheme, host and path are kept as given. A value that redaction changed is percent-encoded again; one it didn't
    change keeps its original spelling.
    """
    rest, hash_sign, fragment = url.partition("#")
    head, question_mark, query = rest.partition("?")
    parts: list[str] = []
    plan: list[tuple[str, str, int | None]] = []  # each query segment: "key=", its raw value, its part
    for segment in query.split("&") if query else []:
        key, eq, raw = segment.partition("=")
        prefix, raw = (key + eq, raw) if eq else ("", segment)
        value = unquote_plus(raw)
        plan.append((prefix, raw, len(parts) if value else None))
        if value:
            parts.append(value)
    fragment_at = None
    if fragment:
        fragment_at = len(parts)
        parts.append(unquote(fragment))
    original = list(parts)

    def rebuild(redacted: list[str]) -> str:
        if redacted == original:
            return url

        def encoded(raw: str, i: int | None, safe: str) -> str:
            return raw if i is None or redacted[i] == original[i] else quote(redacted[i], safe=safe)

        new_query = "&".join(prefix + encoded(raw, i, "") for prefix, raw, i in plan)
        new_fragment = encoded(fragment, fragment_at, "/=&:?")
        rebuilt = head + question_mark + new_query + hash_sign + new_fragment
        return rebuilt if len(rebuilt) <= URL_LIMIT else head

    return parts, rebuild


def _metadata_keys_redacted(data: dict[str, Any]) -> None:
    """Rename each metadata key to its pattern-redacted form; of keys that collide, keep the first."""
    metadata = data.get("metadata")
    if not metadata:
        return
    renamed: dict[str, Any] = {}
    for key, value in metadata.items():
        renamed.setdefault(redact_text(key).text, value)
    if len(renamed) < len(metadata):
        logger.warning(
            "Metadata keys of activity %s collided once redacted; kept the first of each", data["external_id"]
        )
    data["metadata"] = renamed


# Ids and keys: masking one would break it, so an activity with PII in one is refused. Paths in API field names.
def _id_fields(data: dict[str, Any]) -> list[tuple[str, Any]]:
    request, workflow, step = data.get("request") or {}, data.get("workflow") or {}, data.get("step") or {}
    return [
        ("externalId", data.get("external_id")),
        ("request.id", request.get("id")),
        ("intent", data.get("intent")),
        ("workflow.key", workflow.get("key")),
        ("workflow.id", workflow.get("id")),
        ("step.key", step.get("key")),
        ("step.id", step.get("id")),
        *((f"tools[{i}].name", tool.get("name")) for i, tool in enumerate(data.get("tools") or [])),
    ]


@dataclass
class ActivityText:
    """An activity taken apart for redaction: its fields, its text slots and their pattern-redacted text.

    `texts` are what the redactor sees: one per slot, except a URL slot, which has one per query value and fragment.
    """

    data: dict[str, Any]
    slots: list[TextSlot]
    texts: list[str]
    _rebuilds: list[tuple[int, int, _Rebuild]] = field(default_factory=list)  # per slot: its texts and rebuild

    @classmethod
    def of(cls, activity: Activity) -> ActivityText:
        # By field name and unset fields left out, so `build` sets exactly the fields the activity set.
        data = activity.model_dump(by_alias=False, exclude_unset=True)
        _metadata_keys_redacted(data)
        slots = text_slots(data)
        texts: list[str] = []
        rebuilds: list[tuple[int, int, _Rebuild]] = []
        for slot in slots:
            value = _get(data, slot.path)
            parts, rebuild = _url(value) if slot.path[-1] == "url" else _plain(value)
            rebuilds.append((len(texts), len(parts), rebuild))
            texts += [redact_text(part).text for part in parts]
        return cls(data, slots, texts, rebuilds)

    def refused_field(self) -> str | None:
        """The first id field holding PII that can't be masked, by its API path; None if there's none."""
        for path, value in _id_fields(self.data):
            if isinstance(value, str) and holds_unmaskable_pii(value):
                return path
        return None

    def build(self, *, free_text: bool = True) -> Activity:
        """The activity with each slot's text cut to its limit; without the free-text fields if `free_text` is False.

        A free-text field is left out, not cleared: a null would clear the stored value.
        """
        data = self.data
        for slot, (start, count, rebuild) in zip(self.slots, self._rebuilds, strict=True):
            _set(data, slot.path, _cut(rebuild(self.texts[start : start + count]), slot.limit))
        if not free_text:
            for slot in self.slots:
                if slot.free_text:
                    data.pop(str(slot.path[0]), None)
        return Activity.model_validate(data)


def redact_activity(activity: Activity) -> Activity:
    """A copy with every free-text field redacted by pattern, then cut to the server's limits.

    The text fields (`requester`, `ask`, `summary`, `outcome`, `escalation_reason`, `output`, `input_text`), each
    reference's `ref`, the query values and fragment of `request.url` and each reference's `url`, and every key and
    string in `metadata` are redacted. Only fields already set are touched, so an unset
    field stays unset rather than becoming an explicit null, which the API would read as "clear it".
    """
    return ActivityText.of(activity).build()
