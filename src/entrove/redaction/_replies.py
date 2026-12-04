"""Values given in reply to a question: "Agent: What's your PIN?" then "Customer: 4821". No model.

A text is cut into turns: a chat line's speaker ("Agent:", "14:02 [name]:") starts one, as does a change of quote depth
(`>`) and a line that starts another message ("On … wrote:", "-----Original Message-----", "From: …"). A turn asks
for a cue when a sentence in it holds the cue and is a question put to someone ("What is the PIN?", "Kan du oplyse
koden?"), or a request word comes shortly before the cue ("send us the PIN code"). Then the first value of the cue's
shape in the next turn by someone else at the same or a shallower quote depth, within its first few words, is the
answer, and so is one in the turn above a quoted question (a reply written on top); a number that says what it is
("page 404", "error 5003", "250 points", "€250", a date) is passed over. Bounded work per character: each line is
read a fixed number of times.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from collections.abc import Callable
from dataclasses import dataclass

from ._heuristics import _words
from ._ids import after_ticket_word, amount, is_date

type Span = tuple[int, int]

# Asking for something, in the languages the SDK sees; a question mark does as well.
_REQUEST = re.compile(
    r"(?<![^\W_])(?i:send|provide|share|confirm|give|tell|"
    r"oplys|send\s+os|angiv|bekræft|skriv|giv|"
    r"schick\w*|send\w*|geben|gib|nennen|nenne|bestätig\w*|teil\w*\s+mit|angeben|"
    r"envoy\w*|indiqu\w*|communiqu\w*|confirm\w*|donne\w*|"
    r"envía\w*|enviar|indíc\w*|indicar|confirm\w*|proporcion\w*|facilít\w*|"
    r"stuur|geef|bevestig|doorgeven|"
    r"podaj|prześlij|wyślij|potwierdź|napisz)(?![^\W_])"
)
# A question asks for the value when it is put to someone, or asks which: "What is the PIN?", "Kan du oplyse koden?";
# not "Can I change my PIN?".
_ASKING = re.compile(
    r"(?<![^\W_])(?i:you|your|what|which|how|wie|hoe|jak|cómo|comment|hvordan|du|din|dit|dine|hvad|hvilken|hvilket|"
    r"sie|ihre|ihren|was|welche[nrs]?|vous|votre|"
    r"quel|quelle|quels|quelles|usted|su|cuál|qué|tu|u|uw|je|jij|wat|welke|pan|pani|twój|twoja|jaki|jaka|jakie)"
    r"(?![^\W_])"
)
_REQUEST_ROOM = 40  # characters from a request word to its cue: "send us the PIN code"
_SENTENCE_END = re.compile(r"[.!?\n]")
_LOOK_AHEAD = 20  # turns after a question searched for the reply
# A chat line's speaker: after a timestamp of up to three parts, any word or two; else a role ("Agent", "Kunde") or a
# placeholder, so a field ("Subject:", "PIN:") isn't a speaker. Then a role in brackets, maybe, and ":".
_ROLE = r"(?i:agent|customer|visitor|support|operator|bot|user|guest|client|kunde|kundin|klant|cliente|klient|me|you)"
# Each part bounded, so a long token at a line's start costs little: "[2025-12-03", "14:02", "(14:02)".
_STAMP = r"(?:[\[(]?(?=[^\s\[\]()]{0,23}\d)[^\s\[\]()]{1,24}[\])]?[ \t]+){1,3}"
_WHO = r"(?:\[name\]|[^\W\d_][^\W\d_'’.-]{0,30})"
_SPEAKER = re.compile(
    rf"[ \t]*(?:{_STAMP}(?P<stamped>{_WHO}(?:[ \t]{{1,2}}{_WHO}){{0,2}})"
    rf"|(?P<who>(?:{_ROLE}[ \t]{{1,2}})?\[name\](?:[ \t]{{1,2}}\[name\])?|{_ROLE}(?![^\W_])))"
    r"[ \t]*(?:\([^()\n]{0,40}\))?[ \t]*:(?:[ \t]|$)"
)
_QUOTE = re.compile(r"[ \t]*((?:>[ \t]?)*)")
_NEW_MESSAGE = re.compile(
    r"[ \t>]*(?:-{2,}[ \t]*(?i:original\s+message|forwarded\s+message|oprindelig\s+meddelelse|ursprüngliche\s+nachricht"
    r"|message\s+d['’]origine|mensaje\s+original|oorspronkelijk\s+bericht)[ \t]*-{2,}"
    r"|(?i:from|fra|von|de|van|od)[ \t]*:.*"
    r"|.{0,200}(?i:wrote|skrev|schrieb|a\s+écrit|escribió|schreef|napisał\(a\)|napisała|napisał)[ \t]*:)[ \t]*$"
)
# Words before a number that say what it is: not the value asked for.
_NOT_VALUE_AFTER = frozenset(
    """
    page side seite terminal call ring ringe step trin schritt étape paso stap krok chapter section line room table
    gate seat flight bus tram build version status ends ending endet slutter termine
    """.split()
)
_UNIT = re.compile(
    r"[ \t]*(?i:points?|point|punkte?|pkt|days?|dage|tage|jours|días|dagen|dni|hours?|timer|stunden|heures|horas|uur"
    r"|minutes?|min|minutter|minuten|times?|gange|mal|fois|veces|keer|razy|kr|dkk|sek|nok)(?![^\W_])"
)
REPLY_WORDS = 8  # words of a reply before its value, at most, unless a shape says


@dataclass
class _Turn:
    start: int  # where its text starts, past a speaker
    end: int
    speaker: str | None
    depth: int
    asks: bool = False


def _turns(text: str, asks: Callable[[str, int, int], bool]) -> list[_Turn]:
    """The turns of `text`, in order; a line that starts another message is a turn of its own, with no speaker."""
    turns: list[_Turn] = []
    chat = sum(1 for line in text.splitlines() if _SPEAKER.match(line.lstrip(" \t>"))) >= 2
    at = 0
    for line in text.splitlines(keepends=True):
        start, end = at, at + len(line)
        at = end
        quote = _QUOTE.match(text, start, end)
        depth = quote[1].count(">") if quote else 0
        body = quote.end() if quote else start
        if _NEW_MESSAGE.fullmatch(text, start, start + len(line.rstrip("\r\n"))):
            turns.append(_Turn(body, end, "\0message", depth))
            continue
        speaker = _SPEAKER.match(text, body, end) if chat else None
        last = turns[-1] if turns else None
        if speaker is not None:
            who = (speaker["who"] or speaker["stamped"]).casefold()
            turns.append(_Turn(speaker.end(), end, "\0unknown" if "[name]" in who else who, depth))
        elif last is None or last.depth != depth or last.speaker == "\0message":
            turns.append(_Turn(body, end, None, depth))
        else:
            last.end = end
    for turn in turns:
        turn.asks = turn.speaker != "\0message" and asks(text, turn.start, turn.end)
    return turns


def _replies(turns: list[_Turn]) -> list[_Turn]:
    """The turns that answer a turn asking for the cue: the next turn by someone else, and the turn written above a
    quoted question."""
    out: list[_Turn] = []
    for i, turn in enumerate(turns):
        if not turn.asks:
            continue
        for later in turns[i + 1 : i + 1 + _LOOK_AHEAD]:
            if later.speaker == "\0message":
                continue
            if later.depth > turn.depth:
                break  # quoted below the question: the older message it replies to, not an answer
            if later.depth < turn.depth or later.speaker is None or later.speaker != turn.speaker:
                out.append(later)
                break
            if later.speaker == "\0unknown":
                out.append(later)
                break
        for j in range(i - 1, max(-1, i - 1 - _LOOK_AHEAD), -1):
            if turns[j].speaker == "\0message":
                continue
            if turns[j].depth < turn.depth:
                out.append(turns[j])
            break
    return out


def _between(positions: list[int], low: int, high: int) -> bool:
    """Whether any of the sorted `positions` lies in `low:high`."""
    return bisect_left(positions, low) < bisect_left(positions, high)


def _date_or_amount(text: str, start: int, end: int) -> bool:
    return is_date(text, start, end) or amount(text, start, end)


def reply_finder(
    cue: re.Pattern[str],
    not_after: frozenset[str],
    value: re.Pattern[str],
    within: int,
    check: Callable[[str], bool] | None,
) -> Callable[[str], list[Span]]:
    """The values that answer a question for `cue`: the first match of `value` (passing `check`) within `within` words
    of each reply turn's start. A cue right after a word of `not_after` ("error code", "fejlkode") asks for nothing."""

    def asks(text: str, start: int, end: int) -> bool:
        # Sentence ends and request words are found once per turn, so a turn repeating the cue costs linear time.
        ends = [m.start() for m in _SENTENCE_END.finditer(text, start, end)]
        requests = [m.start() for m in _REQUEST.finditer(text, start, end)]
        asking = [m.start() for m in _ASKING.finditer(text, start, end)]
        for m in cue.finditer(text, start, end):
            before = _words(text[max(start, m.start() - 24) : m.start()])
            if before and before[-1].casefold() in not_after:
                continue
            i = bisect_left(ends, m.end())
            stop = ends[i] if i < len(ends) else end
            begin = ends[i - 1] + 1 if i > 0 else start
            question = stop < end and text[stop] == "?" and _between(asking, begin, stop)
            # A request word shortly before the cue: "send us the PIN code", not "I need a new PIN".
            if question or _between(requests, max(begin, m.start() - _REQUEST_ROOM), m.start()):
                return True
        return False

    def find(text: str) -> list[Span]:
        if not cue.search(text):
            return []
        spans: list[Span] = []
        for turn in _replies(_turns(text, asks)):
            for found in value.finditer(text, turn.start, turn.end):
                before = _words(text[turn.start : found.start()])
                if len(before) > within:
                    break
                # "I get error 404", "ticket 4839201", "page 404", "E 5003", "250 points", "€250": the reply names
                # something else.
                if (
                    before
                    and (before[-1].casefold() in not_after or before[-1] in _NOT_VALUE_AFTER or len(before[-1]) == 1)
                ) or (
                    after_ticket_word(text, found)
                    or _UNIT.match(text, found.end())
                    or _date_or_amount(text, *found.span())
                ):
                    continue
                if check is None or check(found[0]):
                    spans.append(found.span())
                    break
        return sorted(set(spans))

    return find
