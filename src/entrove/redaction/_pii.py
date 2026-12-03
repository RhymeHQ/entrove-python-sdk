"""Pattern-based redaction of contact details and payment numbers, then `_heuristics`' dates of birth, ids and addresses.

Email, IBAN, card and phone are ported from agent-forge `backend/src/lib/pii.ts` and must keep matching exactly what it
matches: the cases in `tests/redaction/fixtures/pii_cases.json` are shared with it. URL and IPv4 are the SDK's own.

Text is normalised first (NFKC, zero-width characters removed), and what is returned is the normalised text with
placeholders in it. UUIDs are set aside before any rule runs and put back after, so nothing inside one is ever masked.
Every pattern does bounded work per position, so redaction time grows linearly with the text.
"""

import re
import unicodedata
from bisect import bisect_left
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from ._heuristics import national_ids, redact_heuristics

type PiiKind = Literal["email", "phone", "card", "iban", "url", "ip", "dob", "id", "address", "code"]


@dataclass(frozen=True)
class Redacted:
    """Text with PII replaced by placeholders, and the kinds that were replaced."""

    text: str
    kinds: frozenset[PiiKind]


_ZERO_WIDTH = re.compile(r"[\u200b-\u200d\u2060\ufeff]")
_UUID = re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}(?![0-9A-Fa-f])")
# Each UUID is swapped for one private-use character, which no rule matches or treats as part of a word.
_TOKEN_BASE = 0xF0000
_TOKEN_MAX = 0xFFFD


def normalise(text: str) -> str:
    """NFKC, without zero-width characters: what every rule matches against."""
    return unicodedata.normalize("NFKC", _ZERO_WIDTH.sub("", text))


def _set_aside_uuids(text: str) -> tuple[str, list[str]]:
    uuids: list[str] = []

    def token(m: re.Match[str]) -> str:
        if len(uuids) >= _TOKEN_MAX:
            return m[0]
        uuids.append(m[0])
        return chr(_TOKEN_BASE + len(uuids) - 1)

    return _UUID.sub(token, text), uuids


_TOKEN = re.compile(f"[{chr(_TOKEN_BASE)}-{chr(_TOKEN_BASE + _TOKEN_MAX - 1)}]")


def _put_back_uuids(text: str, uuids: list[str]) -> str:
    if not uuids:
        return text
    return _TOKEN.sub(lambda m: uuids[i] if (i := ord(m[0]) - _TOKEN_BASE) < len(uuids) else m[0], text)


def _luhn_ok(match: str) -> bool:
    digits = [int(c) for c in match if c.isdigit()]
    total = 0
    for i, d in enumerate(reversed(digits)):
        if i % 2 == 1:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def _iban_ok(match: str) -> bool:
    iban = re.sub(r"[^A-Za-z0-9]", "", match)
    rearranged = iban[4:] + iban[:4]
    return int("".join(str(int(c, 36)) for c in rearranged)) % 97 == 1


type _Span = tuple[int, int]
type _Spans = Callable[[re.Match[str]], list[_Span]]


def _whole(valid: Callable[[str], bool] | None = None) -> _Spans:
    return lambda m: [m.span()] if valid is None or valid(m[0]) else []


def _longest_first(candidates: list[_Span]) -> list[_Span]:
    """Non-overlapping spans, the longest taken first and then the leftmost, in text order."""
    chosen: list[_Span] = []
    for start, end in sorted(candidates, key=lambda s: (s[0] - s[1], s[0])):
        if all(end <= s or start >= e for s, e in chosen):
            chosen.append((start, end))
    return sorted(chosen)


_DIGITS = re.compile(r"\d+")
_ALNUM = re.compile(r"[A-Za-z0-9]+")
_IBAN_START = re.compile(r"[A-Za-z]{2}\d{2}")


def _card_spans(m: re.Match[str]) -> list[_Span]:
    """Within a run of digit groups, every 13–19 digit window from a group's start to a group's end that passes Luhn
    and starts with 2–6, so a card next to a CVV, an expiry or another number is still found."""
    groups = [g.span() for g in _DIGITS.finditer(m.string, m.start(), m.end())]
    candidates: list[_Span] = []
    for i, (start, _) in enumerate(groups):
        if m.string[start] not in "23456":
            continue
        digits = ""
        for s, e in groups[i:]:
            digits += m.string[s:e]
            if len(digits) > 19:
                break
            if len(digits) >= 13 and _luhn_ok(digits):
                candidates.append((start, e))
    return _longest_first(candidates)


def _iban_spans(m: re.Match[str]) -> list[_Span]:
    """Within a run of letter-and-digit groups, every 15–34 character window from a country code and check digits to a
    group's end that passes mod-97, so an IBAN after another token or before more text is still found."""
    ends = [g.end() for g in _ALNUM.finditer(m.string, m.start(), m.end())]
    candidates: list[_Span] = []
    for start in _IBAN_START.finditer(m.string, m.start(), m.end()):
        count, at = 0, start.start()
        for end in ends[bisect_left(ends, start.end()) :]:
            count += sum(c.isalnum() for c in m.string[at:end])
            at = end
            if count > 34:
                break
            if count >= 15 and _iban_ok(m.string[start.start() : end]):
                candidates.append((start.start(), end))
    return _longest_first(candidates)


_OCTET = r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"

# Order matters: an IBAN or card number would otherwise be partly read as a phone number, and an email or URL partly
# read as anything else. re.ASCII keeps \d, \s and \w to ASCII, as in JavaScript; NBSP and the like are spaces by then.
# No pattern can match a placeholder such as `[email]`, so redacting twice changes nothing.
_RULES: list[tuple[PiiKind, re.Pattern[str], _Spans]] = [
    (
        "email",
        re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63}){0,8}\.[A-Za-z]{2,63}", re.ASCII),
        _whole(),
    ),
    # Stops before brackets, so a placeholder inside a URL survives, and never ends on sentence punctuation.
    ("url", re.compile(r"\b(?:https?://|www\.)[^\s<>\"'\[\]]*[^\s<>\"'\[\].,;:!?)]", re.ASCII), _whole()),
    ("ip", re.compile(rf"(?<![\w.]){_OCTET}(?:\.{_OCTET}){{3}}(?!\w|\.\d)", re.ASCII), _whole()),
    # Groups of letters and digits split by one or two spaces or a dash; the IBAN is found inside the run.
    (
        "iban",
        re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{2}\d{2}[A-Za-z0-9]*(?:(?:\s{1,2}|-)[A-Za-z0-9]+)*", re.ASCII),
        _iban_spans,
    ),
    # Groups of digits split by a dot, dash, en dash, or one or two spaces; the card is found inside the run.
    ("card", re.compile(r"(?<![A-Za-z0-9_+])\d+(?:(?:[.\-\u2013]|\s{1,2})\d+)*", re.ASCII), _card_spans),
    # International (`+` or `00`), North American, then national numbers with a trunk 0.
    ("phone", re.compile(r"(?<![\w+])(?:\+|00)\d(?:[\s.()-]{0,2}\d){7,14}(?!\d)", re.ASCII), _whole()),
    ("phone", re.compile(r"(?<![\w+])\(?\d{3}\)?[\s.-]?\d{3}[\s.-]\d{4}(?!\d)", re.ASCII), _whole()),
    ("phone", re.compile(r"(?<![\w+.-])0\d{2,4}[\s-]?\d{3,4}[\s-]?\d{3,4}(?!\d)", re.ASCII), _whole()),
]


def _matches(text: str, pattern: re.Pattern[str], spans: _Spans) -> list[_Span]:
    return [span for m in pattern.finditer(text) for span in spans(m)]


def redact_text(text: str) -> Redacted:
    """Replace contact details, payment numbers, dates of birth, national ids and addresses with their [kind]."""
    text, uuids = _set_aside_uuids(normalise(text))
    kinds: set[PiiKind] = set()
    for kind, pattern, spans in _RULES:
        found = _matches(text, pattern, spans)
        if found:
            kinds.add(kind)
            parts, last = [], 0
            for start, end in found:
                parts += [text[last:start], f"[{kind}]"]
                last = end
            text = "".join(parts) + text[last:]
    text, more = redact_heuristics(text)
    return Redacted(_put_back_uuids(text, uuids), frozenset(kinds | more))


# What can't be masked in an id without breaking it, so an activity with one in an id is not sent.
_UNMASKABLE: set[PiiKind] = {"email", "phone", "card", "iban"}


def holds_unmaskable_pii(text: str) -> bool:
    """Whether an id holds an email, phone, card or IBAN number, or a national id. A UUID never does.

    A match made of digits alone is taken for a numeric ticket or order id, which may happen to pass a Luhn or NIR check
    or look like a national phone number; a phone written with `+`, spaces or dashes still counts.
    """
    text, _ = _set_aside_uuids(normalise(text))
    found = [
        text[start:end]
        for kind, pattern, spans in _RULES
        if kind in _UNMASKABLE
        for start, end in _matches(text, pattern, spans)
    ]
    return any(not match.isdigit() for match in found + national_ids(text))
