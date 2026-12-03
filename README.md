# Entrove Python SDK

Python client for the Entrove Agent API. An agent asks Entrove which workflow to follow for a ticket and reports what it did, one activity per ticket turn, which Entrove shows on the agent's Live Activity page.

```sh
pip install entrove-sdk
```

Requires Python 3.12+.

### Migrating from `rhyme-sdk`

This SDK was called `rhyme-sdk`, imported as `rhyme`. To move to `entrove-sdk`:

1. `pip uninstall rhyme-sdk && pip install entrove-sdk`. (`pip install -U rhyme-sdk` also works for now: its last release, 0.2.0, installs `entrove-sdk` and keeps only the alias below. `rhyme-sdk` gets no further releases.)
2. Import from `entrove`, and rename `Rhyme` → `Entrove`, `AsyncRhyme` → `AsyncEntrove`, `RhymeClient` → `EntroveClient`, `AsyncRhymeClient` → `AsyncEntroveClient`, `RhymeError` → `EntroveError`, and in tests `FakeRhyme` → `FakeEntrove`, `AsyncFakeRhyme` → `AsyncFakeEntrove`.
3. Rename the environment variables `RHYME_API_KEY` → `ENTROVE_API_KEY` and `RHYME_BASE_URL` → `ENTROVE_BASE_URL`.
4. If you configure the SDK's logger, it is now `entrove`, not `rhyme`.

Until you do, `import rhyme` (with `rhyme-sdk` installed) and the old names still work and are the same objects as the new ones, and `RHYME_*` variables are still read when the `ENTROVE_*` ones aren't set. Both raise a `DeprecationWarning`; the alias will be removed in a later release. API keys don't change: they keep their `rhyme_ak1_` prefix.

## Quickstart

```python
from entrove import Activity, ActivityRequest, Entrove

client = Entrove(api_key="rhyme_ak1_...", base_url="https://<entrove-host>/api/agent/v1")

client.me()  # smoke-test the key: agent, scopes, limits, today's usage

result = client.post_activity(
    Activity(
        external_id="zendesk:4822:1",
        status="done",
        action="draft_reply",
        request=ActivityRequest(source="zendesk", id="4822"),
        summary="Drafted a reply about a delayed refund",
        duration_ms=8400,
    )
)
if not result.ok:
    print(result.error)
```

`api_key` and `base_url` fall back to the `ENTROVE_API_KEY` and `ENTROVE_BASE_URL` environment variables. There is no default base URL: you choose which Entrove region your activity data goes to.

### Async

`AsyncEntrove` has the same methods, as coroutines:

```python
from entrove import AsyncEntrove

async with AsyncEntrove() as client:
    result = await client.post_activity(activity)
```

### HTTP client

Both clients use [HTTPX2](https://github.com/pydantic/httpx2). To configure proxies, TLS or connection limits, pass your own `httpx2.Client` (or `httpx2.AsyncClient` for `AsyncEntrove`) as `http_client=`. The SDK doesn't close a client you pass in. Redirects aren't followed: a 3xx raises `APIStatusError`.

## Activities

`POST /activities` upserts by `external_id`, so posting the same id again updates the activity (for example `pending` → `done`).

- A field you **don't set** keeps its stored value.
- Setting a field to **`None`** clears it. That works for the text fields (`requester`, `ask`, `summary`, `outcome`, `escalation_reason`, `output`, `input_text`), `duration_ms`, `usage`, `tools` and a reference's `url`. Every other field can't be null: `Activity(action=None)` raises `ValueError`, so leave the field unset instead.
- `request`, `occurred_at`, `workflow`, `step`, `intent` and `mode` are set once. A later, different value is ignored with an `immutable_field_ignored` warning. `metadata` is merged into the stored metadata.
- `done` and `handed_over` are final. A later `pending` or `failed` comes back with result `stale`, and nothing is written.
- A batch is 1–100 activities. Each item gets its own result, so a `200` can still contain rejected items:

```python
batch = client.post_activities(activities)
for item in batch.rejected:
    print(item.index, item.error.code, item.error.field)
```

You can also pass plain dicts in API field names (`{"externalId": ..., "status": ...}`). They are sent as given, without validation.

### Shadow mode

Set `mode="shadow"` when the agent runs on a ticket without acting on it, for example replaying last month's cases. Send the same activity it would send live, with `action` and `output` saying what it would have done. Shadow activities stay out of Live Activity and its totals; reviewers mark them correct or incorrect in the Evaluator. `mode` defaults to `live`.

```python
from entrove import Activity, ActivityMode, ActivityRequest, StepRef, WorkflowRef

client.post_activity(
    Activity(
        external_id="zendesk:4821:triage",
        status="done",
        mode=ActivityMode.SHADOW,
        action="escalate",
        output="Escalated to Tier 2: refund over the £200 limit",
        request=ActivityRequest(source="zendesk", id="4821"),
        workflow=WorkflowRef(key="triage"),
        step=StepRef(key="escalate"),
    )
)
```

A server older than this SDK ignores `mode` with an `unknown_field` warning and stores the activity as live.

### What the turn answered

Set `input_text` to the requester's message (or messages) the turn answered, so a reviewer in the Evaluator can judge the reply against what was asked without opening the ticket. `ask` is a short label for the request; `input_text` is the text itself.

Redact it before you send it: replace names, emails, phone numbers, addresses, order and card numbers with placeholders such as `[name]` or `[email]`. Entrove also redacts what it receives, but only as a fail-safe; a `pii_redacted` warning on the result means your own redaction missed something.

```python
from entrove import Activity, ActivityRequest

client.post_activity(
    Activity(
        external_id="zendesk:4821:2",
        status="done",
        mode="shadow",
        request=ActivityRequest(source="zendesk", id="4821"),
        ask="Gift card not received",
        input_text="Hi, I'm [name]. I bought a gift card for [email] three days ago and it never arrived.",
        output="Resent the gift card email and told the customer to check their spam folder.",
    )
)
```

A server without `input_text` ignores it with an `unknown_field` warning.

### Redacting PII before sending

`entrove.redaction` redacts on the agent's side, before anything is sent. It is a few plain functions, which you call on what you send, at the one place your agent sends it: `redact_activity` on each activity before you post it, and `redact_text` on a `search_intents` summary. The clients don't redact for you.

```python
from entrove.redaction import RedactionRefused, redact_activity, redact_text

try:
    client.post_activity(redact_activity(activity))
except RedactionRefused as err:
    print(f"Not sent: {err.field} holds personal data")

intents = client.search_intents(redact_text("Gift card not received for jane@example.com").text)
```

- **What's redacted:** the text fields (`requester`, `ask`, `summary`, `outcome`, `escalation_reason`, `output`, `input_text`), each reference's `system` and `ref`, the path segments, query keys and values and fragment of `request.url` and each reference's `url` (the scheme and host are kept and any `user:password@` is dropped; a redacted part is percent-encoded, so `[email]` becomes `%5Bemail%5D`; a URL over 2048 characters once redacted is sent as its scheme and host), and every key and string in `metadata`. Rules match a normalised copy (NFKC, zero-width characters removed), so full-width digits or a non-breaking space don't hide a number; only what they mask changes, and the rest is sent as you wrote it. Your activity isn't changed: `redact_activity` returns a redacted copy.
- **Ids can't be masked without breaking them,** so if `externalId`, `request.id`, a workflow or step id, a tool name or a usage model holds an email, phone, card or IBAN number, or a national id, or `intent` or a workflow or step key holds PII of any kind (a code, date of birth, address, IP or URL too, and digits alone count), `redact_activity` raises `RedactionRefused` (an `EntroveError`) instead of returning a copy, so you don't send it. Its `field` names the field by its API path, such as `request.id`; neither it nor the message includes the value, so it's safe to log. In the other ids, a run of digits alone, such as ticket `12345` or `00012345`, is taken for an id, not a phone or card number, and a UUID is never refused. Enums, machine names (`source`, `action`) and token counts are sent as given.
- **Patterns, always:** emails (domain included), phone numbers, card numbers (Luhn-checked, so order and ticket numbers survive), IBANs (checksum-checked), URLs and IPv4 addresses become `[email]`, `[phone]`, `[card]`, `[iban]`, `[url]` and `[ip]`.
- **Rules, always,** after the patterns, in English, German, French, Spanish and Italian. They need no model and no network, and they're conservative, so they miss what isn't written in a usual form:
  - `[dob]`: a date (`12/03/1985`, `1985-03-12`, `12 March 1985`, `March 12, 1985`, `12 de marzo de 1985`) only within a few words after a birth keyword ("date of birth", "DOB", "born on", "birthday", "Geburtsdatum", "geboren am", "date de naissance", "né le", "fecha de nacimiento", "data di nascita"). Other dates, such as order and delivery dates, are kept.
  - `[id]`: US SSNs, UK National Insurance numbers, French NIRs (key-checked, Corsica included), Italian codici fiscali and Spanish NIFs and NIEs (check characters verified), and passport numbers only after "passport", "Reisepass", "passeport", "pasaporte" or "passaporto". Other national ids aren't caught.
  - `[address]`: a house number next to a street word (`221B Baker Street`, `12 rue de Rivoli`, `Hauptstraße 5`, `Calle Mayor 5`, `Via Roma 10`), with the postcode and town right after it; UK postcodes; US ZIP codes after a state code (`IL 62704`); and 4–5 digit postcodes after "postcode", "zip", "PLZ", "CP", "CAP" or "code postal". "Street Fighter", "via email" and "the main road" are kept: a street needs its number. Drive, Way, Close, Court and Place also need "at", "to" or "address" before them, or a postcode after. A street without a number, or a town on its own, isn't caught.
  - `[code]`: PINs, one-time and verification codes, vouchers, gift card and redemption codes, and passwords after their keyword ("code", "PIN", "OTP", "voucher", "gift card", "password", "Gutscheincode", "mot de passe", "código", "codice", ...): 4–32 letters and digits, which may be grouped (`ABCD-EFGH-JKLM`, `482 910`). Right after the keyword, the value needs a digit in it or capitals; up to six words after it in the same sentence ("The card code printed below is GCSYN-7Q4F-9K2M-X3PL", "your PIN for the new card is 4821"), it needs a digit or capitals grouped by dashes, so "the gift card code is valid" keeps "valid". Without a keyword, a gift card code's shape is enough: three or more dash-separated groups of 3–6 letters and digits, with digits in two groups and letters in two (`AB12-CD34-EF56`); dates, UUIDs, versions and order ids such as `ORD-889214` and `ORD-2026-000123` are kept. Error, status, area, zip and promo codes, code reviews, amounts ("1000 EUR") and the number right after "order", "ticket" or "invoice" are kept too, and so is a long number with no keyword before it, such as a 16-digit order number that fails the Luhn check. `[code]` is the SDK's own placeholder: Entrove's rules never match a placeholder, so it passes through. Ids aren't checked for codes, so an id shaped like one is sent.
- **Then a redactor, if you pass one** (`redact_activity(activity, redactor=...)`), for what rules miss, above all names. A `Redactor` is any function from a list of texts to the same number of masked texts, such as a `SpacyRedactor`. It is called once with every non-empty text, after the patterns and rules, and text over the server's limit is cut to fit only after both, ending in `…`, never inside a placeholder. Text more than 64 characters over its limit is cut to that before redaction too, and then loses its last 64 characters as well, so PII split by that first cut isn't sent. Without one, only patterns and rules run. `redact_text` runs the patterns and rules only; for a summary, pass its `.text` through your redactor too (`redactor([text])[0]`). A `Redacted` result's `kinds` names what was found, such as `{"email", "dob"}`.
- **If the redactor fails** (it raises, or returns the wrong number of texts), `redact_activity` raises `RedactionUnavailable` (an `EntroveError`), whose message never includes the text. Nothing is dropped silently: you decide whether to skip the activity, retry, or send it without its free text.
- **In an async agent,** run it in a worker thread, so the event loop never blocks on a model: `clean = await asyncio.to_thread(redact_activity, activity, redactor=ner)`.
- **Entrove redacts what it receives too,** as the fail-safe, for what you missed, such as addresses, dates of birth and ids written in an unusual form. A `pii_redacted` warning on a result means it found something; its message may quote what it found, so don't log it as given. When Entrove's DLP is down it refuses writes with `503 redaction_unavailable`, which the client retries as usual.

#### Names with spaCy

`SpacyRedactor` is a `Redactor` that masks person names with a spaCy NER model, locally, in your agent's process: no API key, no network, no cloud project. Install the extra, which adds spaCy (`>=3.8.10,<3.9`, for Python 3.12 to 3.14):

```bash
pip install 'entrove-sdk[ner]'
```

spaCy models aren't on PyPI; each is a wheel on spaCy's GitHub releases. We recommend the multilingual `xx_ent_wiki_sm`, which the SDK is tested with; for English-only text, `en_core_web_sm` is the alternative. Pin the wheel, so the model can't change under you. Both are version 3.8.0, for spaCy 3.8:

```bash
# uv: a direct reference in your dependencies, which uv locks like any package
uv add 'xx_ent_wiki_sm @ https://github.com/explosion/spacy-models/releases/download/xx_ent_wiki_sm-3.8.0/xx_ent_wiki_sm-3.8.0-py3-none-any.whl'
# pip
pip install 'xx_ent_wiki_sm @ https://github.com/explosion/spacy-models/releases/download/xx_ent_wiki_sm-3.8.0/xx_ent_wiki_sm-3.8.0-py3-none-any.whl'
# or let spaCy pick the version for your spaCy
python -m spacy download xx_ent_wiki_sm
```

For English, use `en_core_web_sm @ https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl` the same way.

```python
from entrove.redaction import SpacyRedactor, redact_activity

ner = SpacyRedactor("xx_ent_wiki_sm").load()  # at startup: raises RedactionUnavailable if the model is missing

client.post_activity(redact_activity(activity, redactor=ner))  # "Hi Jane Doe, ..." is sent as "Hi [name], ..."
```

- **`model`:** a model's package name (or path), loaded with `spacy.load` on the first call, once; or a `Language` you have already loaded. Components NER doesn't need (tagger, parser, lemmatizer, ...) are skipped. All the texts of a call go through one `nlp.pipe` call. It's thread-safe, so `asyncio.to_thread` can run it.
- **Startup check:** `load()` loads the model now, and does nothing if it's loaded already. If the model isn't installed or won't load, it raises `RedactionUnavailable` with the model's name and how to install it, so you can exit at startup rather than find out on every activity. Without `load()`, the first call finds out and raises it. If spaCy itself isn't installed, constructing it raises `ImportError` naming `entrove-sdk[ner]`.
- **What's masked:** by default only person names: `PERSON` (English models) and `PER` (`xx_ent_wiki_sm`) become `[name]`, Entrove's own placeholder. A run of names, such as `[name] [name]`, becomes one `[name]`. Placeholders already in the text are kept: an entity that overlaps one is left alone.
- **`labels`:** to mask more, map more entity labels to placeholder words, such as `labels={"PERSON": "name", "PER": "name", "LOC": "address"}`. Locations, organisations and dates aren't masked by default: their labels cover countries, companies and any date, and masking them would wreck the text.
- **What it misses:** a small model misses some names, especially single first names, lowercase names and names in languages it wasn't trained on, and now and then tags a word that isn't a name. Entrove's own redaction remains the fail-safe.

### Batching

`post_activities` takes up to 100 activities per call. To send more, use `post_all`. It posts them in order, in batches of up to 100:

```python
result = client.post_all(activities)  # or: await client.post_all(...) with AsyncEntrove
for batch in result.batch_results:
    for item in batch.rejected:
        print(item.external_id, item.error.code)
for d in result.dropped:
    print("dropped", d.activity, d.error)
```

- If the API refuses a batch as too large (413) or invalid (400), `post_all` splits it and posts the halves. An activity it still refuses on its own is skipped and returned in `result.dropped` with its error, so one bad item can't block the rest. A plain dict that can't be serialised to JSON is handled the same way.
- On any other error (network, 5xx, rate limits, auth), it stops and raises `entrove.PostAllError`. The underlying error is its `__cause__`. `.batch_results` and `.dropped` describe what happened before it stopped, and `.unsent` holds every activity not yet posted, in order, so you can retry exactly those. Activities upsert by `externalId`, so resending one is safe.

```python
from entrove import PostAllError

try:
    client.post_all(activities)
except PostAllError as e:
    save_for_later(e.unsent)
```

A key can have a lower per-request limit than 100 (see `GET /me`). Pass it as `max_items`:

```python
client.post_all(activities, max_items=client.me().limits.max_items)
```

`post_all` keeps nothing between calls. To collect activities as they happen and send them in batches, keep your own list (or queue) and pass it to `post_all` when it's full or on a timer.

## Intents and workflows

`search_intents` finds the intents that fit a request, and `get_workflow` returns an intent's published workflow as a prompt for your model. Both need a key with the `workflows:read` scope (`client.me().key.scopes` lists the key's scopes); without it they raise `PermissionDeniedError`.

```python
from pydantic import TypeAdapter

from entrove import Activity, ActivityRequest, StepRef, ToolDefinition


def get_order(order_id: str) -> dict: ...


tools = [
    ToolDefinition(
        name="get_order",
        description="Look up an order by its id",
        parameters=TypeAdapter(get_order).json_schema(),
    )
]

result = client.search_intents("The customer bought a gift card and it never arrived")
intent = classify(result.intents)  # your model picks the intent that fits the ticket

wf = client.get_workflow(intent.id, tools=tools)
step = run_agent(wf.prompt, [t for t in tools if t.name in wf.tools])  # the key of the step the turn ended on

client.post_activity(
    Activity(
        external_id="zendesk:4822:1",
        status="done",
        request=ActivityRequest(source="zendesk", id="4822"),
        intent=intent.id,
        workflow=wf.workflow_ref(),
        step=StepRef(key=step),
    )
)
```

- **The summary** is one or two sentences about the request. Leave out personal details such as names, emails and order ids. You get up to 20 of the best matches, or up to `limit=` (at most 100). An agent with 20 or fewer intents gets all of them whatever the summary (`result.strategy == "all"`, with no `score`), so a small agent always sees every intent.
- **The tools** are the ones the agent can call. `parameters` is the tool's JSON Schema from any source: the example uses Pydantic, so no agent framework is needed. A tool with no arguments can leave out `parameters`, but give every tool a `description`: Entrove maps tools onto steps by name and description. `wf.tools` names the tools some step uses, in the order you offered them. That may be fewer than you offered: expose only those to the model.
- **The graph** (`wf.graph`) is the same workflow as the prompt, for code that tracks where the agent is. Each step lists its `tools`, and `next` says where to go after it (empty means finish). `graph.slots` are the facts the branch conditions read, and `graph.rules` are the agent's rules for every step. A step with `handover` set (`wf.graph.handovers`) is where the agent must stop and escalate: `"human_step"` at a review step that needs a person (`mode == "review"`; `handover_roles` says who), or `"tool_missing"` when no offered tool fits (`missing_action` says what it can't do, and `wf.warnings` lists it). The steps before it still run. A step's `executor` is only who does it today: a step a person does now is still the agent's to run unless it's a review step.
- **The first `get_workflow`** for a new workflow version or tool list can take up to about a minute: the server maps the tools with an LLM, then caches the mapping. So it has its own `timeout=`, 90 seconds by default, instead of the client's. A mapping that takes longer than a minute answers 503 `tool_mapping_unavailable`, but keeps going and is saved, so the automatic [retry](#errors-and-retries) gets it from the cache.
- **The version** served is the published one. Pass `version=` to pin an earlier one, for example to go back after a bad publish: a superseded version is still served (`wf.workflow.status == "superseded"`). Drafts are never served.
- **The activity** names the exact workflow version that ran (`wf.workflow_ref()`) and, as `step`, the step the turn ended on, by a `key` from `wf.graph.steps`.
- **Caching** is up to you: the SDK keeps none. `wf.workflow.version_id` identifies the version, so you may cache the prompt by intent and version id while your tools stay the same. Each intent from `search_intents` carries the `version` of its published workflow (`intent.workflow.version`), to tell when it changes. An intent with no published workflow has `workflow=None`: you can still classify into it, then hand over.

### Summary language

Write the summary in the language of the agent's documents and workflows, which for now is always English. Entrove searches it as given and never translates it: your agent already reads the customer's language, so have it write the summary in English. For example, for a ticket in German:

```python
summary = "The customer wants a refund for an order that arrived damaged."  # not "Kunde möchte eine Rückerstattung"
result = client.search_intents(summary)
```

A summary in another language still matches intents on meaning, but misses the full-text half of the search, so the results are worse. The prompt and graph from `get_workflow` are in the same language as the agent's workflows; tell your model which language to answer the customer in.

### Workflow errors

`get_workflow` raises these; branch on `.code`:

| `.code` | Exception | Meaning | What the agent should do |
|---|---|---|---|
| `intent_not_found` | `NotFoundError` (404) | The agent's intents changed | Search again |
| `workflow_not_found` | `NotFoundError` (404) | The intent has no workflow yet | Hand over |
| `workflow_not_published` | `ConflictError` (409) | The workflow isn't published | Hand over |
| `workflow_version_not_found` | `NotFoundError` (404) | The pinned `version=` is unknown, a draft or retired | Leave out `version=` to get the published version |

## Errors and retries

API, network and configuration errors raise a subclass of `entrove.EntroveError`. Invalid arguments, such as a malformed `Activity` or an empty batch, raise `ValueError` (pydantic's `ValidationError` is one).

| Exception | When |
|---|---|
| `BadRequestError` (400) | Invalid body, e.g. not 1 to 100 activities; see `.details` |
| `AuthenticationError` (401) | Missing, unknown or revoked key |
| `PermissionDeniedError` (403) | The key lacks the scope |
| `NotFoundError` (404) | Unknown intent, workflow or version; see [Workflow errors](#workflow-errors) |
| `ConflictError` (409) | `workflow_not_published` |
| `PayloadTooLargeError` (413) | Body over 1 MB |
| `RateLimitError` (429) | `.code` is `rate_limited` or `quota_exceeded`; `.retry_after` in seconds |
| `InternalServerError` (5xx) | Server error, including 503 `intent_search_unavailable` (search is down) and `tool_mapping_unavailable` (the tool mapping failed or took over a minute) |
| `APIConnectionError` / `APITimeoutError` | No response |

Every `APIStatusError` carries `.status_code`, `.code` and `.request_id`. Quote the request id when reporting a problem.

The client retries connection errors, timeouts, 5xx responses and `rate_limited` up to `max_retries` times (default 2). It honours `Retry-After` up to 60 seconds and backs off with jitter otherwise. It never retries `quota_exceeded` or other 4xx errors. Retrying is safe: activities upsert by `external_id`, and `search_intents` and `get_workflow` change nothing.

```python
from entrove import Entrove

client = Entrove(max_retries=5, timeout=30)
```

Each retry is logged at `INFO` on the `entrove` logger, with the error and its request id.

## Testing

`entrove.testing.FakeEntrove` has the same methods as `Entrove`, but sends nothing. It builds each request body exactly as `Entrove` would and records it, then returns every item as `created`. It doesn't model the API: nothing is stored, merged or rejected.

```python
from entrove.testing import FakeEntrove

fake = FakeEntrove()
my_agent.run(entrove=fake)
assert fake.posted[-1]["status"] == "done"  # activities in API (camelCase) field names
assert len(fake.batches) == 1  # one entry per post call
```

Set `fake.error` to an exception to make the next call raise it, or `fake.result` to an `ActivityBatchResult` to make the next post return it (to test how your code handles rejected items, say). `fake.me_calls` counts `me()` calls. `entrove.testing.AsyncFakeEntrove` does the same for `AsyncEntrove`.

For an agent that runs workflows, pass `intents=` and `workflows=`. `search_intents` returns all the intents, as the API does for an agent with 20 or fewer (set `fake.intent_search_result` to make the next search return something else, such as a `hybrid` result). `get_workflow` returns the `WorkflowPrompt` scripted for that intent id, as given, without mapping tools, and raises `NotFoundError` (`intent_not_found`) for any other id. `fake.intent_searches` and `fake.workflow_requests` record each body sent:

```python
from entrove import Intent, WorkflowPrompt
from entrove.testing import FakeEntrove

gift_card = Intent(id="gift-card-not-received", name="Gift card not received")
fake = FakeEntrove(
    intents=[gift_card],
    workflows={gift_card.id: WorkflowPrompt.model_validate_json(saved_json)},  # saved with wf.model_dump_json()
)
my_agent.run(entrove=fake)
assert fake.workflow_requests[-1]["intentId"] == gift_card.id
assert [t["name"] for t in fake.workflow_requests[-1]["tools"]] == ["get_order"]  # in API field names
```

Type your own code against the `EntroveClient` protocol (or `AsyncEntroveClient`), so it accepts either the real client or the fake:

```python
from entrove import AsyncEntroveClient, EntroveClient


def report_turn(entrove: EntroveClient, ticket_id: str) -> None: ...


async def report_turn_async(entrove: AsyncEntroveClient, ticket_id: str) -> None: ...
```

## Development

```sh
uv sync
uv run pytest
uv run ruff check && uv run ruff format --check
uv run pyright
pre-commit install --hook-type pre-commit --hook-type pre-push
```

## Releasing

1. Bump `version` in `pyproject.toml` and add a `CHANGELOG.md` entry.
2. Publish a GitHub release tagged `vX.Y.Z`. The release workflow tests the code, builds it and uploads it to PyPI using trusted publishing. For `v0.2.0` only, it also publishes the last release of `rhyme-sdk` (`packages/rhyme-sdk`), the pre-rename package that installs `entrove-sdk` and the `rhyme` alias; `rhyme-sdk` is archived after that.

## License

Apache-2.0. See [LICENSE](LICENSE).
