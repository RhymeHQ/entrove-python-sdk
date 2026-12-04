"""Postal addresses in the European languages a spec's regions write them in: no model, no gazetteer.

An address is a chain of parts around a street: a flat or building before it ("Flat 6", "Bât. B"), then floors and
flats ("st. th", "2. OG", "3º A", "m. 12"), and a postcode and town ("2200 København N", "3511 AB Utrecht",
"31-042 Kraków", "Leeds LS6 2AB"), joined by commas, spaces, or a line break before the postcode line as in a
signature. A street is a house number next to a street word: a word ending in one ("Bøgevej", "Lindenstraße",
"Keizersgracht"), a type before the name ("rue des Lilas", "Calle Mayor", "ul. Długa"), or after it ("Church Road").
Types that also name other things ("Way", "Drive", "Close") need another part of the chain, a line to themselves, or
an address word before them. After an address word ("Address:", "Min adresse er", "Meine Adresse lautet",
"address=") any capitalised words and a house number are a street too ("Lange Voorhout 58-H").

Every pattern is bounded, so the work at each position is too.
"""

from __future__ import annotations

import re

_UP = "A-ZÀ-ÖØ-ÞĀĂĄĆČĎĐĒĘĚĞĪŁŃŇŌŐŒŘŚŞŠŢŤŪŮŰŹŻŽ"
_LO = r"[^\W\d_]"
_CAP = rf"[{_UP}]{_LO}{{0,30}}(?:['’]{_LO}{{1,3}}|-[{_UP}]?{_LO}{{1,30}})?"  # Jean, Queen's, Saint-Michel
_CONN = (
    r"(?:de|del|della|des|du|da|do|dos|la|le|les|los|las|l['’]|d['’]|y|e|van|von|der|den|het|am|an|im|zum|zur|of|the)"
)
_WORDS = (
    rf"(?:{_CONN}[ \t]+|{_CONN}(?<=['’])){{0,2}}{_CAP}(?:[ \t]+(?:{_CONN}[ \t]+|{_CONN}(?<=['’])){{0,2}}{_CAP}){{0,3}}"
)
# A house number after the street: 12, 12a, 164B, 12-14, 58-H, 12/4, 1 bis; not a year ("Spring 2024").
_HOUSE = (
    r"(?<![\w$€£.,/#\[-])(?!(?:19|20)\d\d(?!\d))\d{1,4}(?:(?:[A-Za-z]|[ ][A-Z])(?![\w]))?(?:[-/]\d{1,4}[A-Za-z]?)?"
    r"(?:-(?:H|hs|I{1,3}|huis|boven)|[ ](?:bis|ter|hs))?(?![\w]|[.,]\d)"
)

# --- streets -----------------------------------------------------------------------------------------------------

_SUFFIX = (
    r"(?:vej|vejen|gade|gaden|allé|stræde|strædet|plads|pladsen|vænget|straße|strasse|str\.|weg|allee|gasse|chaussee"
    r"|straat|gracht|laan|plein|kade|singel|gatan|vägen|veien)"
)
# Endings of other words too ("During", "Investigate", "Sitzplatz", "Käufer"): they need more of an address round them.
_SUFFIX_WEAK = (
    r"(?:alle|vænge|torv|torvet|have|haven|parken|bakke|bakken|toften|engen|løkke|stien|platz|ring|damm|ufer|pfad"
    r"|steig|graben|dijk|dreef|steeg|gata|väg|gate|gaten|vei|torget)"
)
_TYPE_AFTER = (  # a separate word after the name, the number after it: "Søndre Allé 131", "Berliner Allee 33"
    r"(?:Allé|Alle|Vej|Gade|Plads|Stræde|Torv|Straße|Strasse|Str\.|Weg|Platz|Allee|Gasse|Damm|Ufer|Straat|Laan|Plein"
    r"|Gracht|Kade|Singel|Dijk)"
)
_EN_TYPE = (  # the English types, after a number and a name: "42 Church Road"
    r"(?:Street|St\.?|Road|Rd\.?|Avenue|Ave\.?|Lane|Ln\.?|Crescent|Cres\.?|Gardens|Gdns|Terrace|Tce|Grove|Mews"
    r"|Boulevard|Blvd\.?|Parade|Square|Sq\.?)"
)
# Also the names of other things ("3 Musketeers Way", "Boarding Gate"): they need more of an address round them.
_TYPE_AMBIGUOUS = r"(?:Way|Drive|Dr\.?|Close|Place|Pl\.?|Court|Ct\.?|Park|View|End|Hill|Row|Walk|Rise|Green|Vale|Gate)"
_TYPE_BEFORE_NAME = (  # a type before the name, the number after: "Calle Mayor 5", "ul. Długa 7"
    r"(?:Calle|C/|Avda\.?|Avenida|Av\.|Plaza|Pza\.?|Paseo|Pº|Camino|Carrer|Ronda|Travesía|Viale|Piazza|Corso|Rua"
    r"|Largo|ul\.|al\.|pl\.|os\.|ulica|aleja|plac|osiedle)"
)
# Also ordinary words before a name and a number ("Am Montag 12 Uhr", "Via PayPal 50 EUR"): they need more.
_TYPE_BEFORE_NAME_WEAK = (
    r"(?:Via|Am|An[ \t]der|An[ \t]den|Auf[ \t]der|Auf[ \t]dem|Im|In[ \t]der|Zum|Zur|Unter[ \t]den|Hinter[ \t]der)"
)
_TYPE_BEFORE_NUMBER = (  # a number first, then a type and the name: "12 rue de Rivoli"
    r"(?i:rue|avenue|av\.|boulevard|bd|place|allée|impasse|chemin|quai|cours|route|passage|square|voie|sentier)"
)
_HOUSE_NOT_PLAIN = r"(?<![\w$€£.,/#\[-])\d{1,4}[A-Za-z]?(?:[-/]\d{1,4}[A-Za-z]?)?(?![\w]|[.,]\d)"

_STREET = re.compile(
    "|".join(
        [
            rf"(?<![\w\[])(?:{_CAP}[ \t]+){{0,2}}[{_UP}]{_LO}{{1,30}}{_SUFFIX}(?![\w])[ \t]{{1,3}}{_HOUSE}",
            rf"(?<![\w\[])(?:{_WORDS})[ \t]+{_TYPE_AFTER}(?![\w])[ \t]{{1,3}}{_HOUSE}",
            rf"(?<![\w\[]){_TYPE_BEFORE_NAME}(?![\w])[ \t]{{0,3}}{_WORDS},?[ \t]{{1,3}}{_HOUSE}",
            rf"{_HOUSE_NOT_PLAIN},?[ \t]{{1,3}}{_TYPE_BEFORE_NUMBER}[ \t]{{1,3}}{_WORDS}",
            rf"{_HOUSE_NOT_PLAIN},?[ \t]{{1,3}}(?:{_CAP}[ \t]+){{1,3}}{_EN_TYPE}(?![\w])",
        ]
    )
)
_STREET_AMBIGUOUS = re.compile(
    "|".join(
        [
            rf"{_HOUSE_NOT_PLAIN},?[ \t]{{1,3}}(?:{_CAP}[ \t]+){{1,3}}{_TYPE_AMBIGUOUS}(?![\w])",
            rf"(?<![\w\[])(?:{_CAP}[ \t]+){{0,2}}[{_UP}]{_LO}{{1,30}}{_SUFFIX_WEAK}(?![\w])[ \t]{{1,3}}{_HOUSE}",
            rf"(?<![\w\[]){_TYPE_BEFORE_NAME_WEAK}(?![\w])[ \t]{{0,3}}{_WORDS},?[ \t]{{1,3}}{_HOUSE}",
        ]
    )
)
# After an address word, or before a postcode and town: capitalised words and a number, or a number and capitalised
# words.
_STREET_LOOSE = re.compile(rf"(?:{_WORDS})[ \t]{{1,3}}{_HOUSE}|{_HOUSE_NOT_PLAIN},?[ \t]{{1,3}}(?:{_WORDS})")

# --- the other parts ---------------------------------------------------------------------------------------------

_UNIT = (
    r"(?:(?i:flat|apartment|apt\.?|appt\.?|unit|suite|room|floor|wohnung|whg\.?|lejlighed|lejl\.?|piso|puerta|étage"
    r"|escalier|bâtiment|bât\.?|building|block|bloc|lgh)[ \t]?[A-Z0-9]{1,4}"
    r"|\d{1,2}(?:st|nd|rd|th|e|er|ème)[ \t]+(?i:floor|étage)"
    r"|(?:st|kl|\d{1,2})\.?[ \t]?(?:th|tv|mf|sal)\.?(?:[ \t]?\d{1,2})?"  # Danish floors: st. th, 2. tv, 1.mf, 1. sal
    r"|st\."
    r"|\d{1,2}\.[ \t]?(?:OG|Obergeschoss|Etage|Stock|EG|DG)"
    r"|Hinterhaus|Vorderhaus|Seitenflügel|Erdgeschoss|Dachgeschoss|Souterrain"
    # Spanish floors; the rules see º and ª as o and a.
    r"|\d{1,2}[ \t]?[oa°](?:[ \t]?(?:Izq(?:da)?|Dcha|Der|Dch|[A-Z]))?|bajo|ático|entresuelo"
    r"|(?:m|lok|mieszk)\.[ \t]?\d{1,4}"
    rf"|c/o[ \t]+{_CAP}(?:[ \t]+{_CAP}){{0,2}})(?![\w])"
)
_TOWN = (
    rf"[{_UP}]{_LO}{{1,30}}(?:['’-]{_LO}{{1,30}})?(?:[ \t]+(?:{_CONN}[ \t]+)?(?:{_CAP}|[{_UP}]{{1,2}}(?![\w]))){{0,2}}"
)
_UK_POSTCODE = (
    r"(?:GIR ?0AA|(?:[A-Z][0-9]{1,2}|[A-Z][A-HJ-Y][0-9]{1,2}|[A-Z][0-9][A-Z]|[A-Z][A-HJ-Y][0-9][A-Z]?) ?[0-9][A-Z]{2})"
)
_POSTTOWN = (
    rf"(?:(?:[A-Z]{{1,2}}-)?\d{{4,5}}|\d{{3}}[ ]\d{{2}}|\d{{4}}[ ]?[A-Z]{{2}}|\d{{2}}-\d{{3}})[ \t]{{1,3}}{_TOWN}"
    rf"|{_TOWN},?[ \t]{{1,3}}{_UK_POSTCODE}|{_UK_POSTCODE}"
    rf"|{_TOWN},[ \t]{{1,3}}[A-Z]{{2}}[ \t]{{1,3}}\d{{5}}(?:-\d{{4}})?"  # US: "Washington, DC 20500"
)
_JOIN = r"(?:,[ \t]{0,3}|[ \t]{1,3})"
_JOIN_LINE = r"(?:,?[ \t]{0,3}\r?\n[ \t]{0,3})"
_UNIT_BEFORE = re.compile(rf"(?<![\w\[])(?:{_UNIT}){_JOIN}$")
_AFTER = re.compile(rf"{_JOIN}(?:{_UNIT})(?![\w])")
_POST_AFTER = re.compile(rf"(?:{_JOIN}|{_JOIN_LINE})(?:{_POSTTOWN})(?![\w-])")
_UNIT_START = re.compile(rf"(?:{_UNIT}){_JOIN}")
_POSTTOWN_START = re.compile(rf"(?:{_POSTTOWN})(?![\w-])")
# A month word next to a number, so a date, not a street: "On March 12, 2026 I ordered", "12 March 2026 My order";
# "Mar Vista 12" and "August Bebel 12" are streets.
_MONTHS = (
    r"jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec|january|february|march|april|june|july"
    r"|august|september|october|november|december|januar|februar|marts|märz|maj|mai|juni|juli|oktober|dezember"
    r"|janvier|février|mars|avril|juin|juillet|août|septembre|octobre|novembre|décembre|enero|febrero|marzo|abril"
    r"|mayo|junio|julio|agosto|septiembre|octubre|noviembre|diciembre|januari|februari|maart|mei|augustus"
)
_MONTH_DAY = re.compile(
    rf"(?<![^\W_])(?i:{_MONTHS})\.?[ \t]{{1,3}}\d|(?<!\d)\d{{1,2}}\.?[ \t]{{1,3}}(?i:{_MONTHS})\.?(?![^\W_])"
)
# A number of something, not a house number: "send to Runa 500 DKK", "I live in Denmark 5 years".
_NOT_HOUSE_AFTER = re.compile(
    r"[ \t]{0,3}(?:[$€£¥%]|(?<![^\W_])(?:USD|EUR|GBP|DKK|SEK|NOK|CHF|PLN|kr|zł|(?i:euros?|dollars?|pounds?|years?|months?"
    r"|weeks?|days?|hours?|minutes?|times|år|måneder|uger|dage|timer|jahre|monate|wochen|tage|stunden|ans|mois|jours"
    r"|heures|años|meses|semanas|días|horas|jaar|maanden|weken|dagen|uur|lat|miesięcy|tygodni|dni|godzin|uhr))(?![^\W_]))"
)

_ADDRESS_WORDS = (
    r"address|addr|home\s+address|postal\s+address|delivery\s+address|shipping\s+address|billing\s+address|adresse"
    r"|adressen|leveringsadresse|lieferadresse|anschrift|wohnadresse|adresse\s+de\s+livraison|adresse\s+postale"
    r"|dirección|direccion|domicilio|dirección\s+de\s+envío|adres|bezorgadres|woonadres|adres\s+dostawy"
    r"|adres\s+zamieszkania|indirizzo|street"
)
# Where someone lives or wants things sent: "Jeg bor på Kirkebakken 4", "Ich wohne Am Markt 5". Everyday words, so the
# street must end there: "send to Runa 3 items" is no address.
_RESIDENCE_WORDS = (
    r"bor\s+på|bor\s+i|bor|wohne(?:\s+in)?|live\s+(?:at|on|in)|lives\s+(?:at|on|in)|j['’]habite(?:\s+au)?|habito\s+en"
    r"|vivo\s+en|woon\s+(?:op|aan|in)|mieszkam\s+(?:na|przy|w)|ship\s+to|deliver\s+to|send\s+(?:it\s+)?to"
)
_FILLER = r"(?:is|er|ist|lautet|est|es|to|jest|är|is\s+now|er\s+nu|ist\s+jetzt|est\s+maintenant|now)"
_ADDRESS_CUE = re.compile(
    rf"(?<![^\W_])(?i:{_ADDRESS_WORDS}|(?P<residence>{_RESIDENCE_WORDS}))(?![^\W])(?:[ \t]*[:=][ \t]*|[ \t]+{_FILLER}(?:[ \t]*:)?[ \t]+|[ \t]+)"
)

_LINE_END = re.compile(r"[ \t]*(?:\r?\n|$)")
_STREET_END = re.compile(r"[ \t]*(?:[,.;:!?)]|\r?\n|$)")


def _extend(text: str, start: int, end: int) -> tuple[int, int, bool, bool]:
    """Grow a street at `start:end` over the parts around it; whether any part joined, and whether a postcode did."""
    joined = False
    if m := _UNIT_BEFORE.search(text, max(0, start - 40), start):
        start, joined = m.start(), True
    for _ in range(4):
        if m := _AFTER.match(text, end):
            end, joined = m.end(), True
        elif m := _POST_AFTER.match(text, end):
            return start, m.end(), True, True
        else:
            break
    return start, end, joined, False


def _on_own_line(text: str, start: int, end: int) -> bool:
    return (start == 0 or text[start - 1] == "\n") and _LINE_END.match(text, end) is not None


def _cued_at(cues: list[tuple[int, int]], start: int) -> bool:
    return any(end <= start <= end + 12 for _, end in cues)


def find_addresses(text: str) -> list[tuple[int, int]]:
    """The spans of addresses in `text`."""
    cued = [(m.span(), bool(m["residence"])) for m in _ADDRESS_CUE.finditer(text)]
    cues = [span for span, _ in cued]
    spans: list[tuple[int, int]] = []
    for m in _STREET.finditer(text):
        spans.append(_extend(text, *m.span())[:2])
    for m in _STREET_AMBIGUOUS.finditer(text):
        start, end, joined, _ = _extend(text, *m.span())
        if joined or _on_own_line(text, start, end) or _cued_at(cues, start):
            spans.append((start, end))
    # Any capitalised words and a number, with a postcode and town after them: "Lange Voorhout 58, 2514 JK Den Haag".
    for m in _STREET_LOOSE.finditer(text):
        start, end, _, posted = _extend(text, *m.span())
        if posted and not _MONTH_DAY.search(text, m.start(), m.end()) and not _NOT_HOUSE_AFTER.match(text, m.end()):
            spans.append((start, end))
    for (cue_start, cue_end), residence in cued:
        if text[cue_start : cue_start + 6].casefold() == "street" and not re.search(r"[:=]", text[cue_start:cue_end]):
            continue  # "street" names one only as a label: "Street: Bøgevej 12", not "Street Fighter 2"
        at = cue_end
        if unit := _UNIT_START.match(text, at):
            at = unit.end()
        if (loose := _STREET_LOOSE.match(text, at)) and not _NOT_HOUSE_AFTER.match(text, loose.end()):
            start, end, joined, _ = _extend(text, cue_end if unit else loose.start(), loose.end())
            if not residence or joined or unit or _STREET_END.match(text, loose.end()):
                spans.append((start, end))
        elif post := _POSTTOWN_START.match(text, at):
            spans.append((cue_end, post.end()))
    return _longest_first(spans)


def _longest_first(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    chosen: list[tuple[int, int]] = []
    for start, end in sorted(set(spans), key=lambda s: (s[0] - s[1], s[0])):
        if all(end <= s or start >= e for s, e in chosen):
            chosen.append((start, end))
    return sorted(chosen)
