# Redaction spec: agentic CS agent (synthetic)

The same spec as `agentic_cs.json`, in Markdown. Every example is synthetic. Each `## <shape name>` section below holds
one json block with that shape. The block before the first section holds `keep` (error codes that must never be
masked), `name_cues` (greetings, sign-offs, introductions and headers that a name follows, in English, Danish,
German, French, Dutch, Spanish and Polish), `not_names` (words that are a name only next to another name word: the
company, after "Thanks"), `vocabulary` (brands the client sells, some named after people, never taken for a name) and
`regions`, the countries whose phone plans, address forms and national ids the structured detectors look for.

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
  "name_cues": ["hi", "hello", "hey", "dear", "good morning", "good afternoon", "regards", "kind regards", "best regards", "warm regards", "thanks", "thank you", "many thanks", "cheers", "sincerely", "yours sincerely", "my name is", "this is", "name is", "from:", "cardholder name:", "cardholder:", "name:", "full name:", "customer name:", "recipient:", "hej", "kære", "venlig hilsen", "med venlig hilsen", "mvh", "hilsen", "vh", "jeg hedder", "mit navn er", "fra:", "navn:", "kortholder:", "hallo", "liebe", "lieber", "sehr geehrte", "sehr geehrter", "mit freundlichen grüßen", "freundliche grüße", "viele grüße", "beste grüße", "liebe grüße", "ich heiße", "mein name ist", "von:", "karteninhaber:", "bonjour", "bonsoir", "cher", "chère", "salut", "cordialement", "bien à vous", "je m'appelle", "titulaire:", "nom:", "good evening", "best", "best wishes", "lg", "vg", "mfg", "guten tag", "hoi", "goedemorgen", "goedemiddag", "beste", "geachte", "groet", "groetjes", "met vriendelijke groet", "vriendelijke groeten", "hartelijke groet", "mvg", "ik heet", "mijn naam is", "naam:", "van:", "hola", "buenos días", "buenas tardes", "estimado", "estimada", "saludos", "un saludo", "atentamente", "gracias", "me llamo", "mi nombre es", "nombre:", "de:", "cześć", "witam", "dzień dobry", "szanowny panie", "szanowna pani", "pozdrawiam", "z poważaniem", "dzięki", "nazywam się", "mam na imię", "imię i nazwisko:", "od:", "bonne journée", "merci", "bises", "til:", "aan:", "cc:", "hilsner", "venlige hilsner", "tak", "requester:", "account holder:", "titular:", "rekeninghouder:"],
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

## card_pin

```json
{
  "kind": "code",
  "after": ["pin", "pin code", "pinkode", "pin-kode", "kode", "code pin", "cvv", "cvc", "security code", "sicherheitscode"],
  "within_words": 6,
  "value": "{9:3-8}",
  "examples": ["The PIN is 482", "pinkode: 9031", "CVV 123", "My PIN for the return is 4821"],
  "not": ["error code 500"]
}
```

## dk_cpr

With a validator, this shape runs before the built-in rules, so a dashed CPR is [id], not [phone]; it also refuses a CPR in an id.

```json
{
  "kind": "id",
  "mask": "{9:6}[ -]{9:4}",
  "validate": "dk_cpr",
  "refuse_in_ids": true,
  "note": "With a validator, this shape runs before the built-in rules, so a dashed CPR is [id], not [phone]; it also refuses a CPR in an id.",
  "examples": ["010190-1234", "311299-0007", "010190 1234"]
}
```

## dk_cpr_after_keyword

```json
{
  "kind": "id",
  "after": ["cpr", "cpr-nr", "cpr nr", "cpr-nummer", "cprnummer", "personnummer"],
  "within_words": 3,
  "value": "{9:6}[ -]?{9:4}",
  "validate": "dk_cpr",
  "examples": ["CPR-nr: 0101901234", "mit cpr nummer er 1505851111"],
  "not": ["cpr 3201901234"]
}
```

## se_personnummer

```json
{
  "kind": "id",
  "mask": "{9:6}[-+]{9:4}",
  "validate": "se_personnummer",
  "refuse_in_ids": true,
  "examples": ["900101-0009"]
}
```

## se_personnummer_long

```json
{
  "kind": "id",
  "mask": "{9:8}-?{9:4}",
  "validate": "se_personnummer",
  "refuse_in_ids": true,
  "examples": ["198112180008", "19811218-0008"],
  "not": ["198112180009"]
}
```

## pl_pesel

```json
{
  "kind": "id",
  "mask": "{9:11}",
  "validate": "pl_pesel",
  "examples": ["90010110002"],
  "not": ["90010110003"]
}
```

## nl_bsn

```json
{
  "kind": "id",
  "after": ["bsn", "burgerservicenummer", "sofinummer", "sofi-nummer"],
  "within_words": 3,
  "value": "{9:3-4}[ .-]?{9:2-3}[ .-]?{9:3}",
  "validate": "nl_bsn",
  "examples": ["mijn BSN is 111000002", "BSN: 1110.00.002", "BSN 111 000 002"],
  "not": ["BSN 111000003"]
}
```

## de_steuer_id

Unkeyed: one 11-digit number in several hundred passes the check, so a ticket number is rarely taken.

```json
{
  "kind": "id",
  "mask": "{9:2}[ ]?{9:3}[ ]?{9:3}[ ]?{9:3}",
  "validate": "de_steuer_id",
  "note": "Unkeyed: one 11-digit number in several hundred passes the check, so a ticket number is rarely taken.",
  "examples": ["38 273 301 463", "73194965202"],
  "not": ["38 273 301 464"]
}
```

## bank_account

```json
{
  "kind": "id",
  "after": ["account number", "account no", "acct", "kontonummer", "kontonr", "konto", "reg.nr", "reg. nr", "numéro de compte", "rekeningnummer"],
  "within_words": 6,
  "value": "{9:4-12}",
  "examples": ["account number 12345678", "Reg.nr 1234 kontonr 0001234567", "account number for the refund is 12345678"]
}
```

## sort_code

```json
{
  "kind": "id",
  "after": ["sort code", "sort-code", "reg.nr", "reg. nr", "reg nr", "regnr", "registreringsnummer", "bankleitzahl", "blz", "clearingnummer"],
  "within_words": 3,
  "value": "{9:2}[ -]?{9:2}[ -]?{9:2}",
  "examples": ["sort code 12-34-56", "Sort code: 123456", "Reg.nr 12 34 56"]
}
```
