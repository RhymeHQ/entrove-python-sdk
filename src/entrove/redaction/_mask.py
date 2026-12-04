"""The mask language a redaction spec describes a format in, compiled to a bounded pattern, and its validators.

A mask is literal characters plus classes with a length:
- `{9:4}` four digits, `{A:2-3}` two or three capitals, `{a:n}` lowercase, `{X:n}` capitals or digits, `{x:n}` letters
  or digits, `{[0-9A-HJKMNP-TV-Z]:26}` a bracket set, `{U:1}` one UUID;
- `[EO]` one character of a set, and `?` after a literal or a set to make it optional: `{9:6}-?{9:4}`;
- `\\` before a character to take it literally. A literal space matches one space or tab.

There is no raw regex. Each class has a fixed upper bound, and a run of neighbouring classes that share characters, and
so can trade characters when a match is retried, may only have so many ways to split, so a compiled mask does bounded
work at each position, like the SDK's own rules.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

# A UUID is matched against as this one character; see `_pii._Working`.
UUID_TOKEN = "\U000f0000"

MAX_MASK = 200  # characters in the mask as written
MAX_COUNT = 64  # the upper bound on one class
MAX_LENGTH = 128  # the longest text a mask can match
MAX_SPLITS = 4096  # ways a run of overlapping elements can split a match

_CLASSES = {"9": "0-9", "A": "A-Z", "a": "a-z", "X": "A-Z0-9", "x": "A-Za-z0-9"}
_SET_ITEM = re.compile(r"[A-Za-z0-9](?:-[A-Za-z0-9])?|[ ._:/#+-]")
_SPECIAL = set("{}[]?\\")


class MaskError(ValueError):
    """A mask that can't be compiled; the message names the problem, never the text it was meant to match."""


@dataclass(frozen=True)
class _Element:
    regex: str
    chars: frozenset[str]
    low: int
    high: int


def _set_chars(body: str) -> tuple[str, frozenset[str]]:
    """A bracket set's body as a regex set and the characters it holds. Ranges join two letters or two digits."""
    if not body:
        raise MaskError("empty character set")
    chars: set[str] = set()
    at = 0
    for item in _SET_ITEM.finditer(body):
        if item.start() != at:
            break
        at = item.end()
        first, last = item[0][0], item[0][-1]
        if len(item[0]) == 3 and not (
            first <= last and first.isdigit() == last.isdigit() and first.isupper() == last.isupper()
        ):
            raise MaskError(f"bad range in character set: {item[0]}")
        chars |= {chr(c) for c in range(ord(first), ord(last) + 1)}
    if at != len(body):
        raise MaskError("a character set holds only letters, digits, ranges of them, and . _ : / # + - or a space")
    return "[" + "".join(re.escape(c) for c in sorted(chars)) + "]", frozenset(chars)


def _class(spec: str) -> tuple[str, frozenset[str], bool]:
    """A class inside `{...}`: its regex, its characters, and whether it is the UUID class."""
    if spec == "U":
        return re.escape(UUID_TOKEN), frozenset(UUID_TOKEN), True
    if spec in _CLASSES or (spec.startswith("[") and spec.endswith("]")):
        regex, chars = _set_chars(_CLASSES.get(spec) or spec[1:-1])
        return regex, chars, False
    raise MaskError("unknown class: use 9, A, a, X, x, U or a [set]")


def _elements(mask: str) -> list[_Element]:
    elements: list[_Element] = []
    i = 0
    while i < len(mask):
        c = mask[i]
        if c == "{":
            end = mask.find("}", i)
            if end < 0:
                raise MaskError("unclosed {")
            spec, colon, count = mask[i + 1 : end].rpartition(":")
            bounds = re.fullmatch(r"(\d{1,3})(?:-(\d{1,3}))?", count)
            if not colon or not bounds:
                raise MaskError("a class is written {class:n} or {class:min-max}")
            low, high = int(bounds[1]), int(bounds[2] or bounds[1])
            regex, chars, uuid = _class(spec)
            if not 0 <= low <= high or high < 1 or high > MAX_COUNT or (uuid and (low, high) != (1, 1)):
                raise MaskError(f"bad count {count}: 0 <= min <= max, 1 <= max <= {MAX_COUNT}, and U takes 1")
            elements.append(_Element(regex + (f"{{{low}}}" if low == high else f"{{{low},{high}}}"), chars, low, high))
            i = end + 1
            continue
        if c == "[":
            end = mask.find("]", i)
            if end < 0:
                raise MaskError("unclosed [")
            regex, chars = _set_chars(mask[i + 1 : end])
            elements.append(_Element(regex, chars, 1, 1))
            i = end + 1
        elif c == "\\":
            if i + 1 == len(mask):
                raise MaskError("\\ at the end")
            elements.append(_literal(mask[i + 1]))
            i += 2
        elif c == "?":
            if not elements or elements[-1].low != 1 or elements[-1].high != 1 or elements[-1].regex.endswith("}"):
                raise MaskError("? follows a literal or a [set]")
            last = elements.pop()
            elements.append(_Element(f"(?:{last.regex})?", last.chars, 0, 1))
            i += 1
        elif c in _SPECIAL:
            raise MaskError(f"unescaped {c}")
        else:
            elements.append(_literal(c))
            i += 1
    return elements


def _literal(c: str) -> _Element:
    if c in "[]" or unicodedata.category(c).startswith("C"):
        raise MaskError("brackets and control characters can't be literals")
    if c == " ":
        return _Element("[ \t]", frozenset(" \t"), 1, 1)
    return _Element(re.escape(c), frozenset(c), 1, 1)


def _splits(elements: list[_Element], ignore_case: bool) -> int:
    """An upper bound on the ways the whole mask can split one match, which is what a failing match retries.

    A run is a stretch of neighbouring elements that can trade characters: each shares one with the run's characters
    before it, and an element that may match nothing passes the run's characters on, as its neighbours then touch. A
    run with one variable-length element splits a given stretch one way only; a run with more splits it as many ways
    as the product of their ranges. Runs retry independently of each other, so their counts multiply.
    """
    total, run, variable, reach = 1, 1, 0, frozenset[str]()
    for element in elements:
        chars = frozenset(c.lower() for c in element.chars) if ignore_case else element.chars
        width = element.high - element.low + 1
        if not chars & reach and element.low > 0:  # one that may match nothing joins: its neighbours may touch
            total *= run if variable > 1 else 1
            run, variable, reach = 1, 0, frozenset[str]()
        run, variable = run * width, variable + (width > 1)
        reach = reach | chars if element.low == 0 else chars | (reach if width > 1 and chars & reach else frozenset())
    return total * (run if variable > 1 else 1)


@dataclass(frozen=True)
class Mask:
    """A compiled mask. `regex` matches the format alone; `pattern` matches it as a whole token."""

    regex: str
    pattern: re.Pattern[str]


def compile_mask(mask: str, *, ignore_case: bool = False, value: bool = False) -> Mask:
    """Compile `mask`. A token can't touch a letter or digit on either side, or sit inside a number such as `1.5`.

    A `value` mask, for a keyword window, also can't touch a word, path, id or placeholder, as `_heuristics` values can't;
    a closing bracket after it is fine, as in "[PIN 4821]", since a placeholder is never one opened before it.
    """
    if not isinstance(mask, str) or not mask:
        raise MaskError("a mask is a non-empty string")
    if len(mask) > MAX_MASK:
        raise MaskError(f"a mask is at most {MAX_MASK} characters")
    elements = _elements(mask)
    if sum(e.high for e in elements) > MAX_LENGTH:
        raise MaskError(f"a mask matches at most {MAX_LENGTH} characters")
    if sum(e.low for e in elements) < 2:
        raise MaskError("a mask must match at least 2 characters")
    if _splits(elements, ignore_case) > MAX_SPLITS:
        raise MaskError("neighbouring classes that share characters have too many ways to split a match; fix a length")
    regex = "".join(e.regex for e in elements)
    if value:
        token = rf"(?<![\w\[\]./:@#$€£+-])(?:{regex})(?![\w-])(?![.,:/@]\w)"
    else:
        token = rf"(?<![^\W_])(?<!\d[.,])(?:{regex})(?![^\W_])(?![.,]\d)"
    return Mask(regex, re.compile(token, re.IGNORECASE if ignore_case else 0))


# --- validators ---------------------------------------------------------------------------------------------------


def _digits(value: str) -> list[int]:
    return [int(c) for c in value if c.isdigit()]


def luhn(value: str) -> bool:
    total = 0
    for i, d in enumerate(reversed(_digits(value))):
        total += (d * 2 - 9 if d > 4 else d * 2) if i % 2 else d
    return total % 10 == 0


def mod97(value: str) -> bool:
    """ISO 7064 MOD 97-10 over the letters (A=10 … Z=35) and digits as written: IBAN-style, without the move."""
    alnum = [c for c in value.upper() if c.isascii() and c.isalnum()]
    return bool(alnum) and int("".join(str(int(c, 36)) for c in alnum)) % 97 == 1


def mod11(value: str) -> bool:
    """The last digit is the check digit; the others are weighted 2, 3, … 7, 2, … from the right (ISO 7064 style).

    A remainder of 0 gives check digit 0, of 1 is never valid, and otherwise the check digit is 11 − remainder.
    """
    digits = _digits(value)
    if len(digits) < 2:
        return False
    total = sum(d * (2 + i % 6) for i, d in enumerate(reversed(digits[:-1])))
    remainder = total % 11
    return remainder != 1 and (0 if remainder == 0 else 11 - remainder) == digits[-1]


def _real_date(year: int, month: int, day: int) -> bool:
    try:
        date(year, month, day)
    except ValueError:
        return False
    return True


def dk_cpr(value: str) -> bool:
    """A Danish CPR number: a real DDMMYY birth date, the century read from the seventh digit. No mod 11: since 2007
    not every number passes it."""
    d = _digits(value)
    if len(d) != 10:
        return False
    day, month, yy, seventh = d[0] * 10 + d[1], d[2] * 10 + d[3], d[4] * 10 + d[5], d[6]
    if seventh <= 3:
        century = 1900
    elif seventh in (4, 9):
        century = 2000 if yy <= 36 else 1900
    else:
        century = 2000 if yy <= 57 else 1800
    return _real_date(century + yy, month, day)


def se_personnummer(value: str) -> bool:
    """A Swedish personnummer or samordningsnummer (day + 60), 10 or 12 digits: a real date and Luhn on the last ten."""
    d = _digits(value)
    if len(d) not in (10, 12):
        return False
    ten = d[-10:]
    day = ten[4] * 10 + ten[5]
    year = (d[0] * 1000 + d[1] * 100 + d[2] * 10 + d[3]) if len(d) == 12 else 2000 + ten[0] * 10 + ten[1]
    return _real_date(year, ten[2] * 10 + ten[3], day - 60 if day > 60 else day) and luhn("".join(map(str, ten)))


def pl_pesel(value: str) -> bool:
    """A Polish PESEL: 11 digits, a real date with the century in the month, and the 1-3-7-9 checksum."""
    d = _digits(value)
    if len(d) != 11:
        return False
    if (10 - sum(x * w for x, w in zip(d[:10], [1, 3, 7, 9, 1, 3, 7, 9, 1, 3], strict=True)) % 10) % 10 != d[10]:
        return False
    month = d[2] * 10 + d[3]
    century = {0: 1900, 1: 2000, 2: 2100, 3: 2200, 4: 1800}[month // 20]
    return _real_date(century + d[0] * 10 + d[1], month % 20, d[4] * 10 + d[5])


def nl_bsn(value: str) -> bool:
    """A Dutch BSN: 9 digits passing the eleven test (weights 9 … 2, then −1), not all zeros."""
    d = _digits(value)
    if len(d) != 9 or not any(d):
        return False
    return (sum(x * w for x, w in zip(d, [9, 8, 7, 6, 5, 4, 3, 2, -1], strict=True))) % 11 == 0


def de_steuer_id(value: str) -> bool:
    """A German Steuer-ID: 11 digits, no leading 0, one digit of the first ten written two or three times (and no other
    repeated), and an ISO 7064 MOD 11,10 check digit."""
    d = _digits(value)
    if len(d) != 11 or d[0] == 0:
        return False
    counts = sorted((d[:10].count(x) for x in set(d[:10])), reverse=True)
    if counts[0] not in (2, 3) or (len(counts) > 1 and counts[1] > 1):
        return False
    product = 10
    for x in d[:10]:
        total = (x + product) % 10 or 10
        product = total * 2 % 11
    return (11 - product) % 10 == d[10]


def fr_nir(value: str) -> bool:
    """A French NIR (numéro de sécurité sociale): sex 1/2 (or 3, 4, 7, 8), 12 more digits with Corsica's 2A/2B, then a
    key of 97 − (number mod 97)."""
    body = re.sub(r"[^0-9AB]", "", value.upper())
    if len(body) != 15 or body[0] not in "123478":
        return False
    number = body[:13].replace("2A", "19").replace("2B", "18")
    return number.isdigit() and body[13:].isdigit() and 97 - int(number) % 97 == int(body[13:])


VALIDATORS: dict[str, Callable[[str], bool]] = {
    "luhn": luhn,
    "mod97": mod97,
    "mod11": mod11,
    "dk_cpr": dk_cpr,
    "se_personnummer": se_personnummer,
    "pl_pesel": pl_pesel,
    "nl_bsn": nl_bsn,
    "de_steuer_id": de_steuer_id,
    "fr_nir": fr_nir,
}
