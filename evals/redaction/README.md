# Redaction eval

Measures how much PII `entrove.redaction.redact_text` catches, and what it masks that it shouldn't, on synthetic
support tickets in the style of Runa's agentic CS agent (gift cards, payouts). Nothing here touches real data, a
model or the network.

```
uv run python -m evals.redaction                        # dev, test and fresh, 300 tickets each, seed 0
uv run python -m evals.redaction --split test --n 1000 --show-leaks 20
uv run python -m evals.redaction --spec path/to/pii_shapes.json --json
uv run python -m evals.redaction --spec path/to/pii_shapes.json --known   # plus each ticket's known fields
uv run python -m evals.redaction --details              # per format, language and id type
uv run python -m evals.redaction --dump tickets.jsonl   # the generated tickets and gold spans
uv run python -m evals.redaction.variance --spec path/to/pii_shapes.json --kind pin   # seed range and ticket bootstrap
```

Metric definitions, why the headline is a micro-average, the per-ticket leak rate (`ticket_leak_rate`, the share of
tickets with at least one value left visible), and how far each split can be trusted are in
[docs/research/client-side-pii-redaction-method.md](../../docs/research/client-side-pii-redaction-method.md).

`--spec` calls `redact_text(text, spec=PATH)` and `--known` adds `known={kind: [values]}`; each stops with a message
while `redact_text` has no such argument.
Baseline numbers for main's redactor are in [BASELINE.md](BASELINE.md); rerun it after a change to the redactor and
compare.

## The data

`generate.py` fills templates (`templates.py`) with values (`values.py`) from a seeded RNG, so a seed gives the same
tickets every time. Each ticket has gold spans `{start, end, kind, detail}` and negative spans that must survive.

- **Languages:** English (40%), Danish, German, French, Spanish, Dutch, Polish. Agents' internal notes and tool dumps
  are in English whatever the customer writes.
- **PII kinds:** `name` (first, last, full, lowercase, possessive, initial, `LAST, FIRST` headers; local, non-European
  and word-like names such as Grace or June), `email`, `phone` (national and international formats per country),
  `address` (street forms, flats and floors, postcodes and towns per country), `dob`, `national_id` (DK CPR, SE
  personnummer, NL BSN, PL PESEL, UK NINO, ES NIF/NIE, FR NIR, DE Steuer-ID, valid check digits and structure), `card`
  (Luhn-valid Visa/MC/Amex and non-Luhn gift PANs), `pin`, `gift_code`, `card_serial`, `iban` (mod-97 valid), `bank_account`,
  `sort_code`, `username`, `payout_link`, `order_id` (`E-`/`O-` + 26 base32), `shop_ref` (`slug:digits`).
- **Hard negatives:** Runa error codes (`RE…`, `EC…`, `CARD_DECLINED`), Zendesk ticket ids, amounts, dates that
  aren't birth dates, timestamps, versions, SKUs, brands, help-centre terms, and every capitalised word in a
  template's own text (`capitalised_word`).
- **Two template families.** `dev` is tidy support email: greeting, body, sign-off and signature, forwarded headers,
  intake forms, internal notes, side conversations with issuers. `test` is written differently: chat transcripts,
  quoted replies, `key=value` and JSON-ish dumps, terse lowercase messages, shorthand notes. Tune on dev; report both.
  The split also changes the seed, so dev and test values differ too.
- **A third family, `fresh`,** held out again for `username`, `pin` and `gift_code` after `test` had been read for
  them, written without looking at the detector. Styles neither other family uses, in all seven languages: SMS
  shorthand, bare answers to an agent's question, bulleted and numbered lists, values in quotes, «», backticks,
  parentheses or (digits only) square brackets, and English form, CSV, YAML, query-string and tool-call dumps. It also
  writes the values in ways the others don't, each its own `detail`: `pin/cvv`, `pin/otp`, `pin/spaced`, `pin/bracketed`,
  `gift_code/lowercase`, `gift_code/spaced`, `gift_code/split` (over two lines), and usernames shaped `at`
  (`@first_last`), `camel`, `dashed` and `year`. Names, a few phones and the usual negatives sit around them, but
  `fresh` is only meant to be read for those three kinds. Don't tune on it.

- **Known fields.** Each ticket also carries the structured fields the agentic CS agent holds, as `known` keyed by
  placeholder kind: the requester's email always; the requester's name as the full name (75%), the first name only
  (15%) or not at all (10%); a cardholder name in 30% of tickets (half the time someone else, the gift's recipient);
  and the order id in 70% of the tickets that mention one (from the intake form). Names
  in the thread, other people's signatures and the agent's name are not fields, so they stay unknown. Known fields
  come from their own RNG, so the tickets are identical with and without `--known`.
- **Unseen names.** 20% of each ticket's people (requester and other person, drawn separately, in both splits) are
  named from `values.UNSEEN_FIRST` / `UNSEEN_LAST`: rare real and invented names that `generate()` checks are absent
  from the SDK's `data/names/*.txt` (case- and accent-folded) before it builds anything. Dev and test use disjoint
  halves of those pools. Name recall is reported for `seen names`, `unseen names` and `agent names` separately; the
  seen/unseen gap is an upper bound on what fitting to known names buys, since the groups also differ in shape.
- **Name forms.** Each gold name has a `form`: `lowercase` or `possessive` when written so, otherwise where it sits:
  `greeting`, `sign_off`, `header` (a field, a label, an email header or a quote attribution), `chat` (a chat line's
  speaker) or `mid_sentence`.
  Names are also split by whether every word is in the ticket's known name fields.

## The metrics

The redacted text is aligned back to the input (the redactor keeps everything outside a `[kind]` placeholder as
given), so each input character is known to be masked or kept. Whitespace isn't counted.

| metric | meaning |
|---|---|
| span recall | gold spans masked completely |
| char recall | gold characters masked |
| leak rate | gold spans with any character left (1 − span recall) |
| missed rate | gold spans with no character masked |
| kind accuracy | of the spans touched, those whose main placeholder kind fits (`generate.ACCEPTED`) |
| precision | masked characters that lie inside a gold span |
| negative survival | negative spans with no character masked; the headline and per-language figures leave out `capitalised_word`, which has its own row |

`--show-leaks K` prints K leaked spans, taken in turn from each kind, with the gold and the redacted context.
