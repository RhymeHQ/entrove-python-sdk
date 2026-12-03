"""Pattern-based redaction of contact details and payment numbers, then `_heuristics`' dates of birth, ids and addresses.

Email, IBAN, card and phone are ported from agent-forge `backend/src/lib/pii.ts` and must keep matching exactly what it
matches: the cases in `tests/redaction/fixtures/pii_cases.json` are shared with it. URL and IPv4 are the SDK's own.

Rules match a normalised copy of the text (each code point NFKC-normalised, zero-width characters removed), and each
match is masked at its span in the text as given, so text outside a mask is returned exactly as it was sent. UUIDs are
set aside before any rule runs, so nothing inside one is ever masked, unless it is part of an email address.
Every pattern does bounded work per position, so redaction time grows linearly with the text.
"""

import re
import unicodedata
from bisect import bisect_left
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from ._heuristics import PASSES, national_ids

type PiiKind = Literal["email", "phone", "card", "iban", "url", "ip", "dob", "id", "address", "code"]


@dataclass(frozen=True)
class Redacted:
    """Text with PII replaced by placeholders, and the kinds that were replaced."""

    text: str
    kinds: frozenset[PiiKind]


_ZERO_WIDTH = frozenset("\u200b\u200c\u200d\u2060\ufeff")
_UUID = re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}(?![0-9A-Fa-f])")
# A UUID is matched against as this one private-use character, which no rule matches or treats as part of a word.
_UUID_TOKEN = "\U000f0000"
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63}){0,8}\.[A-Za-z]{2,63}", re.ASCII)


class _Working:
    """The text the rules match against, and for each of its characters the span of the text as given it came from.

    Masks are placeholders here; `result` puts them into the text as given at those spans.
    """

    def __init__(self, given: str) -> None:
        self.given = given
        chars: list[str] = []
        self.spans: list[tuple[int, int]] = []
        for i, c in enumerate(given):
            if c not in _ZERO_WIDTH:
                normal = unicodedata.normalize("NFKC", c)
                chars.append(normal)
                self.spans += [(i, i + 1)] * len(normal)
        self.text = "".join(chars)
        self.mask_ids = [0] * len(self.text)  # which mask a character belongs to; 0 for none
        self._masks = 0
        # A UUID inside an email address stays, so the address is still found.
        emails = [m.span() for m in _EMAIL.finditer(self.text)]
        uuids = [m.span() for m in _UUID.finditer(self.text)]
        self.replace(_UUID_TOKEN, [u for u in uuids if not any(s <= u[0] < e for s, e in emails)], mask=False)

    def replace(self, new: str, found: list[tuple[int, int]], *, mask: bool = True) -> None:
        """Replace each of `found` (sorted, not overlapping) with `new`, mapped to the span its characters came from."""
        if not found:
            return
        text, spans, ids, last = [], [], [], 0
        for start, end in found:
            self._masks += 1
            span = (self.spans[start][0], self.spans[end - 1][1])
            text += [self.text[last:start], new]
            spans += [*self.spans[last:start], *[span] * len(new)]
            ids += [*self.mask_ids[last:start], *[self._masks if mask else 0] * len(new)]
            last = end
        self.text = "".join(text) + self.text[last:]
        self.spans = spans + self.spans[last:]
        self.mask_ids = ids + self.mask_ids[last:]

    def result(self) -> str:
        """The text as given, with each mask's placeholder in place of the span it came from."""
        out: list[str] = []
        upto, k = 0, 0
        while k < len(self.text):
            start, end = self.spans[k]
            if mask := self.mask_ids[k]:
                j = k
                while j < len(self.text) and self.mask_ids[j] == mask:
                    j += 1
                out += [self.given[upto:start], self.text[k:j]]
                upto, k = max(upto, end), j
            else:
                if end > upto:
                    out.append(self.given[upto:end])
                    upto = end
                k += 1
        out.append(self.given[upto:])
        return "".join(out)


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
        _EMAIL,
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


def _redact(text: str, *, heuristics: bool) -> Redacted:
    working = _Working(text)
    kinds: set[PiiKind] = set()
    passes: list[tuple[PiiKind, Callable[[str], list[_Span]]]] = [
        (kind, lambda t, p=pattern, s=spans: _matches(t, p, s)) for kind, pattern, spans in _RULES
    ]
    if heuristics:
        passes += PASSES
    for kind, find in passes:
        if found := find(working.text):
            kinds.add(kind)
            working.replace(f"[{kind}]", found)
    return Redacted(working.result(), frozenset(kinds))


def redact_patterns(text: str) -> Redacted:
    """`redact_text` without the rule-based detectors: the part ported from agent-forge, which must match it."""
    return _redact(text, heuristics=False)


def redact_text(text: str) -> Redacted:
    """Replace contact details, payment numbers, dates of birth, national ids and addresses with their [kind]."""
    return _redact(text, heuristics=True)


# What can't be masked in an id without breaking it, so an activity with one in an id is not sent.
_UNMASKABLE: set[PiiKind] = {"email", "phone", "card", "iban"}


def holds_unmaskable_pii(text: str) -> bool:
    """Whether an id holds an email, phone, card or IBAN number, or a national id. A UUID never does.

    A match made of digits alone is taken for a numeric ticket or order id, which may happen to pass a Luhn or NIR check
    or look like a national phone number; a phone written with `+`, spaces or dashes still counts.
    """
    text = _Working(text).text
    found = [
        text[start:end]
        for kind, pattern, spans in _RULES
        if kind in _UNMASKABLE
        for start, end in _matches(text, pattern, spans)
    ]
    return any(not match.isdigit() for match in found + national_ids(text))
