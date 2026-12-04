# Redaction eval: baseline

`entrove.redaction.redact_text(text)` with no spec, at commit `c2df2df` (main's redactor), 2026-12-04:

```
uv run python -m evals.redaction --n 1000 --seed 0
```

## Headline

| split | gold spans | span recall | char recall | precision | negative survival |
|---|---|---|---|---|---|
| dev | 9005 | 0.399 | 0.519 | 0.988 | 0.991 |
| test | 10953 | 0.299 | 0.425 | 0.994 | 0.986 |

The redactor is precise but misses most PII. Names (about a third of all spans, 0.0 recall) and the Runa-specific ids
(`E-`/`O-` order ids, `shop:` refs, usernames: 0.0) account for most of the gap. Test is lower than dev mainly because
its templates hold more names and order ids, and put PINs, DOBs and account numbers after short keys, in quoted lines
or in chat replies rather than after a keyword in a sentence.

## Where it fails, by kind and detail (span recall)

| | dev | test | notes |
|---|---|---|---|
| name (all forms) | 0.00 | 0.00 | nothing detects names |
| order_id, shop_ref, username | 0.00 | 0.00 | no rule for them |
| card_serial (20–26 digits) | 0.00 | 0.00 | not Luhn, too long for a card; partly masked as phone or card |
| bank_account / sort_code | 0.60 / 0.71 | 0.03 / 0.00 | caught only after "account number", "sort code" in a sentence |
| address | 0.17 | 0.19 | DA, NL, PL street forms ~0; flats, floors and towns left outside the mask |
| card | 0.65 | 0.67 | closed-loop gift PANs (not Luhn, 16–19 digits) leak |
| pin | 0.67 | 0.46 | missed after `cvv`, `pinkode`/`pincode`, in a chat reply to the question, and 3-digit PINs |
| national_id: NINO, NIF/NIE, NIR | 1.00, 1.00, 0.96 | 1.00, 1.00, 0.89 | |
| national_id: CPR, personnummer | 0.68, 0.33 | 0.72, 0.29 | what is caught is masked as `[phone]` or `[card]`, never `[id]` |
| national_id: BSN, PESEL, Steuer-ID | 0.00, 0.16, 0.00 | 0.00, 0.13, 0.00 | no validator; PESEL only when it looks like a phone |
| dob | 0.78 | 0.63 | DA, NL, PL keywords (fødselsdato, geboortedatum, data urodzenia) and short keys (`nacimiento=`) missed |
| phone | 0.69 | 0.66 | EN 0.92/0.85; DA 8-digit, PL, ES and FR national forms weakest |
| payout_link | 0.80 | 0.81 | links without `https://` or `www.` leak |
| email, iban | 1.00 | 1.00 | |

Hard negatives the redactor breaks today: a date right after a code keyword ("carte cadeau … le 18-12-2025", 17% of
dev dates masked as `[code]`), and phone and IBAN matches that run across a line break into the next line's
timestamp, date or word (5% of test timestamps). Error codes, ticket ids, SKUs, brands, amounts, versions and
capitalised words survive at 0.98 or better.

## Full output

```
=== dev: 1000 tickets, 0.25 ms each ===
kind                            n        span_recall        char_recall          leak_rate        missed_rate      kind_accuracy
address                       350              0.169              0.412              0.831              0.334              1.000
bank_account                  139              0.604              0.542              0.396              0.273              0.772
card                          481              0.651              0.639              0.349              0.331              0.879
card_serial                   198              0.000              0.089              1.000              0.843              0.194
dob                           417              0.779              0.778              0.221              0.218              0.997
email                        1010              1.000              1.000              0.000              0.000              1.000
gift_code                     358              0.905              0.929              0.095              0.095              1.000
iban                          346              1.000              1.000              0.000              0.000              1.000
name                         3346              0.000              0.000              1.000              1.000                -  
national_id                   250              0.524              0.526              0.476              0.468              0.707
order_id                      420              0.000              0.000              1.000              1.000                -  
payout_link                   342              0.804              0.835              0.196              0.196              1.000
phone                         643              0.686              0.725              0.314              0.314              1.000
pin                           314              0.669              0.717              0.331              0.331              1.000
shop_ref                      205              0.000              0.000              1.000              1.000                -  
sort_code                     110              0.709              0.701              0.291              0.291              1.000
username                       76              0.000              0.000              1.000              1.000                -  
OVERALL                      9005              0.399              0.519              0.601              0.575              0.967

lang                    n        span_recall        char_recall  negative_survival
da                   1132              0.299              0.415              0.996
de                    947              0.411              0.551              0.999
en                   3761              0.430              0.538              0.989
es                    856              0.465              0.575              0.989
fr                    810              0.441              0.578              0.978
nl                    865              0.327              0.461              0.993
pl                    634              0.338              0.471              0.997

negative                            n           survival
amount                            492              0.994
brand                             339              0.994
capitalised_word                 7585              1.000
date                              503              0.831
error_code                        587              1.000
kb_term                           227              1.000
sku                               135              1.000
ticket_id                         154              1.000
timestamp                         157              1.000
version                            63              1.000

precision (masked chars inside gold spans): 0.988   negative survival: 0.991 of 10242

=== test: 1000 tickets, 0.26 ms each ===
kind                            n        span_recall        char_recall          leak_rate        missed_rate      kind_accuracy
address                       336              0.194              0.414              0.806              0.402              1.000
bank_account                   95              0.032              0.126              0.968              0.874              0.000
card                          462              0.667              0.660              0.333              0.307              0.981
card_serial                   201              0.000              0.131              1.000              0.786              0.419
dob                           457              0.632              0.637              0.368              0.368              1.000
email                        1111              1.000              1.000              0.000              0.000              1.000
gift_code                     170              0.747              0.801              0.253              0.247              0.977
iban                          371              1.000              1.000              0.000              0.000              1.000
name                         4941              0.000              0.000              1.000              1.000                -  
national_id                   346              0.526              0.535              0.474              0.460              0.503
order_id                      772              0.000              0.000              1.000              1.000                -  
payout_link                   252              0.806              0.834              0.194              0.194              1.000
phone                         522              0.659              0.711              0.341              0.322              0.975
pin                           596              0.460              0.498              0.540              0.540              1.000
shop_ref                      203              0.000              0.000              1.000              1.000                -  
sort_code                      71              0.000              0.000              1.000              1.000                -  
username                       47              0.000              0.000              1.000              1.000                -  
OVERALL                     10953              0.299              0.425              0.701              0.681              0.958

lang                    n        span_recall        char_recall  negative_survival
da                   1182              0.249              0.333              0.971
de                   1084              0.328              0.425              0.990
en                   4341              0.313              0.471              0.991
es                   1021              0.317              0.429              0.981
fr                   1220              0.328              0.454              0.988
nl                   1048              0.238              0.377              0.978
pl                   1057              0.278              0.348              0.983

negative                            n           survival
amount                            188              0.984
brand                             480              0.998
capitalised_word                 3069              1.000
date                              608              1.000
error_code                        750              0.999
kb_term                           390              1.000
sku                               105              1.000
ticket_id                         459              0.998
timestamp                        2188              0.949
version                            65              1.000

precision (masked chars inside gold spans): 0.994   negative survival: 0.986 of 8302
```
