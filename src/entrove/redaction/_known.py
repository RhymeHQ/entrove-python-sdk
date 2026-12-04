"""Known values: PII the caller already holds, such as the requester's name and email, masked wherever they appear.

Matching folds case and accents after the NFKC normalisation `_pii` does, so "José" matches "JOSE" and "jose". A name
also matches each of its parts ("Jane", "Doe", and "Mary" and "Jane" of "Mary-Jane"), with a genitive `s` ("Janes")
or `'s` after it, which stays outside the mask. A name or part shorter than four letters ("An", "Do") or that is also a
common word ("Will", "Rose") is only matched capitalised. Values are never logged and never appear in an error.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from functools import cache

from ._heuristics import outside_placeholders

type _Span = tuple[int, int]
type Find = Callable[[str], list[_Span]]

# Particles and titles that aren't a name on their own.
_PARTICLES = frozenset(
    "van von der den de del della di da du la le los las bin al el ter ten mr mrs ms miss dr herr frau mme mlle".split()
)
# First names and surnames that are also everyday words in the languages the SDK sees: matched only capitalised.
_COMMON = frozenset(
    """
    will may june april august mark bill rose grace hope joy faith frank sunny art page king love young white black brown
    green long little rich park hill wood field banks case summer winter dawn eve ray chase drew pat sue gay hunter
    baker cook smith miller fisher taylor wolf fox bird stone lane price
    """.split()
)
_MAX_VALUES = 200  # per kind
_MAX_LENGTH = 200  # characters per value


# Letters that carry no combining mark to drop, folded by hand: "Søren" matches "Soren".
_LETTERS = str.maketrans({"ø": "o", "æ": "ae", "œ": "oe", "ł": "l", "đ": "d", "ð": "d", "þ": "th", "ı": "i"})


def fold(text: str) -> tuple[str, list[int]]:
    """`text` case- and accent-folded, and for each folded character the index in `text` it came from."""
    if text.isascii():
        return text.lower(), list(range(len(text)))
    out: list[str] = []
    origin: list[int] = []
    for i, c in enumerate(text):
        folded = c.lower() if c.isascii() else _fold_char(c)
        out.append(folded)
        origin += [i] * len(folded)
    return "".join(out), origin


@cache
def _fold_char(c: str) -> str:
    bare = "".join(ch for ch in unicodedata.normalize("NFD", c) if not unicodedata.combining(ch))
    return bare.casefold().translate(_LETTERS)


def _folded_value(value: str) -> str:
    return " ".join(fold(unicodedata.normalize("NFKC", value))[0].split())


def _name_parts(value: str) -> set[str]:
    parts: set[str] = set()
    for word in value.split(" "):
        for part in {word, *word.split("-")}:
            if len(part.strip(".")) >= 2 and part not in _PARTICLES:
                parts.add(part)
    return parts


def _alternation(values: Iterable[str]) -> str:
    # Longest first, so "jane doe" is taken before "jane"; a space in a value matches any run of whitespace.
    return "|".join(r"\s{1,8}".join(map(re.escape, v.split(" "))) for v in sorted(values, key=lambda v: (-len(v), v)))


def _needs_capital(folded: str, common: frozenset[str] = frozenset()) -> bool:
    """A short name ("An", "Do", "Tô") or one that is also a common word is only taken when written capitalised."""
    bare = folded[:-1] if folded.endswith("s") and folded[:-1] in _COMMON | common else folded
    return len(bare) < 4 or bare in _COMMON or bare in common


def _pattern(values: set[str], suffix: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![^\W_])(?:{_alternation(values)}){suffix}(?![^\W_])")


def name_finder(values: set[str], *, parts: bool = True, capital_only: frozenset[str] = frozenset()) -> Find:
    """Finds folded `values` (and, with `parts`, each of their parts) as names: with a genitive `s` after them, which
    stays outside the span ("[name]s"), and only capitalised when short, common or in `capital_only`."""
    values = {v for v in values if sum(c.isalnum() for c in v) >= 2}
    if parts:
        values |= {p for v in values for p in _name_parts(v)}
    pattern = _pattern(values, r"s?") if values else None

    def find(text: str) -> list[_Span]:
        if pattern is None:
            return []
        folded_text, origin = fold(text)
        spans: list[_Span] = []
        for m in pattern.finditer(folded_text):
            matched = m[0]
            if matched not in values and matched[:-1] in values:  # "Janes": the genitive s stays
                matched = matched[:-1]
            start, end = origin[m.start()], origin[m.start() + len(matched) - 1] + 1
            while end < len(text) and unicodedata.combining(text[end]):  # "José" written with a combining accent
                end += 1
            if _needs_capital(matched, capital_only) and not text[start].isupper():
                continue
            spans.append((start, end))
        return outside_placeholders(text, spans)

    return find


def _finder(kind: str, values: list[str]) -> Find | None:
    folded = {v for v in (_folded_value(v) for v in values) if sum(c.isalnum() for c in v) >= 2}
    if not folded:
        return None
    if kind == "name":
        return name_finder(folded)
    pattern = _pattern(folded, "")

    def find(text: str) -> list[_Span]:
        folded_text, origin = fold(text)
        spans: list[_Span] = []
        for m in pattern.finditer(folded_text):
            start, end = origin[m.start()], origin[m.end() - 1] + 1
            while end < len(text) and unicodedata.combining(text[end]):  # an accent written as a combining mark
                end += 1
            spans.append((start, end))
        return outside_placeholders(text, spans)

    return find


def compile_known(known: Mapping[str, Iterable[str]], kinds: frozenset[str]) -> list[tuple[str, Find]]:
    """A pass per kind that masks its known values. Raises `TypeError` or `ValueError` naming the kind, not a value."""
    if not isinstance(known, Mapping):
        raise TypeError("known maps a kind to a list of strings")
    passes: list[tuple[str, Find]] = []
    for kind, values in known.items():
        if not isinstance(kind, str) or kind not in kinds:
            # Never the key itself: a mapping written the wrong way round has a value there.
            raise ValueError(f"known has a key that isn't a kind; use one of {sorted(kinds)}")
        if isinstance(values, str) or not isinstance(values, Iterable):
            raise TypeError(f"known[{kind!r}] is a list of strings")
        values = list(values)
        if not all(isinstance(v, str) for v in values):
            raise TypeError(f"known[{kind!r}] is a list of strings")
        if len(values) > _MAX_VALUES or any(len(v) > _MAX_LENGTH for v in values):
            raise ValueError(f"known[{kind!r}] holds at most {_MAX_VALUES} values of {_MAX_LENGTH} characters")
        if find := _finder(kind, values):
            passes.append((kind, find))
    return passes
