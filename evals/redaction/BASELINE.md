# Redaction eval: baseline

`entrove.redaction.redact_text(text)` with no spec, at commit `c2df2df` (main's redactor), 2026-12-04:

```
uv run python -m evals.redaction --n 1000 --seed 0
```

## Headline

| split | gold spans | span recall | char recall | precision | negative survival¹ |
|---|---|---|---|---|---|
| dev | 8917 | 0.406 | 0.525 | 0.990 | 0.970 |
| test | 11006 | 0.299 | 0.436 | 0.994 | 0.975 |

¹ Not counting `capitalised_word`, which outnumbers all other negatives and survives at 1.000; it has its own row.

The redactor is precise but misses most PII. Names (about a third of all spans, 0.0 recall) and the Runa-specific ids
(`E-`/`O-` order ids, `shop:` refs, usernames: 0.0) account for most of the gap. Test is lower than dev mainly because
its templates hold more names and order ids, and put PINs, DOBs and account numbers after short keys, in quoted lines
or in chat replies rather than after a keyword in a sentence.

## Where it fails, by kind and detail (span recall)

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

## Full output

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

## With the spec and known fields

Measured on a throwaway merge of this branch with `research/pii-spec` at `030e36a` (not merged here), with
`--spec examples/redaction/agentic_cs.json` from that branch, `--n 1000 --seed 0`. The no-spec rows match the tables
above: known fields don't change the tickets.

| split | mode | span recall | char recall | precision | negative survival | name | order_id |
|---|---|---|---|---|---|---|---|
| dev | no spec | 0.406 | 0.525 | 0.990 | 0.970 | 0.000 | 0.000 |
| dev | `--known` | 0.721 | 0.760 | 0.992 | 0.970 | 0.766 | 0.734 |
| dev | `--spec` | 0.636 | 0.746 | 0.984 | 0.969 | 0.329 | 1.000 |
| dev | `--spec --known` | 0.830 | 0.866 | 0.985 | 0.969 | 0.854 | 1.000 |
| test | no spec | 0.299 | 0.436 | 0.994 | 0.975 | 0.000 | 0.000 |
| test | `--known` | 0.713 | 0.769 | 0.996 | 0.975 | 0.803 | 0.703 |
| test | `--spec` | 0.446 | 0.642 | 0.996 | 0.972 | 0.027 | 1.000 |
| test | `--spec --known` | 0.797 | 0.873 | 0.996 | 0.972 | 0.803 | 1.000 |

Name span recall by form, and by whether the name is in the ticket's known fields:

| dev | n | no spec | `--known` | `--spec` | `--spec --known` |
|---|---|---|---|---|---|
| greeting | 215 | 0.000 | 0.005 | 0.684 | 0.684 |
| header | 399 | 0.000 | 0.842 | 0.657 | 0.998 |
| lowercase | 202 | 0.000 | 0.812 | 0.000 | 0.812 |
| mid-sentence | 1388 | 0.000 | 0.765 | 0.157 | 0.765 |
| possessive | 276 | 0.000 | 1.000 | 0.018 | 1.000 |
| sign-off | 812 | 0.000 | 0.842 | 0.554 | 0.940 |
| in known fields | 2610 | 0.000 | 0.967 | 0.304 | 0.967 |
| not in known fields | 682 | 0.000 | 0.000 | 0.422 | 0.421 |

| test | n | no spec | `--known` | `--spec` | `--spec --known` |
|---|---|---|---|---|---|
| chat | 608 | 0.000 | 0.363 | 0.000 | 0.363 |
| header | 1559 | 0.000 | 0.907 | 0.052 | 0.907 |
| lowercase | 888 | 0.000 | 0.883 | 0.000 | 0.883 |
| mid-sentence | 1753 | 0.000 | 0.805 | 0.000 | 0.805 |
| possessive | 110 | 0.000 | 1.000 | 0.000 | 1.000 |
| sign-off | 52 | 0.000 | 1.000 | 1.000 | 1.000 |
| in known fields | 4242 | 0.000 | 0.941 | 0.031 | 0.941 |
| not in known fields | 728 | 0.000 | 0.000 | 0.000 | 0.000 |

What the numbers say:

- **Known fields do most of the work on names.** Names that are in the fields are masked at 0.97 (dev) and 0.94
  (test); names that aren't (recipients, other people, agents) stay at 0.00 without the spec. Known order ids lift
  `order_id` to about 0.7; the spec's shape takes it to 1.00.
- **The spec's name cues fit dev, not test.** On dev they catch greetings (0.68), headers (0.66) and sign-offs
  (0.55), and they are the only thing that catches names not in the fields (0.42). On test, whose names sit in chat
  speakers, `key=value` dumps and lowercase lines, they reach 0.03. Test is the honest number for unseen ticket
  styles.
- **What known fields still miss** (test, names in the fields): initials ("S. Walsh"), short or common names written
  in lowercase ("rich", "mei"), which the matcher skips on purpose, and particles in a capitalised surname ("VAN DEN
  BERG"). Most greetings ("Hi Sam") and chat speakers (387 of 608 on test) name the agent, who isn't a field.
- Precision and negative survival barely move: known values cost nothing in over-masking here.
