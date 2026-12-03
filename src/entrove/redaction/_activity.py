"""Redact the free-text fields of an activity, as agreed with agent-forge."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, unquote, unquote_plus

from pydantic import ValidationError

from ..types import Activity
from ._pii import holds_unmaskable_pii, redact_text
from ._redactor import RedactionRefused, RedactionUnavailable, Redactor

logger = logging.getLogger("entrove.redaction")

# Agent-forge's limit on a URL; a redacted one over it is sent as its scheme and host alone.
URL_LIMIT = 2048
# Text over its limit plus this is cut to it before it is redacted, so a long field costs no more than a short one;
# the cut after redaction then drops this many characters from the end too, so PII the first cut split can't be sent.
_SLACK = 64
# A reference's own limits.
SYSTEM_LIMIT = 40
REF_LIMIT = 200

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


def _cut(text: str, limit: int | None, *, precut: bool = False) -> str:
    """Cut text that is over `limit` UTF-16 units to fit it, ending in `…`, never inside a placeholder.

    Text that was `precut` before it was redacted also loses its last `_SLACK` characters, where PII the precut split
    may be left unmasked, and always ends in `…`.
    """
    if limit is None or (not precut and sum(_utf16_len(c) for c in text) <= limit):
        return text
    end, units, stop = 0, 0, max(len(text) - _SLACK, 0) if precut else len(text)
    # Room for the ellipsis; stopping on whole characters never splits a surrogate pair.
    while end < stop and units + _utf16_len(text[end]) <= limit - 1:
        units += _utf16_len(text[end])
        end += 1
    for match in _PLACEHOLDER.finditer(text):
        if match.start() < end < match.end():
            end = match.start()
    return text[:end] + "…"


# Free text only a redactor can make safe, such as a customer's own words; patterns alone leave names in it.
FREE_TEXT = ("requester", "ask", "output", "input_text")

type _Path = tuple[str | int, ...]


@dataclass(frozen=True)
class TextSlot:
    """One redactable string in an activity: where it is, its limit, and whether it is in `FREE_TEXT`."""

    path: _Path
    limit: int | None = None
    free_text: bool = False


def text_slots(data: dict[str, Any]) -> list[TextSlot]:
    """Every redactable string in `data` (an activity dumped by field name), in a fixed order.

    The one list both the patterns and the redactor go over, and that the limits are applied from. A new text field
    is one more entry here. A URL slot (`request.url`, a reference's `url`) is redacted in its path segments, query
    keys and values, and fragment.
    """
    slots = [
        TextSlot((field,), limit, field in FREE_TEXT)
        for field, limit in TEXT_LIMITS.items()
        if isinstance(data.get(field), str)
    ]
    if isinstance((data.get("request") or {}).get("url"), str):
        slots.append(TextSlot(("request", "url")))
    for i, reference in enumerate(data.get("references") or []):
        slots.append(TextSlot(("references", i, "system"), SYSTEM_LIMIT))
        slots.append(TextSlot(("references", i, "ref"), REF_LIMIT))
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


def _decoded(raw: str) -> str:
    """`raw` percent-decoded up to three times, until it stops changing.

    Decoded twice over: the first pass by `unquote_plus` (`+` is a space) and the rest by `unquote`, or every pass by
    `unquote` (`+` stays). Whichever leaves fewer letters and digits once redacted is used, the first on a tie: `+44…`
    is a phone only to `unquote`, and `call+%2B44+7700+900123` only to `unquote_plus`.
    """

    def repeated(first: Callable[[str], str]) -> str:
        text = raw
        for decode in (first, unquote, unquote):
            if (decoded := decode(text)) == text:
                break
            text = decoded
        return text

    def kept(text: str) -> int:
        return sum(c.isalnum() for c in redact_text(text).text)

    plus, percent = repeated(unquote_plus), repeated(unquote)
    return percent if kept(percent) < kept(plus) else plus


def _url(url: str) -> tuple[list[str], _Rebuild]:
    """A URL's path segments, query keys and values, and fragment, decoded, and how to put the URL back from them.

    Userinfo (`user:pass@`) is dropped and the scheme and host are kept. A part that redaction changed is
    percent-encoded again; one it didn't change keeps its original spelling. A URL that is over the limit once
    redacted is sent as its scheme and host alone.
    """
    rest, hash_sign, fragment = url.partition("#")
    head, question_mark, query = rest.partition("?")
    scheme, slashes, after = head.partition("://")
    if slashes:
        authority, slash, path = after.partition("/")
        base, path = scheme + slashes + authority.rpartition("@")[2], slash + path
    else:
        base, path = "", head
    parts: list[str] = []

    def part(raw: str) -> int | None:
        if not (value := _decoded(raw)):
            return None
        parts.append(value)
        return len(parts) - 1

    segments = [(raw, part(raw)) for raw in path.split("/")]
    plan: list[tuple[str, int | None, str, str, int | None]] = []  # per query segment: key, part, "=", value, part
    for segment in query.split("&") if query else []:
        key, eq, raw = segment.partition("=")
        plan.append((key, part(key), eq, raw, part(raw)) if eq else ("", None, "", segment, part(segment)))
    fragment_at = part(fragment)
    original = list(parts)

    def rebuild(redacted: list[str]) -> str:
        def encoded(raw: str, i: int | None, safe: str = "") -> str:
            return raw if i is None or redacted[i] == original[i] else quote(redacted[i], safe=safe)

        new_path = "/".join(encoded(raw, i) for raw, i in segments)
        new_query = "&".join(encoded(k, ki) + eq + encoded(v, vi) for k, ki, eq, v, vi in plan)
        new_fragment = encoded(fragment, fragment_at, "/=&:?")
        rebuilt = base + new_path + question_mark + new_query + hash_sign + new_fragment
        return rebuilt if len(rebuilt) <= URL_LIMIT else base

    return parts, rebuild


def _metadata_keys_redacted(data: dict[str, Any]) -> None:
    """Rename each metadata key to its pattern-redacted form; of keys that collide, keep the first."""
    metadata = data.get("metadata")
    if not metadata:
        return
    renamed: dict[str, Any] = {}
    for key, value in metadata.items():
        renamed.setdefault(redact_text(key).text, value)
    if collided := len(metadata) - len(renamed):
        # Counts only: the keys held PII, and the external id may too.
        logger.warning("%d metadata keys collided with another once redacted; kept the first of each", collided)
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
        *((f"usage[{i}].model", usage.get("model")) for i, usage in enumerate(data.get("usage") or [])),
    ]


# Keys are names, not numbers someone else issued: any PII in one refuses it, digits alone included.
_KEY_FIELDS = frozenset({"intent", "workflow.key", "step.key"})


def _refused_field(data: dict[str, Any]) -> str | None:
    """The first id field holding PII that can't be masked, by its API path; None if there's none. A UUID never does."""
    for path, value in _id_fields(data):
        if not isinstance(value, str):
            continue
        if redact_text(value).kinds if path in _KEY_FIELDS else holds_unmaskable_pii(value):
            return path
    return None


@dataclass
class ActivityText:
    """An activity taken apart for redaction: its fields, its text slots and their pattern-redacted text.

    `texts` are what the redactor sees: one per slot, except a URL slot, which has one per query value and fragment.
    """

    data: dict[str, Any]
    slots: list[TextSlot]
    texts: list[str]
    # Per slot: its texts, its rebuild, and whether it was cut before it was redacted.
    _rebuilds: list[tuple[int, int, _Rebuild, bool]] = field(default_factory=list)

    @classmethod
    def of(cls, activity: Activity) -> ActivityText:
        """Raises `RedactionRefused` if an id field holds PII."""
        # By field name and unset fields left out, so `build` sets exactly the fields the activity set.
        data = activity.model_dump(by_alias=False, exclude_unset=True)
        # Before anything is logged, since the external id itself may be what holds the PII.
        if (refused := _refused_field(data)) is not None:
            raise RedactionRefused(refused)
        _metadata_keys_redacted(data)
        slots = text_slots(data)
        texts: list[str] = []
        rebuilds: list[tuple[int, int, _Rebuild, bool]] = []
        for slot in slots:
            value = _get(data, slot.path)
            precut = slot.limit is not None and len(value) > slot.limit + _SLACK
            if precut and slot.limit is not None:
                value = value[: slot.limit + _SLACK]
            parts, rebuild = _url(value) if slot.path[-1] == "url" else _plain(value)
            rebuilds.append((len(texts), len(parts), rebuild, precut))
            texts += [redact_text(part).text for part in parts]
        return cls(data, slots, texts, rebuilds)

    def build(self) -> Activity:
        """The activity with each slot's text cut to its limit."""
        data = self.data
        for slot, (start, count, rebuild, precut) in zip(self.slots, self._rebuilds, strict=True):
            _set(data, slot.path, _cut(rebuild(self.texts[start : start + count]), slot.limit, precut=precut))
        try:
            return Activity.model_validate(data)
        except ValidationError:
            # Pydantic's message quotes the value, which may be text that was never redacted.
            raise RedactionUnavailable("PII redaction is unavailable: the redacted activity is invalid") from None


def _masked(texts: list[str], redactor: Redactor) -> list[str]:
    """`texts` through the redactor; any failure, or the wrong number of texts back, is `RedactionUnavailable`."""
    try:
        masked = redactor(texts)
    except RedactionUnavailable:
        raise
    except Exception as e:
        raise RedactionUnavailable(f"PII redaction is unavailable: the redactor raised {type(e).__name__}") from None
    if not isinstance(masked, list) or len(masked) != len(texts):
        raise RedactionUnavailable("PII redaction is unavailable: the redactor returned the wrong number of texts")
    return masked


def redact_activity(activity: Activity, *, redactor: Redactor | None = None) -> Activity:
    """A copy of `activity` that is safe to send: PII masked in every free-text field, then cut to the server's limits.

    Redacted: the text fields (`requester`, `ask`, `summary`, `outcome`, `escalation_reason`, `output`,
    `input_text`), each reference's `system` and `ref`, the path, query and fragment of `request.url` and each
    reference's `url` (userinfo is dropped), and every key and string in `metadata`. Patterns and rules run first,
    then `redactor`, if given, in one call over every non-empty text. Only fields already set are touched, so an unset
    field stays unset rather than becoming an explicit null, which the API would read as "clear it".

    Raises `RedactionRefused` if an id field (`externalId`, `request.id`, workflow and step ids, tool names, usage
    models) holds an email, phone, card or IBAN number or a national id, or a key (`intent`, workflow and step keys)
    holds PII of any kind; a UUID is never refused. Raises `RedactionUnavailable` if the redactor fails. Neither error
    includes the text. To redact in an async agent, run it in a thread:
    `await asyncio.to_thread(redact_activity, activity, redactor=redactor)`.
    """
    item = ActivityText.of(activity)
    if redactor and (todo := [i for i, text in enumerate(item.texts) if text]):
        for i, text in zip(todo, _masked([item.texts[i] for i in todo], redactor), strict=True):
            item.texts[i] = text
    return item.build()
