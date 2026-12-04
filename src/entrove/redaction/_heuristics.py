"""Rule-based detectors for dates of birth, national ids and addresses: no model, no network.

They run in the pattern pass, after `_pii`'s rules, and write agent-forge's placeholders (`[dob]`, `[id]`,
`[address]`), plus the SDK's own `[code]` for PINs, passwords, vouchers and one-time codes. Each is conservative: a
date is a date of birth only after a birth keyword, an id must pass its check digit or format rules, a passport number
needs a passport keyword, an address needs a house number next to a street word, and a code needs a code keyword
earlier in its sentence or the dash-grouped shape of a gift card code. No rule can match a placeholder, so redacting twice changes nothing.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from collections.abc import Callable
from typing import Literal

type HeuristicKind = Literal["dob", "id", "address", "code"]

# --- dates of birth ---------------------------------------------------------------------------------------------------

_MONTHS = "|".join(
    [
        # English, with abbreviations
        r"january|february|march|april|may|june|july|august|september|october|november|december",
        r"jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec",
        # German, French, Spanish, Italian
        r"januar|jänner|februar|märz|mai|juni|juli|oktober|dezember",
        r"janvier|février|mars|avril|juin|juillet|août|septembre|octobre|novembre|décembre",
        r"enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|setiembre|octubre|noviembre|diciembre",
        r"gennaio|febbraio|aprile|maggio|giugno|luglio|settembre|ottobre|dicembre",
    ]
)
_DAY = r"(?:[12]\d|3[01]|0?[1-9])(?:st|nd|rd|th|er|º|°)?\.?"
_DATE = (
    r"(?:"
    r"\d{4}[-/.]\d{1,2}[-/.]\d{1,2}"  # 1985-03-12
    r"|\d{1,2}[-/.]\d{1,2}[-/.](?:\d{4}|\d{2})"  # 12/03/1985, 12.03.85
    rf"|{_DAY}\s+(?:of\s+|de\s+)?(?:{_MONTHS})\.?,?\s+(?:de\s+|del\s+)?\d{{4}}"  # 12 March 1985, 12 de marzo de 1985
    rf"|(?:{_MONTHS})\.?\s+{_DAY},?\s+\d{{4}}"  # March 12, 1985
    r")(?![\d/.-]\d)"
)
_BIRTH = (
    r"date\s+of\s+birth|d\.o\.b\.?|dob|born(?:\s+on)?|birth\s*day|birth\s*date|geburtsdatum|geboren\s+am"
    r"|date\s+de\s+naissance|née?\s+le|fecha\s+de\s+nacimiento|data\s+di\s+nascita"
)
# The keyword, then up to three words that aren't numbers ("is", "was on"), then the date, which is all that's masked.
_DOB = re.compile(
    rf"(?<!\w)((?:{_BIRTH})(?!\w)[\s:=,–—-]*(?:[^\W\d][\w'’]*[\s:,]+){{0,3}}?)({_DATE})",
    re.IGNORECASE,
)

# --- national ids -----------------------------------------------------------------------------------------------------

_SSN = re.compile(r"(?<![\w-])(\d{3})-(\d{2})-(\d{4})(?![\w-])")


def _ssn_ok(m: re.Match[str]) -> bool:
    area, group, serial = m[1], m[2], m[3]
    return area not in ("000", "666") and not area.startswith("9") and group != "00" and serial != "0000"


# HMRC: the first letter isn't D, F, I, Q, U or V; the second isn't those or O; some prefixes are never issued.
_NINO = re.compile(
    r"(?<![A-Za-z0-9])([A-CEGHJ-PR-TW-Z][A-CEGHJ-NPR-TW-Z])(?: ?\d{2}){3} ?[A-D](?![A-Za-z0-9])", re.IGNORECASE
)
_NINO_UNUSED = {"BG", "GB", "KN", "NK", "NT", "TN", "ZZ"}

# France: sex, year, month, department (2A/2B in Corsica), commune, order, then a key of 97 − (number mod 97).
_NIR = re.compile(
    r"(?<![\w-])([1-478]) ?(\d{2}) ?(\d{2}) ?(\d{2}|2[AB]) ?(\d{3}) ?(\d{3}) ?(\d{2})(?![\w-])", re.IGNORECASE
)


def _nir_ok(m: re.Match[str]) -> bool:
    number = "".join(m.groups()[:6]).upper().replace("2A", "19").replace("2B", "18")
    return 97 - int(number) % 97 == int(m[7])


# Italy: 16 characters; omocodia swaps digits for LMNPQRSTUV, so those positions take either.
_D = "[0-9LMNPQRSTUV]"
_CF = re.compile(rf"(?<![A-Za-z0-9])[A-Z]{{6}}{_D}{{2}}[A-EHLMPRST]{_D}{{2}}[A-Z]{_D}{{3}}[A-Z](?![A-Za-z0-9])")
_CF_ODD = dict(
    zip(
        "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ",
        [1, 0, 5, 7, 9, 13, 15, 17, 19, 21]
        + [1, 0, 5, 7, 9, 13, 15, 17, 19, 21, 2, 4, 18, 20, 11, 3, 6, 8, 12, 14]
        + [16, 10, 22, 25, 24, 23],
        strict=True,
    )
)


def _cf_ok(m: re.Match[str]) -> bool:
    code = m[0]
    total = sum(_CF_ODD[c] if i % 2 == 0 else (int(c) if c.isdigit() else ord(c) - 65) for i, c in enumerate(code[:15]))
    return chr(65 + total % 26) == code[15]


# Spain: NIF is 8 digits and a check letter; NIE is X, Y or Z (0, 1, 2), 7 digits and the same check letter.
_NIF = re.compile(r"(?<![A-Za-z0-9])([XYZ]?)(\d{7,8})[ -]?([A-Z])(?![A-Za-z0-9])")
_NIF_LETTERS = "TRWAGMYFPDXBNJZSQVHLCKE"


def _nif_ok(m: re.Match[str]) -> bool:
    prefix, digits, letter = m[1], m[2], m[3]
    if len(digits) != (7 if prefix else 8):
        return False
    return _NIF_LETTERS[int(str("XYZ".find(prefix)) + digits if prefix else digits) % 23] == letter


# A passport number only after the word, and words such as "number" or "Nr." between; it has a digit in it.
_PASSPORT = re.compile(
    r"(?i:(?<!\w)(?:passport|reisepass|passeport|pasaporte|passaporto)(?!\w))"
    r"((?:[\s:#.,-]+(?i:[^\W\d][\w'’°º]*\.?)){0,3}?[\s:#.,-]+)"
    r"((?=[A-Z0-9]*\d)[A-Z0-9]{6,9})(?![A-Za-z0-9])"
)

# --- addresses --------------------------------------------------------------------------------------------------------

_UP = "A-ZÀ-ÖØ-Þ"
_CAP = rf"(?:[dlDL]['’])?[{_UP}][\w'’.-]{{0,40}}"  # a capitalised word, or d'Italie
_CONN = r"(?:de|del|della|delle|dei|degli|di|da|des|du|la|le|les|los|las|of|the|von|am|an|der|y|e|l['’]|d['’])"
_NAME = rf"(?:{_CONN}\s+){{0,2}}{_CAP}(?:[\s-]+(?:{_CONN}|{_CAP})){{0,3}}?"
_HOUSE = r"(?<![\w$€£.,/#\[-])\d{1,4}[A-Za-z]?(?:[-/]\d{1,4}[A-Za-z]?)?(?![\w.,]\d)"
_EN_TYPE = r"(?i:street|st|road|rd|avenue|ave|lane|ln|boulevard|blvd)\b\.?"
# Also common in names of other things ("3 Musketeers Way", "Test Drive"), so they need a cue before them ("at", "to",
# "address") or a postcode and town after them.
_EN_AMBIGUOUS_TYPE = r"(?i:drive|dr|way|close|court|ct|place|pl)\b\.?"
_CUE = r"(?i:at|to|address|adresse|ship\s+to|deliver\s+to)"
# Written before the name. Avenue, boulevard and place only lowercase, as French writes them, so English title case
# ("2 Place Settings") doesn't match.
_FR_TYPE = r"(?:[Rr]ue|[Cc]hemin|[Aa]llée|[Ii]mpasse|avenue|boulevard|place)\b"
_ROMANCE_TYPE = r"(?i:rue|avenue|boulevard|chemin|allée|place|calle|avenida|plaza|paseo|via|viale|piazza|corso)\b"
_DE_TYPE = r"(?i:straße|strasse|str\.|weg|platz|allee|gasse)"
_DE_STREET = rf"(?:[{_UP}][\w-]{{0,40}}{_DE_TYPE}|{_CAP}\s+{_DE_TYPE}(?!\w))"

_UK_POSTCODE = (
    r"(?:GIR ?0AA|(?:[A-Z][0-9]{1,2}|[A-Z][A-HJ-Y][0-9]{1,2}|[A-Z][0-9][A-Z]|[A-Z][A-HJ-Y][0-9][A-Z]?) ?[0-9][A-Z]{2})"
)
_US_STATES = (
    "AL|AK|AZ|AR|CA|CO|CT|DE|DC|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR"
    "|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY"
)
_TOWN = rf"{_CAP}(?:[\s-]+(?:{_CONN}|{_CAP})){{0,2}}?"
# What may follow a street: "75001 Paris", ", London NW1 6XE", ", Washington, DC 20500", "NW1 6XE".
_TAIL = (
    rf"(?:,?\s+\d{{4,5}}\s+{_TOWN}(?!\w)"
    rf"|,\s*{_TOWN},?\s+(?:{_UK_POSTCODE}|(?:{_US_STATES})\s+\d{{5}}(?:-\d{{4}})?)(?![\w-])"
    rf"|,?\s+{_UK_POSTCODE}(?![\w-]))?"
)
_STREETS = [
    rf"{_HOUSE},?\s+{_NAME}\s+{_EN_TYPE}",  # 221B Baker Street
    rf"{_HOUSE},?\s+{_FR_TYPE}\s+{_NAME}",  # 12 rue de Rivoli
    rf"{_ROMANCE_TYPE}\s+{_NAME},?\s+{_HOUSE}",  # Via Roma 10, Calle Mayor 5
    rf"{_DE_STREET}\s+{_HOUSE}",  # Hauptstraße 5, Berliner Allee 33
]
_ADDRESS = re.compile(rf"(?<![\w\[])(?:{'|'.join(_STREETS)}){_TAIL}")
_ADDRESS_AMBIGUOUS = re.compile(
    rf"(?:(?<!\w)({_CUE}[:\s]+))?((?<![\w\[]){_HOUSE},?\s+{_NAME}\s+{_EN_AMBIGUOUS_TYPE}({_TAIL[:-1]})?)"
)
_KEYWORD_POSTCODE = re.compile(
    r"(?<!\w)((?:(?i:post\s?code|zip(?:\s?code)?|code\s+postal)|PLZ|CP|CAP)(?!\w)[\s:#.]*)"
    rf"(\d{{4,5}}(?![\w.,]?\d)|(?i:{_UK_POSTCODE})(?![\w-]))"
)
_UK_POSTCODE_ALONE = re.compile(rf"(?<![A-Za-z0-9])({_UK_POSTCODE})(?![\w-])")
_ZIP_AFTER_STATE = re.compile(rf"(?<![\w-])((?:{_US_STATES})\s+)(\d{{5}}(?:-\d{{4}})?)(?![\w-])")

_PLACEHOLDER = re.compile(r"\[[a-z]+\]")


def outside(text: str, spans: list[tuple[int, int]], covered: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """The `spans` that share no character with any of `covered`, in time linear in the text."""
    taken = bytearray(len(text) + 1)
    for start, end in covered:
        taken[start:end] = b"\x01" * (end - start)
    return [(s, e) for s, e in spans if not any(taken[s:e])]


def outside_placeholders(text: str, spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """The `spans` that share no character with a placeholder such as `[id]`."""
    return outside(text, spans, [m.span() for m in _PLACEHOLDER.finditer(text)])


# --- codes, PINs and passwords ----------------------------------------------------------------------------------------

_CODE_WORDS = "|".join(
    [
        r"one[- ]time\s+(?:pass)?code|verification\s+code|redemption\s+code|security\s+code|access\s+code",
        r"card\s+code|gift\s+card(?:\s+code)?|voucher(?:\s+code)?|passcode|otp",
        r"gutschein(?:code)?|einmalcode|bestätigungscode|verifizierungscode|sicherheitscode|geschenkkarte",
        r"code\s+de\s+vérification|code\s+de\s+confirmation|code\s+à\s+usage\s+unique|carte\s+cadeau|bon\s+d['’]achat",
        r"código\s+de\s+verificación|código\s+de\s+un\s+solo\s+uso|tarjeta\s+regalo|cupón",
        r"codice\s+di\s+verifica|codice\s+monouso|carta\s+regalo|buono(?:\s+regalo)?",
        # The bare words last, so "code de vérification" is tried before "code".
        r"pin(?:[- ]code)?|code|código|codice",
    ]
)
_PASSWORD_WORDS = r"password|passwort|kennwort|pwd|mot\s+de\s+passe|contraseña|parola\s+d['’]ordine"
# ":", "=", or a space, then optionally "is" in one of the languages.
_FILLER = r"(?:is|was|ist|lautet|est|es|è)"
_SEP = rf"(?:[ \t]*[:#=][ \t]*|[ \t]+)(?:{_FILLER}(?:[ \t]*:)?[ \t]+)?"
# Digits in space-separated groups ("482 910"), or letters and digits, dash-grouped ("ABCD-EFGH-JKLM"). Bounded, as
# no code is longer than 32 characters, so a long run of dashes or digits costs little at each position.
_VALUE = r"\d{1,8}(?: \d{2,8}){1,15}|[A-Za-z0-9]{1,32}(?:-[A-Za-z0-9]{1,32}){0,15}"
_CODE = re.compile(rf"(?<!\w)((?i:{_CODE_WORDS}){_SEP})({_VALUE})(?![\w-])")
# A password needs ":", "=" or "is" after the word, and may hold any character but a space.
_PASSWORD = re.compile(
    rf"(?<!\w)((?i:{_PASSWORD_WORDS})(?:[ \t]*[:=][ \t]*|[ \t]+{_FILLER}(?:[ \t]*:)?[ \t]+))([^\s\[\]]{{4,64}})"
)
# "error code 500", "zip code 90210", "promo code SPRING": codes that aren't anyone's secret.
_NOT_SECRET = (
    "error",
    "status",
    "area",
    "zip",
    "post",
    "postal",
    "country",
    "dial",
    "exit",
    "return",
    "response",
    "http",
    "promo",
    "discount",
    "source",
    "qr",
    "bar",
)


def _word_before(text: str, at: int) -> str:
    """The word that ends before `at`, lowercased; it only has to be compared with `_NOT_SECRET`, so 16 characters do."""
    end = at
    while end > 0 and text[end - 1].isspace():
        end -= 1
    start = end
    while start > 0 and end - start <= 16 and not text[start - 1].isspace():
        start -= 1
    return text[start:end].lower()


def _code_ok(m: re.Match[str]) -> bool:
    if _word_before(m.string, m.start()) in _NOT_SECRET:
        return False
    token = m[2]
    bare = token.replace(" ", "").replace("-", "")
    return 4 <= len(bare) <= 32 and (any(c.isdigit() for c in bare) or bare.isupper())


# A keyword further back in the same sentence: "The card code printed below is GCSYN-7Q4F". The value may be the sixth
# word after the keyword at the most, and the window ends at ".", "!" or "?" before a space, or at a line break.
_WINDOW_WORDS = 6
_KEYWORD = re.compile(rf"(?<![\w\[])(?i:{_CODE_WORDS}|{_PASSWORD_WORDS})(?!\w)")
_SENTENCE_END = re.compile(r"[.!?](?=\s|$)|\n")
# Not part of a longer word, number, path, id or placeholder ("v1.2.3", "zd:123:456", "#48213", "$1000", "[code]").
_WINDOW_VALUE = re.compile(rf"(?<![\w\[\]./:@#$€£+-])({_VALUE})(?![\w\]-])(?![.,:/@]\w)")
# "1000 EUR", "50%": an amount, not a code.
_AMOUNT_AFTER = re.compile(r"[^\S\n]*(?:[%$€£]|(?i:eur|usd|gbp|chf|dollars?|euros?|pounds?)(?!\w))")
# "your code for order 12345 is 4821": the value right after one of these is a reference, kept; the window goes on.
_REFERENCE_WORDS = frozenset("order ticket invoice case line tracking ref bestellung commande pedido ordine".split())
# "code review 4821": the keyword names something else.
_NOT_A_CODE_AFTER = re.compile(r"\s*(?i:review(?:s|ed|er|ers|ing)?|base|block|snippet)(?!\w)")


def _words(gap: str) -> list[str]:
    """The words in `gap`, lowercased and without punctuation; placeholders aren't words."""
    words = [w.strip(".,;:!?()\"'“”«»").lower() for w in gap.split()]
    return [w for w in words if any(c.isalnum() for c in w) and not _PLACEHOLDER.fullmatch(w)]


def window_values(
    text: str,
    keyword: re.Pattern[str],
    value: re.Pattern[str],
    max_words: int,
    accept: Callable[[re.Match[str]], bool],
) -> list[tuple[int, int]]:
    """The spans of values `accept`ed within the window after each `keyword`: the same sentence, and fewer than
    `max_words` words between the keyword and the value.

    A value masked here, like a placeholder, isn't counted among the window's words, so the window reaches as far
    when the text is redacted again.
    """
    spans: list[tuple[int, int]] = []
    sentence_ends = [m.start() for m in _SENTENCE_END.finditer(text)] + [len(text)]
    for cue in keyword.finditer(text):
        if _word_before(text, cue.start()) in _NOT_SECRET or _NOT_A_CODE_AFTER.match(text, cue.end()):
            continue
        end = sentence_ends[bisect_left(sentence_ends, cue.end())]
        count, last, at = 0, "", cue.end()
        for found in value.finditer(text, cue.end(), end):
            words = _words(text[at : found.start()])
            count, last, at = count + len(words), words[-1] if words else last, found.start()
            # "gift card, error code 5003": a code that isn't secret ends the window.
            if count >= max_words or any(w in _NOT_SECRET for w in words):
                break
            if last in _REFERENCE_WORDS:
                continue
            if accept(found) and not _AMOUNT_AFTER.match(text, found.end()):
                spans.append(found.span())
                last, at = "", found.end()
    return sorted(set(spans))


def _window_values(text: str) -> list[tuple[int, int]]:
    """The spans of code-like values within the window after each code or password keyword."""
    return window_values(text, _KEYWORD, _WINDOW_VALUE, _WINDOW_WORDS, lambda m: _looks_like_code(m[0]))


def _looks_like_code(token: str) -> bool:
    """4–32 letters and digits with a digit in them, or capitals grouped by dashes: not "valid", "here" or "OTP"."""
    bare = token.replace(" ", "").replace("-", "")
    return 4 <= len(bare) <= 32 and (any(c.isdigit() for c in bare) or ("-" in token and bare.isupper()))


# No keyword needed: three or more dash-separated groups of 3–6 letters and digits, with digits in two groups at least
# and letters in two groups at least ("GCSYN-7Q4F-9K2M-X3PL", "AB12-CD34-EF56"). Dates, UUIDs, order ids such as
# "ORD-889214" and "ORD-2026-000123", "state-of-the-art", versions and ids with ":" don't have that shape.
_SHAPED_CODE = re.compile(r"(?<![\w\[\]./:@#+-])[A-Za-z0-9]{3,6}(?:-[A-Za-z0-9]{3,6}){2,7}(?![\w-])(?![.:/@]\w)")


def _shaped_code_ok(m: re.Match[str]) -> bool:
    groups = m[0].split("-")
    return (
        sum(any(c.isdigit() for c in g) for g in groups) >= 2 and sum(any(c.isalpha() for c in g) for g in groups) >= 2
    )


# --- the rules, in order ----------------------------------------------------------------------------------------------

type _Check = Callable[[re.Match[str]], bool]

# (kind, pattern, check, group): the group is the part masked, so a keyword before it stays.
_RULES: list[tuple[HeuristicKind, re.Pattern[str], _Check | None, int]] = [
    ("dob", _DOB, None, 2),
    ("id", _SSN, _ssn_ok, 0),
    ("id", _NINO, lambda m: m[1].upper() not in _NINO_UNUSED, 0),
    ("id", _NIR, _nir_ok, 0),
    ("id", _CF, _cf_ok, 0),
    ("id", _NIF, _nif_ok, 0),
    ("id", _PASSPORT, None, 2),
    ("address", _ADDRESS, None, 0),
    ("address", _ADDRESS_AMBIGUOUS, lambda m: bool(m[1] or m[3]), 2),
    ("address", _KEYWORD_POSTCODE, None, 2),
    ("address", _UK_POSTCODE_ALONE, None, 1),
    ("address", _ZIP_AFTER_STATE, None, 2),
    ("code", _CODE, _code_ok, 2),
    ("code", _PASSWORD, None, 2),
    ("code", _SHAPED_CODE, _shaped_code_ok, 0),
]


type Pass = Callable[[str], list[tuple[int, int]]]


def _rule_pass(pattern: re.Pattern[str], check: _Check | None, group: int) -> Pass:
    return lambda text: [m.span(group) for m in pattern.finditer(text) if check is None or check(m)]


# Each pass gives the spans to mask in the text as the passes before it left it; the caller masks them, and keeps the
# map back to the text as given.
PASSES: list[tuple[HeuristicKind, Pass]] = [
    *((kind, _rule_pass(pattern, check, group)) for kind, pattern, check, group in _RULES),
    ("code", _window_values),
]


def national_ids(text: str) -> list[str]:
    """Every national id or passport number in `text` that passes its checks."""
    return [
        m[group]
        for kind, pattern, check, group in _RULES
        if kind == "id"
        for m in pattern.finditer(text)
        if check is None or check(m)
    ]
