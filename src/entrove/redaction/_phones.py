"""National phone numbers, checked against the numbering plans of a spec's regions: no model, no metadata download.

The built-in rules in `_pii` find international numbers (`+` or `00`), North American ones, and national numbers with
a trunk 0 in a few groupings. This finds the rest: a run of digit groups is a phone number when its digits fit one of
the regions' plans (length and leading digits, after a trunk prefix where the region has one) and either it is written
in groups ("27 89 93 16", "602-698-042", "(020) 7946 0942") or a phone word comes shortly before it on its line
("Tlf. 27899316", "call me on 27899316"). After a phone noun ("Tlf.", "mobile"), any 7 to 15 digits are taken,
valid or not. Dates, year ranges, opening hours, decimals, amounts, order and ticket numbers, and numbers inside
longer tokens are never phone numbers.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from ._ids import after_ticket_word, amount


@dataclass(frozen=True)
class _Plan:
    trunk: str  # the national trunk prefix, or "" where numbers are dialled without one
    lengths: tuple[int, ...]  # digits after the trunk prefix
    leading: str  # characters the first of those digits may be


# National significant numbers, simplified to what tells a phone number from another number.
PLANS: dict[str, _Plan] = {
    "DK": _Plan("", (8,), "23456789"),
    "NO": _Plan("", (8,), "234579"),
    "SE": _Plan("0", (7, 8, 9), "123456789"),
    "FI": _Plan("0", (6, 7, 8, 9, 10), "123456789"),
    "GB": _Plan("0", (9, 10), "123578"),
    "IE": _Plan("0", (7, 8, 9), "12456789"),
    "DE": _Plan("0", (6, 7, 8, 9, 10, 11), "123456789"),
    "AT": _Plan("0", (7, 8, 9, 10, 11, 12), "123456789"),
    "CH": _Plan("0", (9,), "123456789"),
    "FR": _Plan("0", (9,), "123456789"),
    "BE": _Plan("0", (8, 9), "123456789"),
    "NL": _Plan("0", (9,), "123456789"),
    "LU": _Plan("", (6, 8, 9), "23469"),
    "ES": _Plan("", (9,), "6789"),
    "PT": _Plan("", (9,), "29"),
    "IT": _Plan("", (9, 10, 11), "03"),
    "PL": _Plan("", (9,), "123456789"),
    "US": _Plan("1", (10,), "23456789"),
    "CA": _Plan("1", (10,), "23456789"),
}

# Groups of digits split by one or two spaces, or by a dot, dash or slash (no spaces round it, so "1234 / 5678" is two
# numbers); a group may sit in brackets, and a "(0)" trunk may follow an area code. Bounded: at most eight groups of at
# most 12 digits.
_GROUP = r"(?:\(\d{1,5}\)|\d{1,12})"
_SEP = r"(?:[ \t]{1,2}|[./-])"
_RUN = re.compile(rf"(?<![\w+./:#$€£@,-]){_GROUP}(?:{_SEP}?\(0\))?(?:{_SEP}{_GROUP}){{0,7}}(?![\w/]|[.,:-]\d)")
# Not phone numbers, whatever their digits: dates (also spaced, "27 10 2026"), year ranges ("2024-2025"), opening
# hours ("08.00-16.00") and decimals ("55.676098").
_NOT_A_PHONE = re.compile(
    r"\d{1,2}[ ./-]\d{1,2}[ ./-](?:\d{4}|\d{2})|\d{4}[./-]\d{1,2}[./-]\d{1,2}|(?:19|20)\d\d-(?:19|20)\d\d"
    r"|\d{1,2}[.:]\d{2}-\d{1,2}[.:]\d{2}|\d{1,3}\.\d{1,12}"
)
# Nouns, after which any 7 to 15 digits are a phone number; and verbs, everyday in support ("I called about order
# …"), after which the number must also fit a region's plan.
_PHONE_NOUNS = (
    r"phone|tel|tlf|telephone|telefon|telefono|teléfono|telefoon|téléphone|telefonnummer|telefonnr|tlfnr|mobile|mob"
    r"|mobil|mobiel|móvil|movil|portable|cell|cellphone|handy|gsm|whatsapp|komórka|numer\s+tel(?:efonu)?|nr\s+tel"
)
_PHONE_VERBS = (
    r"sms|call|called|calling|ring|ringe|ringer|anrufen|erreichen|erreichbar|bellen|gebeld|joindre|appeler|appelez"
    r"|llamar|llamarme|llamadme|llámame|llámenos|contacto|dzwonić|zadzwoń"
)
# Not inside a placeholder: "[phone]" earlier on the line is no phone word.
_PHONE_WORD = re.compile(rf"(?<![^\W_])(?<!\[)(?:(?P<noun>(?i:{_PHONE_NOUNS}))|(?i:{_PHONE_VERBS}))(?![^\W_])")
_LOOK_BACK = 48  # characters before a number, on its line, where a phone word counts
# Between a phone noun and a number right after it: "Tlf. ", "Tel.: ", "phone is ", "Tel nr ", "telefon (". Not a
# preposition: "a phone on 27-10-2026" is a date.
_GAP = r"[ \t.:#=(–—-]"
_NEXT = re.compile(
    rf"{_GAP}{{0,4}}(?:(?i:nr|no|number|nummer|numer|numero|número|is|er|ist|est|es|jest)\.?{_GAP}{{1,4}})?"
)


def _valid(digits: str, regions: tuple[str, ...]) -> bool:
    for region in regions:
        plan = PLANS[region]
        national = digits
        if plan.trunk:
            if not digits.startswith(plan.trunk):
                continue
            national = digits[len(plan.trunk) :]
        if len(national) in plan.lengths and national[:1] in plan.leading:
            return True
    return False


def _cue(text: str, start: int) -> str | None:
    """The last phone word shortly before `start` on its line: "noun_next" right before it, "noun", "verb" or None."""
    line_start = max(text.rfind("\n", max(0, start - _LOOK_BACK), start) + 1, start - _LOOK_BACK)
    cues = list(_PHONE_WORD.finditer(text, line_start, start))
    if not cues:
        return None
    if not cues[-1]["noun"]:
        return "verb"
    return "noun_next" if _NEXT.fullmatch(text, cues[-1].end(), start) else "noun"


def phone_finder(regions: tuple[str, ...]) -> Callable[[str], list[tuple[int, int]]]:
    """The pass that finds national phone numbers for `regions` (ISO codes in `PLANS`)."""

    def find(text: str) -> list[tuple[int, int]]:
        spans: list[tuple[int, int]] = []
        for m in _RUN.finditer(text):
            run = m[0]
            digits = re.sub(r"\D", "", run.replace("(0)", "", 1) if "(0)" in run[2:] else run)
            cue = _cue(text, m.start())
            if not 7 <= len(digits) <= 15 or (cue != "noun_next" and _NOT_A_PHONE.fullmatch(run)):
                continue  # right after "Tlf." a phone number written like a date ("27 89 9316") is still one
            if amount(text, *m.span()) or after_ticket_word(text, m):
                continue
            valid = _valid(digits, regions)
            grouped = len(re.findall(r"\d+", run)) > 1
            if cue in ("noun", "noun_next") or (valid and (cue == "verb" or (grouped and len(digits) >= 8))):
                spans.append(m.span())
        return spans

    return find
