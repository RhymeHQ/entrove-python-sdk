# How the redaction metrics are produced

This document goes with [client-side-pii-redaction-findings.md](client-side-pii-redaction-findings.md). It covers what
the numbers there measure, how they are computed, how much they move, and where they can mislead. The code is in
`evals/redaction/`: `generate.py`, `templates.py`, `values.py`, `score.py` and `variance.py`.

## 1. The data: synthetic tickets with exact gold spans

There is no labelled real data. Real tickets can't leave the client, and none were used. Every ticket is generated:

1. **A template family per split.** Each family has short template pieces with `{slot}` holes, written per language
   (en, da, de, fr, es, nl, pl, weighted 40/12/10/10/10/9/9). A ticket strings together 2 to 4 pieces from its family,
   chosen by a seeded RNG.
2. **Slots are filled from `values.py`.** Each ticket has a cast, so the same person, email or card reads the same
   throughout it. Values are valid where validity matters: cards pass Luhn, IBANs pass mod-97, and national ids carry
   real check digits.
3. **Gold spans are exact by construction.** Each PII slot records `(start, end, kind, detail)` as it is written, so
   there is no annotation noise.
4. **Negatives must survive.** These are hard-negative slots: error codes, ticket ids, amounts, non-birth dates,
   timestamps, versions, SKUs, brands and help-centre terms. Every capitalised word in a template's own text is also a
   `capitalised_word` negative, since it sits where names do.
5. **Known fields** simulate what the agent holds as structured data:
   - the requester's email always;
   - the requester's name: full (75%), first only (15%) or absent (10%);
   - a cardholder name in 30% of tickets;
   - the order id in 70% of the tickets that mention one.

   They are drawn from a separate RNG, so tickets are byte-identical with and without `--known`.
6. **Unseen names.** 20% of people get names from pools checked to be absent from the SDK's name lists. Dev and test
   use disjoint halves of those pools.

The same `(split, n, seed)` always gives the same tickets.

### Templates are the real sample size

1000 tickets are 1000 re-fills of a few dozen template pieces, not 1000 independent texts. The number of distinct
templates holding each kind is the honest count of *contexts* tested:

| Split | Distinct templates | With a name | With a PIN | With a gift code | With a username | With an order id | With a card |
|---|---|---|---|---|---|---|---|
| dev | 132 | 72 | 8 | 8 | 1 | 9 | 10 |
| test | 77 | 60 | 9 | 7 | **1** | 15 | 7 |
| fresh | 68 | 32 | 36 | 40 | 22 | 0 | 0 |

So test's username recall (n=40 spans) comes from one sentence, and its PIN recall from nine. A per-kind number on
test or dev says how the redactor does in *those* contexts. Section 5 covers what that means for uncertainty.

## 2. Running the redactor

Each ticket goes through `redact_text(text, spec=..., known=...)` independently. The output is the input with PII
replaced by `[kind]` placeholders, and nothing else changed.

**Alignment.** To score, the output is aligned back to the input character by character (`score.align`): the
literal stretches between placeholders are found in the input in order, and what lies between them is what each
placeholder replaced. A ticket that can't be aligned is reported and left out. There were 0 such tickets in every run
reported here.

## 3. Metric definitions

Whitespace is never counted, so "Anna Larsen" masked as `[name] [name]` counts as fully masked.

| Metric | Definition | Notes |
|---|---|---|
| **Span recall** | Gold spans whose every non-space character is masked, ÷ gold spans | Masked by any placeholder kind: a PIN masked as `[id]` counts. Micro-averaged over all spans of all tickets. |
| Char recall | Masked non-space gold characters ÷ all non-space gold characters | Partial credit; long values weigh more. |
| Leak rate | 1 − span recall | A span with even one character left visible is a leak. |
| Missed rate | Gold spans with no character masked, ÷ gold spans | The worst kind of leak. |
| Kind accuracy | Of spans with any character masked, those whose majority placeholder is an accepted kind for the gold kind | `ACCEPTED` in `generate.py`; for example, a username may be `[name]` or `[id]`. It doesn't affect recall. |
| **Precision** | Masked non-space characters inside gold spans ÷ all masked non-space characters | **Character-level**, not span-level. A mask that runs past a value into the next word costs precision for that overrun. |
| **Negatives kept** | Negative spans with no character masked, ÷ negative spans | Leaves out `capitalised_word`, which outnumbers every other negative and is reported on its own row. |
| **Ticket leak rate** | Tickets with at least one leaked span, ÷ tickets | Added for this write-up. It is the metric closest to the rule "no PII reaches a model". |

**The headline is a micro-average,** so each split's kind mix drives it:
- names are about 45% of spans on test;
- gift codes, PINs and usernames are about 70% on fresh.

Headline numbers are not comparable *across* splits. Compare per-kind rows.

**Span recall understates the risk to a ticket.** Test has about 11 spans per ticket. A span recall of 0.98 leaves
roughly one ticket in six with a leak (ticket leak rate 0.16). If the rule is "never", ticket leak rate, or leaks per
1000 tickets by kind, should be the headline.

## 4. Splits, and what each may be used for

| Split | Written | Used for | Contamination |
|---|---|---|---|
| dev | First family: tidy support email (greetings, bodies, sign-offs, forwards, intake forms, notes) | Tuning; leaks read freely | Tuned on. Not a measure. |
| test | Second family, different style: chat, quoted replies, `key=value` and JSON dumps, terse messages, shorthand notes. Its own seed namespace, so values differ too. | Reported only | Its leaks for `username`, `pin` and `gift_code` were read while the spec was written. Its numbers for those three kinds, and the spec's lift on them, are optimistic. |
| fresh | Third family, written after that, by a worker that didn't see the detector's source: SMS, bare replies, lists, form, CSV, YAML and query-string dumps; spaced, split, bracketed and lowercase values | Reported once per change; for `username`, `pin` and `gift_code` (plus names) | No fresh leak text has been read. Only aggregate per-detail numbers are used. It has no order ids, cards, shop references or serials. |

One process caveat applies to all of them: the generator, the detector and the example spec were all written by
Claude-based coding agents in the same project. Section 6 explains why that matters.

## 5. How much the numbers move

`python -m evals.redaction.variance` measures two kinds of variation, at n=1000 with known values:
- **Seed:** the range over seeds 0 to 4. A seed draws different values, compositions and template choices from the
  same family.
- **Ticket bootstrap:** a 95% interval from 1000 resamples of *whole tickets* at seed 0. Tickets, not spans, are
  resampled, because the spans of one ticket share its template and values.

| Split | Spec | Metric | Seed 0 | Seeds 0–4 range | 95% ticket-bootstrap CI (seed 0) |
|---|---|---|---|---|---|
| test | no spec | span recall | 0.934 | 0.931 – 0.934 | 0.929 – 0.939 |
| test | no spec | precision | 0.998 | 0.997 – 0.998 | 0.997 – 0.999 |
| test | no spec | negatives kept | 0.998 | 0.997 – 0.998 | 0.997 – 0.999 |
| test | no spec | tickets leaking | 0.513 | 0.513 – 0.535 | 0.481 – 0.542 |
| test | no spec | recall: name | 0.976 | 0.976 – 0.983 | 0.971 – 0.981 |
| test | no spec | recall: pin | 0.852 | 0.845 – 0.860 | 0.824 – 0.881 |
| test | no spec | recall: gift_code | 0.965 | 0.913 – 0.974 | 0.934 – 0.990 |
| test | no spec | recall: username | 0.800 | 0.800 – 0.955 | 0.667 – 0.919 |
| test | no spec | recall: order_id | 0.732 | 0.684 – 0.732 | 0.694 – 0.770 |
| test | spec | span recall | 0.983 | 0.983 – 0.986 | 0.980 – 0.985 |
| test | spec | precision | 0.999 | 0.998 – 0.999 | 0.998 – 0.999 |
| test | spec | negatives kept | 1.000 | 0.999 – 1.000 | 0.999 – 1.000 |
| test | spec | tickets leaking | 0.164 | 0.146 – 0.164 | 0.141 – 0.189 |
| test | spec | recall: name | 0.976 | 0.976 – 0.983 | 0.971 – 0.981 |
| test | spec | recall: pin | 0.976 | 0.974 – 0.990 | 0.964 – 0.988 |
| test | spec | recall: gift_code | 1.000 | 0.976 – 1.000 | 1.000 – 1.000 |
| test | spec | recall: username | 0.875 | 0.875 – 0.977 | 0.763 – 0.972 |
| test | spec | recall: order_id | 1.000 | 1.000 – 1.000 | 1.000 – 1.000 |
| fresh | no spec | span recall | 0.749 | 0.733 – 0.749 | 0.738 – 0.758 |
| fresh | no spec | precision | 0.974 | 0.973 – 0.978 | 0.971 – 0.977 |
| fresh | no spec | negatives kept | 0.951 | 0.951 – 0.962 | 0.945 – 0.957 |
| fresh | no spec | tickets leaking | 0.873 | 0.873 – 0.882 | 0.851 – 0.893 |
| fresh | no spec | recall: name | 0.923 | 0.913 – 0.934 | 0.909 – 0.936 |
| fresh | no spec | recall: pin | 0.455 | 0.422 – 0.455 | 0.432 – 0.478 |
| fresh | no spec | recall: gift_code | 0.740 | 0.717 – 0.740 | 0.721 – 0.758 |
| fresh | no spec | recall: username | 0.902 | 0.866 – 0.902 | 0.882 – 0.924 |
| fresh | spec | span recall | 0.752 | 0.737 – 0.752 | 0.743 – 0.762 |
| fresh | spec | precision | 0.981 | 0.979 – 0.983 | 0.978 – 0.984 |
| fresh | spec | negatives kept | 0.967 | 0.965 – 0.974 | 0.962 – 0.973 |
| fresh | spec | tickets leaking | 0.865 | 0.865 – 0.878 | 0.843 – 0.886 |
| fresh | spec | recall: name | 0.923 | 0.913 – 0.934 | 0.909 – 0.936 |
| fresh | spec | recall: pin | 0.462 | 0.428 – 0.462 | 0.438 – 0.485 |
| fresh | spec | recall: gift_code | 0.743 | 0.718 – 0.743 | 0.723 – 0.760 |
| fresh | spec | recall: username | 0.913 | 0.882 – 0.913 | 0.894 – 0.932 |

**How to read these intervals:**
- Overall metrics are stable to about ±0.01. Per-kind numbers with few spans or few templates are not. Test's username
  recall ranges 0.80 to 0.96 across seeds, from a single template.
- **Seed 0, the seed reported throughout, is at the favourable end of the range for recall.** That holds on fresh,
  and on test without a spec. It is not at that end for every metric. A mean over seeds would be fairer, and the next
  round should report one.
- **Both intervals measure variation *within* a template family.** They say nothing about wording no template has.
  That variation is between families, and it is much larger: PIN recall without a spec is 0.85 on test and 0.46 on
  fresh. The width of a bootstrap interval is not the uncertainty about real tickets.

## 6. Threats to validity

1. **Synthetic text.**
   - The kind mix, the formats and how hard each context is were all chosen by whoever wrote the templates.
   - Real tickets have typos, mixed languages, long threads, signatures with job titles, and PII in places no template
     puts it.
   - The scores are evidence about mechanisms, not an estimate of recall on Runa's traffic.
2. **Correlated authors.** The generator, the detector and the spec come from the same model family working in the
   same project, so they may share blind spots. The eval can be easy exactly where the detector's author thought to
   look. Fresh was written without seeing the detector's source, which reduces this but doesn't remove it.
3. **The spec was fitted to the generator.** The example spec was written looking at dev, and at test's leaks for
   three kinds. Its lift on test, 0.934 to 0.983, is what a spec fitted to *these* formats buys. That is closer to an
   upper bound than to an estimate for a client writing a spec from their own documentation.
4. **Unlabelled PII.** Gold covers only what slots insert. Template text is written to hold no PII, and any
   capitalised word in it is scored as a negative. A template word that is a real name would count against precision,
   not recall.
5. **Known-field rates are assumed.** 75/15/10 for the requester name and 30% for a cardholder are guesses. Names in
   known fields reach 0.96 to 1.00 recall, so the real rates move the name headline.
6. **All-or-nothing per span.** A span with one visible character counts as a full leak. That is right for a "never"
   rule, but it means a span recall of 0.75 doesn't mean a quarter of the characters were exposed. Char recall shows
   the difference: 0.82 on fresh.

## 7. Questions for review

- **Headline metric:** ticket leak rate, leaks per 1000 tickets by kind, or recall by kind with a floor per kind? What
  acceptance threshold fits a "never reaches a model" rule?
- **Measuring on real text without moving it:** could a small hand-labelled sample of real tickets be scored inside
  the client's environment, with only aggregates leaving? That is the one way to estimate real-traffic recall.
- **Generalisation:** should we add leave-one-template-out runs within each family, or keep adding families? How many
  templates per kind would make a per-kind number worth reporting?
- **Spec evaluation:** should the spec be scored on values drawn from its own declared shapes, in every document
  style, separately from the generic layer's recall on formats it doesn't declare?
- **Variance reporting:** mean over seeds with a cluster bootstrap by template, rather than by ticket?

## Reproduce

```
uv run python -m evals.redaction --split test --n 1000 --seed 0 --known [--spec examples/redaction/agentic_cs.json] [--details] [--json]
uv run python -m evals.redaction.variance --split test --split fresh --spec examples/redaction/agentic_cs.json \
  --kind name --kind pin --kind gift_code --kind username --kind order_id
```

Don't use `--show-leaks` on `fresh`: once its leak text has been read, fresh is no longer blind.
