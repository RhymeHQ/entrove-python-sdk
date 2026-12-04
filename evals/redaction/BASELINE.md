# Redaction eval: baseline

## Fresh split for usernames, PINs and gift codes (2026-12-04)

`test` is spent for these three kinds (its leaks were read while building the spec), so `--split fresh` holds them out
again: new templates in styles no other family uses and new ways of writing the values (see the README). Scored on
the code at `f7d5c7d`, `--split fresh --n 1000 --seed 0 --known`, without and with `examples/redaction/agentic_cs.json`.
`dev` and `test` tickets are byte-identical to before.

| split | kind | n | no spec + known | spec + known |
|---|---|---|---|---|
| test | username | 40 | 0.000 | 0.000 |
| test | pin | 593 | 0.754 | 0.879 |
| test | gift_code | 169 | 0.888 | 0.923 |
| **fresh** | username | 1020 | 0.438 | 0.438 |
| **fresh** | pin | 1729 | 0.455 | 0.455 |
| **fresh** | gift_code | 2207 | 0.609 | 0.609 |

Span recall. On fresh the spec adds nothing for these kinds; it lifts `error_code` survival 0.837 → 0.930 and brand
0.880 → 1.000, and precision 0.969 → 0.978 (fresh's overall figures mix in names and aren't the point).

By detail on fresh (span recall; the same with and without the spec):

| detail | n | recall | | detail | n | recall |
|---|---|---|---|---|---|---|
| pin (plain) | 730 | 0.649 | | gift_code (plain) | 1291 | 0.778 |
| pin/cvv | 382 | 0.309 | | gift_code/lowercase | 393 | 0.768 |
| pin/otp | 275 | 0.506 | | gift_code/spaced | 303 | 0.119 |
| pin/spaced | 184 | 0.304 | | gift_code/split | 220 | 0.005 |
| pin/bracketed | 158 | 0.000 | | | | |
| username (plain) | 428 | 0.000 | | username/at | 144 | 1.000 |
| username/camel | 139 | 0.669 | | username/dashed | 161 | 0.702 |
| username/year | 148 | 0.655 | | | | |

`pin/bracketed` is a PIN or CVV in square brackets ("PIN [4821]"). The SDK skips digits that touch a bracket on
purpose (`src/entrove/redaction/_ids.py:124` and `:288`), so all of these leak.

Negatives on fresh that something masks (survival, no spec → spec): `sku` 0.758 → 0.758, `error_code` 0.837 → 0.930,
`brand` 0.880 → 1.000, `ticket_id` 0.998 → 0.996; amounts, dates, timestamps, versions and capitalised words survive.

## Example spec tidied over the generic layer (2026-12-04)

The example spec (`examples/redaction/agentic_cs.json`) drops what the generic layer does as well: its name cues and
its `card_pin` shape, so the generic PIN window runs with its amount filter. It keeps
Runa's order ids, shop refs, payout links, gift serials and PANs, error codes in `keep`, "runa" in `not_names` and its
brand vocabulary (all of it: keys such as `intent` are checked against the client's spec without the generic layer, so
a brand only in `brands.txt` would refuse "Calvin Klein refund"). Its copies of the other generic shapes stay on
purpose, because the generic ones are narrower: as client shapes, the keyword windows (`bank_account`, `sort_code`,
`nl_bsn`, `dk_cpr_after_keyword`) don't skip a value next to a currency ("account no 87654321 £20 refund"), the
checked ids (`dk_cpr`, `se_personnummer`, `pl_pesel`, `de_steuer_id`) don't skip one after an order or reference word
("Reference: 90010110002"), and `se_personnummer_long`'s `refuse_in_ids` also refuses an id of digits alone. New client windows,
tuned on dev only: `pin_keywords` (pin-code, code secret, Geheimzahl, numer pin, NIP, pinkoden, verification code),
`gift_code` (gift code, voucher code, Gutscheincode, gavekortkode, code cadeau, código, cadeaucode, kod podarunkowy,
kod; a value of capitals and digits, 8–30 long), and `username_dotted` / `username_digits` (username words but "login"
and "handle", a noun and a verb that the built-in username rule already covers; a value with a dot or underscore, or
letters then digits). `--n 1000 --seed 0 --known`; "old spec" is the example spec at `cb5ab04`. The Markdown form
scores the same.

| split | mode | span recall | char recall | precision | neg. survival |
|---|---|---|---|---|---|
| dev | no spec + known | 0.953 | 0.944 | 0.996 | 0.993 |
| dev | old spec + known | 0.996 | 0.997 | 1.000 | 0.999 |
| dev | **spec + known** | 0.996 | 0.997 | 1.000 | 0.999 |
| test | no spec + known | 0.925 | 0.922 | 0.998 | 0.998 |
| test | old spec + known | 0.965 | 0.983 | 0.998 | 0.995 |
| test | **spec + known** | 0.973 | 0.986 | 0.998 | 1.000 |

What the spec adds over the generic layer on test (no spec + known → spec + known): `order_id` 0.73 → 1.00 and
`shop_ref` 0.00 → 0.77 (Runa's formats), `card` 0.88 → 1.00 and `card_serial` 0.86 → 1.00 (closed-loop gift PANs
and bare serials), `pin` 0.75 → 0.88 and `gift_code` 0.89 → 0.92 (the new windows), and brand survival 0.98 → 1.00
(its vocabulary). On dev it adds the same formats, brand survival 0.94 → 1.00 and capitalised-word survival 0.987 →
1.000 (mostly "Runa", via `not_names`). Against the old spec, test `pin` 0.735 → 0.879, `gift_code` 0.888 → 0.923
and `amount` survival 0.885 → 1.000 (the generic PIN window's amount filter is no longer replaced by name), with
precision unchanged; dev is unchanged but for `pin` 0.994 → 1.000. Every other kind and negative is the same with the old
and the new spec.

Still missed: `username` on test (0.00: "i log in as …" has no username word, and the new windows weren't tuned to
it), gift codes in lowercase letters only (indistinguishable from a word), and one dev code whose last group is taken
for an `[address]` postcode, leaving the rest. A known false positive of `gift_code`: a capitalised word of eight or
more letters, or a date, within four words of a code word ("gift code is URGENTLY needed", "kod 2026-12-04"); and
`pin_keywords` takes an amount ("code secret pour la carte de 250 €"), since a client window has no amount filter.
A PIN with a currency code next to it ("my pin is 4821 EUR") is left by the generic PIN window's amount filter, which
the old spec's copy didn't have; keeping that filter is what lifts `amount` survival.

Per kind (span recall) and negatives (survival):

**dev**

| | n | no spec + known | old spec + known | spec + known |
|---|---|---|---|---|
| address | 332 | 1.000 | 1.000 | 1.000 |
| bank_account | 147 | 1.000 | 1.000 | 1.000 |
| card | 496 | 0.897 | 1.000 | 1.000 |
| card_serial | 217 | 1.000 | 1.000 | 1.000 |
| dob | 407 | 1.000 | 1.000 | 1.000 |
| email | 992 | 1.000 | 1.000 | 1.000 |
| gift_code | 316 | 0.987 | 0.987 | 0.987 |
| iban | 357 | 1.000 | 1.000 | 1.000 |
| name | 3292 | 0.990 | 0.990 | 0.990 |
| national_id | 252 | 1.000 | 1.000 | 1.000 |
| order_id | 383 | 0.700 | 1.000 | 1.000 |
| payout_link | 301 | 1.000 | 1.000 | 1.000 |
| phone | 671 | 1.000 | 1.000 | 1.000 |
| pin | 349 | 1.000 | 0.994 | 1.000 |
| shop_ref | 216 | 0.000 | 1.000 | 1.000 |
| sort_code | 120 | 1.000 | 1.000 | 1.000 |
| username | 69 | 1.000 | 1.000 | 1.000 |
| OVERALL | 8917 | 0.953 | 0.996 | 0.996 |
| negative: amount | 479 | 1.000 | 1.000 | 1.000 |
| negative: brand | 310 | 0.942 | 0.997 | 0.997 |
| negative: capitalised_word | 7402 | 0.987 | 1.000 | 1.000 |
| negative: date | 461 | 1.000 | 1.000 | 1.000 |
| negative: error_code | 554 | 1.000 | 1.000 | 1.000 |
| negative: kb_term | 208 | 1.000 | 1.000 | 1.000 |
| negative: sku | 107 | 1.000 | 1.000 | 1.000 |
| negative: ticket_id | 168 | 1.000 | 1.000 | 1.000 |
| negative: timestamp | 152 | 0.993 | 0.993 | 0.993 |
| negative: version | 81 | 1.000 | 1.000 | 1.000 |

**test**

| | n | no spec + known | old spec + known | spec + known |
|---|---|---|---|---|
| address | 337 | 0.991 | 0.991 | 0.991 |
| bank_account | 100 | 1.000 | 1.000 | 1.000 |
| card | 461 | 0.883 | 1.000 | 1.000 |
| card_serial | 173 | 0.856 | 1.000 | 1.000 |
| dob | 448 | 0.998 | 0.998 | 0.998 |
| email | 1069 | 1.000 | 1.000 | 1.000 |
| gift_code | 169 | 0.888 | 0.888 | 0.923 |
| iban | 402 | 1.000 | 1.000 | 1.000 |
| name | 4906 | 0.977 | 0.977 | 0.977 |
| national_id | 354 | 1.000 | 1.000 | 1.000 |
| order_id | 777 | 0.732 | 1.000 | 1.000 |
| payout_link | 260 | 1.000 | 1.000 | 1.000 |
| phone | 502 | 1.000 | 1.000 | 1.000 |
| pin | 593 | 0.754 | 0.735 | 0.879 |
| shop_ref | 208 | 0.000 | 0.774 | 0.774 |
| sort_code | 81 | 1.000 | 1.000 | 1.000 |
| username | 40 | 0.000 | 0.000 | 0.000 |
| OVERALL | 10880 | 0.925 | 0.965 | 0.973 |
| negative: amount | 235 | 1.000 | 0.885 | 1.000 |
| negative: brand | 477 | 0.979 | 1.000 | 1.000 |
| negative: capitalised_word | 2774 | 0.990 | 0.990 | 0.990 |
| negative: date | 616 | 1.000 | 1.000 | 1.000 |
| negative: error_code | 729 | 1.000 | 1.000 | 1.000 |
| negative: kb_term | 394 | 1.000 | 1.000 | 1.000 |
| negative: sku | 95 | 1.000 | 1.000 | 1.000 |
| negative: ticket_id | 458 | 1.000 | 0.998 | 0.998 |
| negative: timestamp | 2255 | 1.000 | 1.000 | 1.000 |
| negative: version | 68 | 1.000 | 1.000 | 1.000 |

## Generic layer on by default (2026-12-04)

`redact_text` now runs the generic layer with no spec (`_defaults`: name cues and the name passes, every region's
phone and address detectors, checksummed national ids, PIN, serial, bank account and sort-code windows). The headline
is **no spec, with known fields**: what every client gets. **With the example spec** shows what a client's spec adds
on top (Runa's order ids and shop refs, closed-loop gift PANs, its brands and its own name in `not_names`, its error
codes in `keep`). `--n 1000 --seed 0`, branch `research/pii-generic` rebased on `b21339d` (the examples' overlap merge); "before"
is `317bc43`. Tuned on dev only.

| split | mode | span recall before → after | char recall after | precision after | neg. survival before → after |
|---|---|---|---|---|---|
| dev | **no spec, `--known`** | 0.696 → **0.953** | 0.944 | 0.996 | 0.970 → **0.993** |
| dev | `--spec --known` | 0.989 → 0.996 | 0.997 | 1.000 | 0.999 → 0.999 |
| dev | no spec | 0.406 → 0.922 | 0.891 | 0.996 | 0.970 → 0.993 |
| test | **no spec, `--known`** | 0.683 → **0.925** | 0.922 | 0.998 | 0.975 → **0.998** |
| test | `--spec --known` | 0.960 → 0.965 | 0.983 | 0.998 | 0.995 → 0.995 |
| test | no spec | 0.305 → 0.868 | 0.819 | 0.997 | 0.975 → 0.998 |

What the spec still adds on test (no spec + known → spec + known): `order_id` 0.73 → 1.00 and `shop_ref` 0.00 →
0.77 (Runa's own formats), `card` 0.88 → 1.00 and `card_serial` 0.86 → 1.00 (closed-loop gift PANs and bare serials,
no Luhn), brands 0.98 → 1.00 survival (dev 0.94 → 1.00; its vocabulary), and "Runa" as a capitalised word (`not_names`). Everything
else is the same with or without it.

What the generic layer gained beyond the spec's old generic shapes, all rules safe for any client:

- PIN keywords `pincode`, `pin number`, `pinnummer`, `cvv2`, `cvc2`, `kod pin`, `código pin`; a PIN, account or
  sort-code window skips a value next to a currency (test `amount` survival is 1.000 without the spec, 0.885 with the
  spec's own `card_pin`, which has no such filter).
- A card serial window: 16–30 digits after "serial" / "serienummer" / "Seriennummer" / "numéro de série" / ...
- Code words `kode`/`koden`/`kod`/`kodu` in the code window, a quoted value after a code word (`koden «KBQGHLCDD»`),
  and "kod pocztowy" isn't a code.
- A default vocabulary, `data/names/brands.txt`: about 60 well-known brands written like a name ("Tim Hortons",
  "Calvin Klein", "Marks & Spencer") that are rarely a customer's own name; "John Lewis", "Ted Baker" and "Paul Smith"
  are left to a client's vocabulary, since an unmasked person costs more than a masked brand. Several of the eval's
  brands are on it, so brand survival (dev 0.942, test 0.979) partly reflects that overlap. A rule that took any name
  next to a gift-card word for a brand was tried and dropped: it unmasked people ("the Jane Doe gift card"). A brand
  key ("Brand: John Lewis") also keeps its value.
- A checksummed national id right after an order or ticket word is that order's number ("order 90010110002").
- An upper-snake status (`PAYOUT_ALREADY_REDEEMED`) isn't a bank word unless the number follows it, so "reissued
  under 80898209" survives; `account_number=` and `PAYOUT_ACCOUNT` still are.
- A keyword window tries its longest keyword first ("serial number", "pin number").

Not chased, by the person's call (client keywords and formats belong in the spec): `username` on test stays 0.00 (its
one test line is "i log in as {username}", a lowercase handle with no username key); `pin` on test 0.75; `gift_code`
0.89. Known false positives of the generic layer: brands named after people that aren't on the list (test brand
survival 0.979, dev 0.942), a client's own name after a greeting ("Dear Runa team", 1.3% of dev capitalised words), words
after a greeting or sign-off cue ("Thanks Zendesk", "cc: Finance"), and invalid SSNs after "SSN" read as
phones in IT, ES, LU or PL formats. With the example spec, its `card_pin` shape replaces the generic one by name
and lacks the amount filter (test `amount` 0.885); dropping the spec's copies of generic shapes would fix that.

Per kind (span recall), name form and source, and negatives (survival):

**dev**

| | n | no spec + known: before → after | spec + known: before → after |
|---|---|---|---|
| address | 332 | 0.169 → 1.000 | 1.000 → 1.000 |
| bank_account | 147 | 0.599 → 1.000 | 1.000 → 1.000 |
| card | 496 | 0.702 → 0.897 | 1.000 → 1.000 |
| card_serial | 217 | 0.000 → 1.000 | 1.000 → 1.000 |
| dob | 407 | 0.796 → 1.000 | 1.000 → 1.000 |
| email | 992 | 1.000 → 1.000 | 1.000 → 1.000 |
| gift_code | 316 | 0.883 → 0.987 | 0.883 → 0.987 |
| iban | 357 | 1.000 → 1.000 | 1.000 → 1.000 |
| name | 3292 | 0.703 → 0.990 | 0.990 → 0.990 |
| national_id | 252 | 0.532 → 1.000 | 1.000 → 1.000 |
| order_id | 383 | 0.700 → 0.700 | 1.000 → 1.000 |
| payout_link | 301 | 0.791 → 1.000 | 1.000 → 1.000 |
| phone | 671 | 0.727 → 1.000 | 1.000 → 1.000 |
| pin | 349 | 0.673 → 1.000 | 0.923 → 0.994 |
| shop_ref | 216 | 0.000 → 0.000 | 1.000 → 1.000 |
| sort_code | 120 | 0.683 → 1.000 | 1.000 → 1.000 |
| username | 69 | 0.000 → 1.000 | 1.000 → 1.000 |
| OVERALL | 8917 | 0.696 → 0.953 | 0.989 → 0.996 |
| name form: greeting | 215 | 0.000 → 1.000 | 1.000 → 1.000 |
| name form: header | 399 | 0.794 → 1.000 | 1.000 → 1.000 |
| name form: lowercase | 202 | 0.777 → 1.000 | 1.000 → 1.000 |
| name form: mid_sentence | 1322 | 0.663 → 0.977 | 0.977 → 0.977 |
| name form: possessive | 276 | 0.920 → 0.996 | 0.996 → 0.996 |
| name form: sign_off | 878 | 0.809 → 0.999 | 0.999 → 0.999 |
| name source: agent names | 461 | 0.004 → 1.000 | 1.000 → 1.000 |
| name source: in known fields | 2145 | 0.987 → 1.000 | 1.000 → 1.000 |
| name source: not in known fields | 1147 | 0.173 → 0.972 | 0.972 → 0.972 |
| name source: seen names | 2220 | 0.821 → 0.998 | 0.998 → 0.998 |
| name source: unseen names | 611 | 0.802 → 0.954 | 0.954 → 0.954 |
| negative: amount | 479 | 0.990 → 1.000 | 1.000 → 1.000 |
| negative: brand | 310 | 0.997 → 0.942 | 0.997 → 0.997 |
| negative: capitalised_word | 7402 | 1.000 → 0.987 | 1.000 → 1.000 |
| negative: date | 461 | 0.850 → 1.000 | 1.000 → 1.000 |
| negative: error_code | 554 | 1.000 → 1.000 | 1.000 → 1.000 |
| negative: kb_term | 208 | 1.000 → 1.000 | 1.000 → 1.000 |
| negative: sku | 107 | 1.000 → 1.000 | 1.000 → 1.000 |
| negative: ticket_id | 168 | 1.000 → 1.000 | 1.000 → 1.000 |
| negative: timestamp | 152 | 0.993 → 0.993 | 0.993 → 0.993 |
| negative: version | 81 | 1.000 → 1.000 | 1.000 → 1.000 |
| precision | | 0.993 → 0.996 | 1.000 → 1.000 |
| negative survival | | 0.970 → 0.993 | 0.999 → 0.999 |

**test**

| | n | no spec + known: before → after | spec + known: before → after |
|---|---|---|---|
| address | 337 | 0.258 → 0.991 | 0.991 → 0.991 |
| bank_account | 100 | 0.030 → 1.000 | 1.000 → 1.000 |
| card | 461 | 0.603 → 0.883 | 1.000 → 1.000 |
| card_serial | 173 | 0.006 → 0.856 | 1.000 → 1.000 |
| dob | 448 | 0.685 → 0.998 | 0.998 → 0.998 |
| email | 1069 | 1.000 → 1.000 | 1.000 → 1.000 |
| gift_code | 169 | 0.864 → 0.888 | 0.864 → 0.888 |
| iban | 402 | 1.000 → 1.000 | 1.000 → 1.000 |
| name | 4906 | 0.722 → 0.977 | 0.977 → 0.977 |
| national_id | 354 | 0.548 → 1.000 | 1.000 → 1.000 |
| order_id | 777 | 0.732 → 0.732 | 1.000 → 1.000 |
| payout_link | 260 | 0.827 → 1.000 | 1.000 → 1.000 |
| phone | 502 | 0.715 → 1.000 | 1.000 → 1.000 |
| pin | 593 | 0.440 → 0.754 | 0.656 → 0.735 |
| shop_ref | 208 | 0.000 → 0.000 | 0.774 → 0.774 |
| sort_code | 81 | 0.000 → 1.000 | 1.000 → 1.000 |
| username | 40 | 0.000 → 0.000 | 0.000 → 0.000 |
| OVERALL | 10880 | 0.683 → 0.925 | 0.960 → 0.965 |
| name form: chat | 973 | 0.405 → 0.999 | 0.999 → 0.999 |
| name form: header | 1930 | 0.854 → 0.992 | 0.992 → 0.992 |
| name form: lowercase | 874 | 0.778 → 0.911 | 0.911 → 0.911 |
| name form: mid_sentence | 1026 | 0.713 → 0.982 | 0.982 → 0.982 |
| name form: possessive | 103 | 0.883 → 0.990 | 0.990 → 0.990 |
| name source: agent names | 651 | 0.002 → 0.994 | 0.994 → 0.994 |
| name source: in known fields | 3364 | 0.980 → 0.993 | 0.993 → 0.993 |
| name source: not in known fields | 1542 | 0.162 → 0.940 | 0.940 → 0.940 |
| name source: seen names | 3450 | 0.827 → 0.975 | 0.975 → 0.975 |
| name source: unseen names | 805 | 0.858 → 0.968 | 0.968 → 0.968 |
| negative: amount | 235 | 0.975 → 1.000 | 0.885 → 0.885 |
| negative: brand | 477 | 1.000 → 0.979 | 1.000 → 1.000 |
| negative: capitalised_word | 2774 | 0.993 → 0.990 | 0.990 → 0.990 |
| negative: date | 616 | 1.000 → 1.000 | 1.000 → 1.000 |
| negative: error_code | 729 | 1.000 → 1.000 | 1.000 → 1.000 |
| negative: kb_term | 394 | 1.000 → 1.000 | 1.000 → 1.000 |
| negative: sku | 95 | 1.000 → 1.000 | 1.000 → 1.000 |
| negative: ticket_id | 458 | 0.998 → 1.000 | 0.998 → 0.998 |
| negative: timestamp | 2255 | 0.944 → 1.000 | 1.000 → 1.000 |
| negative: version | 68 | 1.000 → 1.000 | 1.000 → 1.000 |
| precision | | 0.995 → 0.998 | 0.998 → 0.998 |
| negative survival | | 0.975 → 0.998 | 0.995 → 0.995 |

## Data v2: unseen names and fresh test wording (2026-12-04)

The generator changed so the eval measures generalisation, not memorisation:

- **Unseen names.** `values.UNSEEN_FIRST` / `UNSEEN_LAST` hold rare real given names and surnames from regions the
  SDK's lists are thin on (Horn of Africa, Madagascar, Mongolia, Central Asia, Caucasus, Basque Country, Iceland,
  Sápmi, Polynesia, Andes, Mesoamerica, Philippines, Indonesia, Sri Lanka, Myanmar, Baltics) and plausible invented
  ones. `generate()` calls `values.check_unseen()` first, which fails if any word of them, case- and accent-folded, is
  in any `src/entrove/redaction/data/names/*.txt` or in the eval's own seen pools. In both splits each ticket's
  requester and other person are, independently, given an unseen name 20% of the time, drawn from a side RNG
  (`unseen:<ticket id>`), so nothing else in the ticket changes. Dev draws from the even places of the pools and test
  from the odd ones (each half spans every region), so a rule fitted to dev's unseen names isn't fitted to test's.
  Name rows `seen names` / `unseen names` / `agent names` (in `by_name_source`) split name recall by it; agents are
  never unseen and never known fields, so they have their own row. "Seen" means from the eval's own pools, which
  are mostly but not all in the SDK's first-name list; the SDK ships no surname list, so seen surnames are unlisted
  too, and the two groups also differ in shape (unseen names are single words, long, none word-like).
- **Fresh test wording.** The five test lines a detection worker saw were replaced with new keys and order:
  `sort … acct …` → `a/c no. {account}, branch {sort_code}`; `reg … kto …` → `kontonr {account}, regnr {sort_code}`;
  `dob={dob}` in the `requester_name=` dump → a `crm>` line with `born {dob}`; `username …, pw reset` → `i log in as
  {username}`; `Ticket {n_ticket} | via web widget` → `… case no. {n_ticket}`. Dev is untouched.
- **What stays the same.** Same seed, same dev tickets byte for byte, except the 26% (seed 0, n 1000) that carry an
  unseen name, where only the name and what derives from it (email, username) differ. Test tickets are a new draw
  from the same template mix: the new lines fill their holes in a different order, which shifts the RNG stream, so
  test tickets differ from the first changed line on (10880 gold spans vs 11006). They are stable for a seed again
  from here. On dev, 18 of the 740 unchanged tickets still differ in `known`, most likely an unseen other person who
  appears only as the cardholder field, not in the text (not traced).
- **Not reworded.** Test still has `dob {dob}` in two English lines and `<key>={dob}` dumps in the six other
  languages, so most test `dob` spans are in wording of the kind the worker saw; and the new Danish `regnr` is close
  to dev's `reg.nr.`. The reworded CRM line's name (`| holder {full}`) is classed `mid_sentence`, where
  `requester_name={full}` was `header`, which shifts the test name-form rows a little.

All four modes, `--n 1000 --seed 0`, engine at `73b7fd6` (engine, names and vault merged; struct not yet),
`--spec examples/redaction/agentic_cs.json`. "v1" is the old data on the same engine, for comparison; the scorer has
no vault mode.

| split | mode | span recall v1 → v2 | char recall v2 | precision v2 | neg. survival v2 | name v1 → v2 | seen | unseen | agent |
|---|---|---|---|---|---|---|---|---|---|
| dev | no spec | 0.406 → 0.406 | 0.520 | 0.990 | 0.970 | 0.000 → 0.000 | 0.000 | 0.000 | 0.000 |
| dev | `--known` | 0.696 → 0.696 | 0.740 | 0.993 | 0.970 | 0.703 → 0.703 | 0.821 | 0.802 | 0.004 |
| dev | `--spec` | 0.882 → 0.879 | 0.889 | 0.994 | 0.970 | 0.995 → 0.986 | 0.995 | 0.946 | 1.000 |
| dev | `--spec --known` | 0.883 → 0.880 | 0.890 | 0.994 | 0.970 | 0.998 → 0.990 | 0.998 | 0.954 | 1.000 |
| test | no spec | 0.299 → 0.305 | 0.442 | 0.994 | 0.975 | 0.000 → 0.000 | 0.000 | 0.000 | 0.000 |
| test | `--known` | 0.677 → 0.683 | 0.751 | 0.995 | 0.975 | 0.723 → 0.722 | 0.827 | 0.858 | 0.002 |
| test | `--spec` | 0.872 → 0.868 | 0.893 | 0.995 | 0.971 | 0.971 → 0.964 | 0.973 | 0.913 | 0.977 |
| test | `--spec --known` | 0.874 → 0.873 | 0.897 | 0.995 | 0.971 | 0.975 → 0.974 | 0.975 | 0.968 | 0.977 |

Name spans: dev 2220 seen / 611 unseen / 461 agent, test 3450 / 805 / 651.

Test kinds behind the reworded lines, span recall v1 → v2 (all four modes alike unless noted):

| kind | n v2 | no spec, `--known` | `--spec`, `--spec --known` |
|---|---|---|---|
| bank_account | 100 | 0.03 → 0.03 | 0.70 → 0.41 |
| sort_code | 81 | 0.00 → 0.00 | 0.14 → 0.14 |
| dob | 448 | 0.67 → 0.69 | 0.67 → 0.69 |
| username | 40 | 0.00 → 0.00 | 0.00 → 0.00 |
| ticket_id (negative survival) | | 0.996 → 0.998 | 0.994 → 0.996 |

What the numbers say:

- **Name detection does worse on names it wasn't written around.** With the spec, unseen names are masked at 0.946
  (dev) and 0.913 (test) against 0.995 and 0.973 for seen ones: a 5–6 point gap the v1 data couldn't show. Part of
  it may be shape rather than list membership (see "seen" above); non-ASCII letters aren't the cause (the reviewer
  measured non-ASCII unseen names only 2–3 points below ASCII ones, before the pools were split by split). Known fields close most of the gap on test
  (0.968), since a name in a field is matched as given.
- **Known fields alone treat seen and unseen names alike** (0.82 / 0.80 dev, 0.83 / 0.86 test): matching a given
  value doesn't depend on a list. Agents' names are never fields and stay at 0.00 without the spec.
- **The bank line was being remembered.** With the spec, test `bank_account` drops from 0.70 to 0.41 once `acct` and
  `kto` are reworded (`a/c no.`, `kontonr`); `sort_code` stays at 0.14 and `username` at 0.00. `dob` is unchanged in
  substance (the `born` line is caught about as well as `dob=`).
- Overall figures move by under 0.01: the changes are a small share of all spans. Read the seen/unseen rows and the
  kinds above, not the headline, for generalisation.

## v1 data (before the change above)


`entrove.redaction.redact_text(text)` with no spec, at commit `c2df2df` (main's redactor), 2026-12-04:

```
uv run python -m evals.redaction --n 1000 --seed 0
```

### Headline

| split | gold spans | span recall | char recall | precision | negative survival¹ |
|---|---|---|---|---|---|
| dev | 8917 | 0.406 | 0.525 | 0.990 | 0.970 |
| test | 11006 | 0.299 | 0.436 | 0.994 | 0.975 |

¹ Not counting `capitalised_word`, which outnumbers all other negatives and survives at 1.000; it has its own row.

The redactor is precise but misses most PII. Names (about a third of all spans, 0.0 recall) and the Runa-specific ids
(`E-`/`O-` order ids, `shop:` refs, usernames: 0.0) account for most of the gap. Test is lower than dev mainly because
its templates hold more names and order ids, and put PINs, DOBs and account numbers after short keys, in quoted lines
or in chat replies rather than after a keyword in a sentence.

### Where it fails, by kind and detail (span recall)

| | dev | test | notes |
|---|---|---|---|
| name (all forms) | 0.00 | 0.00 | nothing detects names |
| order_id, shop_ref, username | 0.00 | 0.00 | no rule for them |
| card_serial (20–26 digits) | 0.00 | 0.01 | not Luhn, too long for a card; partly masked as phone or card |
| bank_account / sort_code | 0.60 / 0.68 | 0.03 / 0.00 | caught only after "account number", "sort code" in a sentence |
| address | 0.17 | 0.24 | DA, NL, PL street forms ~0; flats, floors and towns left outside the mask |
| card | 0.70 | 0.65 | closed-loop gift PANs (not Luhn, 16–19 digits) leak |
| pin | 0.67 | 0.47 | missed after `cvv`, `pinkode`/`pincode`, in a chat reply to the question, and 3-digit PINs |
| national_id: NINO, NIF/NIE, NIR | 1.00, 1.00, 0.87 | 1.00, 1.00, 0.88 | |
| national_id: CPR, personnummer | 0.71, 0.35 | 0.64, 0.23 | what is caught is masked as `[phone]` or `[card]`, never `[id]` |
| national_id: BSN, PESEL, Steuer-ID | 0.00, 0.13, 0.00 | 0.00, 0.13, 0.00 | no validator; PESEL only when it looks like a phone |
| dob | 0.80 | 0.67 | DA, NL, PL keywords (fødselsdato, geboortedatum, data urodzenia) and short keys (`nacimiento=`) missed |
| phone | 0.73 | 0.69 | EN 0.91/0.87; DA 8-digit, PL, ES and FR national forms weakest |
| payout_link | 0.79 | 0.78 | links without `https://` or `www.` leak |
| email, iban | 1.00 | 1.00 | |

Hard negatives the redactor breaks today: a date right after a code keyword ("carte cadeau … le 18-12-2025", 15% of
dev dates masked as `[code]`), and phone and IBAN matches that run across a line break into the next line's
timestamp, date or word (6% of test timestamps). Error codes, ticket ids, SKUs, brands, amounts, versions and
capitalised words survive at 0.98 or better.

### Full output

```
=== dev: 1000 tickets, 0.25 ms each ===
kind                            n        span_recall        char_recall          leak_rate        missed_rate      kind_accuracy
address                       332              0.169              0.402              0.831              0.373              1.000
bank_account                  147              0.599              0.533              0.401              0.306              0.804
card                          496              0.702              0.692              0.298              0.282              0.933
card_serial                   217              0.000              0.134              1.000              0.770              0.280
dob                           407              0.796              0.802              0.204              0.199              0.994
email                         992              1.000              1.000              0.000              0.000              1.000
gift_code                     316              0.883              0.916              0.117              0.114              0.993
iban                          357              1.000              1.000              0.000              0.000              1.000
name                         3292              0.000              0.000              1.000              1.000                -  
national_id                   252              0.532              0.562              0.468              0.436              0.683
order_id                      383              0.000              0.000              1.000              1.000                -  
payout_link                   301              0.791              0.825              0.209              0.209              1.000
phone                         671              0.727              0.766              0.273              0.273              1.000
pin                           349              0.673              0.728              0.327              0.327              1.000
shop_ref                      216              0.000              0.000              1.000              1.000                -  
sort_code                     120              0.683              0.683              0.317              0.317              1.000
username                       69              0.000              0.000              1.000              1.000                -  
OVERALL                      8917              0.406              0.525              0.594              0.568              0.967

lang                    n        span_recall        char_recall  negative_survival
da                   1215              0.312              0.454              0.996
de                    890              0.413              0.528              0.979
en                   3568              0.428              0.539              0.972
es                    933              0.474              0.577              0.962
fr                    872              0.454              0.574              0.909
nl                    768              0.357              0.484              0.979
pl                    671              0.352              0.488              0.985

negative                            n           survival
amount                            479              0.990
brand                             310              0.997
capitalised_word                 7402              1.000
date                              461              0.850
error_code                        554              1.000
kb_term                           208              1.000
sku                               107              1.000
ticket_id                         168              1.000
timestamp                         152              0.993
version                            81              1.000

precision (masked chars inside gold spans): 0.990   negative survival (not counting capitalised words): 0.970 of 2520

=== test: 1000 tickets, 0.25 ms each ===
kind                            n        span_recall        char_recall          leak_rate        missed_rate      kind_accuracy
address                       327              0.242              0.499              0.758              0.352              1.000
bank_account                  120              0.033              0.209              0.967              0.792              0.000
card                          459              0.654              0.638              0.346              0.331              0.987
card_serial                   172              0.012              0.158              0.988              0.744              0.409
dob                           472              0.665              0.670              0.335              0.335              1.000
email                        1074              1.000              1.000              0.000              0.000              1.000
gift_code                     175              0.737              0.814              0.263              0.251              0.985
iban                          377              1.000              1.000              0.000              0.000              1.000
name                         4970              0.000              0.000              1.000              1.000                -  
national_id                   376              0.484              0.492              0.516              0.497              0.476
order_id                      809              0.000              0.000              1.000              1.000                -  
payout_link                   287              0.784              0.814              0.216              0.216              1.000
phone                         473              0.691              0.747              0.309              0.281              0.971
pin                           589              0.465              0.503              0.535              0.535              1.000
shop_ref                      196              0.000              0.000              1.000              1.000                -  
sort_code                      84              0.000              0.000              1.000              1.000                -  
username                       46              0.000              0.000              1.000              1.000                -  
OVERALL                     11006              0.299              0.436              0.701              0.681              0.953

lang                    n        span_recall        char_recall  negative_survival
da                   1452              0.238              0.348              0.974
de                   1097              0.337              0.449              0.976
en                   4305              0.317              0.483              0.981
es                    978              0.335              0.457              0.959
fr                   1134              0.323              0.457              0.981
nl                    923              0.240              0.384              0.969
pl                   1117              0.261              0.366              0.966

negative                            n           survival
amount                            186              0.984
brand                             506              1.000
capitalised_word                 3202              1.000
date                              613              1.000
error_code                        762              1.000
kb_term                           357              1.000
sku                                75              1.000
ticket_id                         475              0.996
timestamp                        2299              0.944
version                            68              1.000

precision (masked chars inside gold spans): 0.994   negative survival (not counting capitalised words): 0.975 of 5341
```

### With the spec and known fields

Measured on a throwaway merge of this branch with `research/pii-spec` at `030e36a` (not merged here), with
`--spec examples/redaction/agentic_cs.json` from that branch, `--n 1000 --seed 0`. The no-spec rows match the tables
above: known fields don't change the tickets.

| split | mode | span recall | char recall | precision | negative survival | name | order_id |
|---|---|---|---|---|---|---|---|
| dev | no spec | 0.406 | 0.525 | 0.990 | 0.970 | 0.000 | 0.000 |
| dev | `--known` | 0.669 | 0.729 | 0.991 | 0.970 | 0.631 | 0.700 |
| dev | `--spec` | 0.636 | 0.746 | 0.984 | 0.969 | 0.329 | 1.000 |
| dev | `--spec --known` | 0.789 | 0.844 | 0.985 | 0.969 | 0.742 | 1.000 |
| test | no spec | 0.299 | 0.436 | 0.994 | 0.975 | 0.000 | 0.000 |
| test | `--known` | 0.648 | 0.732 | 0.996 | 0.975 | 0.659 | 0.705 |
| test | `--spec` | 0.446 | 0.642 | 0.996 | 0.972 | 0.027 | 1.000 |
| test | `--spec --known` | 0.734 | 0.836 | 0.996 | 0.972 | 0.664 | 1.000 |

Name span recall by form, and by whether the name is in the ticket's known fields (labels as the CLI prints
them):

| dev | n | no spec | `--known` | `--spec` | `--spec --known` |
|---|---|---|---|---|---|
| `greeting` | 215 | 0.000 | 0.000 | 0.684 | 0.684 |
| `header` | 399 | 0.000 | 0.677 | 0.657 | 0.852 |
| `lowercase` | 202 | 0.000 | 0.743 | 0.000 | 0.743 |
| `mid_sentence` | 1322 | 0.000 | 0.593 | 0.115 | 0.604 |
| `possessive` | 276 | 0.000 | 0.920 | 0.018 | 0.924 |
| `sign_off` | 878 | 0.000 | 0.705 | 0.588 | 0.854 |
| `in known fields` | 2149 | 0.000 | 0.967 | 0.299 | 0.967 |
| `not in known fields` | 1143 | 0.000 | 0.000 | 0.384 | 0.319 |

| test | n | no spec | `--known` | `--spec` | `--spec --known` |
|---|---|---|---|---|---|
| `chat` | 956 | 0.000 | 0.349 | 0.000 | 0.349 |
| `header` | 2042 | 0.000 | 0.815 | 0.040 | 0.826 |
| `lowercase` | 888 | 0.000 | 0.748 | 0.000 | 0.748 |
| `mid_sentence` | 974 | 0.000 | 0.527 | 0.053 | 0.532 |
| `possessive` | 110 | 0.000 | 0.891 | 0.000 | 0.891 |
| `in known fields` | 3474 | 0.000 | 0.942 | 0.030 | 0.942 |
| `not in known fields` | 1496 | 0.000 | 0.000 | 0.018 | 0.018 |

What the numbers say:

- **Known fields do most of the work on names, as far as the fields go.** Names whose every word is in a field are
  masked at 0.97 (dev) and 0.94 (test). The requester name field is the full name in 75% of tickets, the first name
  only in 15% and empty in 10%, so a third of names (recipients, other people, agents, and surnames the field
  lacks) are not in the fields; without the spec those stay at 0.00. Known order ids lift `order_id` to 0.70; the
  spec's shape takes it to 1.00.
- **The spec's name cues fit dev, not test.** On dev they catch greetings (0.68), headers (0.66) and sign-offs (0.59).
  On test, whose names sit in chat speakers, `key=value` dumps, quote attributions and lowercase lines, they reach
  0.03. Test is the honest number for unseen ticket styles.
- **Known values weaken the spec's name cues** (an engine interaction, to fix in `research/pii-spec`). When only a
  first name is known (a first-name-only requester field, or in 2 of 75 a cardholder who shares it), the known pass masks it first and the cue no longer takes the surname: "Kind regards,\n[name]
  Thompson", "From: [name] Mensah <[email]>", "mein Name ist [name] Becker". On dev, names not in the fields drop from
  0.384 (`--spec`) to 0.319 (`--spec --known`): 75 names masked in full by the spec alone leak their surname.
- **What known fields still miss** (names in the fields): initials ("S. Walsh"), short or common names written in
  lowercase ("rich", "mei"), which the matcher skips on purpose, and particles in a capitalised surname ("VAN DEN
  BERG"). Greetings ("Hi Sam") and most chat speakers name the agent, who isn't a field.
- Precision and negative survival barely move: known values cost nothing in over-masking here.
