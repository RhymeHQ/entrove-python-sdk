# Client-side PII redaction: what we built and what we found

2026-12-04. Branch `research/client-side-pii-redaction`. Follows the plan in
[client-side-pii-redaction.md](client-side-pii-redaction.md).

**The rule.** No text that holds PII leaves the client toward Entrove, and no PII reaches any model, the agent's own
LLM included. It is enforced in two places:
- **Activities sent to Entrove carry placeholders** (`[name]`, `[id]`, `[code]` …).
- **Models see same-shape dummies.** A per-turn `Vault` swaps every detected value for a fake one of the same shape
  before any model request, and swaps them back, outside the model, for tool calls and the client's own writes.

Detection needs no model install and makes no network calls. Everything below runs in the client's process.

## 1. What is built

| Piece | Where | What it does |
|---|---|---|
| Generic layer, on by default | `src/entrove/redaction/_pii.py`, `_names.py`, `_structured.py`, `_ids.py`, `_phones.py`, `_address.py`, `data/` | Rules and word lists:<br>• names from cues (greetings, sign-offs, labels, chat speakers, attributions, titles, initials, a first-name list, email local parts), then propagated through the text;<br>• phones and addresses for every supported region;<br>• checksummed national ids (CPR, personnummer, PESEL, BSN, Steuer-ID);<br>• PINs, CVVs, serials, bank accounts and sort codes after their keywords;<br>• handles built from a known or found name;<br>• random-looking codes;<br>• a PIN given in reply to a question for one. |
| Client spec | `_spec.py`, `_mask.py`, `_infer.py` | A JSON or Markdown file kept with the client's tools. It holds:<br>• **shapes:** a bounded mask DSL (`{9:4}`, `{X:8-16}`, `[EO]`) with checksum validators, keyword windows (`after`, `within_words`) and reply shapes (`asked`, `not_after`);<br>• **`keep`, `vocabulary`, `name_cues`, `not_names` and `regions`.**<br>A shape given only examples gets an inferred mask, which is refused when it would hit ordinary text. The spec self-tests at load and fails closed. Raw regex is never accepted. |
| Overlap merge | `_pii._Claims` | Generic and spec detections are merged once. A value claimed by both is masked whole under one placeholder. |
| Known values | `_known.py` | Values the client already holds (requester name, cardholder, order id), matched with case and accents folded. |
| Vault | `_vault.py`, `engine/_vault.py` | Per-turn, in-memory, HMAC-derived same-shape dummies:<br>• Cards pass Luhn, IBANs pass mod-97, CPRs and PESELs pass their checks.<br>• Names are swapped for invented names; emails go to `example.*`.<br>• `run_turn(vault=)` and `stop_turn(vault=)`; `vault_model()` for the client's other model calls.<br>• A value the model writes that the vault never issued fails the tool call. It is never passed through. |
| Eval | `evals/redaction/` | Synthetic tickets in 7 languages with gold spans and hard negatives, in three splits. |

`redact_patterns` and `tests/redaction/fixtures/pii_cases.json` are unchanged, so agent-forge parity holds.

**Wired into Runa's agentic CS agent:** branch `research/agentic-cs-pii-vault` in `runa_agents`, local only.
- Its spec is `src/runa_agentic_cs/pii_shapes.json`.
- Each turn gets a vault: the main loop, all five tool models and the KB and error-code embeddings are vaulted.
- Vision is off under the vault.
- An end-to-end safety test proves no gold value reaches any model or the embedder, while Zendesk still gets the real values.
- **Merge blocker:** it points at this SDK branch by a local path, until the SDK is released.

## 2. Scores

n=1000 tickets per split, seed 0, with known values. How these are computed, how much they move with the seed and
the tickets drawn, and where they can mislead are in
[client-side-pii-redaction-method.md](client-side-pii-redaction-method.md). In short:
- **Span recall** is the share of PII spans whose every character is masked.
- **Precision** is character-level: the share of masked characters that are inside PII.
- **Negatives kept** is the share of hard negatives left untouched: error codes, ticket ids, SKUs, brands, amounts and
  dates.
- **Tickets leaking** is the share of tickets with at least one value left visible. It is the measure closest to the
  rule.

| Split | Spec | Span recall | Char recall | Precision | Negatives kept | Tickets leaking |
|---|---|---|---|---|---|---|
| dev (tuned on) | none | 0.953 | 0.944 | 0.996 | 0.993 | 0.342 |
| dev | Runa's | 0.996 | 0.997 | 1.000 | 1.000 | 0.034 |
| test (held out) | none | 0.934 | 0.926 | 0.998 | 0.998 | 0.513 |
| test | Runa's | **0.983** | 0.990 | 0.999 | 1.000 | **0.164** |
| fresh (blind) | none | 0.749 | 0.816 | 0.974 | 0.951 | 0.873 |
| fresh | Runa's | **0.752** | 0.820 | 0.981 | 0.967 | **0.865** |

**Span recall flatters a "never" rule.** Test has about 11 spans per ticket. At 0.983 span recall, one ticket in six
still leaks a value to the model.

**How far to trust each split:**
- **dev:** tuned on, so not a measure.
- **test:** held out for every kind except `username`, `pin` and `gift_code`, whose leaks were read while building
  the spec. Its numbers for those three kinds are optimistic.
- **fresh:** written blind, after that contamination, in new styles: SMS, form, CSV and YAML dumps, lists, and values
  spaced, split or bracketed. It is only meant to measure those three kinds, plus names. No fresh leak text has
  been read.

**Names** (span recall):

| Split | Seen names | Unseen names | Names not in known fields |
|---|---|---|---|
| test | 0.975 | 0.968 | 0.940 |
| fresh | 0.935 | 0.921 | 0.874 |

Unseen names are deliberately absent from the SDK's name list. So the first-name list isn't what carries name
recall: cues and propagation are.

## 3. Finding: the spec catches exactly what it declares, and nothing else

**On test, the spec adds 5 points.** All of it comes from Runa's own formats, which the spec declares exactly:

| Kind | No spec | Runa's spec |
|---|---|---|
| order_id | 0.73 | 1.00 |
| shop_ref | 0.00 | 0.77 |
| card | 0.88 | 1.00 |
| card_serial | 0.86 | 1.00 |
| pin | 0.85 | 0.98 |
| gift_code | 0.97 | 1.00 |
| username | 0.80 | 0.88 |

Every other kind is unchanged: names, emails, phones, IBANs, national ids and addresses are the generic layer's.

**On fresh, the spec adds 0.3 points,** for two reasons.

1. **Fresh holds none of the kinds the spec declares.** It has no order ids, shop references, cards or serials, so
   on fresh the score is the generic layer's.
2. **The misses are formats no spec shape declares.** This is the eval's per-detail breakdown, with no leak text read:

   | Fresh detail | n | No spec | Runa's spec | Why the spec misses it |
   |---|---|---|---|---|
   | gift_code (plain) | 1291 | 0.935 | 0.935 | The generic layer already takes it |
   | gift_code/spaced | 303 | 0.119 | 0.119 | The mask `{X:1}{[A-Z0-9-]:6-28}{X:1}` allows dashes, not spaces |
   | gift_code/split | 220 | 0.118 | 0.141 | The value is split over two lines; one mask can't span it |
   | pin (plain) | 730 | 0.649 | 0.649 | The label is a form or CSV header, not words just before the value |
   | pin/cvv | 382 | 0.309 | 0.309 | The spec has no CVV shape; it relies on the generic layer |
   | pin/otp | 275 | 0.505 | 0.545 | |
   | pin/spaced | 184 | 0.304 | 0.304 | The mask `{9:3-8}` has no spaces |
   | pin/bracketed | 158 | 0.000 | 0.000 | The SDK skips digits touching a bracket on purpose (`_ids.py`), and no shape overrides that |
   | username | 1020 | 0.902 | 0.913 | Generalises: handles built from a known name don't depend on wording |

The pin (plain) row is the most likely reason, not a confirmed one: it comes from the fresh styles, without reading any leaks.

**What this means.** The design is generic coverage everywhere, plus a spec for the client's specific formats, and
it behaves as designed. A real client declares the formats it actually issues: Runa's spaced gift codes would get a
shape and score like `order_id` did on test. But part of the gap is the spec language, not only its contents:
- **Grouping.** A mask can't say "these characters, possibly grouped by spaces or dashes" without one shape per
  grouping.
- **Labels away from the value.** A keyword window reads the words after a keyword. In a form, CSV or YAML dump the
  label is a field name or a column header, possibly lines away from the value.

**Where the generic layer overfits.** Its reply-to-question and keyword mechanisms were tuned on dev's wording. Of
the three fresh kinds, only usernames generalised (0.44 to 0.90). Gift codes partly did (0.61 to 0.74), and PINs
didn't (0.46, unchanged). Fresh's styles aren't in dev, so nothing tuned on dev could learn them.

**Precision on fresh** is below the other splits. SKUs survive 0.76 of the time and error codes 0.84 (0.93 with the
spec). The cause is the same: the styles aren't in dev. It predates the last round of generic changes.

## 4. What the vault guarantees, and its limits

**Guarantees, each with exactly one safety test:**
- In the SDK, `tests/engine/test_harness.py::test_a_vaulted_turn_sends_no_pii_to_any_model`: no gold value reaches
  the loop model or the summary model. The test fails if any one of these is removed: the wrapping, the request
  encoding, the final-action decoding or the key encoding.
- The same check runs in Runa end to end.
- Dummies keep shape and checksums, so tools, KB search and matching work on the shape, never on the value.
- Decoding is deterministic, and outside any model. A vault rebuilt with the same spec, known values and secret
  gives the same mapping.
- The vault lives in memory only: pickling or copying it raises, its repr shows a count, and errors name a kind,
  never a value.

**Limits:**
- **The vault can only swap what detection finds.** A name with no cue, unknown, and not seen earlier in the turn
  reaches the model as written. So detection recall (section 2) is the real ceiling on the rule.
- **Media fails the request,** so vision is off under a vault.
- **One vault per turn.** It isn't thread-safe. Dummies differ across turns unless the client keeps a secret.
- **Open nits:**
  - NamedTuple and some typed arguments (HttpUrl, timedelta) are refused;
  - `\uXXXX` escapes are only read when the whole string is JSON;
  - a known name that is a common word ("Mark Card") is matched more narrowly, which has its own trade-off.

## 5. Next

1. **Spec language:**
   - an option to accept grouping and separators, so one shape covers `ABCD1234`, `ABCD 1234` and `ABCD-1234`;
   - `after` keywords that also match a form field name or a column header.
2. **Eval:**
   - add the fresh-like styles to **dev**, worded differently, with planted SKUs, error codes and brands, so the
     generic layer can be tuned for them without touching fresh;
   - add a spec-conformance score: values drawn from the spec's own shapes, put into every document style. It
     measures whether the spec catches what it declares, apart from the generic layer's recall on undeclared formats.
     `tests/redaction/test_coverage.py` already does this for 18 inline contexts.
3. **Generic layer,** tuned on the new dev and scored once on fresh:
   - PINs from field labels and column headers;
   - precision on SKUs, error codes and brands.

   Use general mechanisms, not keyword lists.
4. **Runa:**
   - release the SDK and drop the local-path source;
   - pass the requester email as a known value;
   - guard `scripts/run_local.py --summarize`, which runs with no vault;
   - re-sync `pii_shapes.json` with `examples/redaction/agentic_cs.json`;
   - have `orders.py`, `intent.py` and `proposals.py` read the same spec.
5. **Spec tidy:** `_spec.py`'s default filters and `own` without `brands()` still force the example spec to repeat
   some generic shapes.

**Decisions taken since the plan:**
- The rule covers every model, the agent's own included: hence the vault.
- No mask-everything strict mode: generic coverage plus the client's spec.
- The generic layer is on by default.
- Raw regex is never accepted in a spec.
- Screenshots are out of scope, so vision is off under the vault.

## 6. Making it reliable and reusable

The accuracy work above serves two goals: the guarantee has to hold reliably, and the same engine has to serve the next client with nothing but their own spec.

**Reliable: the guarantee holds and can't quietly regress.**

**Already in place:**
- A spec that fails its own examples stops the agent at startup.
- The vault refuses a value it never issued, so an unknown value is never passed on.
- There is exactly one safety test per repo that no planted value reaches any model.

**Still needed:**
1. **An agreed acceptance bar,** set with ML. For example: ticket leak rate, or leaks per 1000 tickets by kind, with a floor per kind on test. A change is judged against the bar, not against the last number.
2. **A regression gate in CI:** the eval on dev and test at fixed seeds, failing on a drop beyond the seed range. Fresh stays out of CI, scored only at milestones, so it stays blind.
3. **A measure on real text:** a small hand-labelled sample scored inside the client's environment, with only aggregates leaving. Until then, every number is about mechanisms, not real traffic.
4. **Report with uncertainty:** the mean over seeds, with intervals, and per-kind numbers only where enough templates back them.

**Reusable: a new client brings a spec, not code.**

1. **A client-neutral generic layer.** Audit it for terms specific to one client's domain. Gift-card and voucher words sit in `_heuristics.py`, `_ids.py` and `_known.py`; some were on main already. Keep what is general, and move the rest to the client's spec. Tuning stays on mechanisms, never on one client's phrasing.
2. **A spec language that covers real formats:** grouping and separators in masks, and form or column labels as keywords. Without them every client writes one shape per layout.
3. **Spec tooling a client can run alone:**
   - load and `describe()`, which already exist;
   - a conformance check that draws values from the client's own shapes and places them in every document style, runnable in the client's CI;
   - an authoring guide covering examples-only shapes, `keep` and `vocabulary`.
4. **A pluggable eval:** let a client add their own templates locally, so they can build a held-out set in their own style without sharing text.
5. **One spec per client, read everywhere.** In Runa, `orders.py`, `intent.py` and `proposals.py` should read `pii_shapes.json` rather than keep their own patterns.
6. **Release the SDK,** so clients depend on a version, not a local path. This is the merge blocker for the Runa branch.

## Reproduce

```
uv run python -m evals.redaction --split test --n 1000 --seed 0 --known
uv run python -m evals.redaction --split test --n 1000 --seed 0 --known --spec examples/redaction/agentic_cs.json
uv run python -m evals.redaction --split fresh --n 1000 --seed 0 --known --details   # don't add --show-leaks on fresh
```

The eval's history, change by change, is in [evals/redaction/BASELINE.md](../../evals/redaction/BASELINE.md).
