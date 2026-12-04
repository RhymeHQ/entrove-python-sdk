"""Tokens that are PII by how they are built, not by a keyword: handles made from a name, and random-looking codes.

- A handle holds a name the text already gives (a known name, or one the name passes found) glued to digits, a dot or
  an underscore ("janed84", "jan.kowalski", "pixel_jane3"), or to another part or an initial ("doej", "janedoe").
  Safe for any client: it needs a name already held, of four letters or more and not an everyday word.
- A random-looking token: 8–64 letters and digits, at least two of each, that switch between letters and digits three
  times or more ("k3j9x2m1p0", "7QX4M2KD9R"), or twice in one case and ten long ("sa424jnhxk"), standing alone: not
  part of a dashed, dotted or slashed id, a path, an address or a placeholder, not an ISO timestamp, not right after an
  order, ticket, product or error word, not a size or duration ("30x40x50cm"), and not everyday words and numbers
  ("summer2024winter"). A word with a number ("summer2024",
  "iPhone15Pro") switches fewer times.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable

from ._ids import after_ticket_word
from ._known import fold
from ._names import word_names

type Span = tuple[int, int]
type Find = Callable[[str], list[Span]]

_NAME_PART = re.compile(r"[^\W\d_]{2,}")
_LETTERS = re.compile(r"[^\W\d_]+")
# A run of letters, digits, ".", "_", "-" and `[name]` placeholders, not inside a path, address or other placeholder.
_RUN = re.compile(r"(?<![\w@/#:.\[\]-])(?:\[name\]|[\w.-])+")
_EDGES = "._-"
_PLACEHOLDER = "[name]"


def handle_finder(names: Iterable[str], common: frozenset[str]) -> Find:
    """Finds handles built from `names` (as written or folded):
    - a part of four letters or more that isn't in `common`, with digits, "." or "_" in the token, as a whole run of
      letters or with an initial or two ("janed84", "pixel_jane3", "jan.kowalski"; not "balance_due" for Alan);
    - two parts of one name, or one and the other's initial, run together, with any digits or separators ("doejane",
      "jackb75", "weih83", "obrienf"): five letters or more, or four with digits, and not a word in `common`.
    A `[name]` mask is part of one when glued to digits ("[name]84"), to another mask by "." or "_" ("[name].[name]"),
    or to lowercase letters by ".", "_" or "-" ("jan.[name]", "pixel_[name]", "[name]-doe"); not "[name]-[name]",
    "[name]s" or "Mr.[name]"."""
    strong: set[str] = set()
    combined: set[str] = set()
    for name in names:
        pieces = {fold(p)[0] for p in _NAME_PART.findall(name)}
        pieces |= {"".join(c for c in fold(w)[0] if c.isalpha()) for w in name.split()}  # "O'Brien", "Jae-won"
        pieces = {p for p in pieces if len(p) >= 2}
        strong |= {p for p in pieces if len(p) >= 4 and p not in common}
        for a in pieces:
            for b in pieces - {a}:
                combined |= {a + b, a + b[0], a[0] + b}
    combined = {c for c in combined if len(c) >= 4 and c not in common}

    def built(token: str) -> bool:
        folded = fold(token)[0]
        digits = any(c.isdigit() for c in token)
        core = "".join(c for c in folded if c.isalpha())
        if core in combined and (digits or len(core) >= 5):
            return True
        if not digits and not any(c in "._" for c in token):
            return False
        # The part is a whole letter run ("pixel_jane3", "jan.kowalski") or one with an initial or two ("janed84"):
        # not inside a word ("balance_due" for Alan, "christmas2026" for Chris).
        # Set lookups, so the work per run doesn't grow with the names held.
        if folded in strong:
            return False
        for run in _LETTERS.findall(folded):
            if run in strong:
                return True
            if run not in common and any(run[:-k] in strong or run[k:] in strong for k in (1, 2) if len(run) > k):
                return True
        return False

    def find(text: str) -> list[Span]:
        spans: list[Span] = []
        for m in _RUN.finditer(text):
            if text[m.end() : m.end() + 1] in ("@", "/", "["):
                continue
            start, end = m.start(), m.end()
            while start < end and text[start] in _EDGES:
                start += 1
            while end > start and text[end - 1] in _EDGES:
                end -= 1
            token = text[start:end]
            if _PLACEHOLDER in token:
                if _glued(token):
                    spans.append((start, end))
            elif (strong or combined) and built(token):
                spans.append((start, end))
        return spans

    return find


def _glued(token: str) -> bool:
    """Whether a token holding a `[name]` mask is a handle; see `handle_finder`."""
    rest = token.replace(_PLACEHOLDER, " ")
    letters = "".join(c for c in rest if c.isalpha())
    two = token.count(_PLACEHOLDER) > 1 and any(c in "._" for c in rest)
    lowercase = len(letters) >= 2 and letters.islower() and any(c in "._-" for c in rest)
    return any(c.isdigit() for c in rest) or two or lowercase


def _common() -> frozenset[str]:
    return word_names()


_TOKEN = re.compile(r"(?<![\w@/#:.$€£+\[\]-])[A-Za-z0-9]{8,64}(?![\w@\[\]-]|[./:]\w)")
_TIMESTAMP = re.compile(r"\d{8}T\d{4,6}Z?")
# Sizes, durations and rates: "30x40x50cm", "2h30m15s", "24x330ml", "1080p60fps".
_MEASURE = re.compile(
    r"(?i:(?:\d+(?:x|mm|cm|m|km|g|kg|mg|ml|cl|l|h|s|min|p|fps|hz|khz|ghz|gb|mb|tb|kb|w|kw|v|mah)){2,})"
)
_WORD_BEFORE = re.compile(r"([^\W\d_]+)[ \t:#.]{1,3}$")
_NOT_AFTER = frozenset(
    "sku model item part art artikel varenr varenummer produkt product error fejl fehler erreur commit hash build".split()
)
_SWITCH = re.compile(r"(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])")


def random_tokens(text: str) -> list[Span]:
    """Random-looking tokens; see the module's docstring."""
    spans: list[Span] = []
    for m in _TOKEN.finditer(text):
        token = m[0]
        letters = sum(c.isalpha() for c in token)
        switches = len(_SWITCH.findall(token))
        one_case = token.isupper() or token.islower()
        if (
            letters < 2
            or len(token) - letters < 2
            or not (switches >= 3 or (switches == 2 and one_case and len(token) >= 10))
        ):
            continue
        if all(fold(run)[0] in _common() for run in re.findall(r"[A-Za-z]{3,}", token) or ["-"]):
            continue  # "summer2024winter": words and a number
        if _TIMESTAMP.fullmatch(token) or _MEASURE.fullmatch(token) or after_ticket_word(text, m):
            continue
        if (word := _WORD_BEFORE.search(text, max(0, m.start() - 24), m.start())) and word[1].lower() in _NOT_AFTER:
            continue  # "SKU TSH12BLK34", "error E4012X77A1": a product or an error code
        spans.append(m.span())
    return spans
