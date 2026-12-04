"""Values given in reply to a question: "Agent: What's your PIN?" then "Customer: 4821". No model.

A text is cut into turns: a chat line's speaker ("Agent:", "14:02 [name]:") starts one, as does a change of quote depth
(`>`) and a line that starts another message ("On … wrote:", "-----Original Message-----", "From: …"). A turn asks
for a cue when a sentence in it holds the cue and ends in "?" or holds a request word ("send", "oplys", "angeben").
Then the first value of the cue's shape in the next turn by someone else, within its first few words, is the answer,
and so is one in the turn above a quoted question (a reply written on top). Bounded work per character: each line is
read a fixed number of times.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from collections.abc import Callable
from dataclasses import dataclass

from ._heuristics import _words
from ._ids import after_ticket_word

type Span = tuple[int, int]

# Asking for something, in the languages the SDK sees; a question mark does as well.
_REQUEST = re.compile(
    r"(?<![^\W_])(?i:send|provide|share|confirm|enter|give|tell|type|need|reply|write|"
    r"oplys|send\s+os|angiv|bekræft|skriv|giv|"
    r"schick\w*|send\w*|geben|gib|nennen|nenne|bestätig\w*|teil\w*\s+mit|angeben|"
    r"envoy\w*|indiqu\w*|communiqu\w*|confirm\w*|donne\w*|"
    r"envía\w*|enviar|indíc\w*|indicar|confirm\w*|proporcion\w*|facilít\w*|"
    r"stuur|geef|bevestig|doorgeven|"
    r"podaj|prześlij|wyślij|potwierdź|napisz)(?![^\W_])"
)
_SENTENCE_END = re.compile(r"[.!?\n]")
_LOOK_AHEAD = 20  # turns after a question searched for the reply
# A chat line's speaker: after a timestamp of up to three parts, any word or two; else a role ("Agent", "Kunde") or a
# placeholder, so a field ("Subject:", "PIN:") isn't a speaker. Then a role in brackets, maybe, and ":".
_ROLE = r"(?i:agent|customer|visitor|support|operator|bot|user|guest|client|kunde|kundin|klant|cliente|klient|me|you)"
_STAMP = r"(?:[\[(]?[^\s\[\]()]*\d[^\s\[\]()]*[\])]?[ \t]+){1,3}"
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
            if later.depth != turn.depth or later.speaker is None or later.speaker != turn.speaker:
                out.append(later)
                break
            if later.speaker == "\0unknown":
                out.append(later)
                break
        for earlier in reversed(turns[:i]):
            if earlier.speaker == "\0message":
                continue
            if earlier.depth < turn.depth:
                out.append(earlier)
            break
    return out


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
        for m in cue.finditer(text, start, end):
            before = _words(text[max(start, m.start() - 24) : m.start()])
            if before and before[-1] in not_after:
                continue
            i = bisect_left(ends, m.end())
            stop = ends[i] if i < len(ends) else end
            begin = ends[i - 1] + 1 if i > 0 else start
            if (stop < end and text[stop] == "?") or bisect_left(requests, begin) < bisect_left(requests, stop):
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
                # "I get error 404", "ticket 4839201": the reply names something else.
                if (before and before[-1] in not_after) or after_ticket_word(text, found):
                    continue
                if check is None or check(found[0]):
                    spans.append(found.span())
                    break
        return sorted(set(spans))

    return find
