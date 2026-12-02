"""Pattern-based redaction of contact details and payment numbers, then `_heuristics`' dates of birth, ids and addresses.

Email, IBAN, card and phone are ported from agent-forge `backend/src/lib/pii.ts` and must keep matching exactly what it
matches: the cases in `tests/redaction/fixtures/pii_cases.json` are shared with it. URL and IPv4 are the SDK's own.
"""

import re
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


def _luhn_ok(match: str) -> bool:
    digits = [int(c) for c in match if c.isdigit()]
    total = 0
    for i, d in enumerate(reversed(digits)):
        if i % 2 == 1:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def _iban_ok(match: str) -> bool:
    iban = match.replace(" ", "")
    rearranged = iban[4:] + iban[:4]
    return int("".join(str(int(c, 36)) for c in rearranged)) % 97 == 1


_OCTET = r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"

# Order matters: an IBAN or card number would otherwise be partly read as a phone number, and an email or URL partly
# read as anything else. re.ASCII keeps \d and \w to ASCII, as in JavaScript. No pattern can match a placeholder such
# as `[email]`, so redacting twice changes nothing.
_RULES: list[tuple[PiiKind, re.Pattern[str], Callable[[str], bool] | None]] = [
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}", re.ASCII), None),
    # Stops before brackets, so a placeholder inside a URL survives, and never ends on sentence punctuation.
    ("url", re.compile(r"\b(?:https?://|www\.)[^\s<>\"'\[\]]*[^\s<>\"'\[\].,;:!?)]", re.ASCII), None),
    ("ip", re.compile(rf"(?<![\w.]){_OCTET}(?:\.{_OCTET}){{3}}(?!\w|\.\d)", re.ASCII), None),
    (
        "iban",
        re.compile(r"(?<![A-Za-z0-9])[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?(?![A-Za-z0-9])", re.ASCII),
        _iban_ok,
    ),
    ("card", re.compile(r"(?<![\w-])[2-6](?:[ -]?\d){13,18}(?!\d)", re.ASCII), _luhn_ok),
    # International, North American, then national numbers with a trunk 0.
    ("phone", re.compile(r"(?<![\w+])\+\d(?:[ .()-]{0,2}\d){7,14}(?!\d)", re.ASCII), None),
    ("phone", re.compile(r"(?<![\w+])\(?\d{3}\)?[ .-]?\d{3}[ .-]\d{4}(?!\d)", re.ASCII), None),
    ("phone", re.compile(r"(?<![\w+.-])0\d{2,4}[ -]?\d{3,4}[ -]?\d{3,4}(?!\d)", re.ASCII), None),
]


def redact_text(text: str) -> Redacted:
    """Replace contact details, payment numbers, dates of birth, national ids and addresses with their [kind]."""
    kinds: set[PiiKind] = set()
    for kind, pattern, valid in _RULES:

        def replace(match: re.Match[str], kind: PiiKind = kind, valid: Callable[[str], bool] | None = valid) -> str:
            if valid and not valid(match[0]):
                return match[0]
            kinds.add(kind)
            return f"[{kind}]"

        text = pattern.sub(replace, text)
    text, found = redact_heuristics(text)
    return Redacted(text, frozenset(kinds | found))


# What can't be masked in an id without breaking it, so an activity with one in an id is not sent.
_UNMASKABLE: set[PiiKind] = {"email", "phone", "card", "iban"}


def holds_unmaskable_pii(text: str) -> bool:
    """Whether an id holds an email, phone, card or IBAN number, or a national id.

    A match made of digits alone is taken for a numeric ticket or order id, which may happen to pass a Luhn or NIR check
    or look like a national phone number; a phone written with `+`, spaces or dashes still counts.
    """
    found = [
        m[0]
        for kind, pattern, valid in _RULES
        if kind in _UNMASKABLE
        for m in pattern.finditer(text)
        if valid is None or valid(m[0])
    ]
    return any(not match.isdigit() for match in found + national_ids(text))
