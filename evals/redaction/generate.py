"""Build synthetic support tickets with gold PII spans and hard-negative spans, deterministically from a seed.

A template is text with `{slot}` holes. Each slot is filled from `values` and recorded as a gold span (PII) or a
negative span (must survive). Capitalised words in a template's own text are recorded as `capitalised_word`
negatives, since they sit where names do. The same seed gives the same samples, byte for byte.
"""

from __future__ import annotations

import random
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from . import templates
from . import values as v

# What each gold kind may be masked as and still count as the right kind.
ACCEPTED: dict[str, frozenset[str]] = {
    "name": frozenset({"name"}),
    "email": frozenset({"email"}),
    "phone": frozenset({"phone"}),
    "address": frozenset({"address"}),
    "dob": frozenset({"dob"}),
    "national_id": frozenset({"id"}),
    "card": frozenset({"card"}),
    "pin": frozenset({"code"}),
    "gift_code": frozenset({"code"}),
    "card_serial": frozenset({"code", "card", "id"}),
    "iban": frozenset({"iban"}),
    "bank_account": frozenset({"id", "code"}),
    "sort_code": frozenset({"id", "code"}),
    "username": frozenset({"name", "id"}),
    "payout_link": frozenset({"url"}),
    "order_id": frozenset({"id"}),
    "shop_ref": frozenset({"id"}),
}


@dataclass
class Span:
    start: int
    end: int
    kind: str
    detail: str = ""


@dataclass
class Sample:
    id: str
    split: str
    lang: str
    text: str
    spans: list[Span] = field(default_factory=list)
    negatives: list[Span] = field(default_factory=list)


# A piece of filled text: (text, gold kind or None, negative kind or None, detail).
type Piece = tuple[str, str | None, str | None, str]


class _Ticket:
    """One ticket's cast and values, so the same person, email or card reads the same everywhere in it."""

    def __init__(self, rng: random.Random, lang: str) -> None:
        self.rng, self.lang = rng, lang
        self.person = v.person(rng, lang)
        self.other = v.person(rng, lang)
        self.agent = rng.choice(v.AGENTS)
        self.agent_last = v.person(rng, rng.choice(v.LANGS)).last
        self.cache: dict[str, list[Piece]] = {}

    def fill(self, slot: str) -> list[Piece]:
        if slot.startswith("n_"):  # negatives vary, as dates and times in a thread do
            return _SLOTS[slot](self)
        if slot not in self.cache:
            self.cache[slot] = _SLOTS[slot](self)
        return self.cache[slot]


def _gold(kind: str, detail: str = "") -> Callable[[str], list[Piece]]:
    return lambda text: [(text, kind, None, detail)]


def _name(text: str, detail: str) -> list[Piece]:
    return [(text, "name", None, detail)]


def _possessive(t: _Ticket) -> list[Piece]:
    first = t.person.first
    if t.lang == "en":
        return [*_name(first, "possessive"), (t.rng.choice(["'s", "’s"]), None, None, "")]
    return [*_name(first, "possessive"), ("'" if first.endswith("s") else "s", None, None, "")]


def _last_first(t: _Ticket) -> list[Piece]:
    return [*_name(t.person.last.upper(), "header"), (", ", None, None, ""), *_name(t.person.first.upper(), "header")]


def _nid(t: _Ticket) -> list[Piece]:
    kind = t.rng.choice(v.ID_FOR_LANG[t.lang])
    return [(v.NATIONAL_IDS[kind](t.rng), "national_id", None, kind)]


def _neg(kind: str, make: Callable[[random.Random], str]) -> Callable[[_Ticket], list[Piece]]:
    return lambda t: [(make(t.rng), None, kind, "")]


_SLOTS: dict[str, Callable[[_Ticket], list[Piece]]] = {
    # names
    "first": lambda t: _name(t.person.first, "first"),
    "last": lambda t: _name(t.person.last, "last"),
    "full": lambda t: _name(t.person.full, "full"),
    "first_lc": lambda t: _name(t.person.first.lower(), "lowercase"),
    "full_lc": lambda t: _name(t.person.full.lower(), "lowercase"),
    "first_poss": _possessive,
    "initial_last": lambda t: _name(f"{t.person.first[0]}. {t.person.last}", "initial"),
    "last_first": _last_first,
    "other_first": lambda t: _name(t.other.first, "first"),
    "other_full": lambda t: _name(t.other.full, "full"),
    "agent": lambda t: _name(t.agent, "agent"),
    "agent_full": lambda t: _name(f"{t.agent} {t.agent_last}", "agent"),
    # contact
    "email": lambda t: _gold("email")(v.email(t.rng, t.person)),
    "other_email": lambda t: _gold("email")(v.email(t.rng, t.other)),
    "support_email": lambda t: _gold("email", "company")(t.rng.choice(["support@runa.example", "cs@rewards.test"])),
    "phone": lambda t: _gold("phone", t.lang)(v.phone(t.rng, t.lang)),
    "address": lambda t: _gold("address", t.lang)(v.address(t.rng, t.lang)),
    "address_ml": lambda t: _gold("address", t.lang)(v.address(t.rng, t.lang, oneline=False)),
    "dob": lambda t: _gold("dob", t.lang)(v.dob(t.rng, t.lang)),
    "nid": _nid,
    "username": lambda t: _gold("username")(v.username(t.rng, t.person)),
    # payment and Runa
    "card": lambda t: _gold("card")(v.card(t.rng)),
    "pin": lambda t: _gold("pin")(v.pin(t.rng)),
    "gift_code": lambda t: _gold("gift_code")(v.gift_code(t.rng)),
    "serial": lambda t: _gold("card_serial")(v.serial(t.rng)),
    "iban": lambda t: _gold("iban", t.lang)(v.iban(t.rng, t.lang)),
    "sort_code": lambda t: _gold("sort_code")(v.sort_code(t.rng)),
    "account": lambda t: _gold("bank_account", t.lang)(v.bank_account(t.rng, t.lang)),
    "payout_link": lambda t: _gold("payout_link")(v.payout_link(t.rng)),
    "order_id": lambda t: _gold("order_id")(v.order_id(t.rng)),
    "shop_ref": lambda t: _gold("shop_ref")(v.shop_ref(t.rng)),
    # hard negatives
    "n_error": _neg("error_code", v.neg_error),
    "n_ticket": _neg("ticket_id", v.neg_ticket),
    "n_amount": _neg("amount", v.neg_amount),
    "n_date": _neg("date", v.neg_date),
    "n_time": _neg("timestamp", v.neg_time),
    "n_clock": _neg("timestamp", v.neg_clock),
    "n_version": _neg("version", v.neg_version),
    "n_sku": _neg("sku", v.neg_sku),
    "n_brand": _neg("brand", v.neg_brand),
    "n_kb": _neg("kb_term", v.neg_kb),
}

_HOLE = re.compile(r"\{(\w+)\}")
_CAPITALISED = re.compile(r"(?<![\w'’-])[A-ZÀ-ÖØ-ÞŁŚŻŹĆŃ][a-zß-öø-ÿłśżźćńęą]{2,}(?![\w'’-])")


def _render(template: str, t: _Ticket, out: Sample) -> None:
    def literal(s: str) -> None:
        base = len(out.text)
        for m in _CAPITALISED.finditer(s):
            out.negatives.append(Span(base + m.start(), base + m.end(), "capitalised_word"))
        out.text += s

    at = 0
    for m in _HOLE.finditer(template):
        literal(template[at : m.start()])
        for text, gold, neg, detail in t.fill(m[1]):
            start = len(out.text)
            out.text += text
            if gold:
                out.spans.append(Span(start, len(out.text), gold, detail))
            elif neg:
                out.negatives.append(Span(start, len(out.text), neg, detail))
        at = m.end()
    literal(template[at:])


def check_templates() -> None:
    """Fail fast on a template hole with no slot, or a bracket a placeholder could be confused with."""
    for split, family in (("dev", templates.DEV), ("test", templates.TEST)):
        for lang, parts in family.items():
            for part, items in parts.items():
                for item in items:
                    for hole in _HOLE.findall(item):
                        if hole not in _SLOTS:
                            raise ValueError(f"{split}/{lang}/{part}: unknown slot {{{hole}}}")
                    if "[" in item or "]" in item:
                        raise ValueError(f"{split}/{lang}/{part}: brackets are reserved for placeholders")


def generate(split: str, n: int, seed: int) -> list[Sample]:
    """`n` tickets of the `dev` or `test` template family, the same for the same seed."""
    family = templates.DEV if split == "dev" else templates.TEST
    compose = templates.compose_dev if split == "dev" else templates.compose_test
    # The split is part of the seed, so dev and test values differ as well as their templates.
    rng = random.Random(f"{split}:{seed}")
    langs, weights = zip(*templates.LANG_WEIGHTS.items(), strict=True)
    samples = []
    for i in range(n):
        lang = rng.choices(langs, weights)[0]
        t = _Ticket(rng, lang)
        sample = Sample(f"{split}-{seed}-{i:04}", split, lang, "")
        for part in compose(rng, family, lang):
            _render(part, t, sample)
        samples.append(sample)
    return samples
