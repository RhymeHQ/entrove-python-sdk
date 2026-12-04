"""Names without a cue the client wrote: chat speakers, quote attributions, titles, initials, given names from a word
list, lowercase names after a sign-off, and names taken from email addresses, then propagated through the text.

Everything here is rules and small word lists in `data/names`: a list of given names, a stop list of words that are
written capitalised but aren't names (function words, greetings, labels, everyday support nouns, in the languages the
SDK sees), and names that are also everyday words ("Grace", "Will", "Brown"). A given name counts on its own; one that
is also a word counts only with a surname after it. A spec's `vocabulary` (brands, products, help-centre terms) and
`not_names` are never taken as a name. These passes run only with a spec.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from functools import cache, lru_cache
from importlib.resources import files

from ._heuristics import outside, outside_placeholders
from ._known import fold, name_finder

type _Span = tuple[int, int]
type Find = Callable[[str], list[_Span]]

_NAME_WORD = r"[^\W\d_](?:[^\W\d_]|['’-](?=[^\W\d_])){0,39}"
_WORD = re.compile(_NAME_WORD)
_PARTICLES = frozenset("van von der den de del della di da du la le ter ten bin al el".split())
_GAP = r"[ \t]{1,3}"
_LAST_WORD = re.compile(rf"{_NAME_WORD}[ \t]{{1,3}}$")


@lru_cache(maxsize=4096)
def _folded(word: str) -> str:
    return fold(word)[0]


@cache
def _words(resource: str) -> frozenset[str]:
    text = files(__package__).joinpath("data", "names", resource).read_text(encoding="utf-8")
    return frozenset(_folded(w) for line in text.splitlines() if not line.startswith("#") for w in line.split())


def given_names() -> frozenset[str]:
    return _words("first_names.txt")


def stop_words() -> frozenset[str]:
    """Words that are never a name, or part of one, on their own."""
    return _words("common_words.txt")


def word_names() -> frozenset[str]:
    """Names that are also everyday words, and every stop word: a name only with more evidence."""
    return _words("word_names.txt") | stop_words()


def _bare(word: str) -> str:
    """`word` folded, without a possessive `'s`."""
    return re.sub(r"['’]s$", "", _folded(word))


def _whole(text: str, start: int, end: int) -> bool:
    """Whether text[start:end] is a whole word: no letter, digit, `_`, `@` or placeholder bracket touches it."""
    before = text[start - 1] if start else " "
    after = text[end] if end < len(text) else " "
    return not (before.isalnum() or before in "_@[]/" or after.isalnum() or after in "_@[]/")


def _capitalised(word: str) -> bool:
    # "Jane", "McAllister", "O'Brien", "Jae-won"; not "AM", "CET" or "ID", which are all capitals.
    return word[0].isupper() and (len(word) > 4 or not word.isupper())


class NameRules:
    """The name passes for one spec: its cues (for lowercase names after them), not_names and vocabulary."""

    def __init__(self, cues: Iterable[str], not_names: frozenset[str], vocabulary: Iterable[str]) -> None:
        phrases = {" ".join(_folded(v).split()) for v in vocabulary}
        self._vocabulary = name_finder(phrases, parts=False) if phrases else None
        self._last: tuple[str | None, list[_Span]] = (None, [])
        # A one-word brand ("Pandora") is never a name word; a word of a longer one ("Jack" of "Jack & Jones") may be.
        self.stop = stop_words() | {_folded(n) for n in not_names} | {p for p in phrases if " " not in p}
        self._given = given_names()
        self._wordlike = word_names() | self.stop
        signoffs = sorted({*_SIGN_OFFS, *(c.casefold() for c in cues)}, key=lambda c: (-len(c), c))
        alternation = "|".join(r"\s{1,4}".join(map(re.escape, c.split())) for c in signoffs if c[-1].isalpha())
        self._lowercase_after = re.compile(
            rf"(?<![^\W_])(?i:{alternation})(?![^\W_])[ \t]{{0,8}}[,.!]?[ \t]{{0,8}}(?:\r?\n[ \t]{{0,8}})?"
            rf"([^\W\d_][^\W\d_'’-]{{1,39}}(?:[ \t]{{1,3}}[^\W\d_][^\W\d_'’-]{{1,39}})?)[ \t]{{0,8}}[,.!]?[ \t]{{0,8}}"
            rf"(?=\r?\n|$)"
        )

    # --- word tests ---

    def surname(self, text: str, w: re.Match[str]) -> bool:
        """A capitalised whole word that may follow a given name: not a stop word ("Bruder", "Mvg", "Team")."""
        return _capitalised(w[0]) and _whole(text, *w.span()) and _bare(w[0]) not in self.stop

    def given(self, word: str, *, alone: bool) -> bool:
        """A given name; `alone`, one that isn't also an everyday word ("Will", "Grace"), so needs no surname."""
        bare = _bare(word)
        if not any(p in self._given for p in (bare, bare.split("-")[0])):
            return False
        return not alone or bare not in self._wordlike

    def _name_run(self, text: str, start: int, limit: int) -> int:
        """The end of up to `limit` surname-like words from `start`, on one line, or -1. A lowercase particle ("van",
        "de") is taken only before such a word; a possessive `'s` ends the run and stays outside it."""
        end, taken, at = -1, 0, start
        while taken < limit and (w := _WORD.match(text, at)):
            gap = re.match(_GAP, text[w.end() :])
            if w[0] in _PARTICLES:  # lowercase only: "De" is a word or a name
                if gap is None:
                    break
                at = w.end() + gap.end()
                continue
            if not self.surname(text, w):
                break
            end, taken = w.end(), taken + 1
            if re.search(r"['’]s$", w[0]):
                end -= 2
                break
            if gap is None:
                break
            at = w.end() + gap.end()
        return end

    # --- passes ---

    def passes(self) -> list[tuple[str, Find]]:
        finds = [self._chat, self._attribution, self._titled, self._initials, self._given_names, self._lowercase]
        return [("name", self.protect(f)) for f in finds]

    def protect(self, find: Find) -> Find:
        """`find`, without what touches a placeholder or a vocabulary phrase."""

        def protected(text: str) -> list[_Span]:
            found = outside_placeholders(text, find(text))
            return outside(text, found, self._vocabulary_spans(text)) if found else found

        return protected

    def _vocabulary_spans(self, text: str) -> list[_Span]:
        """Where vocabulary phrases are in `text`, worked out again only when the text has changed."""
        if self._vocabulary is None:
            return []
        last = self._last  # one read: a spec is shared between threads
        if last[0] != text:
            self._last = last = (text, self._vocabulary(text))
        return last[1]

    def _given_names(self, text: str) -> list[_Span]:
        """A given name with any surname after it ("Siobhan", "Ngozi Fernando"); one that is also a word ("Grace",
        "Will") only with a surname. A possessive ("Siobhan's", "Priyas Bruder") ends the name."""
        spans: list[_Span] = []
        at = 0
        while w := _WORD.search(text, at):
            at = w.end()
            if not (_capitalised(w[0]) and _whole(text, *w.span())):
                continue
            word = re.sub(r"['’]s$", "", w[0])
            if word == w[0] and word[-1] in "s'" and not self.given(word, alone=False):
                word = word[:-1]  # a genitive "s" or "'" after a name not ending in s: "Priyas", "Joris'"
            if not self.given(word, alone=False):
                continue
            end = w.start() + len(word)
            if word != w[0]:
                if self.given(word, alone=True):
                    spans.append((w.start(), end))
                continue
            gap = re.match(_GAP, text[end:])
            surname = self._name_run(text, end + gap.end(), 3) if gap else -1
            if surname < 0 and not self.given(word, alone=True):
                continue
            spans.append((w.start(), max(end, surname)))
            at = max(end, surname)
        return spans

    _TITLES = re.compile(
        r"(?<![^\W_])(?:mr|mrs|ms|miss|mx|dr|prof|herr|frau|hr|fru|monsieur|madame|mademoiselle|mme|mlle|m\.|sr|sra|"
        r"srta|señor|señora|señorita|don|doña|dhr|mevr|mevrouw|meneer|pan|pani|pana|panią|panu|panem|sig|sig\.ra)"
        r"(?:\.|(?![^\W_]))[ \t]{1,3}",
        re.IGNORECASE,
    )

    def _titled(self, text: str) -> list[_Span]:
        """The name after a title: "Herr Abubakar", "Mme Moreau", "Mr. van der Berg" (the title stays)."""
        spans: list[_Span] = []
        for m in self._TITLES.finditer(text):
            if not text[m.start()].isupper():
                continue  # "pan" and "don" are words too
            end = self._name_run(text, m.end(), 3)
            if end > 0:
                spans.append((m.end(), end))
        return spans

    _INITIALS = re.compile(r"(?<![^\W_.])(?:[A-Z]\.[ \t]?){1,2}(?=[^\W\d_])")

    def _initials(self, text: str) -> list[_Span]:
        """Initials and a surname: "J. Ashworth", "A.B. Mensah"."""
        spans: list[_Span] = []
        for m in self._INITIALS.finditer(text):
            before = _LAST_WORD.search(text, 0, m.start())
            if before and _capitalised(before[0]) and not self.given(before[0], alone=False):
                continue  # a town's district ("Aarhus C."), a street, a brand
            end = self._name_run(text, m.end(), 2)
            if end > 0:
                spans.append((m.start(), end))
        return spans

    _CHAT = re.compile(
        # A timestamp of a word or two with a digit ("14:02", "[2025-12-03 14:02]", "14:02 CET"), or a role of up to
        # three words and a bracket ("Visitor (", "Internal note ("); then the speaker and ":".
        rf"^[ \t]{{0,8}}(?P<stamp>(?:[\[(]?(?=[^\s\[\]()]{{0,29}}\d)[^\s\[\]()]{{1,30}}[\])]?[ \t]{{1,3}}){{1,3}}"
        rf"(?:[A-Z]{{2,5}}[ \t]{{1,3}})?)?"
        rf"(?P<role>(?:[^\W\d_]{{2,20}}[ \t]{{1,3}}){{0,2}}[^\W\d_]{{2,20}}[ \t]{{0,3}}\()?"
        rf"(?P<name>{_NAME_WORD}(?:[ \t]{{1,3}}{_NAME_WORD}){{0,3}})[ \t]{{0,3}}(?(role)\))[ \t]{{0,3}}:(?=[ \t]|$)",
        re.MULTILINE,
    )

    def _chat(self, text: str) -> list[_Span]:
        """A chat line's speaker: "14:02 Jane Doe: hi", "Visitor (Jane): hi", or "Jane: hi" when Jane is a given
        name. After a timestamp or a role the speaker may be any word that isn't a stop word, even lowercase; a role
        word before the name ("Agent Sam") stays."""
        spans: list[_Span] = []
        for m in self._CHAT.finditer(text):
            words = list(_WORD.finditer(text, *m.span("name")))
            role = False
            while words and _bare(words[0][0]) in _CHAT_ROLES:
                words.pop(0)
                role = True
            if not words or any(_bare(w[0]) in self.stop for w in words if w[0] not in _PARTICLES):
                continue
            if m["stamp"] or m["role"]:
                if all(w[0].islower() for w in words) and len(words) > 2:
                    continue
            elif role:
                if not all(self.surname(text, w) or self.given(w[0], alone=False) for w in words):
                    continue
            elif not (self.given(words[0][0], alone=True) and all(self.surname(text, w) for w in words[1:])):
                continue
            spans.append((words[0].start(), m.end("name")))
        return spans

    _WROTE = r"(?:wrote|skrev|schrieb|a\s+écrit|escribió|schreef|napisał\(a\)|napisała|napisał|scrisse|escreveu)"
    _ADDRESS = r"(?:[ \t]{0,3}(?:<[^<>\n]{1,200}>|\(?<?\[email\]>?\)?))?"
    _BEFORE_WROTE = re.compile(
        rf"((?:{_NAME_WORD}[ \t]{{1,3}}){{0,3}}{_NAME_WORD}){_ADDRESS}[ \t]{{0,3}}{_WROTE}[ \t]{{0,3}}:"
    )
    _AFTER_WROTE = re.compile(
        rf"(?<![^\W_]){_WROTE}[ \t]{{1,3}}((?:{_NAME_WORD}[ \t]{{1,3}}){{0,3}}{_NAME_WORD}){_ADDRESS}[ \t]{{0,3}}:"
    )

    def _attribution(self, text: str) -> list[_Span]:
        """The writer in a quote attribution: "On 3 Dec, Jane Doe <a@b> wrote:", "Am 3. Dez. schrieb Jane Doe:"."""
        spans: list[_Span] = []
        for m in self._BEFORE_WROTE.finditer(text):
            words = list(_WORD.finditer(text, *m.span(1)))
            start = -1
            for w in reversed(words):
                if w[0].casefold() in _PARTICLES and start >= 0:
                    continue
                if not self.surname(text, w):
                    break
                start = w.start()
            if start >= 0:
                spans.append((start, m.end(1)))
        for m in self._AFTER_WROTE.finditer(text):
            end = self._name_run(text, m.start(1), 4)
            if end > 0:
                spans.append((m.start(1), end))
        return spans

    def _lowercase(self, text: str) -> list[_Span]:
        """A lowercase name ending its line after a sign-off: "Cheers, ayşe", "Mvh. wei", "LG sunny"."""
        spans: list[_Span] = []
        for m in self._lowercase_after.finditer(text):
            words = list(_WORD.finditer(text, *m.span(1)))
            if words and all(
                w[0].islower() and (_bare(w[0]) not in self.stop or self.given(w[0], alone=False)) for w in words
            ):
                spans.append(m.span(1))
        return spans

    # --- from emails, and everywhere ---

    def propagate(self, names: Iterable[str], emails: Iterable[str]) -> Find | None:
        """Each name already found, and each name in an email address's local part, wherever else it appears."""
        values = {v for v in (self._clean(n) for n in names) if v}
        weak: set[str] = set()  # from emails: matched capitalised only, unless a given name
        for email in emails:
            for part in _local_parts(email.split("@")[0]):
                if part not in self.stop and part not in _ROLES:
                    (values if part in self._given and part not in self._wordlike else weak).add(part)
        if not values and not weak:
            return None
        return self.protect(name_finder(values | weak, capital_only=self._wordlike | (weak - values)))

    def _clean(self, name: str) -> str:
        """A found name's words, without titles, initials, stop words and vocabulary."""
        words = [w[0] for w in _WORD.finditer(name)]
        kept = [w for w in words if len(w) > 1 and _bare(w) not in self.stop and w.casefold() not in _PARTICLES]
        return _folded(" ".join(kept))


def _local_parts(local: str) -> list[str]:
    """Name-like parts of an email's local part: "jane.doe85" gives "jane" and "doe"; "jdoe" gives "doe"."""
    parts = [_folded(p) for p in re.split(r"[._+\-\d]+", local) if len(p) >= 3 and p.isalpha()]
    if len(parts) == 1 and parts[0] == _folded(local) and parts[0] not in given_names() and len(parts[0]) >= 5:
        parts.append(parts[0][1:])  # "jdoe", "wsmit": an initial and a surname, perhaps
    return parts


# Words naming a chat speaker's role before the name: "Agent Sam: hi".
_CHAT_ROLES = frozenset(
    "agent customer visitor support operator bot user guest client kunde kundin klant cliente".split()
)

# Local parts that name a mailbox, not a person.
_ROLES = frozenset(
    """
    support info noreply reply help contact kontakt admin sales billing team hello mail post office orders order
    returns payments accounts customer customers care service services kundeservice kundenservice kundendienst
    klantenservice servicio atencion serwis biuro news newsletter notifications notification alerts test user example
    webmaster postmaster mailer daemon hr jobs press media marketing shop store hej hallo bonjour hola
    """.split()
)

# Sign-offs a lowercase name may end the line after, in the languages the SDK sees; a spec's cues are added to them.
_SIGN_OFFS = (
    "thanks",
    "thank you",
    "many thanks",
    "cheers",
    "regards",
    "best",
    "best wishes",
    "kind regards",
    "mvh",
    "vh",
    "hilsen",
    "venlig hilsen",
    "lg",
    "vg",
    "grüße",
    "gruß",
    "cordialement",
    "bonne journée",
    "merci",
    "saludos",
    "un saludo",
    "gracias",
    "groetjes",
    "groet",
    "mvg",
    "gr",
    "pozdrawiam",
    "pozdrowienia",
    "dzięki",
)
