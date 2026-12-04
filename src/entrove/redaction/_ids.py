"""Structured values a spec's `regions` turn on, besides phones and addresses: no model.

- digit-group runs: four or more groups of digits, one separator throughout; 16–19 digits in groups of four are a
  card (closed-loop gift cards fail Luhn), 20–34 digits a serial or account number;
- usernames after a username word, and `@handles`;
- links without a scheme whose path holds a token ("payout.example/claim/Xk2pQ9wLm4…");
- dates of birth after the keywords `_heuristics` lacks (Danish, Dutch, Polish, Swedish, short keys), and any full
  date more than 13 years ago;
- with `leftover_ids`, any number of six or more digits still unmasked, except a ticket number or an amount;
- and a filter on the built-in code window, which takes a date or an amount after "gift card" for a code.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date

from ._mask import UUID_TOKEN

type Span = tuple[int, int]
type Find = Callable[[str], list[Span]]

# --- digit-group runs --------------------------------------------------------------------------------------------

_RUN = re.compile(r"(?<![\w+.,/-])\d{2,6}(?P<sep>[ -])\d{2,6}(?:(?P=sep)\d{2,6}){2,7}(?![\w]|[.,/-]\d)")


def _runs(text: str, card: bool) -> list[Span]:
    spans = []
    for m in _RUN.finditer(text):
        groups = m[0].split(m["sep"])
        digits = sum(map(len, groups))
        is_card = 16 <= digits <= 19 and all(len(g) == 4 for g in groups[:4]) and 2 <= len(groups[-1]) <= 4
        if (card and is_card) or (not card and not is_card and 20 <= digits <= 34):
            spans.append(m.span())
    return spans


def card_runs(text: str) -> list[Span]:
    """16–19 digits written in groups of four (a last group of 2–4): a card number, Luhn or not."""
    return _runs(text, card=True)


def serial_runs(text: str) -> list[Span]:
    """20–34 digits in four or more groups: a gift-card serial or a bank account number."""
    return _runs(text, card=False)


# --- usernames and handles ---------------------------------------------------------------------------------------

# Words after which the next value is a username whatever it looks like, and weaker ones after which it must look
# like a handle (a digit, a dot or an underscore in it).
_USER_STRONG = (
    r"user\s*name|user\s*id|login\s+name|screen\s*name|gamertag|brugernavn|bruger-id|benutzername|benutzerkennung"
    r"|nom\s+d['’]utilisateur|nombre\s+de\s+usuario|gebruikersnaam|nazwa\s+użytkownika|användarnamn|brukernavn"
)
_USER_WEAK = r"user|usuario|login|identifiant|handle|account|konto|compte|cuenta|profile|profil"
_USER_WORD = re.compile(rf"(?<![^\W_])(?:(?P<strong>(?i:{_USER_STRONG}))|(?i:{_USER_WEAK}))(?![^\W_])")
_FILLER = r"(?i:is|er|ist|lautet|est|es|to|jest|är|was)"
_USER_GAP = re.compile(rf"[ \t]*[:=]?[ \t]*(?:{_FILLER}[ \t]*:?[ \t]+)?")
_USER_FILLER = re.compile(rf"[ \t]*[:=][ \t]*|[ \t]+{_FILLER}[ \t]*:?[ \t]+")
_HANDLE = re.compile(r"@?[A-Za-z0-9][A-Za-z0-9._-]{1,38}[A-Za-z0-9](?![\w@\[])")
_USER_ROOM = 48  # characters between a username word and a filler further on ("username on the site is")
_NOT_USERNAMES = frozenset(
    """
    is was the a an on at for of in my your our their this that and or with to from it er ist est es jest has have
    had not no reset password pw changed change still does doesn't can't cannot will would should
    """.split()
)
_AT_HANDLE = re.compile(
    r"(?<![\w@.\[])@(?=[\w.]{0,29}[A-Za-z])[A-Za-z0-9_](?:[A-Za-z0-9_.]{0,28}[A-Za-z0-9_])?(?![\w@])"
)

# Two capitalised words: a full name, not a handle.
_FULL_NAME = re.compile(r"[A-ZÀ-ÖØ-Þ][a-zß-öø-ÿ]+[ \t]+[A-ZÀ-ÖØ-Þ][a-zß-öø-ÿ]+(?![\w@.])")


def _handle_like(token: str) -> bool:
    return any(c.isdigit() or c in "._" for c in token)


def _username_after(text: str, at: int, strong: bool) -> Span | None:
    gap = _USER_GAP.match(text, at)
    token = _HANDLE.match(text, gap.end() if gap else at)
    if token is None or token[0].lower() in _NOT_USERNAMES or text[token.end() : token.end() + 1] in ("'", "’"):
        return None
    if _FULL_NAME.match(text, token.start()):
        return None  # "Username: Mette Hansen" is a name, left whole for the name passes
    # After a weak word, a handle: not a number, date or amount ("account 500 EUR", "account 2026-10-27").
    if not strong and (
        not _handle_like(token[0]) or not any(c.isalpha() for c in token[0]) or amount(text, *token.span())
    ):
        return None
    return token.span()


def usernames(text: str) -> list[Span]:
    """`@handles`, and the value after a username word: right after it ("username: jdoe85", "brugernavn jdoe"), or
    after a filler further on its line ("my username on the site is jdoe"). After a weak word ("user", "account")
    the value must look like a handle."""
    spans = [m.span() for m in _AT_HANDLE.finditer(text)]
    for word in _USER_WORD.finditer(text):
        strong = word["strong"] is not None
        found = _username_after(text, word.end(), strong)
        if found is None and strong:
            line_end = text.find("\n", word.end(), word.end() + _USER_ROOM)
            end = line_end if line_end >= 0 else min(word.end() + _USER_ROOM, len(text))
            if filler := _USER_FILLER.search(text, word.end(), end):
                found = _username_after(text, filler.end(), strong)
        if found is not None:
            spans.append(found)
    return spans


# --- bank details on a bank line ---------------------------------------------------------------------------------

_BANK_WORD = re.compile(
    r"(?<![^\W_])(?i:account|acct|acc|a/c|bank|sort|konto|kontonr|kontonummer|reg|regnr|reg\.[ \t]?nr|"
    r"registreringsnummer|udbetaling|payout|refund|rekening|compte|cuenta|rachunek|konta|blz|bankleitzahl|clearing"
    r"|routing|transit)(?![^\W_])"
)
_BANK_NUMBER = re.compile(
    r"(?<![\w\[\]./:#@$€£+-])(?:\d{2}(?P<sep>[ -])\d{2}(?P=sep)\d{2}|\d{6,12})(?![\w\]]|[.,:/-]\d)"
)
_BANK_ROOM = 40  # characters before a number, on its line, where a bank word counts


# An upper-snake constant ("PAYOUT_ALREADY_REDEEMED") is a status, not a field name, unless the number follows it.
_CONSTANT = re.compile(r"[A-Z0-9]+(?:_[A-Z0-9]+)+")
_RIGHT_AFTER = re.compile(r"[ \t]*[:=#]?[ \t]*$")


def _bank_word(text: str, word: re.Match[str], number: int) -> bool:
    """Whether `word` counts for the number at `number`: a snake_case key does ("account_number=", "PAYOUT_ACCOUNT:"),
    a constant only right before it."""
    start, end = word.start(), word.end()
    while start > 0 and (text[start - 1].isalnum() or text[start - 1] == "_"):
        start -= 1
    while end < len(text) and (text[end].isalnum() or text[end] == "_"):
        end += 1
    if not _CONSTANT.fullmatch(text, start, end):
        return True
    return _RIGHT_AFTER.match(text[end:number]) is not None


def bank_numbers(text: str) -> list[Span]:
    """Sort codes ("12-34-56", "123456") and account numbers of 6–12 digits shortly after a bank word on their line,
    except a ticket number ("refund for ticket 12345678") and an amount."""
    spans = []
    for m in _BANK_NUMBER.finditer(text):
        line_start = max(text.rfind("\n", max(0, m.start() - _BANK_ROOM), m.start()) + 1, m.start() - _BANK_ROOM)
        if (
            any(_bank_word(text, w, m.start()) for w in _BANK_WORD.finditer(text, line_start, m.start()))
            and not amount(text, *m.span())
            and not after_ticket_word(text, m)
        ):
            spans.append(m.span())
    return spans


# --- links without a scheme --------------------------------------------------------------------------------------

_SEGMENT = rf"[A-Za-z0-9._~%+{UUID_TOKEN}-]{{1,64}}"
_LINK = re.compile(
    rf"(?<![\w@/.:\[-])(?:[a-z0-9](?:[a-z0-9-]{{0,61}}[a-z0-9])?\.){{1,4}}[a-z]{{2,24}}(?:/{_SEGMENT}){{1,6}}/?"
    r"(?:[?#][^\s<>\"'\[\]]{0,200})?",
    re.IGNORECASE,
)


def _token_like(segment: str) -> bool:
    if UUID_TOKEN in segment:
        return True
    return len(segment) >= 10 and any(c.isdigit() for c in segment) and any(c.isalpha() for c in segment)


def links(text: str) -> list[Span]:
    """Links without `https://` whose path holds a token or a UUID: payout and redemption links."""
    spans = []
    for m in _LINK.finditer(text):
        link = m[0].rstrip(".,;:!?)")
        path = link.split("/", 1)[1] if "/" in link else ""
        if any(_token_like(s) for s in re.split(r"[/?#&=]", path)):
            spans.append((m.start(), m.start() + len(link)))
    return spans


# --- dates of birth ----------------------------------------------------------------------------------------------

_MONTHS = (
    r"januar|februar|marts|april|maj|juni|juli|august|september|oktober|november|december"  # da, no
    r"|januari|februari|maart|mei|augustus"  # nl
    r"|mars|augusti"  # sv
    r"|stycznia|lutego|marca|kwietnia|maja|czerwca|lipca|sierpnia|września|października|listopada|grudnia"  # pl
    r"|styczeń|luty|marzec|kwiecień|maj|czerwiec|lipiec|sierpień|wrzesień|październik|listopad|grudzień"
    r"|jan|feb|mar|apr|jun|jul|aug|sep|sept|okt|oct|nov|dec|dez|mrt|mei"
    r"|january|february|march|may|june|july|october"  # en
    r"|märz|mai|dezember|janvier|février|avril|juin|juillet|août|septembre|octobre|novembre|décembre"  # de, fr
    r"|enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|setiembre|octubre|noviembre|diciembre"  # es
)
_DAY = r"(?:[12]\d|3[01]|0?[1-9])\.?"
_DATE = (
    r"(?:\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{1,2}[-/.]\d{1,2}[-/.](?:\d{4}|\d{2})"
    rf"|{_DAY}[ \t]{{0,2}}(?:de[ \t]+)?(?i:{_MONTHS})\.?,?[ \t]{{1,2}}(?:de[ \t]+)?\d{{4}}"
    rf"|(?i:{_MONTHS})\.?[ \t]{{1,2}}{_DAY},?[ \t]{{1,2}}\d{{4}}"
    r"|\d{8}(?=\D|$))(?![\d/.-]\d)"
)
# Word roots, so their inflections count too ("urodziłam", "geboortedatum", "Geburtstag"), then whole words.
_BIRTH = (
    r"(?:fødsel|født|födelse|geboorte|geburt|urodz|syntymä|birth)[^\W\d_]{0,16}"
    r"|fødd|född|geboren|geb\.|ur\.|naissance|née?|nacid[oa]|nací|nacimiento|born|f\.[ \t]?dato|f\.[ \t]?nac\.?"
    r"|dob|d\.o\.b\.?|bday|b-day|date[ \t_]?of[ \t_]?birth|data[ \t]+(?:di[ \t]+nascita|ur\.)"
)
_DOB = re.compile(
    rf"(?<![^\W_])(?i:{_BIRTH})(?![^\W_])[ \t:=,–—()-]{{0,8}}(?:[^\W\d_][\w'’]{{0,40}}[ \t:,]{{1,4}}){{0,3}}?({_DATE})"
)


def dates_of_birth(text: str) -> list[Span]:
    """Dates after a birth keyword, but none this year or later ("birthday present arrived on 27-10-2026")."""
    return [m.span(1) for m in _DOB.finditer(text) if _year(m[1]) < date.today().year]


_FULL_DATE = re.compile(
    rf"(?<![\w./-])(?:\d{{4}}[-/.]\d{{1,2}}[-/.]\d{{1,2}}|\d{{1,2}}[-/.]\d{{1,2}}[-/.]\d{{4}}"
    rf"|{_DAY}[ \t]{{0,2}}(?:de[ \t]+)?(?i:{_MONTHS})\.?,?[ \t]{{1,2}}(?:de[ \t]+)?\d{{4}}"
    rf"|(?i:{_MONTHS})\.?[ \t]{{1,2}}{_DAY},?[ \t]{{1,2}}\d{{4}})(?![\w/-]|[.:]\d)"
)
_ADULT = 13  # years: a full date this long ago or more is taken for a date of birth


# A date after one of these starts or ends something other than a life: "customer since 2010-05-01".
_NOT_BIRTH_BEFORE = re.compile(
    r"(?<![^\W_])(?i:since|from|until|till|created|opened|registered|joined|member|version|warranty|valid|expires?|expired"
    r"|siden|fra|seit|ab|depuis|desde|sinds|vanaf|od|från)[ \t:]*(?:on|den|am|le|el|op)?[ \t]*$"
)


def old_dates(text: str) -> list[Span]:
    """Full dates, with a day, a month and a four-digit year, at least `_ADULT` years before this year: in a support
    ticket almost always someone's date of birth, whatever words come before it, unless a "since" or "version" word
    does. The cut-off moves with the calendar, so the same text may redact differently from one year to the next."""
    latest = date.today().year - _ADULT
    return [
        m.span()
        for m in _FULL_DATE.finditer(text)
        if 1900 <= _year(m[0]) <= latest and not _NOT_BIRTH_BEFORE.search(text, max(0, m.start() - 24), m.start())
    ]


def _year(found: str) -> int:
    years = re.findall(r"(?<!\d)\d{4}(?!\d)", found)
    return int(years[0]) if years else 0


# --- the code window: not dates or amounts -----------------------------------------------------------------------

# With a four-digit year: "code 10-11-12" may well be a code.
_PLAIN_DATE = re.compile(r"\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{1,2}[-/.]\d{1,2}[-/.]\d{4}")
# Symbols, ISO codes in capitals, and currency words, each a whole word: not the "eur" of "Monsieur" or Danish "nok".
_CURRENCY = r"(?:[$€£¥]|(?<![^\W\d_])(?:USD|EUR|GBP|DKK|SEK|NOK|CHF|PLN|zł|(?i:euros?|dollars?|pounds?))(?![^\W\d_]))"
_AMOUNT_BEFORE = re.compile(rf"{_CURRENCY}[ \t]?$")
_AMOUNT_AFTER = re.compile(rf"[ \t]?{_CURRENCY}")


def amount(text: str, start: int, end: int) -> bool:
    """Whether a currency sits right before or after `text[start:end]`."""
    return bool(_AMOUNT_BEFORE.search(text, max(0, start - 6), start) or _AMOUNT_AFTER.match(text, end))


def is_date(text: str, start: int, end: int) -> bool:
    """Whether `text[start:end]` is a date: year first or last, and a day and month that can be one, either way round."""
    if not _PLAIN_DATE.fullmatch(text, start, end):
        return False
    parts = [int(p) for p in re.split(r"[-/.]", text[start:end])]
    a, b = (parts[1], parts[2]) if parts[0] > 31 or len(str(parts[0])) == 4 else (parts[0], parts[1])
    return 1 <= min(a, b) and max(a, b) <= 31 and min(a, b) <= 12


def not_dates_or_amounts(find: Find) -> Find:
    """`find`, without the spans that are a date or a number with a currency next to it."""
    return lambda text: [(s, e) for s, e in find(text) if not is_date(text, s, e) and not amount(text, s, e)]


# --- numbers left over -------------------------------------------------------------------------------------------

_NUMBER = re.compile(r"(?<![\w\[\]./:#@$€£+-])\d{6,24}(?![\w\]]|[.,:/-]\d)")
_TICKET_WORDS = re.compile(
    r"(?<![^\W_])(?i:ticket|tickets|ticketnummer|ticketnr|case|sag|sagsnummer|sagsnr|fall|vorgang|dossier|caso|zaak|zgłoszenie"
    r"|zgłoszenia|ärende|incident|issue|build|version|order|ordre|ordrenummer|bestilling|bestellung|bestellnummer"
    r"|commande|pedido|bestelling|zamówienie|zamówienia|invoice|faktura|fakturanummer|rechnung|facture|factura|factuur"
    r"|booking|reservation|reference|ref|tracking|sendung|shipment)[ \t]*(?:no\.?|nr\.?|number|nummer|n[º°o])?[ \t:#]*$"
)


def after_ticket_word(text: str, m: re.Match[str]) -> bool:
    """Whether a ticket, case or build word comes right before `m`."""
    return _TICKET_WORDS.search(text, max(0, m.start() - 24), m.start()) is not None


def not_after_ticket_words(find: Find) -> Find:
    """`find`, without the spans right after a ticket, order or case word: "order 90010110002" is an order number,
    though it passes a PESEL check."""
    return lambda text: [(s, e) for s, e in find(text) if not _TICKET_WORDS.search(text, max(0, s - 24), s)]


def leftover_numbers(text: str) -> list[Span]:
    """Numbers of six or more digits not yet masked, except a ticket or build number and an amount."""
    return [m.span() for m in _NUMBER.finditer(text) if not after_ticket_word(text, m) and not amount(text, *m.span())]
