"""Pattern-based redaction of contact details and payment numbers, then `_heuristics`' dates of birth, ids and addresses.

Email, IBAN, card and phone are ported from agent-forge `backend/src/lib/pii.ts` and must keep matching exactly what it
matches: the cases in `tests/redaction/fixtures/pii_cases.json` are shared with it. URL and IPv4 are the SDK's own.

Rules match a normalised copy of the text (each code point NFKC-normalised, zero-width characters removed, and, past
the part ported from agent-forge, a symbol that folds to several letters, such as "№" or "™", read as a space outside
email addresses and URLs), and each
match is masked at its span in the text as given, so text outside a mask is returned exactly as it was sent. UUIDs are
set aside before any rule runs, so nothing inside one is ever masked, unless it is part of an email address.
Every pattern does bounded work per position, so redaction time grows linearly with the text.

`redact_text` always runs with a spec: without one, `_spec.default_spec()`, the generic layer of `_defaults`.
A `RedactionSpec` adds the client's own shapes, keyword windows and name cues after the built-in rules; shapes with a
validator run before them instead, outside emails and URLs, so their kind wins. The values its `keep` entries match are
set aside with the UUIDs. `known` values are masked after the built-in rules too. Where a spec shape's match overlaps
another pass's, both are masked as one placeholder over their union, and what a shape matched in the text as given but
no pass masked is masked last; see `_Claims`. With a spec, each name found (and each name in an email address) is then
masked wherever else it appears; see `_names`.
"""

import os
import re
import typing
import unicodedata
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from ._heuristics import PASSES, national_ids, outside
from ._known import KnownNames, compile_known
from ._mask import UUID_TOKEN
from ._spec import RedactionSpec, name_neighbours, resolve
from ._structured import structured as structured_passes
from ._tokens import handle_finder

type PiiKind = Literal["email", "phone", "card", "iban", "url", "ip", "dob", "id", "address", "code", "name"]
KINDS: frozenset[str] = frozenset(typing.get_args(PiiKind.__value__))


@dataclass(frozen=True)
class Redacted:
    """Text with PII replaced by placeholders, and the kinds that were replaced."""

    text: str
    kinds: frozenset[PiiKind]


_ZERO_WIDTH = frozenset("\u200b\u200c\u200d\u2060\ufeff")
_UUID = re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}(?![0-9A-Fa-f])")
# A UUID is matched against as this one private-use character, which no rule matches or treats as part of a word.
_UUID_TOKEN = UUID_TOKEN
# A value a spec keeps, likewise; a mask's `U` class matches only the UUID one.
_KEEP_TOKEN = "\U000f0001"
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63}){0,8}\.[A-Za-z]{2,63}", re.ASCII)


class _Working:
    """The text the rules match against, and for each of its characters the span of the text as given it came from.

    Masks are placeholders here; `result` puts them into the text as given at those spans.
    """

    def __init__(
        self, given: str, keep: Callable[[str], list[tuple[int, int]]] | None = None, *, symbols: bool = False
    ) -> None:
        self.given = given
        chars: list[str] = []
        self.spans: list[tuple[int, int]] = []
        for i, c in enumerate(given):
            if c not in _ZERO_WIDTH:
                normal = unicodedata.normalize("NFKC", c)
                chars.append(normal)
                self.spans += [(i, i + 1)] * len(normal)
        self.text = "".join(chars)
        if symbols:
            self._symbols_as_spaces()
        self.mask_ids = [0] * len(self.text)  # which mask a character belongs to; 0 for none
        self._masks = 0
        self._masked: list[tuple[str, tuple[int, int]]] = []  # each mask's placeholder and the span it came from
        # A UUID inside an email address stays, so the address is still found.
        emails = [m.span() for m in _EMAIL.finditer(self.text)]
        uuids = [m.span() for m in _UUID.finditer(self.text)]
        self.replace(_UUID_TOKEN, [u for u in uuids if not any(s <= u[0] < e for s, e in emails)], mask=False)
        if keep is not None:
            # A kept value inside an email address or URL doesn't stop the address or URL from being found.
            self.replace(_KEEP_TOKEN, outside(self.text, keep(self.text), _addresses(self.text)), mask=False)

    def _symbols_as_spaces(self) -> None:
        """Read a symbol that folds to several letters ("№" to "No", "™" to "TM") as a space, so it doesn't glue onto
        the value beside it; "ⓙ" is still "j", and a symbol inside an email address or URL stays folded, as part of it."""
        inside = bytearray(len(self.given) + 1)
        for start, end in _addresses(self.text):
            inside[self.spans[start][0] : self.spans[end - 1][1]] = b"\x01" * (
                self.spans[end - 1][1] - self.spans[start][0]
            )
        chars: list[str] = []
        spans: list[tuple[int, int]] = []
        k = 0
        while k < len(self.text):
            i = self.spans[k][0]
            j = k
            while j < len(self.text) and self.spans[j][0] == i:
                j += 1
            normal, c = self.text[k:j], self.given[i]
            if len(normal) > 1 and not inside[i] and not c.isalnum() and any(n.isalnum() for n in normal):
                normal = " "
            chars.append(normal)
            spans += [(i, i + 1)] * len(normal)
            k = j
        self.text, self.spans = "".join(chars), spans

    def replace(self, new: str | list[str], found: list[tuple[int, int]], *, mask: bool = True) -> None:
        """Replace each of `found` (sorted, not overlapping) with `new` (or its own of `new`), mapped to the span its
        characters came from."""
        if not found:
            return
        text, spans, ids, last = [], [], [], 0
        news = [new] * len(found) if isinstance(new, str) else new
        for (start, end), new in zip(found, news, strict=True):
            self._masks += 1
            span = (self.spans[start][0], self.spans[end - 1][1])
            if mask:
                self._masked.append((new, span))
            text += [self.text[last:start], new]
            spans += [*self.spans[last:start], *[span] * len(new)]
            ids += [*self.mask_ids[last:start], *[self._masks if mask else 0] * len(new)]
            last = end
        self.text = "".join(text) + self.text[last:]
        self.spans = spans + self.spans[last:]
        self.mask_ids = ids + self.mask_ids[last:]

    @property
    def mask_count(self) -> int:
        return self._masks

    def masked(self, kind: str) -> list[str]:
        """The text as given under each `[kind]` mask so far."""
        return [self.given[start:end] for new, (start, end) in self._masked if new == f"[{kind}]"]

    def found(self) -> list[tuple[int, int, str]]:
        """Each mask's span in the text as given and its kind, in text order: what `result` puts placeholders at."""
        out: list[tuple[int, int, str]] = []
        k = 0
        while k < len(self.text):
            if mask := self.mask_ids[k]:
                j = k
                while j < len(self.text) and self.mask_ids[j] == mask:
                    j += 1
                start, end = self.spans[k][0], self.spans[j - 1][1]
                out.append((start, end, self.text[k:j].strip("[]")))
                k = j
            else:
                k += 1
        return out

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


def _iban_spans(m: re.Match[str], *, bounded: bool = False) -> list[_Span]:
    """Within a run of letter-and-digit groups, every 15–34 character window from a country code and check digits to a
    group's end that passes mod-97, so an IBAN after another token or before more text is still found.

    `bounded`, as with a spec's regions: mod-97 passes one window in 97, so a window doesn't start inside a dashed
    token ("KD6W-FC56-…") or take in a group of letters alone that is longer than four or written in another case
    than the country code ("virker", "ikke" after a code in capitals): those are words after the IBAN, not part of it."""
    groups = list(_ALNUM.finditer(m.string, m.start(), m.end()))
    ends = [g.end() for g in groups]
    candidates: list[_Span] = []
    for start in _IBAN_START.finditer(m.string, m.start(), m.end()):
        at0 = start.start()
        if bounded and at0 >= 2 and m.string[at0 - 1] == "-" and m.string[at0 - 2].isalnum():
            continue
        upper = start[0][:2].isupper()
        count, at = 0, at0
        for i in range(bisect_left(ends, start.end()), len(groups)):
            group, end = groups[i][0], ends[i]
            if bounded and groups[i].start() > at0 and group.isalpha() and (len(group) > 4 or group.isupper() != upper):
                break
            count += sum(c.isalnum() for c in m.string[at:end])
            at = end
            if count > 34:
                break
            if count >= 15 and _iban_ok(m.string[at0:end]):
                candidates.append((at0, end))
    return _longest_first(candidates)


# Stops before brackets, so a placeholder inside a URL survives, and never ends on sentence punctuation.
_URL = re.compile(r"\b(?:https?://|www\.)[^\s<>\"'\[\]]*[^\s<>\"'\[\].,;:!?)]", re.ASCII)
_INTERNATIONAL_PHONE = re.compile(r"(?<![\w+])(?:\+|00)\d(?:[\s.()-]{0,2}\d){7,14}(?!\d)", re.ASCII)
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
    ("url", _URL, _whole()),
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
    ("phone", _INTERNATIONAL_PHONE, _whole()),
    ("phone", re.compile(r"(?<![\w+])\(?\d{3}\)?[\s.-]?\d{3}[\s.-]\d{4}(?!\d)", re.ASCII), _whole()),
    ("phone", re.compile(r"(?<![\w+.-])0\d{2,4}[\s-]?\d{3,4}[\s-]?\d{3,4}(?!\d)", re.ASCII), _whole()),
]


def _one_line(pattern: re.Pattern[str]) -> re.Pattern[str]:
    """`pattern` with its spaces not matching a line break, so a number doesn't run on into the next line."""
    source = pattern.pattern.replace(r"[\s", r"[ \t\r\f\v").replace(r"\s", r"[ \t\r\f\v]")
    return re.compile(source, pattern.flags)


def _wrapped_cards(m: re.Match[str]) -> list[_Span]:
    """`_card_spans`, but a card across a line break only in groups of four, as a mail client wraps one: a Luhn check
    passes one run in ten, so a phone number and the time on the next line would otherwise read as a card."""
    return [
        (start, end)
        for start, end in _card_spans(m)
        if "\n" not in m.string[start:end] or all(len(g) == 4 for g in _DIGITS.findall(m.string, start, end))
    ]


# With a spec's regions, phone numbers stop at a line break ("+45 2789 9316\n2200 København"), cards cross one only as
# above, and IBANs are `bounded`. IBANs still cross a line break: their country code and mod-97 check decide where.
_REGION_SPANS: dict[str, _Spans] = {"card": _wrapped_cards, "iban": lambda m: _iban_spans(m, bounded=True)}
_REGION_RULES = [
    (kind, _one_line(pattern) if kind == "phone" else pattern, _REGION_SPANS.get(kind, spans))
    for kind, pattern, spans in _RULES
]


def _matches(text: str, pattern: re.Pattern[str], spans: _Spans) -> list[_Span]:
    return [span for m in pattern.finditer(text) for span in spans(m)]


type _Pass = tuple[str, Callable[[str], list[_Span]]]
type Known = Mapping[str, Iterable[str]]


def _redact(
    text: str,
    *,
    heuristics: bool,
    spec: RedactionSpec | None = None,
    known: list[_Pass] | None = None,
    structured: bool = True,
) -> Redacted:
    working, kinds = _detect(text, heuristics=heuristics, spec=spec, known=known, structured=structured)
    return Redacted(working.result(), frozenset(typing.cast(set[PiiKind], kinds)))


def _detect(
    text: str, *, heuristics: bool, spec: RedactionSpec | None, known: list[_Pass] | None, structured: bool = True
) -> tuple[_Working, set[str]]:
    # Symbols are read as spaces only with the heuristics: `redact_patterns` matches agent-forge, which folds them.
    working = _Working(text, _keep(spec, known or []) if spec is not None else None, symbols=heuristics)
    kinds: set[str] = set()
    # A validated spec shape runs first, but never inside what a checked rule or a known value finds, which is then
    # masked whole: see `_certain`.
    passes: list[_Pass] = []
    if spec is not None:
        certain = _certain_cache(known or [], spec.unvalidated_finds())
        passes = [(kind, lambda t, f=find: outside(t, f(t), certain(t))) for kind, find in spec.early_passes()]
    early = len(passes)
    if structured and spec is not None and spec.regions:
        # A spec's regions add `_structured`'s passes around the built-in ones, and keep phone numbers to one line.
        extra = structured_passes(spec.regions, spec.leftover_ids)
        rules = [(kind, lambda t, p=pattern, s=spans: _matches(t, p, s)) for kind, pattern, spans in _REGION_RULES]
        passes += rules[:4] + extra.early + rules[4:] + extra.before_heuristics  # [:4]: email, URL, IP, IBAN
        passes += (extra.heuristics if heuristics else []) + extra.late
        passes += known or []
        late = len(passes)  # the spec's shape passes, then its name passes
        passes += spec.passes() + extra.last
    else:
        passes += [(kind, lambda t, p=pattern, s=spans: _matches(t, p, s)) for kind, pattern, spans in _RULES]
        if heuristics:
            passes += PASSES
        passes += known or []
        late = len(passes)
        passes += spec.passes() if spec is not None else []

    # Where the spec's shapes match the text as given, merged with what the passes masked once they've run: `_Claims`.
    claims = None if spec is None else _Claims(working, spec.shape_finds())
    shape_passes = {*range(early), *range(late, late + (len(spec.shape_finds()) if spec is not None else 0))}
    by_shapes: set[int] = set()  # the masks a spec shape's pass made

    def run(kind: str, find: Callable[[str], list[_Span]]) -> None:
        if found := find(working.text):
            kinds.add(kind)
            working.replace(f"[{kind}]", _non_overlapping(found))

    for i, (kind, find) in enumerate(passes):
        before = working.mask_count
        run(kind, find)
        if i in shape_passes:
            by_shapes.update(range(before + 1, working.mask_count + 1))
    if claims is not None and (merged := claims.merge(working, by_shapes)):
        kinds.update(new[1:-1] for new, _ in merged)
        working.replace([new for new, _ in merged], [span for _, span in merged])
    if spec is not None and (spread := spec.names.propagate(working.masked("name"), working.masked("email"))):
        # Each name found so far, and each name in an email address, wherever else it is written.
        run("name", spread)
    if spec is not None:
        # Handles built from a name held or found ("janed84", "[name].[name]"); see `_tokens`.
        held = [v for _, find in known or [] if isinstance(find, KnownNames) for v in find.values]
        run("id", handle_finder([*held, *working.masked("name")], spec.names.common))
    if spec is not None or known:
        # Last, so a surname next to a known first name, or a cue's name, joins it; only with a spec or known values,
        # so a `[name]` already in the text changes nothing without them.
        neighbours = name_neighbours(spec.not_names if spec is not None else frozenset())
        run("name", spec.names.protect(neighbours) if spec is not None else neighbours)
    return working, kinds


def pii_spans(text: str, *, spec: RedactionSpec | None, known: list[_Pass]) -> list[tuple[int, int, str]]:
    """Where `redact_text` would put each placeholder, as (start, end, kind) in `text`, in text order."""
    return _detect(text, heuristics=True, spec=spec, known=known)[0].found()


class _Claims:
    """The spec shapes' matches in the text as given, in groups of overlapping matches, so generic detections and spec
    detections together mask their union. The passes run as they would alone; then each group that still holds an
    unmasked letter or digit (a built-in rule took part of a shape's value, or an earlier mask took a window's keyword)
    is masked whole, with every mask it cuts into, under one placeholder. Its kind is a validated shape's, else that of
    the first generic mask it joins, else the shape's own. A group masked whole already, by one mask or by several, is
    left as it is: an email holding a CPR stays [email], "[phone]/[code]" stays two. Kept values are never in a match.

    Groups are found once and each is merged in time proportional to its length, so redaction stays linear.
    """

    def __init__(self, working: _Working, finds: list[tuple[str, bool, Callable[[str], list[_Span]]]]) -> None:
        spans = working.spans
        claims = sorted(
            (spans[start][0], spans[end - 1][1], kind, validated)
            for kind, validated, find in finds
            for start, end in find(working.text)
        )
        self.groups: list[list[Any]] = []  # [low, high, kind, validated kind or None]
        for low, high, kind, validated in claims:
            if not self.groups or low >= self.groups[-1][1]:
                self.groups.append([low, high, kind, None])
            group = self.groups[-1]
            group[1] = max(group[1], high)
            if validated and group[3] is None:
                group[3] = kind

    def merge(self, working: _Working, by_shapes: set[int]) -> list[tuple[str, _Span]]:
        """Each group to mask now, as its placeholder and its span in the working text."""
        text, ids = working.text, working.mask_ids
        starts, ends = [start for start, _ in working.spans], [end for _, end in working.spans]
        out: list[tuple[str, _Span]] = []
        for low, high, kind, validated in self.groups:
            # Every character the group covers; a mask it cuts into is taken whole, as its characters share one span.
            start, end = bisect_right(ends, low), bisect_left(starts, high)
            if not any(not ids[k] and text[k].isalnum() for k in range(start, end)):
                continue
            generic = next((k for k in range(start, end) if ids[k] and ids[k] not in by_shapes), None)
            if validated is None and generic is not None:
                kind = text[generic + 1 : text.index("]", generic)]
            new = f"[{validated or kind}]"
            if out and start < out[-1][1][1]:  # groups don't overlap, but may share a mask
                last_new, (last_start, _) = out.pop()
                new, start = (last_new if validated is None else new), last_start
            out.append((new, (start, end)))
        return out


def _addresses(text: str) -> list[_Span]:
    """The spans of email addresses and URLs in `text`."""
    return [m.span() for pattern in (_EMAIL, _URL) for m in pattern.finditer(text)]


def _certain(text: str, finds: list[Callable[[str], list[_Span]]]) -> list[_Span]:
    """What an early spec pass must not cut into: emails and URLs, mod-97-checked IBANs, Luhn-checked cards (looked
    for with the IBANs blanked out, as the card rule sees the text once they're masked), international phone numbers
    (`+` or `00`), and what `finds` find (known values, the spec's other shapes). National phone numbers aren't: a
    dashed CPR is shaped like one, and the validated shape is the more certain."""
    spans = _addresses(text)
    ibans = [s for kind, pattern, f in _RULES if kind == "iban" for s in _matches(text, pattern, f)]
    blanked = list(text)
    for start, end in ibans:
        blanked[start:end] = " " * (end - start)
    cards = [s for kind, pattern, f in _RULES if kind == "card" for s in _matches("".join(blanked), pattern, f)]
    phones = [m.span() for m in _INTERNATIONAL_PHONE.finditer(text)]
    return spans + ibans + cards + phones + [span for find in finds for span in find(text)]


def _certain_cache(known: list[_Pass], shapes: list[Callable[[str], list[_Span]]]) -> Callable[[str], list[_Span]]:
    """`_certain`, worked out again only when an early pass has changed the text."""
    last: list[tuple[str, list[_Span]]] = []

    def certain(text: str) -> list[_Span]:
        if not last or last[0][0] != text:
            last[:] = [(text, _certain(text, [find for _, find in known] + shapes))]
        return last[0][1]

    return certain


def _keep(spec: RedactionSpec, known: list[_Pass]) -> Callable[[str], list[_Span]]:
    """The spec's keep spans, but none that overlaps a known value: those are certain ("Runa" in a known "Runa Hansen")."""
    return lambda t: outside(t, spec.keep_spans(t), [span for _, find in known for span in find(t)])


def _non_overlapping(spans: list[_Span]) -> list[_Span]:
    """`spans` sorted, without any that overlap one before it: a spec's passes may find overlapping spans."""
    chosen: list[_Span] = []
    for start, end in sorted(set(spans)):
        if not chosen or start >= chosen[-1][1]:
            chosen.append((start, end))
    return chosen


def known_passes(known: Known | None) -> list[_Pass]:
    """The passes that mask `known` values; see `_known`."""
    return compile_known(known, KINDS) if known else []


def redact_patterns(text: str) -> Redacted:
    """`redact_text` without the rule-based detectors: the part ported from agent-forge, which must match it."""
    return _redact(text, heuristics=False)


def redact_text(
    text: str, *, spec: RedactionSpec | str | os.PathLike[str] | None = None, known: Known | None = None
) -> Redacted:
    """Replace contact details, payment numbers, dates of birth, national ids and addresses with their [kind].

    `spec` adds a client's own shapes, keep list and name cues (a `RedactionSpec`, or a spec file's path, loaded once).
    `known` maps a kind to values the caller already holds, such as `{"name": ["Jane Doe"], "id": ["E-…"]}`, masked
    wherever they appear; a name's parts too.
    """
    return _redact(text, heuristics=True, spec=resolve(spec), known=known_passes(known))


# What can't be masked in an id without breaking it, so an activity with one in an id is not sent.
_UNMASKABLE: set[PiiKind] = {"email", "phone", "card", "iban"}


def holds_unmaskable_pii(text: str, spec: RedactionSpec | None = None) -> bool:
    """Whether an id holds an email, phone, card or IBAN number, or a national id, or a spec shape marked
    `refuse_in_ids`. A UUID never does.

    A match made of digits alone is taken for a numeric ticket or order id, which may happen to pass a Luhn or NIR check
    or look like a national phone number; a phone written with `+`, spaces or dashes still counts. A spec shape counts
    even when it is digits alone.
    """
    text = _Working(text).text
    if spec is not None and spec.refused_in_ids(text):
        return True
    found = [
        text[start:end]
        for kind, pattern, spans in _RULES
        if kind in _UNMASKABLE
        for start, end in _matches(text, pattern, spans)
    ]
    return any(not match.isdigit() for match in found + national_ids(text))
