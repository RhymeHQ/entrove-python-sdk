"""A redaction spec: the client's own PII shapes, values to keep, and name cues, as JSON or Markdown.

`RedactionSpec.load(path)` or `RedactionSpec.from_dict(data)` validates and compiles a spec once, then checks it
against its own examples, and raises `RedactionSpecError` on any problem. Its passes run after the SDK's built-in rules
on the same normalised text, so they get the same span mapping, UUID protection and idempotence. Errors name a shape
and the index of an example, never the example itself.

JSON: `{"version": 1, "shapes": [...], "keep": [...], "name_cues": [...], "not_names": [...], "vocabulary": [...],
"regions": [...], "leftover_ids": false}`; `regions` names which of `_structured`'s detectors and `_defaults`' regional
shapes run (all, if left out). Every spec includes `_defaults`, the generic layer, after its own shapes and cues.
A shape is either a format mask (`{"name", "kind", "mask", "examples", ...}`), a keyword window (`{"name", "kind",
"after", "within_words", "value", "examples", "not_after"?, ...}`), a reply (`{"name", "kind", "asked", "value",
"within_words"?, "not_after"?, "examples", ...}`: a value given in answer to a question; see `_replies`), or examples
alone, from which `_infer` infers a mask (and a validator, if none is given); see `_mask` for the mask language and
`RedactionSpec.describe` to review an inferred mask. `vocabulary` lists the client's brands, products and help-centre
terms, never taken for a name; see `_names`. Markdown: optional prose, then an optional ```json
block with every top-level key but `shapes` before the first `## ` heading, then one `## <shape name>` section per
shape holding one ```json block.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
from bisect import bisect_left
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from . import _defaults as defaults
from ._heuristics import _PLACEHOLDER as PLACEHOLDER
from ._heuristics import _SENTENCE_END, _words, outside_placeholders
from ._ids import not_after_ticket_words, not_dates_or_amounts
from ._infer import InferError, infer
from ._known import fold
from ._mask import VALIDATORS, MaskError, compile_mask
from ._names import NameRules, brands, given_names, stop_words
from ._phones import PLANS
from ._replies import REPLY_WORDS, reply_finder

type _Span = tuple[int, int]
type Find = Callable[[str], list[_Span]]


class RedactionSpecError(ValueError):
    """A redaction spec that is malformed or fails its own examples. The message never quotes an example."""

    def __init__(self, message: str) -> None:
        super().__init__(f"redaction spec: {message}")


_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")
_TOP_KEYS = {"version", "shapes", "keep", "name_cues", "not_names", "vocabulary", "regions", "leftover_ids"}
_SHAPE_KEYS = {"name", "kind", "mask", "after", "within_words", "value", "validate", "examples", "not"}
_SHAPE_KEYS |= {"refuse_in_ids", "ignore_case", "note", "asked", "not_after"}
_KEEP_KEYS = {"mask", "examples", "ignore_case", "note"}
_LIMITS = {
    "shapes": 200,
    "keep": 100,
    "name_cues": 200,
    "not_names": 200,
    "vocabulary": 2000,
    "examples": 50,
    "after": 50,
    "asked": 50,
    "not_after": 50,
    "regions": 50,
}
_ONE_WORD = re.compile(r"[^\W_](?:[\w'’-]{0,38}[^\W_])?")
_MAX_TEXT = 500  # characters in an example, a cue or a note
_MAX_WINDOW = 12

# --- name cues ----------------------------------------------------------------------------------------------------

_NAME_WORD = r"[^\W\d_](?:[^\W\d_]|['’-](?=[^\W\d_])){0,39}"
_TITLE = r"(?:(?i:mr|mrs|ms|miss|mx|dr|prof|herr|frau|hr|fr|madame|monsieur|mme|mlle|m)\.?[ \t]{1,8})?"
# After the cue: spaces, one of , : ! and up to two line breaks, as in "Regards,\n\nJane". Every run is bounded, so a
# long run of spaces after a cue costs little.
_CUE_GAP = r"[ \t]{0,8}(?:[,:!][ \t]{0,8})?(?:\r?\n[ \t]{0,8}){0,2}"
_PARTICLES = frozenset("van von der den de del della di da du la le ter ten bin al el".split())
# Words that follow a greeting or a sign-off but aren't a name: "Hi there", "Dear Customer Service", "Thanks again".
_NOT_NAMES = frozenset(
    """
    there all everyone everybody again team guys folks sir madam customer customers service support friend friends and
    the i i'm im we you your yours thanks thank regards best kind many hello hi hey dear please yes no ok okay
    sorry good morning afternoon evening sincerely cheers faithfully truly wishes warm greetings for in to so just
    zusammen alle allerseits damen herren tak hej kære venlig venlige hilsen hilsner mvh med mit freundlichen grüßen
    grüße gruß beste viele liebe lieber hallo guten tag salut bonjour bonsoir madame monsieur mesdames messieurs
    cordialement merci à tous vous kundenservice kundeservice kundendienst client cliente clients kunde kunden
    mr mrs ms miss mx dr prof herr frau hr fr mme mlle
    """.split()
)
# Words that, capitalised next to a name, start or carry on the sentence rather than the name: "[name] Can you",
# "Call [name]". Only for `name_neighbours`: after a cue they may be a name ("Hi My,").
_NOT_NEIGHBOURS = _NOT_NAMES | frozenset(
    """
    can could would should is are was were it this that my our his her their what when where why how do does did have
    has had also but or if as on at by of from with about yesterday today tomorrow call ask tell contact email mail
    phone text ring send see cc attn
    """.split()
)


_PROSE_AFTER = re.compile(r"[ \t]{1,8}([^\W_])")


def _not_a_name(lower: str) -> bool:
    """A word after a cue that isn't a name: a stop word, unless it is a given name too ("Min", "Will")."""
    folded = fold(lower)[0]
    return lower in _NOT_NAMES or (folded in stop_words() and folded not in given_names())


def _cue_regex(cue: str) -> str:
    regex = r"\s{1,8}".join(map(re.escape, cue.split()))
    return regex + (r"(?![^\W_])" if cue[-1].isalnum() else "")


def _name_cues(cues: list[str], not_names: frozenset[str]) -> Find | None:
    """The capitalised name right after a cue. A lowercase particle ("van der Berg") and a word of `not_names`
    (the client's own company, say) are part of a name only when a capitalised name word follows them."""
    if not cues:
        return None
    alternation = "|".join(_cue_regex(c) for c in sorted(cues, key=lambda c: (-len(c), c)))
    pattern = re.compile(
        rf"(?<![^\W_])(?i:{alternation}){_CUE_GAP}{_TITLE}({_NAME_WORD}(?:[ \t]{{1,4}}{_NAME_WORD}){{0,4}})"
    )
    word = re.compile(_NAME_WORD)
    cue = re.compile(rf"(?i:{alternation})")

    def find(text: str) -> list[_Span]:
        spans: list[_Span] = []
        at = 0
        # Each search resumes after the words a name took, not after all the regex read, so a cue among those words
        # ("Hello Anna this is Bob") is still found.
        while m := pattern.search(text, at):
            start = end = pending = -1  # pending: where held words (particles, not_names) begin
            for w in word.finditer(text, m.start(1), m.end(1)):
                lower = re.sub(r"['’]s$", "", w[0].casefold())
                # The wide stop list only for the first word: "Hej,\n\nDet er" isn't a name, "Hi Jane Price" is.
                stop = _not_a_name(lower) if start < 0 else lower in _NOT_NAMES
                if (lower in _PARTICLES and not w[0][0].isupper()) or lower in not_names:
                    pending = w.start() if pending < 0 else pending
                    continue
                # A later word that starts another cue ("Hello Anna From: Bob") ends this name; that cue is found next.
                if not w[0][0].isupper() or stop or (start >= 0 and cue.match(text, w.start())):
                    break
                if start < 0:
                    start = pending if pending >= 0 else w.start()
                end, pending = w.end(), -1
            # On a line of its own after the cue ("Regards,\nJane, Finance"), a name isn't followed by prose or a
            # number: "Hej,\n\nDet er" and "Hej,\n\nKortnummer 3723" aren't names.
            if start >= 0 and "\n" in text[m.start() : start] and (prose := _PROSE_AFTER.match(text, end)):
                start = -1 if prose[1].islower() or prose[1].isdigit() else start
            if start >= 0 and end - start == 1 and text.startswith(".", end):
                end += 1  # an initial: "Many thanks\nJ. [name]"
            if start >= 0:
                for possessive in ("'s", "’s"):
                    if text.endswith(possessive, start, end) and end - start > 2:
                        end -= 2
                spans.append((start, end))
            at = end if start >= 0 else m.start(1)
        return spans

    return find


_NAME_MASK = "[name]"
_AFTER_NAME = re.compile(rf"(?<=\[name\])((?:[ \t]{{1,4}}{_NAME_WORD}){{1,3}})")
_BEFORE_NAME = re.compile(rf"((?:{_NAME_WORD}[ \t]{{1,4}}){{1,3}})(?=\[name\])")
_WORD = re.compile(_NAME_WORD)
_INITIALS_BEFORE = re.compile(r"(?<![^\W_.])(?:[A-Z]\.[ \t]?)?[A-Z]\.(?=[ \t]?\[name\])")


def _name_word(text: str, w: re.Match[str], not_names: frozenset[str]) -> bool:
    """A whole capitalised word ("Jane", not the "AB" of "AB12345") that isn't a stop word, a word of `_names`' stop
    list ("Bruder", "Kontoinhaber", "Mvg", "CET") or one of `not_names`."""
    lower = re.sub(r"['’]s$", "", w[0].casefold())
    whole = not text[w.end() : w.end() + 1].isalnum() and not text[max(w.start() - 1, 0) : w.start()].isalnum()
    stop = _NOT_NEIGHBOURS | not_names | _PARTICLES
    return whole and w[0][0].isupper() and lower not in stop and fold(lower)[0] not in stop_words()


_LAST_WORD = re.compile(rf"(?<![^\W\d_]){_NAME_WORD}$")


def _word_before_is_name(text: str, at: int, not_names: frozenset[str]) -> bool:
    """Whether the word right before `at`, past spaces, is a name word."""
    before = text[max(0, at - 50) : at].rstrip(" \t")
    last = _LAST_WORD.search(before)
    return last is not None and _name_word(before, last, not_names)


def name_neighbours(not_names: frozenset[str]) -> Find:
    """Up to three capitalised name words next to a `[name]` mask, as the rest of that name: with only "Jane" known,
    "Kind regards, [name] Thompson" and "From: [name] Mensah" lose the surname too.

    After the mask, words are taken up to the first that isn't one; possessive `'s` stays. Before it, words are taken
    back to the first that isn't one, but the first word of a sentence only when the name ends its line or is followed
    by a comma ("Ama [name],"), since a capitalised word there may just start the sentence ("Yesterday [name] wrote").
    Initials right before the mask ("S. [name]") join it too. A run of more than three name words is left whole, so
    redacting again changes nothing.
    """

    def find(text: str) -> list[_Span]:
        spans: list[_Span] = []
        for m in _AFTER_NAME.finditer(text):
            end, taken = -1, 0
            for w in _WORD.finditer(text, m.start(1), m.end(1)):
                if w[0] in _PARTICLES:  # "[name] van der Berg": lowercase particles, taken only with a name after
                    continue
                if not _name_word(text, w, not_names):
                    break
                end, taken = w.end(), taken + 1
            beyond = _WORD.match(text, end + len(text[end:]) - len(text[end:].lstrip(" \t"))) if end > 0 else None
            if taken == 3 and beyond is not None and _name_word(text, beyond, not_names):
                continue  # a run longer than three: not taken at all, so a second pass doesn't take more
            if end > 0:
                start = m.start(1) + len(text[m.start(1) : end]) - len(text[m.start(1) : end].lstrip(" \t"))
                if text.endswith(("'s", "’s"), start, end) and end - start > 2:
                    end -= 2
                spans.append((start, end))
        for m in _BEFORE_NAME.finditer(text):
            words = list(_WORD.finditer(text, m.start(1), m.end(1)))
            start, taken = -1, 0
            for w in reversed(words):
                if not _name_word(text, w, not_names):
                    break
                start, taken = w.start(), taken + 1
            if start < 0 or (taken == 3 and _word_before_is_name(text, start, not_names)):
                continue
            before = text[:start].rstrip(" \t")
            after = text[m.end(1) + len(_NAME_MASK) :]
            if (not before or before[-1] in ".!?\n") and not re.match(r"[ \t]*(?:[,\n]|$)", after):
                first = _WORD.search(text, start, m.end(1))
                next_word = _WORD.search(text, first.end(), m.end(1)) if first else None
                if next_word is None:
                    continue
                start = next_word.start()
            end = m.end(1) - (len(m[1]) - len(m[1].rstrip(" \t")))
            spans.append((start, end))
        spans += [m.span() for m in _INITIALS_BEFORE.finditer(text)]  # "S. [name]"
        return outside_placeholders(text, spans)

    return find


# --- shapes -------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Shape:
    name: str
    kind: str
    find: Find
    whole: re.Pattern[str] | None  # a mask shape's format alone, which each example must match in full
    examples: tuple[str, ...]
    not_: tuple[str, ...]
    refuse_in_ids: bool
    validated: bool  # runs before the built-in rules, so its kind wins: a dashed CPR is [id], not [phone]
    described: dict[str, Any]  # its format, for `RedactionSpec.describe`
    default: bool = False  # from `_defaults`, so not self-tested against the client's spec


def _fail(where: str, problem: str) -> RedactionSpecError:
    return RedactionSpecError(f"{where}: {problem}")


def _strings(where: str, field: str, value: Any, *, required: bool) -> tuple[str, ...]:
    if value is None and not required:
        return ()
    limit = _LIMITS.get(field, _LIMITS["examples"])
    if not isinstance(value, list) or not all(isinstance(v, str) and 0 < len(v) <= _MAX_TEXT for v in value):
        raise _fail(where, f"{field} is a list of non-empty strings of at most {_MAX_TEXT} characters")
    if (required and not value) or len(value) > limit:
        raise _fail(where, f"{field} holds 1 to {limit} strings" if required else f"{field} holds at most {limit}")
    return tuple(value)


def _flag(where: str, data: dict[str, Any], key: str) -> bool:
    value = data.get(key, False)
    if not isinstance(value, bool):
        raise _fail(where, f"{key} is true or false")
    return value


def _compile(where: str, mask: Any, *, ignore_case: bool, value: bool = False) -> tuple[str, re.Pattern[str]]:
    try:
        compiled = compile_mask(mask, ignore_case=ignore_case, value=value)
    except MaskError as e:
        raise _fail(where, f"bad mask: {e}") from None
    return compiled.regex, compiled.pattern


def _shape(index: int, data: Any, kinds: frozenset[str]) -> _Shape:
    where = f"shape {index + 1}"
    if not isinstance(data, dict):
        raise _fail(where, "a shape is an object")
    name = data.get("name")
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise _fail(where, "name is lowercase letters, digits and _, starting with a letter, at most 64 characters")
    where = f"shape {name!r}"
    if unknown := sorted(set(data) - _SHAPE_KEYS):
        raise _fail(where, f"unknown keys {unknown}")
    kind = data.get("kind")
    if not isinstance(kind, str) or kind not in kinds:
        raise _fail(where, f"kind is one of {sorted(kinds)}")
    validate = data.get("validate")
    if validate is not None and (not isinstance(validate, str) or validate not in VALIDATORS):
        raise _fail(where, f"unknown validator; use one of {sorted(VALIDATORS)}")
    check = VALIDATORS[validate] if validate else None
    ignore_case = _flag(where, data, "ignore_case")
    examples = _strings(where, "examples", data.get("examples"), required=True)
    not_ = _strings(where, "not", data.get("not"), required=False)
    if "note" in data and not isinstance(data["note"], str):
        raise _fail(where, "note is a string")
    not_after = frozenset(w.casefold() for w in _strings(where, "not_after", data.get("not_after"), required=False))
    if any(not _ONE_WORD.fullmatch(w) for w in not_after):
        raise _fail(where, "not_after holds single words")
    if not_after and "mask" in data:
        raise _fail(where, "not_after is for a keyword window or a reply shape")
    if "asked" in data:
        return _asked_shape(where, data, kind, check, examples, not_, not_after, ignore_case)
    window = {"after", "within_words", "value"} & set(data)
    inferred = "mask" not in data and not window
    if inferred:  # examples alone: the mask, and a validator if none is given, are inferred from them
        try:
            guess = infer(examples, ignore_case=ignore_case, validate=validate)
        except (InferError, MaskError) as e:
            raise _fail(where, f"no mask given and none inferred: {e}") from None
        data, validate = data | {"mask": guess.mask}, guess.validate
        check = VALIDATORS[validate] if validate else None
        where = f"shape {name!r} (inferred mask)"
    if ("mask" in data) == bool(window) or (window and len(window) != 3):
        raise _fail(where, "give either mask, or after, within_words and value")
    described = {"name": name, "kind": kind, "validate": validate, "inferred": inferred}

    if "mask" in data:
        regex, pattern = _compile(where, data["mask"], ignore_case=ignore_case)

        def find_mask(text: str) -> list[_Span]:
            spans = [m.span() for m in pattern.finditer(text) if check is None or check(m[0])]
            return outside_placeholders(text, spans)

        whole = re.compile(regex, re.IGNORECASE if ignore_case else 0)
        refuse = _flag(where, data, "refuse_in_ids")
        described["mask"] = data["mask"]
        return _Shape(name, kind, find_mask, whole, examples, not_, refuse, check is not None, described)

    cues = _strings(where, "after", data["after"], required=True)
    within = data["within_words"]
    if not isinstance(within, int) or isinstance(within, bool) or not 1 <= within <= _MAX_WINDOW:
        raise _fail(where, f"within_words is a whole number from 1 to {_MAX_WINDOW}")
    _, value = _compile(where, data["value"], ignore_case=ignore_case, value=True)
    # Not a placeholder such as "[code]", but a keyword in brackets ("[PIN 4821]") is one.
    # Longest first, so "serial number" is one keyword, not "serial" and a word of the window.
    alternation = "|".join(_cue_regex(c) for c in sorted(cues, key=lambda c: (-len(c), c)))
    keyword = re.compile(rf"(?<!\w)(?i:{alternation})(?![\w\]])")

    def find_window(text: str) -> list[_Span]:
        return _window(text, keyword, value, within, check, not_after)

    refuse = _flag(where, data, "refuse_in_ids")
    described |= {"after": list(cues), "within_words": within, "value": data["value"]}
    if not_after:
        described["not_after"] = sorted(not_after)
    return _Shape(name, kind, find_window, None, examples, not_, refuse, check is not None, described)


def _asked_shape(
    where: str,
    data: dict[str, Any],
    kind: str,
    check: Callable[[str], bool] | None,
    examples: tuple[str, ...],
    not_: tuple[str, ...],
    not_after: frozenset[str],
    ignore_case: bool,
) -> _Shape:
    """A value given in reply to a question for one of `asked`; see `_replies`. Its examples are whole exchanges."""
    if {"mask", "after"} & set(data) or "value" not in data:
        raise _fail(where, "a reply shape gives asked and value, and no mask or after")
    cues = _strings(where, "asked", data["asked"], required=True)
    within = data.get("within_words", REPLY_WORDS)
    if not isinstance(within, int) or isinstance(within, bool) or not 1 <= within <= _MAX_WINDOW:
        raise _fail(where, f"within_words is a whole number from 1 to {_MAX_WINDOW}")
    _, value = _compile(where, data["value"], ignore_case=ignore_case, value=True)
    alternation = "|".join(_cue_regex(c) for c in sorted(cues, key=lambda c: (-len(c), c)))
    cue = re.compile(rf"(?<!\w)(?i:{alternation})(?![\w\]])")
    find = reply_finder(cue, not_after, value, within, check)
    described = {"name": data["name"], "kind": kind, "validate": data.get("validate"), "inferred": False}
    described |= {"asked": list(cues), "within_words": within, "value": data["value"]}
    if not_after:
        described["not_after"] = sorted(not_after)
    refuse = _flag(where, data, "refuse_in_ids")
    return _Shape(data["name"], kind, find, None, examples, not_, refuse, check is not None, described)


# Characters a keyword window reads past its keyword: room for `within_words` words and a value, so each keyword costs
# bounded work however many keywords the text repeats.
_WORD_ROOM = 40
_VALUE_ROOM = 160


def _window(
    text: str,
    keyword: re.Pattern[str],
    value: re.Pattern[str],
    within: int,
    check: Callable[[str], bool] | None,
    not_after: frozenset[str] = frozenset(),
) -> list[_Span]:
    """Values within `within` words after a keyword, in its sentence, unless the word before the keyword is one of
    `not_after` ("error code"). Unlike the built-in code window, nothing else (order, an amount) ends or skips it: a
    spec's own validators and `not` examples say what isn't a value."""
    spans: set[_Span] = set()
    ends = [m.start() for m in _SENTENCE_END.finditer(text)] + [len(text)]
    for cue in keyword.finditer(text):
        if (
            not_after
            and (before := _words(text[max(0, cue.start() - 24) : cue.start()]))
            and before[-1].casefold() in not_after
        ):
            continue
        # A value must start within the words' room, and may run on past it by up to a whole value (128 characters at
        # most), so one at the edge is matched whole, not in part.
        sentence_end = ends[bisect_left(ends, cue.end())]
        start_by = cue.end() + within * _WORD_ROOM + _VALUE_ROOM
        count, at = 0, cue.end()
        for found in value.finditer(text, cue.end(), min(sentence_end, start_by + _VALUE_ROOM)):
            if found.start() >= start_by:
                break
            count += len(_words(text[at : found.start()]))
            if count >= within:
                break
            at = found.start()
            if check is None or check(found[0]):
                spans.add(found.span())
                at = found.end()
    return sorted(spans)


# --- the spec -----------------------------------------------------------------------------------------------------


class RedactionSpec:
    """A compiled, self-tested redaction spec. Build it with `load` or `from_dict`; pass it as `spec=`."""

    def __init__(
        self,
        shapes: list[_Shape],
        keep: list[tuple[re.Pattern[str], tuple[str, ...]]],
        cues: Find | None,
        not_names: frozenset[str] = frozenset(),
        names: NameRules | None = None,
        regions: tuple[str, ...] = (),
        leftover_ids: bool = False,
    ):
        self._shapes = shapes
        self._keep = keep
        self._cues = cues
        self.not_names = not_names
        self.names = names or NameRules(not_names, (), _NOT_NEIGHBOURS)
        # Turn on `_structured`'s detectors: phone plans, addresses and the rest; see there.
        self.regions = regions
        self.leftover_ids = leftover_ids
        self.own = self  # without `_defaults`; see `from_dict`

    def __repr__(self) -> str:
        return f"RedactionSpec(shapes={[s.name for s in self._shapes]})"

    @property
    def shape_names(self) -> list[str]:
        return [s.name for s in self._shapes]

    def describe(self) -> list[dict[str, Any]]:
        """Each shape's name, kind, format (its mask, or its keyword window) and validator, and whether the mask was
        inferred from its examples: to review an inferred mask, and pin it by writing it into the spec. Never holds
        an example."""
        return [dict(s.described) for s in self._shapes if not s.default]  # the client's own, not `_defaults`'

    @classmethod
    def load(cls, path: str | os.PathLike[str]) -> RedactionSpec:
        """Load a `.json` or `.md` spec. Raises `RedactionSpecError` if it is malformed or fails its examples."""
        path = Path(path)
        text = path.read_text(encoding="utf-8")
        if path.suffix == ".json":
            try:
                data = json.loads(text)
            except json.JSONDecodeError as e:
                raise RedactionSpecError(f"invalid JSON at line {e.lineno}") from None
        elif path.suffix == ".md":
            data = _from_markdown(text)
        else:
            raise RedactionSpecError("a spec file ends in .json or .md")
        return cls.from_dict(data)

    @classmethod
    def from_dict(cls, data: Any) -> RedactionSpec:
        """Compile a spec from its JSON form. Raises `RedactionSpecError` if it is malformed or fails its examples."""
        from ._pii import KINDS

        if not isinstance(data, dict):
            raise RedactionSpecError("a spec is an object")
        if unknown := sorted(set(data) - _TOP_KEYS):
            raise RedactionSpecError(f"unknown keys {unknown}")
        if type(data.get("version")) is not int or data["version"] != 1:
            raise RedactionSpecError("version must be 1")
        shapes_data, keep_data = data.get("shapes", []), data.get("keep", [])
        for field, value in (("shapes", shapes_data), ("keep", keep_data)):
            if not isinstance(value, list) or len(value) > _LIMITS[field]:
                raise RedactionSpecError(f"{field} is a list of at most {_LIMITS[field]}")
        shapes = [_shape(i, s, KINDS) for i, s in enumerate(shapes_data)]
        if len({s.name for s in shapes}) != len(shapes):
            raise RedactionSpecError("shape names must be unique")
        keep: list[tuple[re.Pattern[str], tuple[str, ...]]] = []
        for i, entry in enumerate(keep_data):
            where = f"keep {i + 1}"
            if not isinstance(entry, dict) or (unknown := sorted(set(entry) - _KEEP_KEYS)):
                raise _fail(where, f"an object with keys {sorted(_KEEP_KEYS)}")
            ignore_case = _flag(where, entry, "ignore_case")
            regex, pattern = _compile(where, entry.get("mask"), ignore_case=ignore_case)
            if not re.sub(r"\{[^}]*\}|\[[^\]]*\]|\?", "", entry["mask"]).strip():
                raise _fail(where, "a keep mask needs a literal character, so it can't keep every number or word")
            examples = _strings(where, "examples", entry.get("examples"), required=True)
            for j, example in enumerate(examples):
                if not re.fullmatch(regex, example, re.IGNORECASE if ignore_case else 0):
                    raise _fail(where, f"example {j + 1} doesn't match its mask")
            keep.append((pattern, examples))
        cues = _strings("name_cues", "name_cues", data.get("name_cues"), required=False)
        if any(not any(c.isalpha() for c in cue) or len(cue) > 40 for cue in cues):
            raise RedactionSpecError("name_cues are at most 40 characters, each with a letter")
        not_names = _strings("not_names", "not_names", data.get("not_names"), required=False)
        vocabulary = _strings("vocabulary", "vocabulary", data.get("vocabulary"), required=False)
        if any(len(v) > 100 or sum(c.isalnum() for c in v) < 2 for v in vocabulary):
            raise RedactionSpecError("vocabulary entries are at most 100 characters, each with two letters or digits")
        folded = frozenset(n.casefold() for n in not_names)
        names = NameRules(folded, (*vocabulary, *brands()), _NOT_NEIGHBOURS)
        # No `regions` means every region; a spec narrows them by naming some.
        regions = tuple(PLANS)
        if data.get("regions") is not None:
            regions = _strings("regions", "regions", data["regions"], required=False)
        if unknown := set(regions) - set(PLANS):
            raise RedactionSpecError(f"{len(unknown)} unknown regions; use ISO codes from {sorted(PLANS)}")
        leftover_ids = _flag("spec", data, "leftover_ids")
        if leftover_ids and not regions:
            raise RedactionSpecError("leftover_ids needs regions")
        # The client's own spec alone, as base ran it: for activity keys, which the generic name cues would refuse.
        own = cls(
            list(shapes),
            keep,
            _name_cues(list(cues), folded),
            folded,
            NameRules(folded, vocabulary, _NOT_NEIGHBOURS),
            regions,
            leftover_ids,
        )
        shapes += _default_shapes(regions, {s.name for s in shapes})
        cues += tuple(c for c in defaults.NAME_CUES if c not in cues)
        spec = cls(shapes, keep, _name_cues(list(cues), folded), folded, names, regions, leftover_ids)
        spec.own = own
        spec._self_test()
        return spec

    def _self_test(self, defaults: bool = False) -> None:
        """Every example is masked, and every `not` and keep example is sent as written; `defaults`, `_defaults`'
        shapes' too."""
        from ._pii import _redact, _Working

        def redacted(text: str) -> str:
            return _redact(text, heuristics=True, spec=self, known=[]).text

        for shape in (s for s in self._shapes if defaults or not s.default):
            where = f"shape {shape.name!r}" + (" (inferred mask)" if shape.described["inferred"] else "")
            for i, example in enumerate(shape.examples, 1):
                result = redacted(example)
                if shape.whole is not None:
                    if not shape.whole.fullmatch(_Working(example).text):  # as the rules see it
                        raise _fail(where, f"example {i} doesn't match its mask")
                    masked = not re.search(r"[^\W_]", PLACEHOLDER.sub("", result))
                else:
                    # Each value the window finds in the example is gone, and nothing is left for it to find; the keyword
                    # itself may look like a value ("username").
                    text = _Working(example).text
                    values = [text[start:end] for start, end in shape.find(text)]
                    masked = (
                        bool(values) and not any(v in result for v in values) and not shape.find(_Working(result).text)
                    )
                if not masked:
                    raise _fail(where, f"example {i} is not masked")
            for i, survivor in enumerate(shape.not_, 1):
                if redacted(survivor) != survivor:
                    raise _fail(where, f"not {i} is masked")
        for k, (_, examples) in enumerate(self._keep, 1):
            for i, example in enumerate(examples, 1):
                if redacted(example) != example:
                    raise _fail(f"keep {k}", f"example {i} is masked")

    # --- used by `_pii` ---

    def early_passes(self) -> list[tuple[str, Find]]:
        """The passes of shapes with a validator, in the order given: they run before the built-in rules, since a
        checksum or a real date makes their kind more certain than a built-in's."""
        return [(s.kind, s.find) for s in self._shapes if s.validated]

    def shape_finds(self) -> list[tuple[str, bool, Find]]:
        """Each shape's kind, whether it has a validator, and its pass."""
        return [(s.kind, s.validated, s.find) for s in self._shapes]

    def unvalidated_finds(self) -> list[Find]:
        """The passes of shapes without a validator, which an early pass must not cut into."""
        return [s.find for s in self._shapes if not s.validated]

    def passes(self) -> list[tuple[str, Find]]:
        """Every shape's pass, in the order given, then `_names`' passes with the name cues: they run after the
        built-in rules. Validated shapes run here again, for what the early pass couldn't take (a value next to a card
        or IBAN not yet masked)."""
        passes = [(s.kind, s.find) for s in self._shapes]
        return passes + self.names.passes(self._cues)

    def keep_spans(self, text: str) -> list[_Span]:
        """Spans of `text` that no pass may mask: non-overlapping, longest first."""
        found = sorted(
            (m.span() for pattern, _ in self._keep for m in pattern.finditer(text)), key=lambda s: (s[0], -s[1])
        )
        chosen: list[_Span] = []
        for start, end in found:
            if not chosen or start >= chosen[-1][1]:
                chosen.append((start, end))
        return chosen

    def refused_in_ids(self, text: str) -> bool:
        """Whether a shape marked `refuse_in_ids` is found in `text`, normalised as `_pii` does. A `_defaults` shape's
        match of digits alone doesn't count: like the built-in rules, it is taken for a numeric ticket or order id."""
        return any(
            s.refuse_in_ids and any(not (s.default and text[a:b].isdigit()) for a, b in s.find(text))
            for s in self._shapes
        )


def _default_shapes(regions: tuple[str, ...], taken: set[str]) -> list[_Shape]:
    """`_defaults`' shapes for `regions`, but none whose name a spec's own shape takes."""
    from ._pii import KINDS

    shapes = [_shape(i, data, KINDS) for i, (_, data) in enumerate(defaults.SHAPES)]
    return [
        # A keyword window's value with a currency next to it is an amount ("PIN for the €250 card"); a checked
        # number right after an order or ticket word is that order's ("order 90010110002").
        dataclasses.replace(
            shape,
            default=True,
            find=not_dates_or_amounts(shape.find)
            if {"after", "asked"} & set(shape.described)
            else not_after_ticket_words(shape.find),
        )
        for shape, (only, data) in zip(shapes, defaults.SHAPES, strict=True)
        if data["name"] not in taken and (only is None or set(only) & set(regions))
    ]


def _from_markdown(text: str) -> dict[str, Any]:
    """The JSON form of a Markdown spec."""
    sections: list[tuple[str | None, list[str]]] = [(None, [])]
    block: list[str] | None = None
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if block is not None:
            if stripped == "```":
                sections[-1][1].append("\n".join(block))
                block = None
            else:
                block.append(line)
        elif stripped == "```json":
            block = []
        elif line.startswith("## "):
            sections.append((line[3:].strip(), []))
        elif stripped.startswith("```"):
            raise RedactionSpecError(f"line {number}: only ```json blocks are read")
    if block is not None:
        raise RedactionSpecError("unclosed ```json block")

    def parsed(where: str, raw: str) -> Any:
        try:
            return json.loads(raw)
        except json.JSONDecodeError as e:
            raise _fail(where, f"invalid JSON at line {e.lineno} of its block") from None

    top: dict[str, Any] = {"version": 1}
    heading, blocks = sections[0]
    if len(blocks) > 1:
        raise RedactionSpecError("the top section holds at most one ```json block")
    if blocks:
        head = parsed("top section", blocks[0])
        if not isinstance(head, dict) or set(head) - (_TOP_KEYS - {"shapes"}):
            raise RedactionSpecError("the top section's block holds every top-level key but shapes")
        top |= head
    shapes = []
    for heading, blocks in sections[1:]:
        where = f"section {heading!r}"
        if len(blocks) != 1:
            raise _fail(where, "a shape section holds exactly one ```json block")
        shape = parsed(where, blocks[0])
        if isinstance(shape, dict):
            if shape.setdefault("name", heading) != heading:
                raise _fail(where, "the shape's name differs from its heading")
        shapes.append(shape)
    return top | {"shapes": shapes}


_LOADED: dict[tuple[str, int, int], RedactionSpec] = {}


@cache
def default_spec() -> RedactionSpec:
    """The generic layer alone: `_defaults` for every region, as `redact_text` runs without a spec."""
    spec = RedactionSpec.from_dict({"version": 1})
    spec._self_test(defaults=True)
    return spec


def resolve(spec: RedactionSpec | str | os.PathLike[str] | None) -> RedactionSpec:
    """`spec` itself, the spec at that path (loaded once for each version of the file), or without one the default."""
    if spec is None:
        return default_spec()
    if isinstance(spec, RedactionSpec):
        return spec
    if not isinstance(spec, str | os.PathLike):
        raise TypeError("spec is a RedactionSpec or the path of a spec file")
    path = Path(spec).resolve()
    stat = path.stat()
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    if key not in _LOADED:
        _LOADED[key] = RedactionSpec.load(path)
    return _LOADED[key]
