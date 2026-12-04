# Redaction spec: agentic CS agent (synthetic)

The same spec as `agentic_cs.json`, in Markdown. Every example is synthetic. Each `## <shape name>` section below holds
one json block with that shape. The generic layer runs with every spec (name cues, PINs, card serials, bank accounts,
sort codes and the checked national ids), so this spec holds what is Runa's own, plus a few copies of generic shapes
kept on purpose (each says why). The block before the first section holds `keep` (error codes that must never be
masked), `not_names` (words that are a name only next to another name word: the company, after "Thanks"),
`vocabulary` (brands the client sells, some named after people, never taken for a name) and `regions`, the countries
whose phone plans, address forms and national ids the generic layer looks for.

```json
{
  "version": 1,
  "regions": ["DK", "SE", "NO", "GB", "IE", "DE", "AT", "CH", "FR", "BE", "NL", "ES", "PL", "US"],
  "keep": [
    {
      "mask": "RE{9:3-6}",
      "examples": ["RE4012"],
      "note": "Runa error codes"
    },
    {
      "mask": "EC{9:3-6}",
      "examples": ["EC1001"]
    },
    {
      "mask": "{A:2-12}_{[A-Z_]:2-40}",
      "examples": ["CARD_DECLINED", "INSUFFICIENT_FUNDS"]
    }
  ],
  "not_names": ["runa"],
  "vocabulary": ["Amazon", "Amazon.co.uk", "Apple", "App Store", "Google Play", "Steam", "Spotify", "Netflix", "Uber", "Uber Eats", "Deliveroo", "Just Eat", "IKEA", "H&M", "Zara", "Zalando", "Marks & Spencer", "M&S", "John Lewis", "Ted Baker", "Tim Hortons", "Starbucks", "Costa", "Pandora", "Sephora", "Boots", "Argos", "Currys", "Tesco", "Sainsbury's", "Primark", "River Island", "Nike", "Adidas", "Decathlon", "Fnac", "Darty", "Carrefour", "El Corte Inglés", "MediaMarkt", "Saturn", "Douglas", "Rituals", "Bol.com", "Allegro", "Empik", "Rossmann", "Lidl", "Aldi", "Netto", "Matas", "Magasin", "Elgiganten", "Airbnb", "Booking.com", "Hotels.com", "Xbox", "PlayStation", "Nintendo", "Roblox", "Love2shop", "One4all", "TK Maxx", "Waterstones", "Hollister", "Calvin Klein", "Tommy Hilfiger", "Hugo Boss", "Ralph Lauren", "Marc O'Polo", "Jack & Jones", "Vero Moda", "Massimo Dutti", "Superdry", "JD Sports", "Foot Locker", "Selfridges", "Harrods", "Fortnum & Mason", "Wagamama", "Nando's", "Pizza Express", "Domino's", "McDonald's", "Burger King", "Caffè Nero", "Odeon", "Vue", "Cineworld", "Pathé", "Victoria's Secret", "Lush", "Ann Summers", "Pets at Home", "Halfords", "B&Q", "Dunelm", "Clarks", "Jo Malone", "Charlotte Tilbury", "Dr. Martens", "Lloyds Bank"]
}
```

## runa_order_id

```json
{
  "kind": "id",
  "mask": "[EO]-{[0-9A-HJKMNP-TV-Z]:6-26}",
  "ignore_case": true,
  "examples": ["E-01KY4F1WQNJ1WAAZMJFSS56NJ6", "O-01KVBJ4B4ABFTTKP218HK88EQD", "e-01ky4f1wqnj1waazmjfss56nj6"],
  "not": ["E-1", "RE1234", "e-mail", "E-commerce"]
}
```

## shop_reference

```json
{
  "kind": "id",
  "mask": "{a:1}{[a-z0-9]:4-31}:{9:4-12}",
  "ignore_case": true,
  "examples": ["fakeshop:123456", "f4keshop9:7654321"],
  "not": ["zd:12345:67890", "at 10:30", "ab:12345"]
}
```

## payout_link

Payout and redemption links without a scheme; with https:// the built-in URL rule masks them.

```json
{
  "kind": "url",
  "note": "Payout and redemption links without a scheme; with https:// the built-in URL rule masks them.",
  "mask": "{[a-z0-9-]:2-30}.{[a-z0-9.-]:4-40}/-/{[A-Za-z0-9_-]:6-48}",
  "ignore_case": true,
  "examples": ["spend.example.com/-/Xk2pQ9wLm4"],
  "not": ["example.com/help"]
}
```

## payout_link_uuid

```json
{
  "kind": "url",
  "mask": "{[a-z0-9-]:2-30}.{[a-z0-9.-]:4-40}/-/{U:1}",
  "ignore_case": true,
  "examples": ["payout.example.com/-/123e4567-e89b-12d3-a456-426614174000"]
}
```

## gift_card_serial

Long digit serials (ecode.extra.serial); the built-in card rule stops at 19 digits.

```json
{
  "kind": "code",
  "note": "Long digit serials (ecode.extra.serial); the built-in card rule stops at 19 digits.",
  "mask": "{9:20-26}",
  "examples": ["12345678901234567890", "11112222333344445555666"]
}
```

## gift_card_pan

Closed-loop gift card PANs often fail Luhn, so the built-in card rule misses them.

```json
{
  "kind": "card",
  "note": "Closed-loop gift card PANs often fail Luhn, so the built-in card rule misses them.",
  "mask": "{9:16-19}",
  "examples": ["6036123456789012", "6036123456789012345"],
  "not": ["1234567890123"]
}
```

## gift_card_pan_grouped

```json
{
  "kind": "card",
  "mask": "{9:4} {9:4} {9:4} {9:4}",
  "examples": ["6036 1234 5678 9012"]
}
```

## dk_cpr

Kept like pl_pesel: the generic copy skips a CPR right after an order or reference word.

```json
{
  "kind": "id",
  "mask": "{9:6}[ -]{9:4}",
  "validate": "dk_cpr",
  "refuse_in_ids": true,
  "note": "Kept like pl_pesel: the generic copy skips a CPR right after an order or reference word.",
  "examples": ["010190-1234", "311299-0007", "010190 1234"]
}
```

## dk_cpr_after_keyword

Kept like bank_account: no currency filter.

```json
{
  "kind": "id",
  "after": ["cpr", "cpr-nr", "cpr nr", "cpr-nummer", "cprnummer", "personnummer"],
  "within_words": 3,
  "value": "{9:6}[ -]?{9:4}",
  "validate": "dk_cpr",
  "note": "Kept like bank_account: no currency filter.",
  "examples": ["CPR-nr: 0101901234", "mit cpr nummer er 1505851111"],
  "not": ["cpr 3201901234"]
}
```

## se_personnummer

Kept like pl_pesel: no order or reference word filter ("order: 900101+0009").

```json
{
  "kind": "id",
  "mask": "{9:6}[-+]{9:4}",
  "validate": "se_personnummer",
  "refuse_in_ids": true,
  "note": "Kept like pl_pesel: no order or reference word filter (\"order: 900101+0009\").",
  "examples": ["900101-0009"]
}
```

## se_personnummer_long

Kept from the generic layer on purpose: as a client shape, refuse_in_ids also refuses an id of digits alone (the generic layer takes those for ticket ids).

```json
{
  "kind": "id",
  "mask": "{9:8}-?{9:4}",
  "validate": "se_personnummer",
  "refuse_in_ids": true,
  "note": "Kept from the generic layer on purpose: as a client shape, refuse_in_ids also refuses an id of digits alone (the generic layer takes those for ticket ids).",
  "examples": ["198112180008", "19811218-0008"],
  "not": ["198112180009"]
}
```

## pl_pesel

Kept on purpose: the generic layer skips a checked id right after an order, case or reference word, which a customer may fill in with their PESEL.

```json
{
  "kind": "id",
  "mask": "{9:11}",
  "validate": "pl_pesel",
  "note": "Kept on purpose: the generic layer skips a checked id right after an order, case or reference word, which a customer may fill in with their PESEL.",
  "examples": ["90010110002"],
  "not": ["90010110003"]
}
```

## nl_bsn

Kept like bank_account: no currency filter.

```json
{
  "kind": "id",
  "after": ["bsn", "burgerservicenummer", "sofinummer", "sofi-nummer"],
  "within_words": 3,
  "value": "{9:3-4}[ .-]?{9:2-3}[ .-]?{9:3}",
  "validate": "nl_bsn",
  "note": "Kept like bank_account: no currency filter.",
  "examples": ["mijn BSN is 111000002", "BSN: 1110.00.002", "BSN 111 000 002"],
  "not": ["BSN 111000003"]
}
```

## de_steuer_id

Kept like pl_pesel: no order or reference word filter.

```json
{
  "kind": "id",
  "mask": "{9:2}[ ]?{9:3}[ ]?{9:3}[ ]?{9:3}",
  "validate": "de_steuer_id",
  "note": "Kept like pl_pesel: no order or reference word filter.",
  "examples": ["38 273 301 463", "73194965202"],
  "not": ["38 273 301 464"]
}
```

## bank_account

Copies of generic shapes, kept on purpose: the generic layer drops a window value next to a currency, but an account number in a refund line often has one ("account no 87654321 £20 refund").

```json
{
  "kind": "id",
  "after": ["account number", "account no", "acct", "kontonummer", "kontonr", "konto", "reg.nr", "reg. nr", "numéro de compte", "rekeningnummer"],
  "within_words": 6,
  "value": "{9:4-12}",
  "note": "Copies of generic shapes, kept on purpose: the generic layer drops a window value next to a currency, but an account number in a refund line often has one (\"account no 87654321 £20 refund\").",
  "examples": ["account number 12345678", "Reg.nr 1234 kontonr 0001234567", "account number for the refund is 12345678"]
}
```

## sort_code

Kept like bank_account: no currency filter.

```json
{
  "kind": "id",
  "after": ["sort code", "sort-code"],
  "within_words": 3,
  "value": "{9:2}[ -]?{9:2}[ -]?{9:2}",
  "note": "Kept like bank_account: no currency filter.",
  "examples": ["sort code 12-34-56", "Sort code: 123456", "sort code 12 34 56"]
}
```

## pin_keywords

PIN words beyond the generic layer's card_pin, which keeps running alongside (with its amount filter).

```json
{
  "kind": "code",
  "note": "PIN words beyond the generic layer's card_pin, which keeps running alongside (with its amount filter).",
  "after": ["pin-code", "code secret", "geheimzahl", "numer pin", "nip", "pinkoden", "verification code"],
  "within_words": 6,
  "value": "{9:3-8}",
  "examples": ["Geheimzahl: 4821", "code secret 9031", "numer PIN to 1234", "pinkoden er 482910", "verification code 551203"],
  "not": ["code secret pour le compte"]
}
```

## gift_code

Gift and voucher codes: capitals and digits, 8 to 30 long, dashes inside.

```json
{
  "kind": "code",
  "note": "Gift and voucher codes: capitals and digits, 8 to 30 long, dashes inside.",
  "after": ["gift code", "voucher code", "gutscheincode", "gavekortkode", "code cadeau", "código", "cadeaucode", "kod podarunkowy", "kod"],
  "within_words": 4,
  "value": "{X:1}{[A-Z0-9-]:6-28}{X:1}",
  "examples": ["gift code ABCD-EF23-GH45", "Gutscheincode: QWERTY234567", "kod podarunkowy K7M2-P9QX-4RT8-ZZ3N", "el código ABCDE-FGHJK-LMNPQ-RSTUV-WXYZ2"],
  "not": ["voucher code doesn't work", "gift code RE4012", "kod pocztowy 00-950"]
}
```

## gift_card_code

A gift code after a gift card word (gavekort, cadeaukaart), in Runa's grouped format: three to five groups of four to six capitals and digits.

```json
{
  "kind": "code",
  "note": "A gift code after a gift card word (gavekort, cadeaukaart), in Runa's grouped format: three to five groups of four to six capitals and digits.",
  "after": ["gavekort", "gavekortet", "gavekortets", "gift card", "giftcard", "geschenkkarte", "gutschein", "carte cadeau", "tarjeta regalo", "cadeaukaart", "cadeaubon", "karta podarunkowa"],
  "within_words": 4,
  "value": "{X:4-5}-{X:4-6}-{X:4-5}-?{X:0-5}-?{X:0-5}",
  "examples": ["gavekortet «KQ7M-P2XR-9TDF» virker ikke", "gift card code is ABCD-EF2345-GH45", "karta podarunkowa ABCDE-FGHJK-LMNPQ-RSTUV-WXYZ2 nie działa"],
  "not": ["gavekortet virker ikke", "gift card for 250 DKK", "gavekortet fra 2026-11-03"]
}
```

## gift_card_code_plain

A gift code after a gift card word, in Runa's plain format: 8 to 16 capitals and digits.

```json
{
  "kind": "code",
  "note": "A gift code after a gift card word, in Runa's plain format: 8 to 16 capitals and digits.",
  "after": ["gavekort", "gavekortet", "gavekortets", "gift card", "giftcard", "geschenkkarte", "gutschein", "carte cadeau", "tarjeta regalo", "cadeaukaart", "cadeaubon", "karta podarunkowa"],
  "within_words": 4,
  "value": "{X:8-16}",
  "examples": ["de cadeaukaart met code ZX9KQ2MP7T werkt niet", "my gift card QWERTY234567"],
  "not": ["gavekortet virker ikke", "gift card RE4012 again"]
}
```

## code_reply

A one-time, verification or card code given in reply to an agent asking for it; the generic pin_reply covers PIN and CVV.

```json
{
  "kind": "code",
  "note": "A one-time, verification or card code given in reply to an agent asking for it; the generic pin_reply covers PIN and CVV.",
  "asked": ["code", "kode", "koden", "kod", "código", "codice", "verification code", "bekræftelseskode", "engangskode", "bestätigungscode", "code de vérification", "código de verificación", "verificatiecode", "kod weryfikacyjny"],
  "not_after": ["error", "fejl", "fehler", "erreur", "promo", "rabat", "rabatt", "discount", "postal", "post", "zip", "area", "país", "country"],
  "value": "{9:4-8}",
  "examples": ["Agent: Can you send me the code from the SMS?\nCustomer: 551203", "> Hvad er koden?\n\nden er 4821 tak"],
  "not": ["Agent: Which error code do you see?\nCustomer: 5003", "Agent: What is the code?\nCustomer: it says €2500"]
}
```

## gift_code_reply

A gift code given in reply to an agent asking for it, in Runa's grouped format (as gift_card_code).

```json
{
  "kind": "code",
  "note": "A gift code given in reply to an agent asking for it, in Runa's grouped format (as gift_card_code).",
  "asked": ["gift code", "gavekortkode", "gavekortkoden", "gavekortet", "gift card", "code", "kode", "koden", "gutscheincode", "gutschein", "code cadeau", "cadeaucode", "cadeaukaart", "código", "kod"],
  "not_after": ["error", "fejl", "fehler", "erreur", "promo", "rabat", "rabatt", "discount", "postal", "post", "zip", "area", "país", "country"],
  "value": "{X:4-5}-{X:4-6}-{X:4-5}-?{X:0-5}-?{X:0-5}",
  "examples": ["Agent: What is the code on the gift card?\nCustomer: KQ7M-P2XR-9TDF", "Kan du sende koden?\n\n> ZX9K-Q2MP-7TAB-CDEF"],
  "not": ["Agent: What is the error code?\nCustomer: CARD_DECLINED", "Agent: Can you send the gift code?\nCustomer: it was 2026-11-03"]
}
```

## gift_code_reply_plain

A gift code given in reply to an agent asking for it, in Runa's plain format (as gift_card_code_plain).

```json
{
  "kind": "code",
  "note": "A gift code given in reply to an agent asking for it, in Runa's plain format (as gift_card_code_plain).",
  "asked": ["gift code", "gavekortkode", "gavekortkoden", "gavekortet", "gift card", "code", "kode", "koden", "gutscheincode", "gutschein", "code cadeau", "cadeaucode", "cadeaukaart", "código", "kod"],
  "not_after": ["error", "fejl", "fehler", "erreur", "promo", "rabat", "rabatt", "discount", "postal", "post", "zip", "area", "país", "country"],
  "value": "{X:8-16}",
  "examples": ["Agent: What is the code on the gift card?\nCustomer: ZX9KQ2MP7T", "> Wie lautet der Gutscheincode?\n\nQWERTY234567"],
  "not": ["Agent: Can you send the gift code?\nCustomer: RE4012 again"]
}
```

## username_dotted

A handle after a username word or a login phrase ("log in as", "logger ind som"): with a dot or underscore. The built-in username rule takes the value right after a username word, and after "login" and "handle" (a verb, a noun) a handle-like one.

```json
{
  "kind": "id",
  "note": "A handle after a username word or a login phrase (\"log in as\", \"logger ind som\"): with a dot or underscore. The built-in username rule takes the value right after a username word, and after \"login\" and \"handle\" (a verb, a noun) a handle-like one.",
  "after": ["username", "user name", "user id", "brugernavn", "benutzername", "nom d'utilisateur", "identifiant", "usuario", "gebruikersnaam", "nazwa użytkownika", "log in as", "logged in as", "login as", "sign in as", "signed in as", "logger ind som", "logget ind som", "melde mich als", "angemeldet als", "connecté en tant que", "connecte en tant que", "sesión como", "log in als", "ingelogd als", "zalogowany jako", "loguję się jako", "account name", "kontonavn"],
  "within_words": 5,
  "ignore_case": true,
  "value": "{x:1-20}[._]{x:1-20}",
  "examples": ["my username on the site is sunny_jane3", "brugernavn på siden: jan.kowalski", "I log in as jane_d92 on the app"],
  "not": ["username reset, see the FAQ"]
}
```

## username_digits

A handle after a username word or a login phrase: letters then digits.

```json
{
  "kind": "id",
  "note": "A handle after a username word or a login phrase: letters then digits.",
  "after": ["username", "user name", "user id", "brugernavn", "benutzername", "nom d'utilisateur", "identifiant", "usuario", "gebruikersnaam", "nazwa użytkownika", "log in as", "logged in as", "login as", "sign in as", "signed in as", "logger ind som", "logget ind som", "melde mich als", "angemeldet als", "connecté en tant que", "connecte en tant que", "sesión como", "log in als", "ingelogd als", "zalogowany jako", "loguję się jako", "account name", "kontonavn"],
  "within_words": 5,
  "ignore_case": true,
  "value": "{a:2-20}{9:1-4}",
  "examples": ["benutzername auf der Seite ist janed84", "my user id for the app is pixelfox7", "jeg logger ind som mettej84"],
  "not": ["login at 10:30", "username for order 4", "I log in as usual"]
}
```
