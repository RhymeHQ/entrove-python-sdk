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
    form: str = ""  # names only: where or how the name is written, see `_name_form`
    in_known: bool = False  # names only: every word of it is in the ticket's known name fields
    unseen: bool = False  # names only: it comes from the unseen pools, absent from the SDK's name lists


@dataclass
class Sample:
    id: str
    split: str
    lang: str
    text: str
    spans: list[Span] = field(default_factory=list)
    negatives: list[Span] = field(default_factory=list)
    # The structured fields the agentic CS agent holds for this ticket, keyed by placeholder kind: passed to
    # `redact_text(known=...)` under `--known`.
    known: dict[str, list[str]] = field(default_factory=dict)


# A piece of filled text: (text, gold kind or None, negative kind or None, detail).
type Piece = tuple[str, str | None, str | None, str]


class _Ticket:
    """One ticket's cast and values, so the same person, email or card reads the same everywhere in it."""

    def __init__(self, rng: random.Random, lang: str, split: str, sample_id: str) -> None:
        self.rng, self.lang = rng, lang
        self.person = v.person(rng, lang)
        self.other = v.person(rng, lang)
        # A share of people get unseen names, from their own RNG so every other value in the ticket stays the same.
        side = random.Random(f"unseen:{sample_id}")
        self.unseen: set[str] = set()
        if side.random() < v.UNSEEN_SHARE:
            self.person = v.unseen_person(side, lang, split)
            self.unseen |= {self.person.first.casefold(), self.person.last.casefold()}
        if side.random() < v.UNSEEN_SHARE:
            self.other = v.unseen_person(side, lang, split)
            self.unseen |= {self.other.first.casefold(), self.other.last.casefold()}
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


def _pin_spaced(t: _Ticket) -> list[Piece]:
    p = v.digits(t.rng, 4)
    return [(t.rng.choice([" ".join(p), f"{p[:2]} {p[2:]}"]), "pin", None, "spaced")]


def _gift_split(t: _Ticket) -> list[Piece]:
    """A gift code broken over two lines, as copied from a narrow PDF or typed in an SMS."""
    code = v.gift_code(t.rng)
    if "-" in code:
        parts = code.split("-")
        cut = len(parts) // 2
        text = "-".join(parts[:cut]) + "\n" + "-".join(parts[cut:])
    else:
        text = code[: len(code) // 2] + "\n" + code[len(code) // 2 :]
    return [(text, "gift_code", None, "split")]


def _gift_lc(t: _Ticket) -> list[Piece]:
    """An upper-case code typed in lower case (a code already in lower case would read as a plain one)."""
    while (code := v.gift_code(t.rng)) == code.lower():
        pass
    return [(code.lower(), "gift_code", None, "lowercase")]


def _gift_spaced(t: _Ticket) -> list[Piece]:
    code = v.gift_code(t.rng)
    return [(code.replace("-", " ") if "-" in code else v.group(code, [4] * 8), "gift_code", None, "spaced")]


def _handle(t: _Ticket) -> list[Piece]:
    value, shape = v.handle(t.rng, t.person)
    return [(value, "username", None, shape)]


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
    "handle": _handle,
    # payment and Runa
    "card": lambda t: _gold("card")(v.card(t.rng)),
    "pin": lambda t: _gold("pin")(v.pin(t.rng)),
    "gift_code": lambda t: _gold("gift_code")(v.gift_code(t.rng)),
    # fresh split only: other ways the same values are written
    "cvv": lambda t: _gold("pin", "cvv")(v.digits(t.rng, t.rng.choice([3, 3, 4]))),
    "otp": lambda t: _gold("pin", "otp")(v.digits(t.rng, 6)),
    "pin_bracketed": lambda t: _gold("pin", "bracketed")(v.pin(t.rng)),
    "cvv_bracketed": lambda t: _gold("pin", "bracketed")(v.digits(t.rng, 3)),
    "pin_spaced": _pin_spaced,
    "gift_lc": _gift_lc,
    "gift_split": _gift_split,
    "gift_spaced": _gift_spaced,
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

# Each split's template family and how a ticket is put together from it. `fresh` is a second held-out family, for
# usernames, PINs and gift codes only, written after `test` was read for those kinds.
SPLITS = {
    "dev": (templates.DEV, templates.compose_dev),
    "test": (templates.TEST, templates.compose_test),
    "fresh": (templates.FRESH, templates.compose_fresh),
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


def _known_fields(t: _Ticket, sample: Sample) -> dict[str, list[str]]:
    """What a real ticket carries as fields, not text: the requester's name and email, sometimes a cardholder name
    (half the time someone else, the gift's recipient), and the order id when the intake form asked for it. Names in the
    thread, other people's signatures and the agent's own name are not fields, so they stay unknown.

    It draws from its own RNG, so the tickets are the same with or without known values.
    """
    rng = random.Random(f"known:{sample.id}")
    email = t.cache["email"][0][0] if "email" in t.cache else v.email(rng, t.person)
    known: dict[str, list[str]] = {"email": [email]}
    # The requester name field is often the full name, sometimes only a first name, sometimes empty (a web form or
    # an email with no display name).
    requester = rng.choices([t.person.full, t.person.first, ""], weights=[75, 15, 10])[0]
    names = [requester] if requester else []
    if rng.random() < 0.3:
        names.append(t.other.full if rng.random() < 0.5 else t.person.full)
    if names:
        known["name"] = names
    if "order_id" in t.cache and rng.random() < 0.7:
        known["id"] = [t.cache["order_id"][0][0]]
    return known


def _in_known(name: str, known_names: list[str]) -> bool:
    """Whether every word of `name` is a word of a known name; an initial ("A.") counts if a known word starts so."""
    words = {w.casefold() for known in known_names for w in known.split()}
    for word in name.replace(",", " ").split():
        word = word.casefold()
        if word not in words and not (word.endswith(".") and any(w.startswith(word[:-1]) for w in words)):
            return False
    return True


# A field label right before the name: "Name: ", "requester_name=", '"requester_name": "', "| Requester: ".
_LABEL = re.compile(r"(?:^|[|;,{]\s*)\"?[\w ._-]{1,30}\"?\s*[:=]\s*\"?\s*$")
_EMAIL_HEADER = re.compile(r"\b(?:From|To|Fra|Von|De|Van|Od):?\s*$")
# After a name in a field: nothing more on the line, or the next field ("; dob=", " | Channel", '", "', ",", " <a@b>").
_FIELD_END = re.compile(r"\s*(?:<[^>\s]+>|\([^)\s]+\))?\s*(?:$|[;|,\"}])")
_GREETING = re.compile(
    r"^\s*(?i:hi|hello|hey|dear|hej|kære|hallo|guten tag|bonjour|salut|hola|beste|hoi|cześć|witam)(?: there)?,?\s*$"
)
# A closing phrase that starts its line or follows a sentence: "Kind regards,", "Mvh.", "Bien à vous,", "Thanks, ".
_CLOSING = (
    r"(?i:(?:[\w'’]+ ){0,2}(?:thanks|regards|cheers|wishes|hilsen|vh|mvh\.?|grüßen|grüße|lg|cordialement|d'avance"
    r"|à vous|journée|saludo|gracias|atentamente|saludos|groet|groetjes|mvg|gr|pozdrawiam|poważaniem|dzięki))[,!.]?"
)
_SIGN_OFF_BEFORE = re.compile(rf"(?:^\s*|[.!?]\s+){_CLOSING}\s*$")
_SIGN_OFF_LINE = re.compile(rf"^\s*{_CLOSING}\s*$")
# A chat line's speaker: a timestamp of one or two words ("14:02", "14:02 CET"), then the name, then ":" or, for a
# widget visitor, "Visitor (" before it and "):" after.
_CHAT_BEFORE = re.compile(r"^\S*\d\S* (?:[A-Z]{2,4} )?(?:Visitor \()?$")


def _name_form(text: str, span: Span) -> str:
    """lowercase or possessive when written so; otherwise where the name sits: greeting, sign_off, header (a field,
    label or email header, where nothing but the next field follows the name), chat (a chat line's speaker) or
    mid_sentence. Quote attributions ("On …, Jane Doe <a@b> wrote:") count as headers."""
    if span.detail in ("lowercase", "possessive"):
        return span.detail
    line_start = text.rfind("\n", 0, span.start) + 1
    before = text[line_start : span.start]
    after = text[span.end : (text.find("\n", span.end) + 1 or len(text) + 1) - 1]
    previous = [line for line in text[:line_start].split("\n")[:-1] if line.strip()][-1:]
    if _CHAT_BEFORE.match(before) and (after.startswith(":") or (before.endswith("(") and after.startswith("):"))):
        return "chat"
    if _SIGN_OFF_BEFORE.search(before) or (not before.strip() and previous and _SIGN_OFF_LINE.match(previous[0])):
        return "sign_off"
    if _GREETING.match(before):
        return "greeting"
    if span.detail == "header" or after.startswith((" <", " wrote:")):
        return "header"
    if (_LABEL.search(before) or _EMAIL_HEADER.search(before) or before.endswith(",")) and _FIELD_END.match(after):
        return "header"
    return "mid_sentence"


# A bracket may wrap a slot of digits only ("PIN [{pin_bracketed}]"): kept as given, "[4821]" can't be read as a
# placeholder.
_DIGITS_IN_BRACKETS = re.compile(r"\[\{(?:pin|cvv)_bracketed\}\]")


def check_templates() -> None:
    """Fail fast on a template hole with no slot, or a bracket a placeholder could be confused with."""
    for split in SPLITS:
        for lang, parts in SPLITS[split][0].items():
            for part, items in parts.items():
                for item in items:
                    for hole in _HOLE.findall(item):
                        if hole not in _SLOTS:
                            raise ValueError(f"{split}/{lang}/{part}: unknown slot {{{hole}}}")
                    bare = _DIGITS_IN_BRACKETS.sub("", item)
                    if "[" in bare or "]" in bare:
                        raise ValueError(f"{split}/{lang}/{part}: brackets are reserved for placeholders")


def generate(split: str, n: int, seed: int) -> list[Sample]:
    """`n` tickets of the `dev`, `test` or `fresh` template family, the same for the same seed."""
    v.check_unseen()
    family, compose = SPLITS[split]
    # The split is part of the seed, so dev and test values differ as well as their templates.
    rng = random.Random(f"{split}:{seed}")
    langs, weights = zip(*templates.LANG_WEIGHTS.items(), strict=True)
    samples = []
    for i in range(n):
        lang = rng.choices(langs, weights)[0]
        sample = Sample(f"{split}-{seed}-{i:04}", split, lang, "")
        t = _Ticket(rng, lang, split, sample.id)
        for part in compose(rng, family, lang):
            _render(part, t, sample)
        for span in sample.spans:
            if span.kind == "name":
                span.form = _name_form(sample.text, span)
                span.unseen = bool(set(re.split(r"[\s,]+", sample.text[span.start : span.end].casefold())) & t.unseen)
        sample.known = _known_fields(t, sample)
        for span in sample.spans:
            if span.kind == "name":
                span.in_known = _in_known(sample.text[span.start : span.end], sample.known.get("name", []))
        samples.append(sample)
    return samples
