"""Synthetic values for the generator: names, contact details, ids with valid check digits, codes and hard negatives.

Every value is made up from a seeded `random.Random`. Names are common given names and surnames, mixed across
countries, plus rare and invented ones the SDK's name lists lack (`UNSEEN_FIRST`, `UNSEEN_LAST`); none is meant to point at a real person. Domains are `example.*`, `*.test` or webmail hosts with made-up
local parts. Phone numbers use each country's format with random digits (UK mobiles in Ofcom's drama range).
"""

from __future__ import annotations

import random
import re
import string
import unicodedata
from dataclasses import dataclass
from importlib import resources

LANGS = ("en", "da", "de", "fr", "es", "nl", "pl")

# --- names ------------------------------------------------------------------------------------------------------------

FIRST = {
    "en": "Oliver Amelia Harry Isla Jack Poppy Noah Freya George Ivy Callum Niamh Rhys Siobhan Ellie Tom".split(),
    "da": "Mette Søren Freja Mads Ida Kasper Line Rasmus Signe Anders Astrid Bjørn Karen Jens Malene Øjvind".split(),
    "de": "Lukas Lena Jonas Hannah Felix Marie Leon Sophie Jürgen Ute Maximilian Greta Torsten Heike".split(),
    "fr": "Camille Lucas Chloé Hugo Léa Théo Manon Mathis Amélie Jean-Luc Hélène Benoît Margaux Gaëlle".split(),
    "es": "Lucía Mateo Sofía Martina Alejandro Paula Diego Inés Álvaro Nuria Javier Ainhoa Íker Rocío".split(),
    "nl": "Daan Sanne Bram Fleur Sem Lotte Thijs Noor Joris Femke Pieter Anouk Wouter Ilse".split(),
    "pl": "Zofia Jakub Maja Antoni Szymon Julia Kacper Małgorzata Wojciech Agnieszka Paweł Katarzyna Łukasz".split(),
    # Non-European names, mixed into every language.
    "intl": "Aisha Mohammed Priya Arjun Wei Mei Hiroshi Yuki Chinedu Ngozi Kwame Amara Fatima Omar Thanh Minh "
    "Seo-yeon Jae-won Tariq Zainab Oluwaseun Deepika Rahul Xin Kofi Leilani Ayşe Mehmet Nkechi Sipho".split(),
    # Given names that are also common words: hard for any cue- or dictionary-based detector.
    "word": "Grace Hope Rose Mark June Will Faith Joy Sunny Rich Bill Dawn".split(),
}
LAST = {
    "en": "Thompson Walsh Hughes Bennett Clarke Fletcher Doyle McAllister O'Brien Whitfield Pemberton Ashworth".split(),
    "da": "Nørgaard Kristensen Østergaard Lund Bech Mikkelsen Thomsen Dahl Vestergaard Søndergaard Holm Kjær".split(),
    "de": "Schröder Wagner Becker Hoffmann Köhler Zimmermann Weiß Krüger Hartmann Brandt Vogel".split(),
    "fr": "Lefèvre Moreau Girard Fontaine Rousseau Chevalier Mercier Dubois Lemaire Faure Gauthier".split(),
    "es": "García López|Fernández Ruiz|Martín|Sánchez|Navarro Gil|Romero|Iglesias|Domínguez|Cano Ortega".split("|"),
    "nl": "de Vries|van den Berg|Jansen|Bakker|van Dijk|Visser|Smit|de Jong|Mulder|van der Linden".split("|"),
    "pl": "Kowalska Wiśniewski Wójcik Kamińska Lewandowski Zieliński Szymańska Dąbrowski Kaczmarek Grabowska".split(),
    "intl": "Rahman Haddad Sharma Iyer Chen Wang Tanaka Nakamura Okonkwo Mensah Adeyemi Al-Sayed Nguyen Tran Kim "
    "Park Santos Oliveira Hussain Mbeki Abubakar Yilmaz Mahlangu Fernando Kapoor".split(),
}
AGENTS = "Sam Alex Robin Charlie Jamie Kim Nikolaj Maren Ines Teodor".split()

# Names the SDK's name lists don't hold, to measure whether name detection generalises rather than recalls its list:
# rare real given names and surnames from regions the lists are thin on (Horn of Africa, Madagascar, Mongolia, Central
# Asia, the Caucasus, the Basque Country, Iceland, Sápmi, Polynesia, the Andes, Mesoamerica, the Philippines, Indonesia,
# Sri Lanka, Myanmar, the Baltics), then plausible invented ones. `check_unseen` proves the absence at generation time.
UNSEEN_FIRST = """Tsegaye Mulugeta Yodit Aster Haileab Feven Fanja Hery Voahangy Bolormaa Batbayar Enkhjargal Ganzorig Nodira
Dilnoza Bakhyt Aigerim Nurlan Zhanar Tamari Levani Nino Ketevan Arpine Hovhannes Siranush Gevorg Iñaki Garazi
Hrafnhildur Sigurrós Þórdís Ragnheiður Áslaug Inga Máret Ánde Niilas Ailo Kalani Keoni Mele Tavita Sione Losana Wiremu
Aroha Rawiri Mereana Teuila Malakai Quilla Yupanqui Amaru Killa Tupaq Ixchel Itzel Nayeli Tenoch Citlali Bayani Dalisay
Ligaya Marilag Wulan Bagus Tharushi Nimesha Kasun Dilrukshi Thiri Nandar Zawmin Khin Phyu Saule Ugne Dovydas Rytis Aistė
Liene Kristaps Elīna Brigita Ilze Oskars Vaiana Hinemoa Tamatea Koru Ondine Ysolde Brannoch Corvenna Talvi Ilvenna Marlix
Quorin Severan Tovalyn Brisande Edrimo Calvessa Orrin Pellandra Vesko Zarelle Teodric Myrrin Halvessa Jorvic Ulmira
Kestrin Davoren""".split()
UNSEEN_LAST = """Gebremedhin Woldemariam Tesfamariam Haileselassie Andriamanitra Rasoanaivo Randriamampionona Tsedevsuren
Batsukh Ganbold Tursunov Abdurakhmanova Nurmagambetov Zhaksybekova Beridze Kapanadze Tsiklauri Gelashvili Hovsepyan
Sargsyan Petrosyan Grigoryan Etxeberria Goikoetxea Arrieta Agirre Sigurðardóttir Kristjánsson Þorvaldsson
Guðmundsdóttir Sombyrinen Aikio Valkeapää Kalakaua Kahananui Tupou Fifita Leiataua Tuilagi Ngata Tamihana Huaman Quispe
Mamani Condori Tzul Cuxil Xicay Bautista Dimaculangan Macaraeg Panganiban Sudarsono Wirawan Pratiwi Setiawan
Wickramasinghe Jayawardena Senanayake Gunasekara Thein Tun Htet Aung Myint Jankauskas Petrauskaitė Kazlauskas Bērziņš
Kalniņa Ozoliņš Vaikla Tamm Kask Halvorrin Drummalt Vessington Ostrakova Pellwright Corrandale Tavernick Brisklow
Mardoven Quellen Sarkovian Thornquill Ivelbrook Kestrany""".split()
# The share of a ticket's people (requester and other person, drawn separately) named from the unseen pools.
UNSEEN_SHARE = 0.2

# --- small helpers ----------------------------------------------------------------------------------------------------

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_ALNUM_UP = string.ascii_uppercase + string.digits
_BASE62 = string.ascii_letters + string.digits


def digits(rng: random.Random, n: int) -> str:
    return "".join(rng.choice(string.digits) for _ in range(n))


def chars(rng: random.Random, pool: str, n: int) -> str:
    return "".join(rng.choice(pool) for _ in range(n))


def group(s: str, sizes: list[int], sep: str = " ") -> str:
    out, at = [], 0
    for size in sizes:
        if s[at : at + size]:
            out.append(s[at : at + size])
        at += size
    if at < len(s):
        out.append(s[at:])
    return sep.join(out)


def ascii_fold(s: str) -> str:
    """A name as it might appear in an email address: lowercase ASCII, no spaces or apostrophes."""
    s = s.lower().translate(str.maketrans({"ø": "o", "æ": "ae", "å": "aa", "ł": "l", "ß": "ss", "ı": "i"}))
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9-]", "", s)


def luhn_digit(body: str) -> str:
    total = 0
    for i, c in enumerate(reversed(body)):
        d = int(c)
        if i % 2 == 0:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return str((10 - total % 10) % 10)


# --- people -----------------------------------------------------------------------------------------------------------


@dataclass
class Person:
    first: str
    last: str
    lang: str

    @property
    def full(self) -> str:
        return f"{self.first} {self.last}"


def _name_folds(word: str) -> set[str]:
    """`word` case- and accent-folded, plainly and with letters NFKD leaves alone (ø, ł, þ, ð, ß) spelled out."""
    plain = "".join(c for c in unicodedata.normalize("NFKD", word.casefold()) if not unicodedata.combining(c))
    return {plain, plain.translate(str.maketrans({"ø": "o", "æ": "ae", "ł": "l", "þ": "th", "ð": "d", "ß": "ss"}))}


def check_unseen() -> None:
    """Fail if an unseen name is in the SDK's name lists (any word of any file under its data/names) or in this eval's
    own seen pools, so the `unseen` rows measure names the redactor can't have been given."""
    names = resources.files("entrove.redaction") / "data" / "names"
    listed: set[str] = set()
    for path in names.iterdir():
        if path.name.endswith(".txt"):
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.startswith("#"):
                    for word in re.split(r"[\s'’-]+", line):
                        listed |= _name_folds(word) if word else set()
    if not listed:
        raise RuntimeError(f"no names read from {names}")
    seen = {
        f for pool in (*FIRST.values(), *LAST.values(), AGENTS) for n in pool for w in n.split() for f in _name_folds(w)
    }
    for name in (*UNSEEN_FIRST, *UNSEEN_LAST):
        for word in re.split(r"[\s'’-]+", name):
            if hits := _name_folds(word) & listed:
                raise ValueError(f"unseen name {name!r} is in the SDK's name lists as {sorted(hits)}")
            if _name_folds(word) & seen:
                raise ValueError(f"unseen name {name!r} is also in the eval's seen pools")


def unseen_person(rng: random.Random, lang: str, split: str) -> Person:
    """An unseen name, from dev's half of the pools (even places) or test's (odd), so a rule fitted to dev's unseen
    names isn't fitted to test's. The pools are grouped by region, so each half spans every region."""
    half = slice(0, None, 2) if split == "dev" else slice(1, None, 2)
    return Person(rng.choice(UNSEEN_FIRST[half]), rng.choice(UNSEEN_LAST[half]), lang)


def person(rng: random.Random, lang: str) -> Person:
    pool = rng.choices(["local", "intl", "word"], weights=[6, 3, 1])[0]
    first = rng.choice(FIRST[lang] if pool == "local" else FIRST[pool])
    last = rng.choice(LAST[lang] if pool != "intl" else LAST["intl"])
    return Person(first, last, lang)


# Reserved domains only (RFC 2606 / 6761), so no generated address can be a real mailbox.
_WEBMAIL = {
    "en": ["example.com", "example.co.uk", "mail.test", "webmail.example"],
    "da": ["example.dk", "post.test", "webmail.example", "example.com"],
    "de": ["example.de", "mail.test", "webmail.example", "example.com"],
    "fr": ["example.fr", "mail.test", "webmail.example", "example.com"],
    "es": ["example.es", "correo.test", "webmail.example", "example.com"],
    "nl": ["example.nl", "mail.test", "webmail.example", "example.com"],
    "pl": ["example.pl", "poczta.test", "webmail.example", "example.com"],
}


def email(rng: random.Random, p: Person) -> str:
    f, la = ascii_fold(p.first), ascii_fold(p.last)
    local = rng.choice([f"{f}.{la}", f"{f[0]}{la}", f"{f}{rng.randint(1, 99)}", f"{la}.{f}", f"{f}_{la[:3]}"])
    return f"{local}@{rng.choice(_WEBMAIL[p.lang])}"


def username(rng: random.Random, p: Person) -> str:
    f, la = ascii_fold(p.first), ascii_fold(p.last)
    words = ["pixel", "fox", "nordic", "sunny", "blue", "gamer", "moon", "kiwi"]
    return rng.choice(
        [
            f"{f}{la[0]}{rng.randint(70, 99)}",
            f"{rng.choice(words)}_{f}{rng.randint(1, 9)}",
            f"{f[:3]}.{la}",
            f"{la}{f[0]}",
        ]
    )


def handle(rng: random.Random, p: Person) -> tuple[str, str]:
    """A username in a shape `username` doesn't make, for the fresh split: (value, shape)."""
    f, la = ascii_fold(p.first).replace("-", ""), ascii_fold(p.last).replace("-", "")
    shape = rng.choice(["at", "camel", "dashed", "year"])
    if shape == "at":
        return f"@{f}_{la}", shape
    if shape == "camel":
        return f"{f.capitalize()}{la.capitalize()}{rng.randint(1, 99)}", shape
    if shape == "dashed":
        return f"{f}-{la}-{rng.randint(1, 99)}", shape
    return f"{la}{rng.randint(1975, 2006)}", shape


# --- phones -----------------------------------------------------------------------------------------------------------


def phone(rng: random.Random, lang: str) -> str:
    d = lambda n: digits(rng, n)  # noqa: E731
    pick = rng.choice
    if lang == "en":
        n = "900" + d(3)
        return pick(
            [
                f"+44 7700 {n}",
                f"07700 {n}",
                f"07700{n}",
                f"+447700{n}",
                f"(020) 7946 0{d(3)}",
                f"+44 (0)20 7946 0{d(3)}",
                f"+1 (555) 01{d(1)}-{d(4)}",
                f"555.01{d(1)}.{d(4)}",
                f"+353 87 {d(3)} {d(4)}",
            ]
        )
    if lang == "da":
        n = pick("2345") + d(7)
        return pick(
            [
                f"+45 {group(n, [2, 2, 2, 2])}",
                group(n, [2, 2, 2, 2]),
                n,
                f"+45{n}",
                f"0045 {group(n, [4, 4])}",
                group(n, [4, 4]),
            ]
        )
    if lang == "de":
        return pick(
            [
                f"+49 151 {d(8)}",
                f"0151 {d(4)} {d(4)}",
                f"030 {d(8)}",
                f"+49 (0)30 {d(3)} {d(4)}",
                f"0176/{d(8)}",
                f"+49-89-{d(7)}",
            ]
        )
    if lang == "fr":
        n = pick("67") + d(8)
        return pick(
            [
                f"+33 {group(n, [1, 2, 2, 2, 2])}",
                "0" + group(n, [1, 2, 2, 2, 2]),
                "0" + group(n, [1, 2, 2, 2, 2], "."),
                f"+33{n}",
                "0" + n,
                "0" + group(n, [1, 2, 2, 2, 2], "-"),
            ]
        )
    if lang == "es":
        n = pick("67") + d(8)
        return pick(
            [
                f"+34 {group(n, [3, 3, 3])}",
                group(n, [3, 3, 3]),
                group(n, [3, 2, 2, 2]),
                n,
                f"+34{n}",
                f"0034 {group(n, [3, 3, 3])}",
            ]
        )
    if lang == "nl":
        return pick(
            [
                f"+31 6 {d(8)}",
                f"06-{d(8)}",
                f"06 {d(2)} {d(2)} {d(2)} {d(2)}",
                f"+31 (0)6 {d(4)} {d(4)}",
                f"020-{d(3)} {d(4)}",
                f"0031 6 {d(8)}",
            ]
        )
    n = pick("5678") + d(8)
    return pick(
        [
            f"+48 {group(n, [3, 3, 3])}",
            group(n, [3, 3, 3]),
            group(n, [3, 3, 3], "-"),
            f"+48{n}",
            n,
            f"(22) {d(3)} {d(2)} {d(2)}",
        ]
    )


# --- addresses --------------------------------------------------------------------------------------------------------

_STREETS = {
    "en": "Elm Grove|Kingsley|Albert|Station|Hawthorn|Mill Lane|Church|Victoria|Park View|Queen's".split("|"),
    "da": "Nørrebrogade|Vesterbrogade|Østergade|Søndre Allé|Hovedgaden|Skovvej|Kirkevej|Strandvejen|Bøgevej".split("|"),
    "de": "Lindenstraße|Hauptstraße|Bahnhofstr.|Gartenweg|Am Weinberg|Schillerplatz|Berliner Allee|Mühlgasse".split(
        "|"
    ),
    "fr": "rue des Lilas|avenue Jean Jaurès|boulevard Voltaire|rue du Moulin|place de la Gare|allée des Tilleuls|impasse "
    "Victor Hugo|chemin des Vignes".split("|"),
    "es": "Calle de Alcalá|Calle Mayor|Avenida de la Constitución|Plaza del Sol|Paseo de Gracia|C/ Mayor|Calle Real".split(
        "|"
    ),
    "nl": "Keizersgracht|Prinsenstraat|Dorpsstraat|Kerkweg|Molenlaan|Stationsplein|Lange Voorhout|Oudegracht".split(
        "|"
    ),
    "pl": "ul. Marszałkowska|ul. Długa|ul. Polna|al. Jerozolimskie|ul. Ogrodowa|ul. Kościuszki|pl. Zbawiciela".split(
        "|"
    ),
}
_EN_TYPES = ["Road", "Street", "Avenue", "Lane", "Close", "Drive", "Way", "Crescent", "Gardens", "Terrace"]
_TOWNS = {
    "en": [
        ("Leeds", "LS6 2AB"),
        ("Bristol", "BS7 9XY"),
        ("Manchester", "M14 5RT"),
        ("Cardiff", "CF24 3DF"),
        ("Glasgow", "G12 8QQ"),
        ("Norwich", "NR2 4EB"),
    ],
    "da": [("København N", "2200"), ("Aarhus C", "8000"), ("Odense", "5000"), ("Aalborg", "9000"), ("Vejle", "7100")],
    "de": [("Berlin", "10969"), ("München", "80331"), ("Hamburg", "20095"), ("Köln", "50667"), ("Leipzig", "04109")],
    "fr": [("Lyon", "69003"), ("Paris", "75011"), ("Nantes", "44000"), ("Lille", "59000"), ("Bordeaux", "33000")],
    "es": [("Madrid", "28009"), ("Barcelona", "08007"), ("Sevilla", "41001"), ("Valencia", "46002")],
    "nl": [("Amsterdam", "1016 DV"), ("Utrecht", "3511 AB"), ("Den Haag", "2514 JK"), ("Rotterdam", "3011 BN")],
    "pl": [("Warszawa", "00-590"), ("Kraków", "31-042"), ("Gdańsk", "80-831"), ("Wrocław", "50-077")],
}


def address(rng: random.Random, lang: str, *, oneline: bool = True) -> str:
    """A street address with house number, often a flat, and often the postcode and town."""
    town, pc = rng.choice(_TOWNS[lang])
    street = rng.choice(_STREETS[lang])
    n = str(rng.randint(1, 240)) + rng.choice(["", "", "", "a", "B"])
    sep = ", " if oneline else "\n"
    tail = rng.random() < 0.75
    if lang == "en":
        st = f"{n} {street} {rng.choice(_EN_TYPES)}" if street != "Mill Lane" else f"{n} {street}"
        flat = rng.choice(["", "", f"Flat {rng.randint(1, 12)}, ", f"Apartment {rng.randint(1, 40)}, "])
        return flat + st + (f"{sep}{town} {pc}" if tail else "")
    if lang == "da":
        floor = rng.choice(
            ["", f", {rng.randint(1, 5)}. tv", f", {rng.randint(1, 5)}. th", ", st. th", f" {rng.randint(1, 4)}.mf"]
        )
        return f"{street} {n}{floor}" + (f"{sep}{pc} {town}" if tail else "")
    if lang == "de":
        extra = rng.choice(["", "", f", {rng.randint(1, 4)}. OG", ", Hinterhaus"])
        return f"{street} {n}{extra}" + (f"{sep}{pc} {town}" if tail else "")
    if lang == "fr":
        flat = rng.choice(["", "", f"Appt {rng.randint(1, 30)}{rng.choice('ABC')}, ", "Bât. B, "])
        return f"{flat}{n} {street}" + (f"{sep}{pc} {town}" if tail else "")
    if lang == "es":
        floor = rng.choice(["", f", {rng.randint(1, 8)}º {rng.choice('ABCD')}", f", {rng.randint(1, 8)}ºIzq", ", bajo"])
        return f"{street} {n}{floor}" + (f"{sep}{pc} {town}" if tail else "")
    if lang == "nl":
        add = rng.choice(["", "", "-H", " bis", f"-{rng.randint(1, 3)}"])
        return f"{street} {n}{add}" + (f"{sep}{pc} {town}" if tail else "")
    flat = rng.choice(["", f"/{rng.randint(1, 40)}", f" m. {rng.randint(1, 40)}", f" lok. {rng.randint(1, 40)}"])
    return f"{street} {n}{flat}" + (f"{sep}{pc} {town}" if tail else "")


# --- dates of birth ---------------------------------------------------------------------------------------------------

_MONTHS = {
    "en": "January February March April May June July August September October November December".split(),
    "da": "januar februar marts april maj juni juli august september oktober november december".split(),
    "de": "Januar Februar März April Mai Juni Juli August September Oktober November Dezember".split(),
    "fr": "janvier février mars avril mai juin juillet août septembre octobre novembre décembre".split(),
    "es": "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre".split(),
    "nl": "januari februari maart april mei juni juli augustus september oktober november december".split(),
    "pl": "stycznia lutego marca kwietnia maja czerwca lipca sierpnia września października listopada grudnia".split(),
}


def birth(rng: random.Random) -> tuple[int, int, int]:
    return rng.randint(1948, 2006), rng.randint(1, 12), rng.randint(1, 28)


def _ordinal(d: int) -> str:
    return "th" if 11 <= d <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(d % 10, "th")


def dob(rng: random.Random, lang: str) -> str:
    y, m, d = birth(rng)
    month = _MONTHS[lang][m - 1]
    forms = [
        f"{d:02}/{m:02}/{y}",
        f"{d:02}.{m:02}.{y}",
        f"{y}-{m:02}-{d:02}",
        f"{d}-{m}-{y}",
        f"{d:02}/{m:02}/{y % 100:02}",
    ]
    if lang == "en":
        forms += [f"{d} {month} {y}", f"{month} {d}, {y}", f"{d}{_ordinal(d)} {month[:3]} {y}"]
    elif lang == "es":
        forms += [f"{d} de {month} de {y}"]
    elif lang == "da":
        forms += [f"{d}. {month} {y}"]
    else:
        forms += [f"{d} {month} {y}"]
    return rng.choice(forms)


# --- national ids (valid check digits) --------------------------------------------------------------------------------


def dk_cpr(rng: random.Random) -> str:
    y, m, d = birth(rng)
    # The seventh digit and the two-digit year together give the century.
    if y >= 2000:
        sevenths = "456789"
    else:
        sevenths = "0123" + ("49" if y % 100 >= 37 else "")
    while True:
        body = f"{d:02}{m:02}{y % 100:02}" + rng.choice(sevenths) + digits(rng, 3)
        # Mod-11 is no longer required for new CPRs; keep both kinds.
        if (
            rng.random() < 0.5
            or sum(int(c) * w for c, w in zip(body, [4, 3, 2, 7, 6, 5, 4, 3, 2, 1], strict=True)) % 11 == 0
        ):
            return rng.choice([f"{body[:6]}-{body[6:]}", body, f"{body[:6]} {body[6:]}"])


def se_personnummer(rng: random.Random) -> str:
    y, m, d = birth(rng)
    body = f"{y % 100:02}{m:02}{d:02}" + digits(rng, 3)
    full = body + luhn_digit(body)
    return rng.choice([f"{full[:6]}-{full[6:]}", f"{y // 100}{full[:6]}-{full[6:]}", f"{y // 100}{full}"])


def nl_bsn(rng: random.Random) -> str:
    while True:
        body = str(rng.randint(1, 9)) + digits(rng, 7)
        check = sum(int(c) * w for c, w in zip(body, range(9, 1, -1), strict=True)) % 11
        if check < 10:
            n = body + str(check)
            return rng.choice([n, f"{n[:4]}.{n[4:6]}.{n[6:]}", f"{n[:3]} {n[3:6]} {n[6:]}"])


def pl_pesel(rng: random.Random) -> str:
    y, m, d = birth(rng)
    mm = m + (20 if y >= 2000 else 0)
    body = f"{y % 100:02}{mm:02}{d:02}" + digits(rng, 4)
    total = sum(int(c) * w for c, w in zip(body, [1, 3, 7, 9, 1, 3, 7, 9, 1, 3], strict=True))
    return body + str((10 - total % 10) % 10)


def uk_nino(rng: random.Random) -> str:
    prefix = rng.choice(["AB", "CE", "JK", "PR", "WT", "HM", "LS", "ER", "NP", "ST"])
    n = digits(rng, 6)
    suffix = rng.choice("ABCD")
    return rng.choice([f"{prefix}{n}{suffix}", f"{prefix} {n[:2]} {n[2:4]} {n[4:]} {suffix}"])


def es_nif(rng: random.Random) -> str:
    letters = "TRWAGMYFPDXBNJZSQVHLCKE"
    if rng.random() < 0.7:
        n = digits(rng, 8)
        return rng.choice([f"{n}{letters[int(n) % 23]}", f"{n}-{letters[int(n) % 23]}"])
    p = rng.choice("XYZ")
    n = digits(rng, 7)
    return f"{p}{n}{letters[int(str('XYZ'.index(p)) + n) % 23]}"


def fr_nir(rng: random.Random) -> str:
    y, m, _ = birth(rng)
    body = (
        f"{rng.choice('12')}{y % 100:02}{m:02}{rng.randint(1, 95):02}{rng.randint(1, 999):03}{rng.randint(1, 999):03}"
    )
    key = 97 - int(body) % 97
    return f"{body[0]} {body[1:3]} {body[3:5]} {body[5:7]} {body[7:10]} {body[10:13]} {key:02}"


def de_steuer_id(rng: random.Random) -> str:
    # Of the first ten digits exactly one appears twice and the rest once; the first isn't 0.
    while True:
        pool = rng.sample(string.digits, 9)
        pool.append(rng.choice(pool))
        rng.shuffle(pool)
        if pool[0] != "0":
            break
    body = "".join(pool)
    product = 10
    for c in body:
        total = (int(c) + product) % 10 or 10
        product = (total * 2) % 11
    check = (11 - product) % 10
    n = body + str(check)
    return rng.choice([n, f"{n[:2]} {n[2:5]} {n[5:8]} {n[8:]}"])


NATIONAL_IDS = {
    "dk_cpr": dk_cpr,
    "se_personnummer": se_personnummer,
    "nl_bsn": nl_bsn,
    "pl_pesel": pl_pesel,
    "uk_nino": uk_nino,
    "es_nif": es_nif,
    "fr_nir": fr_nir,
    "de_steuer_id": de_steuer_id,
}
# The id a customer writing in each language most likely has; Swedish customers write in English or Danish here.
ID_FOR_LANG = {
    "en": ["uk_nino", "se_personnummer"],
    "da": ["dk_cpr", "dk_cpr", "se_personnummer"],
    "de": ["de_steuer_id"],
    "fr": ["fr_nir"],
    "es": ["es_nif"],
    "nl": ["nl_bsn"],
    "pl": ["pl_pesel"],
}

# --- payment ----------------------------------------------------------------------------------------------------------


def card(rng: random.Random) -> str:
    kind = rng.choice(["visa", "mc", "amex", "gift19", "gift16"])
    if kind == "amex":
        body = rng.choice(["34", "37"]) + digits(rng, 12)
        n = body + luhn_digit(body)
        return rng.choice([n, group(n, [4, 6, 5]), group(n, [4, 6, 5], "-")])
    if kind.startswith("gift"):
        # Closed-loop gift card PANs: often not Luhn-valid.
        n = rng.choice(["6", "7", "9"]) + digits(rng, 18 if kind == "gift19" else 15)
        return rng.choice([n, group(n, [4, 4, 4, 4]), group(n, [4, 4, 4, 4], "-")])
    body = ("4" if kind == "visa" else rng.choice(["51", "53", "55", "22"])) + digits(rng, 14 if kind == "visa" else 13)
    n = body + luhn_digit(body)
    return rng.choice([n, group(n, [4, 4, 4, 4]), group(n, [4, 4, 4, 4], "-"), group(n, [4, 4, 4, 4], "  ")])


def pin(rng: random.Random) -> str:
    return digits(rng, rng.choice([4, 4, 4, 6, 8, 3]))


def gift_code(rng: random.Random) -> str:
    form = rng.randint(0, 5)
    pool = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    if form == 0:
        return "-".join(chars(rng, pool, 4) for _ in range(rng.choice([3, 4])))
    if form == 1:
        return f"{chars(rng, pool, 4)}-{chars(rng, pool, 6)}-{chars(rng, pool, 4)}"
    if form == 2:
        return chars(rng, pool, 16)
    if form == 3:
        return chars(rng, pool, rng.randint(8, 12))
    if form == 4:
        return chars(rng, string.ascii_lowercase + string.digits, 10)
    return "-".join(chars(rng, pool, 5) for _ in range(5))


def serial(rng: random.Random) -> str:
    n = digits(rng, rng.choice([20, 22, 24, 26]))
    return rng.choice([n, group(n, [4] * 6, " ")])


_IBAN_BBAN = {
    "DK": lambda r: digits(r, 14),
    "DE": lambda r: digits(r, 18),
    "FR": lambda r: digits(r, 10) + chars(r, _ALNUM_UP, 11) + digits(r, 2),
    "ES": lambda r: digits(r, 20),
    "NL": lambda r: chars(r, "ABINRSG", 4) + digits(r, 10),
    "PL": lambda r: digits(r, 24),
    "GB": lambda r: chars(r, "ABCLMNRSWX", 4) + digits(r, 14),
}
_IBAN_FOR_LANG = {"en": "GB", "da": "DK", "de": "DE", "fr": "FR", "es": "ES", "nl": "NL", "pl": "PL"}


def iban(rng: random.Random, lang: str) -> str:
    cc = _IBAN_FOR_LANG[lang]
    bban = _IBAN_BBAN[cc](rng)
    numeric = "".join(str(int(c, 36)) for c in bban + cc + "00")
    n = f"{cc}{98 - int(numeric) % 97:02}{bban}"
    return rng.choice([n, group(n, [4] * 8), group(n, [4] * 8)])


def sort_code(rng: random.Random) -> str:
    n = digits(rng, 6)
    return rng.choice([group(n, [2, 2, 2], "-"), n, group(n, [2, 2, 2], " ")])


def bank_account(rng: random.Random, lang: str) -> str:
    if lang == "da":
        return digits(rng, 10)
    if lang == "pl":
        return group(digits(rng, 26), [2, 4, 4, 4, 4, 4, 4])
    return digits(rng, 8)


# --- Runa identifiers -------------------------------------------------------------------------------------------------


def order_id(rng: random.Random) -> str:
    return f"{rng.choice('EO')}-{rng.choice('01')}{chars(rng, _CROCKFORD, 25)}"


def shop_ref(rng: random.Random) -> str:
    slug = rng.choice(["fakeshop", "giftlyshop", "shopnord9", "acmegifts", "f4keshop9", "rewardhub"])
    return f"{slug}:{digits(rng, rng.randint(4, 8))}"


def payout_link(rng: random.Random) -> str:
    token = chars(rng, _BASE62, rng.randint(22, 32))
    uuid = "-".join(chars(rng, "0123456789abcdef", n) for n in (8, 4, 4, 4, 12))
    return rng.choice(
        [
            f"https://spend.example.com/-/{uuid}",
            f"https://payout.runa.example/r/{token}",
            f"https://spend.rewards.test/-/{uuid}?lang=da",
            f"payout.runa.example/claim/{token}",
            f"https://links.runa.example/p/{token}#redeem",
        ]
    )


# --- hard negatives ---------------------------------------------------------------------------------------------------


def neg_error(rng: random.Random) -> str:
    return rng.choice(
        [
            f"RE{rng.randint(1000, 9999)}",
            f"RE-{rng.randint(100, 999)}",
            f"EC{rng.randint(100, 9999)}",
            f"EC_{rng.randint(10, 99)}",
            "CARD_DECLINED",
            "INSUFFICIENT_FUNDS",
            "LINK_EXPIRED",
            "PAYOUT_ALREADY_REDEEMED",
            "ORDER_NOT_FOUND",
            str(rng.choice([400, 403, 404, 422, 500, 502])),
        ]
    )


def neg_ticket(rng: random.Random) -> str:
    n = str(rng.randint(1_000_000, 99_999_999))
    return rng.choice([f"#{n}", n, f"ZD-{n}", n + digits(rng, 4)])


def neg_amount(rng: random.Random) -> str:
    a = rng.choice([10, 15, 20, 25, 50, 75, 100, 150, 250, 500, 1250])
    return rng.choice(
        [f"€{a}.00", f"{a} DKK", f"£{a}", f"{a},00 kr.", f"USD {a}", f"{a} zł", f"{a:,}.50 EUR", f"{a} €", f"${a}"]
    )


def neg_date(rng: random.Random) -> str:
    m, d = rng.randint(1, 12), rng.randint(1, 28)
    y = rng.choice([2025, 2026])
    return rng.choice([f"{y}-{m:02}-{d:02}", f"{d:02}/{m:02}/{y}", f"{d}.{m}.{y}", f"{d:02}-{m:02}-{y}"])


def neg_time(rng: random.Random) -> str:
    h, mi, s = rng.randint(0, 23), rng.randint(0, 59), rng.randint(0, 59)
    return rng.choice(
        [
            f"2026-11-{rng.randint(1, 28):02}T{h:02}:{mi:02}:{s:02}Z",
            f"{h:02}:{mi:02}",
            f"{h:02}:{mi:02} CET",
            f"{h:02}:{mi:02}:{s:02}.{rng.randint(100, 999)}",
        ]
    )


def neg_clock(rng: random.Random) -> str:
    return f"{rng.randint(0, 23):02}:{rng.randint(0, 59):02}"


def neg_version(rng: random.Random) -> str:
    a, b, c = rng.randint(1, 17), rng.randint(0, 20), rng.randint(0, 9)
    return rng.choice(
        [f"v{a}.{b}.{c}", f"{a}.{b}.{c}", f"iOS {a}.{b}", f"Android {rng.randint(10, 15)}", f"build {a}{b}{c}0"]
    )


def neg_sku(rng: random.Random) -> str:
    return rng.choice(
        [
            f"AMZN-GB-{rng.choice([10, 25, 50]):04}",
            f"GC-{rng.choice(['DE', 'DK', 'FR'])}-{rng.choice(['ZAL', 'IKEA', 'STM'])}-{rng.choice([25, 50, 100]):03}",
            f"SKU-{rng.randint(10000, 99999)}",
            f"VCH-{rng.choice(['EUR', 'GBP', 'DKK'])}-{rng.randint(10, 500)}",
            f"P{rng.randint(1000, 9999)}-{rng.choice(['A', 'B'])}",
        ]
    )


BRANDS = [
    "Amazon.co.uk",
    "Zalando",
    "IKEA",
    "Steam",
    "Apple",
    "Netflix",
    "Uber Eats",
    "Deliveroo",
    "John Lewis",
    "Marks & Spencer",
    "Ted Baker",
    "Matas",
    "Salling Group",
    "MediaMarkt",
    "Fnac",
    "El Corte Inglés",
    "Bol.com",
    "Allegro",
    "H&M",
    "Spotify",
    "Google Play",
    "Tim Hortons",
    "Rituals",
    "Pandora",
]
KB_TERMS = [
    "Help Centre",
    "Payout Portal",
    "Redemption Guide",
    "Account Settings",
    "Gift Card Balance",
    "Rewards Catalogue",
    "Order History",
    "Refund Policy",
    "Known Issues",
    "Merchant Dashboard",
    "Payout Link FAQ",
    "Card Activation",
]


def neg_brand(rng: random.Random) -> str:
    return rng.choice(BRANDS)


def neg_kb(rng: random.Random) -> str:
    return rng.choice(KB_TERMS)
