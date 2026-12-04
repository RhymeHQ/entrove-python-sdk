# Client-side PII redaction without models

Research, 2026-12-03. Branch `research/client-side-pii-redaction`. This is the plan as written before the build; what
was built, the scores and the findings are in [client-side-pii-redaction-findings.md](client-side-pii-redaction-findings.md).
Section 5's decisions are settled there.

**Goal.** Give `entrove.redaction` a redactor that:
- runs entirely in the client's process;
- needs no model install (no spaCy, ONNX or downloads) and no online service;
- is configured by a JSON or Markdown file of example PII shapes that the client keeps in its own agent repo.

**Target:** the agentic CS agent, `runa_agents/agentic_cs_agent` (v2), not the older `cs_agent`. Every Runa path below is in `agentic_cs_agent`.

**The rule.** Text that holds PII never reaches an online model or LLM.

Sources: three read-only research passes, one per repo, with `path:line` evidence:
- `~/Documents/Git/.tasks/pii-research/sdk.md`
- `~/Documents/Git/.tasks/pii-research/forge.md`
- `~/Documents/Git/.tasks/pii-research/runa.md`

They were joined with outside research (links at the end).

## 1. What the rule runs into today

This section comes first because the rule decides what a redactor can promise.

| Where PII reaches an online model or service today | Evidence | Can a client-side redactor fix it? |
|---|---|---|
| **The agentic CS agent's own LLM** (Claude on Vertex EU) reads the whole raw ticket: names, thread, notes, screenshots, plus order lookups with card PAN and PIN. Its tool models (intake, draft guard, duplicates, priority) do too. | `agentic_cs_agent/src/runa_agentic_cs/cs/prompt/context.py:11-39`, labelled "IN-BOUNDARY … PII, PROMPT-ONLY" (`agentic_cs_agent/src/runa_agentic_cs/pipeline/ticket/models.py:96`) | **No, not as built.** The agent needs the raw ids, emails and names to do its job. Meeting the rule here takes pseudonymisation before the model (section 5, decision 1). |
| **Names in activities** are left to Google DLP on agent-forge. The SDK has masked no names since spaCy was removed. The DLP flag is env-wide and **off by default**, so names are often stored as sent. | SDK `README.md:151-152`; forge `lib/redaction/index.ts:15-19` | **Yes.** This is the main gap the new engine closes. |
| **Platform DLP is itself an online Google service.** Its region defaults to `us-central1` unless pinned (#280 pins it for `eu_vertex` orgs). | forge `ingestion/redact.ts:44-47` | Yes, if the client sends no PII. DLP is then only a net over text that is already clean. |
| **Intent search summary** goes to a Vertex embedding model with no platform-side redaction. | forge `services/intent-search.ts:54` | Already redacted client-side (`redact_text`); the new engine strengthens it. |
| **The SDK engine's optional `summary_model`** is sent raw slices of messages and tool results. Only its output is redacted. | SDK `engine/harness.py:151-163` | **Yes:** redact its input with the same policy (section 4). |
| Platform models downstream of stored activities: AI summaries in #275 (OpenRouter), the rule-check judge, the runbook miner | forge §4 rows 6-9 | Yes, indirectly: they only ever see what the client sent. |

**What the engine can promise:** no PII leaves the client toward Entrove/agent-forge or any model the platform runs. It can't promise that about the agentic CS agent's own LLM unless decision 1 changes the agent.

## 2. Methods that need no model

All of these are deterministic code plus small data files. Ranked by value for the agentic CS agent.

1. **Known-value redaction (exact match).** The client already knows much of the PII in a ticket as structured data: requester name and email, cardholder name, order ids, card last 4. Pass them in per call (`known={"name": [...], "email": [...]}`) and mask every occurrence.
   - Matching folds case, accents and NFKC. Names also match their parts ("Jane", "Doe") and possessives.
   - This is the most reliable model-free way to catch names: it finds the names that matter in that ticket. Presidio documents the same pattern as "anonymizing known values" with ad-hoc deny lists.
   - Cost: one trie or alternation per call over a few values.
2. **Declarative shapes compiled to bounded patterns.** The config describes a format, not a raw regex. For example:
   - a mask such as `E-` + 26×`[0-9A-Z]`, or `AAAA-9999-XXXX`;
   - a character class with a length range and separators;
   - a literal prefix.

   The engine compiles it to a pattern with fixed bounds, so the SDK keeps its linear-time guarantee (`_pii.py:9`). Python `re` backtracks and has no timeout, so **raw client regexes are not accepted**. RE2 (`google-re2`) could make them safe, but that adds a native dependency.
3. **Checksum validators from a fixed registry.** Shapes can name a validator: `luhn`, `mod97`, `mod11`, `iso7064`, or `date` for CPR's embedded birth date. The checksum spares look-alike ids, the trick that already keeps order numbers out of `[card]` and `[iban]`.
   - `python-stdnum` is pure Python and validates many national numbers (CPR, PESEL, BSN, and more) with no model.
   - Vendoring the few checks we need avoids the dependency.
4. **Keyword context windows.** Mask a value within N words after a cue such as "PIN", "serial", "sort code" or "account number". This reuses the SDK's `_window_values` mechanism. It covers values that have no shape of their own: PINs, account numbers, short codes.
5. **Name cues (no dictionary).** Bounded patterns for the places names sit in support text:
   - greetings: `Hi X`, `Dear X`;
   - sign-offs: `Regards,\nX`, `Best, X`;
   - introductions: `my name is X`, `this is X`;
   - headers: `From: X <…>`, `Cardholder name: X`.

   This works with known values (method 1) and catches names that aren't in the ticket's fields.
6. **Optional name gazetteer.** A data file of first names and surnames matched as capitalised tokens next to another name token or a cue.
   - Usable lists: the CC0 popular-names-by-country dataset, Statistics Denmark name counts.
   - Avoid `names-dataset`: its data comes from a leaked Facebook dump.
   - Known weaknesses: lists don't generalise to unseen names, show demographic bias (Mansfield et al. 2022), and collide with common words.
   - **Recommendation:** off by default, and only gated by capitalisation plus a cue.
7. **Keep-lists and negative examples.** Shapes that must survive, such as the error codes in `agentic_cs_agent/src/runa_agentic_cs/pipeline/ticket/error_codes.py` (`RE…`, `EC…`, `CARD_DECLINED`) and Zendesk ids. These protect the agent's audit trail from over-masking.

**Rejected:**

| Option | Why it's out |
|---|---|
| spaCy, ONNX or transformer NER | model installs |
| Presidio | its analyzer brings an NLP engine (spaCy by default); its pattern and deny-list features are what methods 1-4 already are |
| Google DLP or any API | online |
| An LLM redactor | online, and against the rule itself |
| libpostal for addresses | a roughly 2 GB trained model |
| grex at runtime | it infers regexes from examples, but the output is raw regex. Use the idea at load time, generating a bounded mask from examples, not the library. |

## 3. The client's shapes file

**JSON is the canonical format.** Markdown is an authoring form: each `## kind` section with a fenced `json` block, read by the same loader. That lets a client keep prose next to each shape. The file lives with the agent code that sends, so it is reviewed in the same PRs.

For the agentic CS agent that is `agentic_cs_agent/src/runa_agentic_cs/pii_shapes.json`:
- it ships in the image with no build change, since only `src/` is copied (`agentic_cs_agent/Dockerfile:28`);
- it is loaded with `importlib.resources`.

Sketch:

```json
{
  "version": 1,
  "shapes": [
    {
      "kind": "id",
      "name": "runa_order_id",
      "mask": "[EO]-{[0-9A-HJKMNP-TV-Z]:26}",
      "examples": ["E-01KY4F1WQNJ1WAAZMJFSS56NJ6", "O-01KVBJ4B4ABFTTKP218HK88EQD"],
      "not": ["E-1", "RE1234"],
      "refuse_in_ids": false
    },
    {
      "kind": "id",
      "name": "dk_cpr",
      "mask": "{9:6}-?{9:4}",
      "validate": "dk_cpr",
      "examples": ["010100-0000"],
      "note": "illustrative: no CPR appears in agentic_cs_agent fixtures yet"
    },
    {
      "kind": "code",
      "name": "card_pin",
      "after": ["pin", "pin code", "kode"],
      "within_words": 4,
      "value": "{9:3-8}"
    },
    {
      "kind": "id",
      "name": "shop_reference",
      "mask": "{[a-z0-9]:5-32}:{9:4-12}",
      "examples": ["fakeshop:123456"]
    }
  ],
  "name_cues": ["hi", "dear", "regards", "my name is", "cardholder name"],
  "keep": [{ "mask": "{[A-Z]:2}{9:3-6}", "examples": ["RE4012"] }]
}
```

**Rules for the file:**
- **Self-testing at load.**
  - Every example must be masked, and every `not` and `keep` example must survive.
  - Masks must compile to bounded patterns.
  - A bad file fails the agent's startup (fail closed), the way the old `SpacyRedactor.load()` did.
  - The repo's test suite runs the same check in one parametrised test.
- **Examples are synthetic.** runa's `CLAUDE.md` constraint 3 forbids real customer data in the repo, and the file never leaves the client.
- **Kinds map to the shared placeholder vocabulary:** `name`, `id`, `code`, `address`, `dob`, `phone`, and so on. agent-forge's idempotence and DLP mapping then treat them as already masked.
  - Custom placeholders would need a fixed grammar (`\[[a-z][a-z0-9_]{0,31}\]`).
  - They would also need an update to `_activity._PLACEHOLDER` (`_activity.py:54`), or a length cut could split one.
  - Recommend mapping to the core kinds first.
- **Platform stamp:** only a hash of the file, e.g. `redaction: {configHash, sdk}` on the activity. Never the examples. Agent-forge then sees "agent X with config H still leaks `[name]`". The platform's own redaction stays on regardless of the stamp: a stamp is a claim, not proof.

## 4. Engine shape in the SDK

- **Where it plugs in.** `Policy.load(path)` compiles the file once. Its passes join the existing `_pii._redact` pipeline (`_pii.py:205-217`) after the built-in rules, so they inherit:
  - NFKC and zero-width normalisation;
  - UUID protection;
  - mapping masks back to the original text;
  - idempotence.

  `redact_patterns`, the layer that is shared with agent-forge, is untouched, so `pii_cases.json` stays byte-identical.
- **API.**
  - `redact_text(text, *, policy=None, known=None)` and `redact_activity(activity, *, policy=None, known=None)`.
  - `None` means today's behaviour exactly, so existing callers keep working.
  - The policy is threaded through `_redacted` and `_decoded`.
  - `policy.refuse_in_ids` feeds `holds_unmaskable_pii`.
- **Also redact the engine's `summary_model` input** with the same policy and known values, not just its output. That closes the one SDK path that sends raw text to a model.
- **The agentic CS agent's side.** The choke point `agentic_cs_agent/src/runa_agentic_cs/pipeline/audit/activity.py` loads the policy and passes the ticket's known values. The patterns in `agentic_cs_agent/src/runa_agentic_cs/cs/tools/orders.py`, `agentic_cs_agent/src/runa_agentic_cs/pipeline/run/intent.py` and `agentic_cs_agent/src/runa_agentic_cs/cs/proposals.py` should import their shapes from the same file, or they will drift.
- **Prior decision.** Adding the file reverses D68's "runa_agents holds no redaction logic". It is data, not logic, but it needs a decision-log entry.
- **Tests (within the lean-test rules).**
  - Extend the existing table tests: config loading, and the self-check rows (typical, boundary, failure).
  - One test that known values mask names.
  - One test that the summary model gets redacted input; it is safety-critical, so exactly one.

## 5. Decisions for you

1. **Does the rule cover the agentic CS agent's own LLM?**
   - If yes, the agent needs reversible pseudonymisation before every model call. Ids, emails and names become tokens (`[email#1]`) that tools resolve locally. Screenshots go too, or vision is turned off.
   - That is a redesign of the agentic CS agent (v2), not a redactor. The residency rule (EU Vertex, ZDR) is what covers it today.
   - If no, the promise is "nothing with PII leaves for the platform or its models".
2. **Platform DLP.** Once the client masks names (known values plus cues), should agent-forge keep DLP as a net over already-clean text, pinned to the org's region by #280? Or drop it for orgs whose client stamps a policy? Recommend keep, as defence in depth: it only ever sees redacted text.
3. **The gazetteer (method 6):** leave it out, or ship it off by default?
4. **Raw regex in the file:** never (recommended), or allowed behind RE2?

## Sources

- Presidio: [customizing the analyzer](https://microsoft.github.io/presidio/samples/python/customizing_presidio_analyzer), [anonymizing known values](https://microsoft.github.io/presidio/samples/python/Anonymizing%20known%20values), [ad-hoc recognizers](https://microsoft.github.io/presidio/tutorial/09_ad_hoc), [deny lists](https://microsoft.github.io/presidio/tutorial/01_deny_list)
- [python-stdnum](https://pypi.org/project/python-stdnum), [dk.cpr source](https://sources.debian.org/src/python-stdnum/2.1-3/stdnum/dk/cpr.py)
- [grex](https://github.com/pemistahl/grex)
- Name lists and bias: [Mansfield et al. 2022](https://aclanthology.org/2022.ltedi-1.10), [NAV de-identification guide](https://data.nav.no/fortelling/cleanup-guide/chapters/identifyingPI.html), [Rust `pii` dictionary recognizer](https://docs.rs/crate/pii/latest/source/src/recognizers/dictionary.rs), [name-dataset](https://github.com/philipperemy/name-dataset), [Statistics Denmark names](https://www.dst.dk/en/Statistik/emner/borgere/navne/HvorMange)
- Rule-based de-identification: [Philter](https://philterd.github.io/philter/policies/filters), [npj Digital Medicine 2020](https://pmc.ncbi.nlm.nih.gov/articles/PMC7156708)
