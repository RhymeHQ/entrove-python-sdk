# Redaction spec: agentic CS agent (synthetic)

The same spec as `agentic_cs.json`, in Markdown. Every example is synthetic. Each `## <shape name>` section below holds
one json block with that shape. The generic layer runs with every spec (name cues, PINs, card serials, bank accounts,
sort codes and the checked national ids), so this spec holds only what is Runa's own. The block before the first
section holds `keep` (error codes that must never be masked), `not_names` (words that are a name only next to another
name word: the company, after "Thanks"), `vocabulary` (brands the client sells, some named after people, never taken
for a name; the generic layer's own brand list is added to it) and `regions`, the countries whose phone plans, address
forms and national ids the generic layer looks for.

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
  "vocabulary": ["Amazon", "Amazon.co.uk", "Apple", "App Store", "Google Play", "Steam", "Spotify", "Netflix", "Uber", "Uber Eats", "Deliveroo", "Just Eat", "IKEA", "H&M", "Zara", "Zalando", "M&S", "John Lewis", "Ted Baker", "Starbucks", "Costa", "Sephora", "Boots", "Argos", "Currys", "Tesco", "Primark", "River Island", "Nike", "Adidas", "Decathlon", "Fnac", "Darty", "Carrefour", "El Corte Inglés", "MediaMarkt", "Saturn", "Douglas", "Rituals", "Bol.com", "Allegro", "Empik", "Rossmann", "Lidl", "Aldi", "Netto", "Matas", "Magasin", "Elgiganten", "Airbnb", "Booking.com", "Hotels.com", "Xbox", "PlayStation", "Nintendo", "Roblox", "Love2shop", "One4all", "TK Maxx", "Waterstones", "Hollister", "Vero Moda", "Superdry", "JD Sports", "Foot Locker", "Selfridges", "Harrods", "Wagamama", "Pizza Express", "Burger King", "Caffè Nero", "Odeon", "Vue", "Cineworld", "Pathé", "Lush", "Pets at Home", "Halfords", "B&Q", "Dunelm", "Clarks", "Jo Malone", "Lloyds Bank"]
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

## username_dotted

A handle after a username word: with a dot or underscore. The built-in username rule takes the value right after the word.

```json
{
  "kind": "id",
  "note": "A handle after a username word: with a dot or underscore. The built-in username rule takes the value right after the word.",
  "after": ["username", "user name", "user id", "login", "handle", "brugernavn", "benutzername", "nom d'utilisateur", "identifiant", "usuario", "gebruikersnaam", "nazwa użytkownika"],
  "within_words": 5,
  "ignore_case": true,
  "value": "{x:1-20}[._]{x:1-20}",
  "examples": ["my username on the site is sunny_jane3", "login on the site: jan.kowalski"],
  "not": ["username reset, see the FAQ"]
}
```

## username_digits

A handle after a username word: letters then digits.

```json
{
  "kind": "id",
  "note": "A handle after a username word: letters then digits.",
  "after": ["username", "user name", "user id", "login", "handle", "brugernavn", "benutzername", "nom d'utilisateur", "identifiant", "usuario", "gebruikersnaam", "nazwa użytkownika"],
  "within_words": 5,
  "ignore_case": true,
  "value": "{a:2-20}{9:1-4}",
  "examples": ["benutzername auf der Seite ist janed84", "the handle I use is pixelfox7"],
  "not": ["login at 10:30", "username for order 4"]
}
```
