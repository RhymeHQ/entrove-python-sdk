"""The vault: swaps PII for same-shape dummies on the way into a model, and back on the way out.

One `Vault` serves one run. It finds PII as `redact_text` does (the spec, the known values, and every value it has
already swapped, so a value found once is swapped everywhere after), and gives each value a dummy drawn from
HMAC(secret, kind + normalised value): the same value always gets the same dummy, and a vault made with the same spec,
known values and secret gives the same dummies for the same texts. A dummy keeps the value's shape: a card passes
Luhn, an IBAN mod-97, a date of birth is a real date, a value a spec shape or a built-in rule finds is found by it again
in the same place; emails use reserved example domains, phones fictional ranges where a country has one (UK, North
America), IPs the documentation ranges, and names come from a fixed synthetic list, each part of a name on its own, so
"Jane" and "Jane Doe" stay consistent.

`decode` swaps dummies back (case, spacing and a possessive `s` may differ) and refuses a PII-shaped value the model
was never given. `placeholders` turns dummies into `[kind]` for what is sent to Entrove.

Values live only in this object's memory: they are never logged, never in an error message or a repr, and the vault
can't be pickled or copied.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import random
import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from datetime import date
from typing import Any, NoReturn

from ._known import fold
from ._mask import luhn
from ._pii import Known, known_passes, pii_spans, redact_text
from ._spec import _PARTICLES as PARTICLES
from ._spec import RedactionSpec, resolve

_TRIES = 64  # draws per value before the first draw that collides with nothing is taken
_CONTEXT = 60  # characters on each side a dummy is checked in
_MAX_KNOWN = 200  # values per kind fed back into detection, as `known` allows


class VaultError(ValueError):
    """A value can't be swapped or swapped back. The message names a kind, never a value."""


# Synthetic name words, invented so that none is a real name, place or word ("Bravix", "Tavzand"): a real one would
# be sent as a dummy and swapped back into someone else's name.
_ONSETS = "Bra Cor Dav Elv Fen Gal Hask Ith Jor Kel Lor Mav Nev Orl Per Quel Ros Syl Tav Ulv Vash Wen Yor Zan".split()
_ENDINGS = "vix zand thryl quin drex ryth zor kesh".split()
_NAMES = [onset + ending for onset in _ONSETS for ending in _ENDINGS]
_DOMAINS = ["example.org", "example.net", "example.com"]
_TEST_NETS = ["192.0.2", "198.51.100", "203.0.113"]  # RFC 5737
# Address words kept as written: they carry the address's form, not the person's.
_STREET_WORDS = frozenset(
    """
    street st road rd lane ln avenue ave av way drive dr close court ct place pl square sq gardens grove crescent
    terrace flat apt apartment unit suite floor fl sal th tv mf st. rue avenue boulevard bd bis allee allée chemin
    impasse place calle avenida avda plaza paseo piso puerta via viale piazza corso ulica ul al os plac straße strasse
    str weg platz gasse ring allee laan straat plein gracht weg dijk kade vej gade allé stræde plads torv vägen gatan
    """.split()
)
_STREET_SUFFIXES = tuple(
    "vej gade allé stræde plads straße strasse weg platz gasse ring allee straat laan plein gracht vägen gatan".split()
)


def _key(value: str) -> str:
    """A value as it is compared: case and accents folded, everything but letters and digits dropped."""
    return re.sub(r"[\W_]+", "", fold(unicodedata.normalize("NFKC", value))[0])


def _styled(word: str, like: str) -> str:
    """`word` in the case `like` is written in."""
    if like.isupper() and len(like) > 1:
        return word.upper()
    if like.islower():
        return word.lower()
    return word[:1].upper() + word[1:].lower()


def _shaped(value: str, rng: random.Random) -> str:
    """Each digit, capital and lowercase letter swapped for a random one of its class; everything else kept."""
    out = []
    for c in value:
        if c.isdigit():
            out.append(rng.choice("0123456789"))
        elif c.isalpha():
            letter = rng.choice("abcdefghijklmnopqrstuvwxyz")
            out.append(letter.upper() if c.isupper() else letter)
        else:
            out.append(c)
    return "".join(out)


def _with_digits(value: str, digits: str) -> str:
    """`value` with its digits, in order, replaced by `digits`."""
    it = iter(digits)
    return "".join(next(it) if c.isdigit() else c for c in value)


def _card(value: str, rng: random.Random) -> str:
    digits = [c for c in value if c.isdigit()]
    body = digits[0] + "".join(rng.choice("0123456789") for _ in digits[1:-1])
    check = next(d for d in "0123456789" if luhn(body + d))
    return _with_digits(value, body + check)


def _iban(value: str, rng: random.Random) -> str:
    bban = _shaped(re.sub(r"[\W_]", "", value)[4:], rng).upper()
    country = value[:2].upper()
    number = int("".join(str(int(c, 36)) for c in bban + country + "00"))
    compact = f"{country}{98 - number % 97:02d}{bban}"
    it = iter(compact)
    return "".join(next(it) if c.isalnum() else c for c in value)


def _phone(value: str, rng: random.Random) -> str:
    digits = "".join(c for c in value if c.isdigit())
    plus = value.lstrip().startswith("+")
    prefix = "00" if not plus and digits.startswith("00") else ""
    national = digits[len(prefix) :] if prefix or plus else digits
    tail = lambda n: "".join(rng.choice("0123456789") for _ in range(n))  # noqa: E731
    if (prefix or plus) and national.startswith("44") and len(national) == 12 and national[2] == "7":
        new = "447700900" + tail(3)  # Ofcom's drama range
    elif not (prefix or plus) and len(national) == 11 and national.startswith("07"):
        new = "07700900" + tail(3)
    elif (prefix or plus) and national.startswith("1") and len(national) == 11:
        new = "1" + rng.choice("23456789") + tail(2) + "55501" + tail(2)  # NANP's fictional 555-01XX
    elif not (prefix or plus) and len(national) == 10 and national[0] in "23456789":
        new = rng.choice("23456789") + tail(2) + "55501" + tail(2)
    else:
        # The country code (or trunk 0) and the first digit stay, so the number still reads as that country's.
        keep = 3 if (prefix or plus) else 1
        new = national[:keep] + rng.choice("123456789") + tail(len(national) - keep - 1)
    return _with_digits(value, prefix + new)


# Month names in the languages the eval and the SDK's date rules know, folded; a word matches a name it is, or a
# prefix of three letters or more that only one month's names share ("sept", "juil").
_MONTH_NAMES = [
    "january januar janner janvier enero gennaio januari styczen jan",
    "february februar fevrier febrero febbraio februari luty feb",
    "march marz mars marzo maart marts marzec mar",
    "april avril abril aprile kwiecien apr",
    "may mai mayo maggio mei maj",
    "june juni juin junio giugno czerwiec jun",
    "july juli juillet julio luglio lipiec jul",
    "august aout agosto augustus sierpien aug",
    "september septembre septiembre setiembre settembre wrzesien sep sept",
    "october oktober octobre octubre ottobre pazdziernik oct okt",
    "november novembre noviembre listopad nov",
    "december dezember decembre diciembre dicembre grudzien dec dez",
]


def _month(word: str) -> int | None:
    exact = {n for n, names in enumerate(_MONTH_NAMES, 1) if word in names.split()}
    prefix = {n for n, names in enumerate(_MONTH_NAMES, 1) if any(name.startswith(word) for name in names.split())}
    found = exact or (prefix if len(word) >= 3 else set())
    return found.pop() if len(found) == 1 else None


def _year(year: int) -> int:
    """A two-digit year in the last hundred years, as a person reading it would take it."""
    if year > 99:
        return year
    this = date.today().year
    century = this - this % 100
    return century + year if year <= this % 100 else century - 100 + year


def _readings(value: str) -> list[date | None]:
    """The date `value` reads as, day-month-year, year-month-day and month-day-year in turn (None where it doesn't)."""
    groups = [int(g) for g in re.findall(r"\d+", value)]
    if len(groups) == 2:  # a month written as a word
        month = next((m for w in re.findall(r"[^\W\d_]{3,}", fold(value)[0]) if (m := _month(w))), None)
        groups = [min(groups), month, max(groups)] if month else []
    if len(groups) != 3:
        return []
    a, b, c = groups
    out: list[date | None] = []
    for year, month, day in ((c, b, a), (a, b, c), (c, a, b)):
        try:
            out.append(date(_year(year), month, day))
        except ValueError:
            out.append(None)
    return out


def _dob(value: str, rng: random.Random) -> str:
    """Random digits, the century kept, until the date reads in exactly the orders the real one does, so a date the
    model parses from it decodes in the order it chose."""
    digits = [c for c in value if c.isdigit()]

    def shape(readings: list[date | None]) -> tuple[list[bool], int]:  # the orders it reads in, and how many dates
        return [r is not None for r in readings], len({r for r in readings if r})

    wanted = shape(_readings(value))
    for _ in range(500):
        candidate = _with_digits(value, "".join(rng.choice("0123456789") for _ in digits))
        for m in re.finditer(r"\d{4}", value):  # a four-digit year keeps its century
            candidate = candidate[: m.start()] + value[m.start() : m.start() + 2] + candidate[m.start() + 2 :]
        # Groups written the same in the real date ("05-05-1985", "11/11/11") are the same in the dummy, else it
        # rarely reads in as few dates.
        groups = [m.span() for m in re.finditer(r"\d+", value)]
        for i, (start, end) in enumerate(groups):
            same = next((g for g in groups[:i] if value[g[0] : g[1]] == value[start:end]), None)
            if same is not None:
                candidate = candidate[:start] + candidate[same[0] : same[1]] + candidate[end:]
        if shape(_readings(candidate)) == wanted:
            return candidate
    return _shaped(value, rng)


def _address(value: str, rng: random.Random) -> str:
    out = []
    for word in re.split(r"([\W_]+)", value):
        folded = fold(word)[0]
        if not any(c.isalnum() for c in word):
            out.append(word)
        elif any(c.isdigit() for c in word):
            out.append(_shaped(word, rng))
        elif folded in _STREET_WORDS or len(word) <= 2:
            out.append(word)
        else:
            suffix = next((s for s in _STREET_SUFFIXES if folded.endswith(fold(s)[0]) and len(folded) > len(s)), "")
            stem = rng.choice(_NAMES)
            out.append(_styled(stem, word) + (word[-len(suffix) :] if suffix else ""))
    return "".join(out)


def _url(value: str, rng: random.Random) -> str:
    m = re.match(r"(?i)(https?://)?(www\.)?([^/?#]*)(.*)", value, re.DOTALL)
    assert m is not None
    return (m[1] or "") + (m[2] or "") + rng.choice(_DOMAINS) + _shaped(m[4], rng)


def _email(value: str, rng: random.Random) -> str:
    local = value.rpartition("@")[0]
    return f"{_shaped(local, rng)}@{rng.choice(_DOMAINS)}"


_DRAW: dict[str, Callable[[str, random.Random], str]] = {
    "email": _email,
    "url": _url,
    "ip": lambda v, rng: f"{rng.choice(_TEST_NETS)}.{rng.randint(1, 254)}",
    "card": _card,
    "iban": _iban,
    "phone": _phone,
    "dob": _dob,
    "address": _address,
}
# A JSON or repr escape (`\n`, `\t`, `\r`, `\"`) is read as the whitespace or quote it stands for, kept two characters
# long so spans still fit the text: otherwise "Regards,\nJane" reads as one word "nJane".
_ESCAPE = re.compile(r'\\[nrt"]')


def _unescaped(m: re.Match[str]) -> str:
    return {"\\n": " \n", '\\"': ' "'}.get(m[0], "  ")


# The parts of one name, each swapped on its own, as the one `[name]` redact_text would write.
_NAME_RUN = re.compile(rf"\[name\](?:(?:[ \t]*-[ \t]*|[ \t]+(?:(?:{'|'.join(sorted(PARTICLES))})[ \t]+)*)\[name\])+")
_NAME_PART = re.compile(r"[^\W\d_](?:[^\W\d_]|['’](?=[^\W\d_]))*")


class Vault:
    """Swaps one run's PII for dummies and back. Make one per run; see the module's docstring."""

    __slots__ = (
        "_cache",
        "_dummies",
        "_finds",
        "_given",
        "_reals",
        "_secret",
        "_sent",
        "_spec",
        "_swap",
        "_text",
        "_version",
    )

    def __init__(
        self,
        spec: RedactionSpec | str | os.PathLike[str] | None = None,
        known: Known | None = None,
        secret: bytes | None = None,
    ) -> None:
        self._spec = resolve(spec)
        self._secret = secret if secret is not None else os.urandom(32)
        self._reals: dict[str, tuple[str, str]] = {}  # real key -> (dummy, kind)
        self._dummies: dict[str, tuple[str, str]] = {}  # dummy key -> (real, kind)
        self._sent: dict[str, None] = {}  # what the model was given, folded, to tell its own values from new ones
        self._cache: tuple[int, dict[str, str]] = (0, {})
        self._version = 0
        self._text = ""  # the text being encoded, as compared: a dummy must not already be in it
        self._finds: tuple[int, list[Any]] | None = None
        self._swap: tuple[int, re.Pattern[str] | None] | None = None
        if isinstance(known, Mapping):
            known = {k: v if isinstance(v, str) or not isinstance(v, Iterable) else list(v) for k, v in known.items()}
        known_passes(known)  # checks `known` as redact_text does, never quoting a value
        self._given: dict[str, list[str]] = {k: list(v) for k, v in (known or {}).items()}  # type: ignore[arg-type]
        # In a fixed order, so a vault made with the same known values and secret gives them the same dummies.
        for kind in sorted(known or {}):
            for value in sorted(set(known[kind])):  # type: ignore[index]
                self._dummy(kind, value, "", "")

    def __repr__(self) -> str:
        return f"Vault({len(self._reals)} values)"

    def __reduce__(self) -> NoReturn:
        raise TypeError("a Vault holds PII and can't be pickled or copied")

    def __copy__(self) -> NoReturn:
        self.__reduce__()

    def __deepcopy__(self, memo: Any) -> NoReturn:
        self.__reduce__()

    # --- the three directions -------------------------------------------------------------------------------------

    def encode(self, text: str) -> str:
        """`text` with each PII value swapped for its dummy; dummies already in it stay as they are."""
        if self._cache[0] != self._version:
            self._cache = (self._version, {})
        if (cached := self._cache[1].get(text)) is not None:
            return cached
        version = self._version
        self._text = _key(text)
        spans = self._spans(text)
        for start, end, kind in spans:
            self._swapped(kind, text, start, end)
        if self._version != version:
            # It taught the vault a value: look again, so an earlier mention of it is swapped too, keeping what the
            # first look found (a known part can split a name the first look took whole).
            spans = _union(spans + self._spans(text))
        out, at = [], 0
        for start, end, kind in spans:
            out += [text[at:start], self._swapped(kind, text, start, end)]
            at = end
        encoded = "".join(out) + text[at:]
        if self._cache[0] != self._version:
            self._cache = (self._version, {})
        self._cache[1][text] = encoded
        self._sent[" ".join(fold(encoded)[0].split())] = None
        self._text = ""
        return encoded

    def decode(self, text: str) -> str:
        """`text` with each dummy swapped back for its real value. Raises `VaultError` if it holds a value that looks
        like PII but is neither a dummy nor something the model was given."""
        dummies = self._swap_pattern()
        for start, end, kind in self._spans(text):
            value = text[start:end]
            rest = dummies.sub("", value) if dummies else value
            if not _key(rest) or _key(value) in self._reals:
                continue
            given = r"\s+".join(map(re.escape, fold(value)[0].split()))
            if not re.search(rf"(?<![^\W_]){given}(?![^\W_])", "\n".join(self._sent)):
                raise VaultError(f"holds a value of kind {kind} that the model was never given")
        return self._replace(text, lambda real, kind, written: _as_written(real, kind, written))

    def decode_date(self, value: date) -> date | None:
        """The real date of birth a dummy one stands for, matched by the date it reads as in the same order, however
        it was written; None when `value` is no dummy's date. Raises `VaultError` when it is one but can't be told
        back for certain (two dummies, or an order the real date doesn't read in)."""
        reals: set[date | None] = set()
        for dummy, kind in self._reals.values():
            if kind == "dob":
                real = self._dummies[_key(dummy)][0]
                reals |= {r for d, r in zip(_readings(dummy), _readings(real), strict=False) if d == value}
        if len(reals) > 1 or None in reals:
            raise VaultError("a date of birth that can't be swapped back for certain")
        return reals.pop() if reals else None

    def placeholders(self, text: str) -> str:
        """`text` with each dummy, and any PII left, as its `[kind]`: for what is sent to Entrove."""
        swapped = self._replace(text, lambda real, kind, written: f"[{kind}]")
        return _NAME_RUN.sub("[name]", redact_text(swapped, spec=self._spec, known=self._known()).text)

    # --- swapping in ----------------------------------------------------------------------------------------------

    def _known(self) -> dict[str, list[str]]:
        """The caller's known values, then every value swapped so far, so a value found once is found everywhere. A
        name part found by a rule needs three letters: a two-letter false find ("My") would otherwise go everywhere."""
        known = {kind: values[:_MAX_KNOWN] for kind, values in self._given.items()}
        for real, kind in self._dummies.values():
            values = known.setdefault(kind, [])
            if len(values) < _MAX_KNOWN and len(real) <= 200 and (kind != "name" or len(real) >= 3):
                values.append(real)
        return known

    def _spans(self, text: str) -> list[tuple[int, int, str]]:
        if self._finds is None or self._finds[0] != self._version:
            self._finds = (self._version, known_passes(self._known()))
        return pii_spans(_ESCAPE.sub(_unescaped, text), spec=self._spec, known=self._finds[1])

    def _swapped(self, kind: str, text: str, start: int, end: int) -> str:
        value = text[start:end]
        if _key(value) in self._dummies:
            return value
        if kind != "name":
            return self._dummy(kind, value, text[max(0, start - _CONTEXT) : start], text[end : end + _CONTEXT])
        # Each part of a name on its own, so a first name alone gets the same dummy as in the full name.
        return _NAME_PART.sub(lambda m: m[0] if _key(m[0]) in self._dummies else self._name(m[0]), value)

    def _rng(self, kind: str, key: str, attempt: int) -> random.Random:
        digest = hmac.new(self._secret, f"{kind}\0{key}\0{attempt}".encode(), hashlib.sha256).digest()
        return random.Random(digest)

    def _free(self, key: str, real_key: str) -> bool:
        free = key != real_key and key not in self._reals and key not in self._dummies
        return bool(key) and free and key not in self._text

    def _name(self, part: str) -> str:
        if len(part) < 2:
            return part  # an initial says little, and a one-letter dummy would decode every stray capital
        if (found := self._reals.get(key := _key(part))) is not None:
            return _styled(found[0], part)
        if part[-1:] in "sS" and (found := self._reals.get(key[:-1])) is not None and found[1] == "name":
            return _styled(found[0], part) + part[-1]  # a genitive without an apostrophe: "Janes", as Danish writes it
        for attempt in range(_TRIES * 4):
            candidate = _styled(self._rng("name", key, attempt).choice(_NAMES), part)
            if self._free(_key(candidate), key):
                return self._store(key, part, candidate, "name")
        # Every listed name is taken: two of them joined.
        rng = self._rng("name", key, -1)
        while not self._free(_key(candidate := _styled(rng.choice(_NAMES) + rng.choice(_NAMES).lower(), part)), key):
            pass
        return self._store(key, part, candidate, "name")

    def _dummy(self, kind: str, value: str, before: str, after: str) -> str:
        if kind == "name":
            return _NAME_PART.sub(lambda m: self._name(m[0]), value)
        if (found := self._reals.get(key := _key(value))) is not None:
            return found[0]
        draw = _DRAW.get(kind, _shaped)
        # A value the rules find in its place must give a dummy they find there too, as the same kind.
        found_as = (len(before), len(before) + len(value), kind)
        must_fit = found_as in self._bare_spans(before + value + after)
        first = None
        for attempt in range(_TRIES):
            candidate = draw(value, self._rng(kind, key, attempt))
            if not self._free(_key(candidate), key):
                continue
            if not must_fit or (len(before), len(before) + len(candidate), kind) in self._bare_spans(
                before + candidate + after
            ):
                return self._store(key, value, candidate, kind)
            first = first or candidate
        if first is None:
            raise VaultError(f"no free dummy for a value of kind {kind}")
        return self._store(key, value, first, kind)

    def _bare_spans(self, text: str) -> list[tuple[int, int, str]]:
        return pii_spans(text, spec=self._spec, known=[])

    def _store(self, key: str, real: str, dummy: str, kind: str) -> str:
        self._reals[key] = (dummy, kind)
        self._dummies[_key(dummy)] = (real, kind)
        self._version += 1
        return dummy

    # --- swapping out ---------------------------------------------------------------------------------------------

    def _swap_pattern(self) -> re.Pattern[str] | None:
        """Every dummy, longest first, letting case and the spacing between its letters and digits differ."""
        if self._swap is None or self._swap[0] != self._version:
            forms = []
            for dummy, kind in self._reals.values():
                chars = [re.escape(c) for c in dummy if c.isalnum()]
                # Its punctuation at either end ("+45 …") is taken when written, so it isn't left behind.
                lead = re.escape(re.match(r"[\W_]*", dummy)[0])  # type: ignore[index]
                trail = re.escape(re.search(r"[\W_]*$", dummy)[0])  # type: ignore[index]
                core = r"[\W_]{0,3}".join(chars)
                forms.append((len(chars), rf"(?:{lead})?{core}(?:{trail})?" if lead or trail else core, kind == "name"))
            alternation = "|".join(
                rf"{form}(?=s?(?![^\W_]))" if name else rf"{form}(?![^\W_])"
                for _, form, name in sorted(forms, key=lambda f: -f[0])
            )
            self._swap = (self._version, re.compile(rf"(?<![^\W_])(?:{alternation})", re.IGNORECASE) if forms else None)
        return self._swap[1]

    def _replace(self, text: str, swap: Callable[[str, str, str], str]) -> str:
        pattern = self._swap_pattern()
        if pattern is None:
            return text

        # Matched on the same view detection reads, so a dummy right after an escaped `\n` is found too.
        out, at = [], 0
        for m in pattern.finditer(_ESCAPE.sub(_unescaped, text)):
            written = text[m.start() : m.end()]
            if (found := self._dummies.get(_key(written))) is not None:
                out += [text[at : m.start()], swap(found[0], found[1], written)]
                at = m.end()
        return "".join(out) + text[at:]


def _as_written(real: str, kind: str, written: str) -> str:
    """The real value as given; a name in the case the model wrote its dummy in, when that is all one case."""
    if kind == "name" and len(written) > 1 and written.isupper():
        return real.upper()
    if kind == "name" and written.islower():
        return real.lower()
    return real


def _union(spans: list[tuple[int, int, str]]) -> list[tuple[int, int, str]]:
    """Overlapping spans joined, each taking the kind of its longest part, in text order."""
    out: list[tuple[int, int, str, int]] = []
    for start, end, kind in sorted(spans):
        if out and start < out[-1][1]:
            s, e, k, length = out[-1]
            out[-1] = (s, max(e, end), kind if end - start > length else k, max(length, end - start))
        else:
            out.append((start, end, kind, end - start))
    return [(s, e, k) for s, e, k, _ in out]
