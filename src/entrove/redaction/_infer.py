"""A mask inferred from a shape's examples alone, and random values drawn from a mask, for a spec without masks.

`infer(examples)` splits each example (NFKC-normalised, a UUID as one `{U:1}`) into separators and runs of letters or
digits. Separators must be the same in every example; each run becomes a literal when it is the same in every example
(letters in two or more, digits in three or more, so a chance match isn't taken for a prefix), a one-character set
when a single letter repeats across examples (`E`, `O`, `E` gives `[EO]`), and otherwise a class over the characters seen
with the shortest to longest length seen. A run whose letters and digits interleave differently across examples is one
class over the whole run. Then each validator that passes every example and is unlikely to by chance is tried, and the
most selective one kept: all examples passing by chance must be under 0.2%, so a Luhn-style check needs three examples
and a date-bearing id two. A mask that would match ordinary words, amounts, short numbers or tiny tokens is refused
(one separator alone doesn't anchor it; a run of 16 or more letters isn't a word): it needs more examples, a literal, a validator or an explicit mask. Errors never quote an example.

`sample(mask, rng)` draws a value a mask matches (and its validator passes), for checking validators here and for the
coverage tests.
"""

from __future__ import annotations

import random
import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise

from ._mask import UUID_TOKEN, VALIDATORS, _elements

MIN_DIGITS = 12  # a bare number shorter than this is an amount, a ticket or an order number as often as PII
MIN_CLASS_CHARS = 4  # characters a mask must take from classes, beyond its literals
_CHANCE = 0.002  # how likely every example may pass a validator by chance, for it to be attached
_SAMPLES = 4000  # values drawn to estimate how often a validator passes by chance
_SPECIAL = set("{}[]?\\")
_UPPER = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_LONG_WORD = 16  # letters in a row that no ordinary word reaches
_SET = 4  # a one-character set this small is as narrow as a literal


class InferError(ValueError):
    """Examples a mask can't safely be inferred from. The message never quotes an example."""


@dataclass(frozen=True)
class Inferred:
    mask: str
    validate: str | None


@dataclass(frozen=True)
class _Part:
    """One piece of a mask: a literal, or a class over `chars` of `low` to `high` characters."""

    mask: str
    chars: frozenset[str] | None  # None for a literal
    low: int


def _runs(segment: str) -> list[str]:
    return re.findall(r"[0-9]+|[A-Za-z]+", segment)


def _tokens(example: str) -> list[str]:
    """Separators (one character each), UUID tokens and runs of ASCII letters and digits."""
    return re.findall(rf"[A-Za-z0-9]+|{UUID_TOKEN}|.", example, re.DOTALL)


def _class(chars: set[str], ignore_case: bool) -> tuple[str, frozenset[str]]:
    digits, upper, lower = (any(test(c) for c in chars) for test in (str.isdigit, str.isupper, str.islower))
    if ignore_case and (upper or lower):
        upper, lower = True, False
    name = {
        (True, False, False): "9",
        (False, True, False): "A",
        (False, False, True): "a",
        (True, True, False): "X",
        (False, True, True): "[A-Za-z]",
        (True, False, True): "[a-z0-9]",
        (True, True, True): "x",
    }[(digits, upper, lower)]
    allowed = set("0123456789") if digits else set()
    allowed |= set(_UPPER) if upper else set()
    allowed |= set(_UPPER.lower()) if lower or (ignore_case and upper) else set()
    return name, frozenset(allowed)


def _column(values: list[str], ignore_case: bool) -> _Part:
    """One aligned run across the examples."""
    keyed = [v.lower() if ignore_case else v for v in values]
    alpha = any(c.isalpha() for v in values for c in v)
    if len(set(keyed)) == 1 and len(values) >= (2 if alpha else 3):
        return _Part(keyed[0] if ignore_case else values[0], None, len(values[0]))
    if alpha and all(len(v) == 1 for v in values) and len(set(keyed)) < len(values) and len(set(keyed)) <= _SET:
        chars = sorted(set(keyed))
        if len(chars) == 1:
            return _Part(chars[0], None, 1)
        return _Part("[" + "".join(chars) + "]", frozenset(chars), 1)
    name, chars = _class({c for v in values for c in v}, ignore_case)
    low, high = min(map(len, values)), max(map(len, values))
    return _Part(f"{{{name}:{low}}}" if low == high else f"{{{name}:{low}-{high}}}", chars, low)


def _segment(values: list[str], ignore_case: bool) -> list[_Part]:
    """A run of letters and digits across the examples: run by run when two or more interleave alike, else whole (one
    example's "Xk2pQ9" says nothing about where its letters and digits fall)."""
    shapes = {tuple(r[0].isdigit() for r in _runs(v)) for v in values}
    if len(shapes) == 1 and len(values) > 1:
        split = [_runs(v) for v in values]
        return [_column([s[i] for s in split], ignore_case) for i in range(len(split[0]))]
    return [_column(values, ignore_case)]


def _normalised(example: str) -> str:
    from ._pii import _Working

    return _Working(example).text


def infer(examples: Sequence[str], *, ignore_case: bool = False, validate: str | None = None) -> Inferred:
    """A mask for `examples` and the validator they all pass, if one is unlikely to by chance (or `validate`)."""
    texts = list(dict.fromkeys(_normalised(e).lower() if ignore_case else _normalised(e) for e in examples))
    tokens = [_tokens(t) for t in texts]
    separators = {tuple(t if not t.isalnum() else "" for t in ts) for ts in tokens}
    if len(separators) != 1:
        raise InferError(
            "the examples differ in their separators or how many parts they have; give a mask (`-?` for an optional"
            " separator) or one shape per format"
        )
    parts: list[_Part] = []
    for i, token in enumerate(tokens[0]):
        if token == UUID_TOKEN:
            parts.append(_Part("{U:1}", frozenset(token), 1))
        elif token.isalnum():
            if not all(ts[i].isascii() for ts in tokens):
                raise InferError("only ASCII letters and digits can be inferred; give a mask")
            parts += _segment([ts[i] for ts in tokens], ignore_case)
        elif not token.isprintable() and token != " ":
            raise InferError("an example holds a control character or line break; give a mask")
        else:
            parts.append(_Part("\\" + token if token in _SPECIAL else token, None, 1))
    mask = "".join(p.mask for p in parts)
    if validate is None:
        validate = _validator(mask, texts, ignore_case)
    _check_broad(parts, validate, len(texts))
    return Inferred(mask, validate)


def _validator(mask: str, texts: list[str], ignore_case: bool) -> str | None:
    """The most selective validator every example passes, if all passing by chance is unlikely."""
    rng = random.Random(0)
    drawn = [sample(mask, rng, ignore_case=ignore_case) for _ in range(_SAMPLES)]
    best: tuple[float, str] | None = None
    for name, check in VALIDATORS.items():
        if all(check(t) for t in texts):
            rate = max(sum(map(check, drawn)), 1) / _SAMPLES
            if rate ** len(texts) <= _CHANCE and rate <= 0.5 and (best is None or rate < best[0]):
                best = (rate, name)
    return best[1] if best else None


def _check_broad(parts: list[_Part], validate: str | None, count: int) -> None:
    """Refuse a mask that would match ordinary words, amounts, dates or short numbers, or a word and a number ("item
    4455"). Only a literal letter or digit, a narrow set, or a run of separators anchors a mask; one separator alone
    doesn't ("{9:2}.{9:2}" is an amount). Unanchored, it needs a run of 16 or more letters or 12 or more digits."""
    if all(p.mask != "{U:1}" for p in parts) and sum(p.low for p in parts if p.chars) < MIN_CLASS_CHARS:
        raise InferError(f"the mask would take fewer than {MIN_CLASS_CHARS} characters; give a mask")
    anchored = any(p.mask == "{U:1}" or any(c.isalnum() for c in (p.chars or p.mask)) for p in parts if _narrow(p))
    # Two or more separators in a row ("/-/", "::") aren't in prose, amounts or dates either.
    anchored |= any(a.chars is None and b.chars is None and " " not in a.mask + b.mask for a, b in pairwise(parts))
    if validate is not None or anchored:
        return
    hint = f"add examples ({count} given) that share a prefix, a validate, or a mask"
    letters = [p for p in parts if p.chars is not None and p.chars & set(_UPPER + _UPPER.lower())]
    digits = sum(p.low for p in parts if p.chars is not None and p.chars <= set("0123456789"))
    if any(p.low >= _LONG_WORD for p in letters) or digits >= MIN_DIGITS:
        return
    if not digits:
        raise InferError(f"the mask would match ordinary words; {hint}")
    if not letters:
        raise InferError(f"the mask would match amounts, dates and numbers of fewer than {MIN_DIGITS} digits; {hint}")
    raise InferError(f"the mask would match a word and a number, such as a year or an amount; {hint}")


def _narrow(part: _Part) -> bool:
    return part.chars is None or len(part.chars) <= _SET


def sample(mask: str, rng: random.Random, *, ignore_case: bool = False, validate: str | None = None) -> str:
    """A random value `mask` matches as written (one `{U:1}` as a UUID) and `validate`, if given, passes."""
    elements = _elements(mask)
    check = VALIDATORS[validate] if validate else None
    for _ in range(20_000):
        out: list[str] = []
        for element in elements:
            if element.chars == {UUID_TOKEN}:
                out.append(str(uuid.UUID(int=rng.getrandbits(128), version=4)))
                continue
            chars = sorted(element.chars - {"\t"})
            out += [rng.choice(chars) for _ in range(rng.randint(element.low, element.high))]
        value = "".join(c.swapcase() if ignore_case and rng.random() < 0.5 else c for c in out)
        if check is None or check(value):
            return value
    raise InferError("no value of the mask passes its validator")
