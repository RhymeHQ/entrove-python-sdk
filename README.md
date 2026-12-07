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
- `request`, `occurred_at`, `workflow`, `step`, `intent`, `mode`, `run_id` and `resumed_from` are set once. A later, different value is ignored with an `immutable_field_ignored` warning. A step's `completed` and `stop_reason` are the exception: they keep the latest value sent. `metadata` is merged into the stored metadata.
- `done`, `handed_over` and `no_action` are final. A later `pending` or `failed` comes back with result `stale`, and nothing is written.
- A batch is 1–100 activities. Each item gets its own result (`created`, `updated`, `stale`, `rejected`, or `not_held` when another worker's live claim holds the activity), so a `200` can still contain items that weren't written; `batch.rejected` lists them:

```python
batch = client.post_activities(activities)
for item in batch.rejected:
    print(item.index, item.result, item.error and item.error.code)  # a `not_held` item has no error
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

### Where a turn stopped, and its run

A turn that waits for someone (it asked a question, or handed over) can later be picked up where it stopped. To make that possible, an activity records how its end step ended, and which run it belongs to:

- `StepRef(key=..., completed=..., stop_reason=...)`: `completed` says whether the agent finished the step (its question was sent, its handover done), not whether the model thinks so; `stop_reason` is a snake_case code saying why the turn stopped there, such as `awaiting_reply`, `handed_over`, `error`, `step_cap` or `refused`. Any snake_case reason is accepted; Entrove decides which ones can resume. Both keep the latest value sent, so a turn that first posts "not completed" can complete the step later. `entrove.engine` sets them for you.
- `run_id`: the run this turn belongs to, which is the `external_id` of the run's first turn; a turn that resumes a run copies it. `resumed_from`: the `external_id` of the turn this one resumes. Both follow `external_id`'s rules and are set once.

A server without these fields rejects an activity whose step has `completed` or `stop_reason`, and ignores `run_id` and `resumed_from` with an `unknown_field` warning.

`latest_activity(request, mode=None, exclude_external_id=None)` reads them back: the agent's newest activity on that request (by `occurred_at`, of that mode when given, leaving out `exclude_external_id`, the turn you just claimed, and `no_action` turns, so a stray comment the agent chose not to act on doesn't hide a paused run; failed and step-less turns still count), as a `LatestActivity`, or None. Only the request's `source` and `id` are sent. Besides the end step, run and workflow, it has `resumable` (Entrove's verdict on the stop reason, which the SDK trusts) `step_calls`, that turn's calls in its end step: the previous turn's only, not the earlier turns of its run, and `run`, the trace of its run: the run's turns on that request, of its mode, up to it (oldest first, that turn last, without `no_action` turns or `exclude_external_id`), each with its status, action, end step and its calls at the steps of its workflow version (name, `ok`, step; never arguments or text), capped at the newest 20 turns and 50 calls a turn (`truncated` says a cap cut something). Both list top-level calls only: a call nested in another tool call (its `parent_id` names a tool call of the turn, such as a final-action check under `validate`) is left out, while one nested under a model call stays, before the cap. `run` is None for a turn without a run id, from a server that doesn't send it, or when it doesn't parse, and the engine then does exactly what it did without it. The read has no time limit (a run can resume however long ago it stopped), and turns at the same `occurred_at` are ordered by Entrove's id. It needs agent-forge with `POST /activities/latest`; see [Resuming a run](#resuming-a-run) for what the engine does with it.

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

`entrove.redaction` redacts on the agent's side, before anything is sent, with regex patterns and rule-based detectors. It is a few plain functions, which you call on what you send, at the one place your agent sends it: `redact_activity` on each activity before you post it, and `redact_text` on a `search_intents` summary. The clients don't redact for you.

```python
from entrove.redaction import RedactionRefused, redact_activity, redact_text

try:
    client.post_activity(redact_activity(activity))
except RedactionRefused as err:
    print(f"Not sent: {err.field} holds personal data")

intents = client.search_intents(redact_text("Gift card not received for jane@example.com").text)
```

- **What's redacted:** the text fields (`requester`, `ask`, `summary`, `outcome`, `escalation_reason`, `output`, `input_text`), each reference's `system` and `ref`, the path segments, query keys and values and fragment of `request.url` and each reference's `url` (the scheme and host are kept and any `user:password@` is dropped; a redacted part is percent-encoded, so `[email]` becomes `%5Bemail%5D`; a URL over 2048 characters once redacted is sent as its scheme and host), and every key and string in `metadata`. Rules match a normalised copy (NFKC, zero-width characters removed), so full-width digits or a non-breaking space don't hide a number; only what they mask changes, and the rest is sent as you wrote it. Your activity isn't changed: `redact_activity` returns a redacted copy.
- **Ids can't be masked without breaking them,** so if `externalId`, `runId`, `resumedFrom`, `request.id`, a workflow or step id, a tool name or a usage model holds an email, phone, card or IBAN number, or a national id, or `intent`, a workflow or step key or `step.stopReason` holds PII of any kind (read with `_` as a space, so `phone_07700900123` counts; and a run of four or more digits in a stop reason) (a code, date of birth, address, IP or URL too, and digits alone count), `redact_activity` raises `RedactionRefused` (an `EntroveError`) instead of returning a copy, so you don't send it. Its `field` names the field by its API path, such as `request.id`; neither it nor the message includes the value, so it's safe to log. In the other ids, a run of digits alone, such as ticket `12345` or `00012345`, is taken for an id, not a phone or card number, and a UUID is never refused. Enums, machine names (`source`, `action`) and token counts are sent as given.
- **Patterns, always:** emails (domain included), phone numbers, card numbers (Luhn-checked, so order and ticket numbers survive), IBANs (checksum-checked), URLs and IPv4 addresses become `[email]`, `[phone]`, `[card]`, `[iban]`, `[url]` and `[ip]`.
- **Rules, always,** after the patterns, in English, German, French, Spanish and Italian. They need no model and no network, and they're conservative, so they miss what isn't written in a usual form:
  - `[dob]`: a date (`12/03/1985`, `1985-03-12`, `12 March 1985`, `March 12, 1985`, `12 de marzo de 1985`) only within a few words after a birth keyword ("date of birth", "DOB", "born on", "birthday", "Geburtsdatum", "geboren am", "date de naissance", "né le", "fecha de nacimiento", "data di nascita"). Other dates, such as order and delivery dates, are kept.
  - `[id]`: US SSNs, UK National Insurance numbers, French NIRs (key-checked, Corsica included), Italian codici fiscali and Spanish NIFs and NIEs (check characters verified), and passport numbers only after "passport", "Reisepass", "passeport", "pasaporte" or "passaporto". Other national ids aren't caught.
  - `[address]`: a house number next to a street word (`221B Baker Street`, `12 rue de Rivoli`, `Hauptstraße 5`, `Calle Mayor 5`, `Via Roma 10`), with the postcode and town right after it; UK postcodes; US ZIP codes after a state code (`IL 62704`); and 4–5 digit postcodes after "postcode", "zip", "PLZ", "CP", "CAP" or "code postal". "Street Fighter", "via email" and "the main road" are kept: a street needs its number. Drive, Way, Close, Court and Place also need "at", "to" or "address" before them, or a postcode after. A street without a number, or a town on its own, isn't caught.
  - `[code]`: PINs, one-time and verification codes, vouchers, gift card and redemption codes, and passwords after their keyword ("code", "PIN", "OTP", "voucher", "gift card", "password", "Gutscheincode", "mot de passe", "código", "codice", ...): 4–32 letters and digits, which may be grouped (`ABCD-EFGH-JKLM`, `482 910`). Right after the keyword, the value needs a digit in it or capitals; up to six words after it in the same sentence ("The card code printed below is GCSYN-7Q4F-9K2M-X3PL", "your PIN for the new card is 4821"), it needs a digit or capitals grouped by dashes, so "the gift card code is valid" keeps "valid". Without a keyword, a gift card code's shape is enough: three or more dash-separated groups of 3–6 letters and digits, with digits in two groups and letters in two (`AB12-CD34-EF56`); dates, UUIDs, versions and order ids such as `ORD-889214` and `ORD-2026-000123` are kept. Error, status, area, zip and promo codes, code reviews, amounts ("1000 EUR") and the number right after "order", "ticket" or "invoice" are kept too, and so is a long number with no keyword before it, such as a 16-digit order number that fails the Luhn check. `[code]` is the SDK's own placeholder: Entrove's rules never match a placeholder, so it passes through. Ids aren't checked for codes, so an id shaped like one is sent.
- **Then the cut:** text over the server's limit is cut to fit after redaction, ending in `…`, never inside a placeholder. Text more than 64 characters over its limit is cut to that before redaction too, and then loses its last 64 characters as well, so PII split by that first cut isn't sent. `redact_text` runs the same patterns and rules on one string, without a cut. A `Redacted` result's `kinds` names what was found, such as `{"email", "dob"}`.
- **Names aren't masked.** No rule can tell a name from other words, and the SDK has no pluggable redactor or NER model: redaction is regex patterns and rule-based detectors only.
- **Entrove redacts what it receives too,** as the fail-safe, for what you missed, such as names, addresses, dates of birth and ids written in an unusual form. A `pii_redacted` warning on a result means it found something; its message may quote what it found, so don't log it as given. When Entrove's DLP is down it refuses writes with `503 redaction_unavailable`, which the client retries as usual.

### Reading an activity back

`get_activity(external_id)` returns what Entrove has stored for an activity: its `id`, `status`, `mode`, `occurred_at` and `updated_at`, the time a post last wrote to it (a `stale` post doesn't change it). An id nothing was posted under raises `NotFoundError` with code `activity_not_found`.

### Claiming a ticket

When several workers can pick up the same ticket turn, claim it first. `claim()` atomically makes the activity `pending` with a lease, unless another worker's lease is still fresh or the turn has finished, and gives you a handle for the turn:

```python
from entrove import Activity

with client.claim("zendesk:4822:1", lease_seconds=300) as claim:  # a lease longer than a turn takes
    if claim.ok:
        output = run_turn()
        claim.finish(Activity(external_id="zendesk:4822:1", status="done", output=output))
```

- **Run the turn only if `claim.ok`**, which is true when `claim.result` is `claimed`. `held` means another worker's lease is still fresh, and `finished` means the activity is `done`, `handed_over` or `no_action`. On either of those the block should do nothing, and leaving it posts nothing.
- **`claim.finish(activity)`** posts the turn's final activity under the claimed external id, with the claim's token. A plain dict can leave out `externalId`; a different id raises `ValueError`, and a second `finish` raises `RuntimeError`. If another worker's lease holds the turn, the server writes nothing and answers `not_held`: `finish()` raises `ClaimLost`, and leaving the block posts nothing.
- **`claim.renew()`** claims the turn again, atomically, restarting the lease during a long turn. If another worker has taken it over meanwhile, it raises `ClaimLost`: stop the turn there. Call it before any write outside Entrove, such as replying to the customer, so a turn whose lease ran out never writes twice.
- **`claim.release()`** hands the turn back without finishing it: the lease ends now, the activity stays `pending`, and the next worker can claim it at once. It returns a `ClaimRelease`, and the handle is then done: `finish()`, `renew()` and a second `release()` raise `RuntimeError`, and leaving the block posts nothing.
- **If the block raises**, leaving it posts `failed` for the turn, with the claim's token, which records the failure, and the next worker can claim it at once instead of waiting out the lease. The block's exception still propagates; if posting `failed` also fails, that error is only logged, by type, on the `entrove` logger. If it comes back `not_held` (another worker took the turn over), that is logged too and nothing is written.
- **If the block returns after a `finish()` that was rejected or raised** (say, a connection error), leaving it posts `failed` the same way, since the turn ran but may be unrecorded.
- **If the block returns without trying to finish**, leaving it releases the claim, as `release()` does. If the release fails, that error is only logged, by type, on the `entrove` logger, and the turn waits out its lease.
- **After `ClaimLost`** leaving the block posts and releases nothing, since the turn is now another worker's.
- **`claim.activity`** is the activity after the last claim or renewal, the same as `get_activity` returns.

`AsyncEntrove.claim()` works the same way with `async with`, `await claim.finish(...)`, `await claim.renew()` and `await claim.release()`.

A turn is `claimed` when its activity is new, `failed`, or `pending` with no live lease (posted as `pending`, released, or its holder's lease ran out); it is then `pending` under a lease of this claim's `lease_seconds` from now. Another worker's claim is `held` until that lease runs out, however short its own `lease_seconds`. A post never sets or renews the lease: only `renew()` does. `mode=` and `occurred_at=` set those fields when the claim creates the activity, as on a post. Pass the ticket as `request=` (an `ActivityRequest` or a dict, as on an activity) so the claim can be traced to its ticket: `claim()` and `claim_activity()` send it with the claim, and `claim()` also sends it with the `failed` post on exit. Each `claim()` sends its own claim token, which it never exposes, and `renew()` reuses it, so a [retry](#errors-and-retries) after a lost response is still `claimed`.

#### Manual claims

`claim()` is built on `claim_activity()` and `release_claim()`, the low-level calls. `claim_activity()` returns an `ActivityClaim` (`result` and `activity`) and posts nothing else, so a turn you claim with it is yours to renew and to finish with `post_activity`, or to hand back with `release_claim()`. While a claim's lease is live, Entrove writes a post to that activity only if it carries the lease's token: set `claim_token=` on the `Activity` (or `claimToken` in a dict). Without it the item comes back `not_held` and nothing is written. Once the activity is no longer `pending`, its token and lease are cleared.

Entrove stores a claim token with each lease and never returns it. A claim with the current lease's token is `claimed` again and renews it; any other token is `held` while the lease is fresh, and a takeover replaces the token. Pass your own `claim_token=` (1–100 characters of `A-Z`, `a-z`, `0-9`, `.`, `_`, `:` or `-`), one per worker and unit of work, and never share it between workers. Claim again with it to renew the lease, or to check that the turn is still yours before writing outside Entrove:

```python
import uuid

token = uuid.uuid4().hex
if client.claim_activity("zendesk:4822:1", lease_seconds=300, claim_token=token).result == "claimed":
    ...  # part of the turn
    if client.claim_activity("zendesk:4822:1", lease_seconds=300, claim_token=token).result == "claimed":
        ...  # still yours: reply to the customer, then post the final activity
```

Without `claim_token=`, each `claim_activity` call generates its own token and reuses it across that call's own retries, so a lost response the client retries is still `claimed`. A second call without the token is a different claim: it comes back `held` against your own lease, and the turn waits until the lease expires (it never runs twice).

`release_claim(external_id, claim_token=token)` ends the lease held under `token` without finishing the turn. It returns a `ClaimRelease` whose `result` is `released` (the lease has ended; the activity stays `pending` and can be claimed at once), `not_held` (another token holds the lease, there is no live claim, or the activity is `failed`) or `finished` (the activity is `done`, `handed_over` or `no_action`). An id nothing was posted or claimed under raises `NotFoundError`.

### Tool calls

`tools` and `model_calls` let the Evaluator draw a turn as a waterfall: one bar per tool call or model request, placed by when it started and sized by how long it took, grouped by workflow step. `ToolTrace` times them for you on a monotonic clock, as offsets from the turn's start, so send `trace.started_at` as `occurred_at` (the start of the turn) and keep `duration_ms` for the whole turn:

```python
import asyncio

from entrove import Activity, ActivityRequest, ToolTrace


async def get_order(order_id: str) -> dict:
    return {"id": order_id}


async def get_customer(order_id: str) -> dict:
    return {"order": order_id}


async def turn() -> Activity:
    trace = ToolTrace()  # pass started_at= to count from when you picked up the ticket

    async def traced(name: str, call):
        async with trace.call(name, step="find-order"):  # an exception inside records ok=False and propagates
            return await call

    with trace.model_call("claude-sonnet-4-6", step="find-order") as span:
        span.input_tokens, span.output_tokens = 1200, 80  # from the model's response
    await asyncio.gather(traced("get_order", get_order("A1")), traced("get_customer", get_customer("A1")))

    return Activity(
        external_id="zendesk:4821:3",
        status="done",
        request=ActivityRequest(source="zendesk", id="4821"),
        occurred_at=trace.started_at,
        duration_ms=trace.elapsed_ms(),
        tools=trace.calls,
        model_calls=trace.model_calls,
    )


client.post_activity(await turn())
```

- The two lookups ran together, so they show as overlapping bars. Each list is in the order calls started, keeps the first 500 (as many as an activity takes) and warns past that.
- A tool call or model request can have an `id`, and a call made inside another (a tool that runs a sub-agent) names it as `parent_id`. Ids are unique across `tools` and `model_calls`.
- `model_calls` carries each request's timing and tokens; `usage` stays the per-model totals.
- Send only timing, keys and token counts: never tool arguments, results, prompts or error messages.
- Calls without `offset_ms` are drawn end to end in list order.

**Don't send `offset_ms`, `step`, `id`, `parent_id` or `model_calls` until the Entrove server accepts them.** Its `tools` items are strict, so a server without them rejects the activity (`invalid_field`) instead of ignoring the keys.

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
- **The tools** are the ones the agent can call. `parameters` is the tool's JSON Schema from any source: the example uses Pydantic, so no agent framework is needed. A tool with no arguments can leave out `parameters`, but give every tool a `description`: Entrove maps tools onto steps by name and description. `wf.tools` names the tools some step uses, in the order you offered them. That may be fewer than you offered: expose only those to the model (the work tools; always offer your final actions).
- **Final actions** (how the agent ends a turn: ask, reply, hand over) go in the same `tools` with `final=True` (`ToolDefinition(..., final=True)`, sent as `"final": true`; a tool without it is sent exactly as before). Entrove places each on the steps that ask, reply or hand over, so `graph.steps[].tools` names it there and a turn that ends on it can be recorded at that step; it stays the agent's to take at any step, and the prompt never names it. This needs agent-forge #295 deployed: an older server ignores the flag and maps final actions as plain work tools.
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

## Running workflows with `entrove.engine`

`entrove.engine` is an agent-neutral agentic loop: it runs one workflow from `get_workflow` on one unit of work, with the agent's own tools, final-action checks and hooks, on [Pydantic AI](https://ai.pydantic.dev). It is an optional extra, and `import entrove` never loads it:

```sh
pip install 'entrove-sdk[engine]'
```

The engine knows nothing about any domain and makes no network calls of its own: you fetch the workflow with the client and pass the `WorkflowPrompt` to `run_turn`. Everything specific to the agent (its tools, what a unit of work is, where writes go, what gets recorded) stays in the agent, which plugs in through an `AgentProfile`:

```python
from dataclasses import dataclass, field

from pydantic import BaseModel, Field
from pydantic_ai import RunContext
from pydantic_ai.models import Model
from pydantic_ai.usage import UsageLimits

from entrove import AsyncEntrove, AsyncEntroveClient, ToolCall
from entrove.engine import AgentProfile, Check, ExecutionPlan, ToolRegistry, TurnResult, run_turn, stop_turn


@dataclass
class Deps:  # one per turn: what the engine reads and writes, plus what the agent's tools and hooks keep
    text: str
    plan: ExecutionPlan | None = None
    trace: list[ToolCall] = field(default_factory=list)


class Reply(BaseModel):
    """Reply to the requester and end the turn.

    Returns: nothing.
    Side effects: ends the turn; the reply is sent at commit.
    Constraints: never promises a refund; a reply that does is sent back with code `refund`.
    """

    body: str = Field(description="The reply, as the requester will see it.")


class HandOver(BaseModel):
    """Hand the ticket to a person and end the turn.

    Returns: nothing.
    Side effects: ends the turn.
    Constraints: none.
    """

    reason: str = Field(description="Why, as a snake_case code.")


TOOLS: ToolRegistry[Deps] = ToolRegistry()


@TOOLS.tool()
async def get_order(ctx: RunContext[Deps], order_id: str) -> str:
    """Look up an order's delivery status.

    Returns: `pending`, or `delivered` once the carrier has delivered it.
    Side effects: none.
    Constraints: none.

    Args:
        order_id: The order's id, as the requester gave it.
    """
    return "delivered"


# A final action: a Pydantic model the model fills in, its name the activity's `action`, and the activity's status.
# A reply waits for the requester: the step's stop reason once it is committed (a handover's is `handed_over`).
TOOLS.register_terminal("reply", Reply, status="done", stop_reason="awaiting_reply")
TOOLS.register_terminal("hand_over", HandOver, status="handed_over")


async def no_refunds(ctx, plan, output):
    promised = isinstance(output, Reply) and "refund" in output.body
    yield Check("no_refund", "refund" if promised else None, "Don't promise a refund." if promised else "")


async def nothing(*args) -> None: ...


async def record(deps: Deps, result: TurnResult) -> None:
    if isinstance(result.terminal, Reply):
        result.activity.output = result.terminal.body  # the agent decides what of the model's text to keep


profile = AgentProfile(
    name="support",
    registry=TOOLS,
    prompt=lambda deps: [deps.text],  # facts only: the workflow's prompt is the model's only instructions
    final_action_checks=no_refunds,
    enforce=nothing,
    commit=nothing,  # send the reply here
    record=record,  # the claim below posts the activity, or `failed` if the turn raises
    fallback_action=lambda code: HandOver(reason=code),
    usage_limits=UsageLimits(request_limit=10),
)


async def handle(entrove: AsyncEntroveClient, external_id: str, text: str, model: Model) -> None:
    async with entrove.claim(external_id, lease_seconds=300) as claim:
        if not claim.ok:
            return
        deps = Deps(text)
        intents = (await entrove.search_intents(text)).intents  # in practice, a summary without personal details
        if intents:
            workflow = await entrove.get_workflow(intents[0].id, tools=TOOLS.manifest())
            result = await run_turn(workflow, deps, external_id=external_id, profile=profile, model=model)
        else:
            result = await stop_turn("no_intent", deps, external_id=external_id, profile=profile)
        await claim.finish(result.activity)


await handle(AsyncEntrove(), "zendesk:4822:1", "My gift card never arrived.", model)
```

**What the agent implements.** Per-turn deps: any object with `plan: ExecutionPlan | None` and `trace: list[ToolCall]`, new for each turn. A `ToolRegistry` of its tools (`@registry.tool()`, on an `async def` taking `ctx: RunContext[Deps]` and reading only `ctx.deps`) and final actions (`register_terminal(name, output, status=..., stop_reason=None)`, where `name` is a valid activity `action`, `status` is the activity's status when the turn ends on it, and `stop_reason` the step's stop reason once the turn commits it, `handed_over` by default for a `handed_over` status and none otherwise; an `AgentProfile` whose registry has none raises `ValueError`). `TOOLS.manifest()` is the `list[ToolDefinition]` to pass to `get_workflow`: the tools and the final actions (`final=True`, each described by its output model's docstring and JSON schema, as the model sees it), sorted by name. Entrove places the final actions on steps, so a turn that only asks, replies or hands over is recorded at a step; they are still always offered, and only the mapped tools are. It needs agent-forge #295 (an older server would map final actions as work tools): against one, pass `manifest(final_actions=False)`. A final action's step never goes back: the first step listing it at or after where the turn is; if only an earlier step lists it, the turn stays where it is (a resumed turn still choosing its path keeps the earlier end step). And an `AgentProfile`:

| Field | What it is |
|---|---|
| `name`, `registry` | The agent's name and its `ToolRegistry`. |
| `prompt(deps)` | The unit of work as the user message. Facts only: the workflow's `prompt` is the model's only instructions. |
| `final_action_checks(ctx, plan, output)` | An async generator that yields one `Check(name, code=None, reason="")` per check on a proposed final action. They gate the final action before anything is committed; they don't validate the plan, whose problems are `interpret`'s `notes` and `stop_turn`. A check with a `code` fails: its `reason` goes back to the model and the code is recorded as a veto. |
| `enforce(deps, plan, result)` | Async. Runs after the final-action checks and can't reject. It may replace `result.terminal`. |
| `commit(deps, plan, result)` | Async. Makes the writes. |
| `record(deps, result)` | Async. Completes `result.activity` and stores or sends it. It also runs for a turn that failed before `commit` returned, with the activity `failed`. |
| `fallback_action(code)` | The final action when the run can't end on its own. `code` is `step_cap`, a `Refusal`'s code, the last rejected response's failed checks' codes joined by commas, `output_retries` (the model kept replying in plain text or with arguments no final action accepts), `content_filter`, `output_token_limit`, or the reason `stop_turn` was given. |
| `usage_limits` | Pydantic AI `UsageLimits` for the loop. Reaching them ends the turn as `fallback_action("step_cap")`. |
| `summary_model`, `summary_timeout`, `summary_failure_timeout`, `summary_max_tokens` | Optional. A Pydantic AI model that writes the activity's `step_summaries` (see below), within a timeout (20 s by default, 5 s on a failed turn) and an output token cap (1024). Left `None`, no summary is written. |

What the hooks decide beyond the final action (proposals, writes made, skips) is the agent's to keep on its deps. `await traced_step(deps, func, *args)` traces one of the agent's own steps that is not a tool, such as an intake step; to run a registered tool that way, pass `HarnessContext(deps)` as its `ctx`.

**The turn's clock.** The turn starts at `deps.now` if the deps have that (an aware `datetime`, such as when the ticket was picked up), else at the first `traced_step` or at `run_turn`, whichever is first. The engine keeps the turn's clock privately on the deps (an attribute it adds, or by id for deps that take none), so intake steps traced before `run_turn` and the loop's calls share one clock. Each traced call gets an `id` unique in the turn (`t1`, `t2`, ...), and a call traced while another runs is nested under it (`parent_id`). `deps.trace` is in start order: a call is in it from its start and completed when it ends. Besides the agent's `traced_step` calls and the model's tool calls, the engine traces each pass of the final-action checks as `validate` (with the final action's step; each check is a call nested under it, one pass per proposed final action) and the commit hook as `commit` (no step, so it shows as wrap-up; `traced_step` calls inside it nest under it).

**The agent's own model calls.** The loop's model requests are timed for you. A model the agent calls itself, inside `traced_step` or a tool (an intake classifier, a summary, a model-backed tool), shows only as the enclosing call's bar unless you wrap it: `agent.run(prompt, model=traced_model(model))`. Each request then becomes one of the turn's `model_calls`, nested under the call it ran in (`parent_id` is that call's `id`, with its `step`), with its tokens and on the same clock. The current call is held in a context variable while it runs, so concurrent tool calls each parent their own requests, and outside a traced call `traced_model` passes requests through without recording, so it is safe anywhere. Loop and wrapped requests share the 500 cap; `traced_model`'s own frames are left out of `error_frames`. An agent that builds its own activity (such as when intake fails before `run_turn`) gets the model calls recorded so far from `turn_model_calls(deps)`: in start order, at most 500, with `parent_id` dropped where the parent isn't in `deps.trace`'s first 500, and `[]` if nothing started the turn's clock. It doesn't end the turn.

**How a turn runs.** `await run_turn(workflow, deps, external_id=..., profile=profile, model=model)` returns a `TurnResult`: the turn's `activity`, an `Activity` under `external_id`, and `terminal`, the final action it ended on. An invalid `external_id` raises `ValueError` before anything runs.

1. **Interpret.** `interpret(workflow, registry)` makes an `ExecutionPlan`. Of the workflow's mapped `tools`, only those the agent has are in play, and `steps` holds the graph's steps in order, each with the tools in play it lists. A tool can be listed by several steps, so a call serves the step the turn is at: `plan.step_for(tool, reached)`, where `reached` is the step of the turn's most recent stepped call, takes the first step listing the tool at or after `reached`, else the last one before it (with nothing reached, the first). A tool the current step and an earlier one both list stays in the current step, repeated calls stay put, and after a loop back to an earlier step the calls resolve from there. Mapped tools the agent doesn't have, and steps with no tool, become `notes` (`unknown_tool:<name>`, `tool_missing:<step>`). Every final action is always in play, mapped or not: they are how a turn ends, so the loop can always end on its own, even when nothing was mapped.
2. **Loop.** A Pydantic AI agent runs with the workflow's prompt as instructions, the plan's tools (scoped and traced to their step) and its final actions as output tools. A proposed final action goes through `final_action_checks`; failed checks go back to the model at most twice across all final actions (a response with several failing final actions is one try, and its vetoes count once), then the turn ends as `fallback_action` with the last failure's codes. Once a final action passes, nothing else the model asked for in that response runs. A run that stops for another reason ends as `fallback_action` with that reason's code (see `fallback_action` above); a provider error still fails the turn. A tool that raises `Refusal(code, reason)` gets the reason back as a retry, and once its retries run out the turn ends as `fallback_action(code)`.
3. **No loop.** When the plan stops, or there is no workflow (`await stop_turn(reason, deps, profile=profile)`), the turn ends as `fallback_action(reason)`, checked once by `final_action_checks`.
4. **After the loop.** `enforce`, then `commit`, then `record`. Once `commit` has returned, the writes are made and nothing makes the turn `failed`: if building its `tools` and `duration_ms` fails, the error is logged by type and the activity recorded without them, and if `record` then raises, its error is logged by type and raised as it is.
5. **Failure.** Any other exception records the turn as `failed`, with the step it failed at, the usage so far and, in `metadata`, `error_type` and `error_frames` (up to 20 stack frames as `file:line:function`, innermost last: the frames inside pydantic-ai, pydantic, httpx and asyncio are left out except the one that raised, so the agent's own frames stay in; never the message), then raises `TurnFailed` from it, whose `result` is the recorded one.

The engine fills in the activity: `status` and `action` from the final action (`no_action` and no action for a final action the registry doesn't name, which only `enforce` or `fallback_action` can return), `workflow` (`workflow_ref()`), `step` (the workflow step of the most recent stepped call, with whether the turn finished it: see below), `run_id` (the `external_id`, unless the turn resumes a run: see below), `occurred_at` (the turn's start), `tools` (the trace in start order: each call's name, ok, workflow `step`, `offset_ms` from the turn's start and `duration_ms`, never arguments or errors), `model_calls` (one per model request: its offset, duration, tokens and the step the turn had reached), `usage` (one `ModelUsage` per model) and `duration_ms` (from the turn's start up to the step summary, if any). As [Tool calls](#tool-calls) says, these timing fields need a server that accepts them. Its `metadata` gets `vetoes` (the failed checks' codes, without any `:detail`) and `workflow_notes` when there are any. The hooks add the rest, such as `output`, `ask`, `summary`, `mode` and their own `metadata` keys, merged into the engine's. `terminal` holds the model's own text, so the agent decides what of it goes in `output`.

**Where the turn stopped.** On a turn with a step, the engine sets the step's `completed` and `stop_reason`. Once `commit` has returned for the final action the loop chose (it passed its checks), the step is `completed`, with that final action's registered `stop_reason`. If `enforce` put another final action in its place, the step isn't completed, with `stop_reason` `checks_failed`. A turn that ended as `fallback_action` didn't complete it, and its `stop_reason` says why: `step_cap`, `content_filter`, `output_token_limit` and `output_retries` as they are, `refused` for a `Refusal`, and `checks_failed` for failed final-action checks. A turn that raised didn't complete it either, with `stop_reason` `error`. `stop_turn` and a turn with no step send neither. The engine overwrites what `enforce` or `commit` set on the step, so adjust it in `record`, before it posts the activity (for example, when `commit` only drafted the question).

**Step summaries.** Opt in with `summary_model`, and after commit the engine asks that model, once per turn, for one or two plain sentences per workflow step the turn visited: what the agent did there and why (`step_summaries`, one `StepSummary(step, text)` per step in visit order, at most 300 characters each). The model sees, per step, the step's workflow description, its calls (name, ok, duration) and that step's slice of the loop's messages and tool results, plus the request. The prompt is the SDK's: it asks for the agent's actions and reasons and never to quote the customer or copy identifiers. The text is still model-written, so the redacting client redacts it before sending, as it does `output`. It runs on failed turns too, but only when the turn visited a workflow step, and with the shorter `summary_failure_timeout` so recording the failure isn't held up. `duration_ms` is the turn up to the summary; the summary is timed separately, so its bars draw past the end of the turn. It's traced as a step-less `summarize_steps` call (wrap-up) with its requests nested under it, and its tokens count toward `usage`. A failure or timeout leaves `summarize_steps` failed and no `step_summaries`; it never fails the turn.

**Tool docstrings.** A tool's docstring and parameter descriptions are what the model reads and what Entrove maps workflow steps against, so write them for the model, as `get_order` above does: one sentence on what it does, then `Returns:` (the format and every outcome value), `Side effects:` (turn state it records, whether it proposes a write sent at commit or ends the turn, or `none`), `Constraints:` (the rules a call must follow, or `none`) and `Args:` (every parameter is required to have a description; for an enum, describe every value with a `oneOf` of `const` and `description`). Don't say when to use the tool: that is the workflow's job. A tool's code checks its declared rules and refuses with `ModelRetry`, or with `Refusal(code, reason)` when running out of retries should end the turn as `fallback_action(code)` rather than fail it. Anything the model must never choose is a plain function, not a tool: every registered tool is in the manifest.

### Resuming a run

A turn can pick up where the request's previous turn stopped, instead of starting the workflow again. Read that turn with `latest_activity`, fetch the workflow at the version its run is pinned to, and let `decide_resume(latest, workflow)` apply the rule; pass its `Resume` to `run_turn(..., resume=resume)`:

```python
from entrove import ActivityRequest, AsyncEntrove, AsyncEntroveClient, ToolDefinition, WorkflowPrompt
from entrove.engine import Resume, decide_resume


async def where_to_start(
    entrove: AsyncEntroveClient, ticket: ActivityRequest, external_id: str, intent_id: str, tools: list[ToolDefinition]
) -> tuple[WorkflowPrompt, Resume]:
    """The workflow to run, and where in it, for the turn just claimed as `external_id` (of the same mode)."""
    latest = await entrove.latest_activity(ticket, mode="live", exclude_external_id=external_id)
    pinned = latest.pinned_workflow if latest else None
    workflow = None
    if pinned and pinned[0] == intent_id:  # intake found the new input is still about the same thing
        workflow = await entrove.get_workflow(pinned[0], tools=tools, version=pinned[1])
    resume = decide_resume(latest, workflow, mode="live")
    if workflow is None or resume.start == "fresh":  # a fresh run takes the newest published version
        workflow = await entrove.get_workflow(intent_id, tools=tools)
    return workflow, resume


ticket = ActivityRequest(source="zendesk", id="4822")
workflow, resume = await where_to_start(AsyncEntrove(), ticket, "zendesk:4822:2", "gift-card-not-received", [])
assert resume.start == "fresh" and resume.reason == "no_earlier_turn"
```

The earlier turn's end step, whether the engine completed it and `resumable` decide, not its status: an ask recorded `done` with `completed` and `awaiting_reply` resumes. The exceptions are a `pending` turn (in flight) and a `cancelled` one (its run was stopped from the platform), which is never resumed, whatever `resumable` says.

| The earlier turn | `Resume.start`, `reason` | What `run_turn` does |
|---|---|---|
| Completed its end step, which has outgoing paths | `after`, `completed` | Starts at the next step. With one unconditional path, the turn is at that step from the start; with several or conditional ones, the model is told the step keys to choose from, and a call resolves to the first of them that lists its tool. If the turn settles on none of them (no stepped call, as when its final action is listed by no step), the earlier turn's end step is recorded again, completed, so the next turn chooses again, but always with this turn's own stop reason: a fallback's (such as `content_filter`), `checks_failed` when `enforce` replaced the chosen action, or the chosen action's registered one, and none when it has none. So whether the run can resume follows why this turn stopped, never the earlier turn's reason. Only a turn that raised keeps the earlier step as it was. Earlier steps aren't redone. |
| Didn't complete its end step | `reenter`, `incomplete` | Carries on in that step. Of the calls to the agent's tools that turn made there (`step_calls`: the previous turn's only), the model is told, once each by name, which succeeded and must not be made again, and which only failed and may be retried if the step still needs them. With the run's trace, a call that succeeded earlier in the run's current stay in this step (earlier turns that stopped there without completing it, since the run last came to it) counts as done too A run cut by a cap falls back to the latest turn's `step_calls`. |
| Completed its end step, which has no outgoing paths | `fresh`, `flow_finished` | A new run from the entry step. |
| `cancelled`: its run was stopped from the platform | `fresh`, `cancelled` | A new run, told about the earlier turn as below. |
| Not `resumable`; no step; no workflow; another intent or workflow; another version; a step the workflow doesn't have | `fresh`, `not_resumable`, `no_step`, `no_workflow`, `other_workflow`, `version_mismatch`, `unknown_step` | A new run, told the earlier turn's status, end step, workflow key, whether it completed it, its stop reason and action. |
| None, still `pending` (another turn in flight), or of another mode than `mode` | `fresh`, `no_earlier_turn`, `in_flight`, `other_mode` | Exactly a turn without `resume`. |

A resumed turn's activity copies the earlier turn's `run_id` (its `external_id` when it has none) and sets `resumed_from` to the earlier `external_id`; a fresh one starts its own run. A resumed turn must run the version its run is pinned to: any other raises `ValueError` before the turn starts. What the model is told is the SDK's own short text, added to the workflow's instructions, with only ids and codes from the earlier activity (step keys, tool and action names, stop reasons), never stored text. Final-action checks, enforce, commit, fallbacks and the step's `completed` and `stop_reason` work exactly as in any turn. `latest_activity` skips `no_action` turns, and a turn whose final action the registry doesn't name (only `fallback_action` or `enforce` can return one) is recorded `no_action`: keep `fallback_action` a registered final action, or a turn that wrote something and then fell back is invisible to the next turn. Shadow turns resume only from shadow ones and live from live: pass the new turn's `mode` to both `latest_activity` and `decide_resume`. With the earlier turn's `run`, the model is also told the run's turns so far (the newest 10), oldest first: each one's status, action, end step and stop reason, and, by step, which calls to the agent's own tools succeeded or failed (the engine's spans such as `validate` are left out, at most 20 a turn). After a completed step it is told that calls which already succeeded are done unless the step needs them anew; a fresh turn gets the trace as context only. Every value is an id or code, filtered as the rest of the text. A turn that stops before any stepped call (a fallback) records the step it started at, the entry step or where it resumed, never the fallback action's step. A resumed turn never goes back before where it started: the model is still offered every tool, and a call in a step that is neither a start step nor reachable from one along the workflow's paths is traced under that step, but the turn stays where it was, so its recorded step is its start (or, while choosing, the earlier end step, as above). A loop back the workflow has still counts. A final action never takes it back either (see `manifest()` above).

## Errors and retries

API, network and configuration errors raise a subclass of `entrove.EntroveError`. Invalid arguments, such as a malformed `Activity` or an empty batch, raise `ValueError` (pydantic's `ValidationError` is one).

| Exception | When |
|---|---|
| `BadRequestError` (400) | Invalid body, e.g. not 1 to 100 activities; see `.details` |
| `AuthenticationError` (401) | Missing, unknown or revoked key |
| `PermissionDeniedError` (403) | The key lacks the scope |
| `NotFoundError` (404) | `activity_not_found`, or an unknown intent, workflow or version; see [Workflow errors](#workflow-errors) |
| `ConflictError` (409) | `workflow_not_published` |
| `PayloadTooLargeError` (413) | Body over 1 MB |
| `RateLimitError` (429) | `.code` is `rate_limited` or `quota_exceeded`; `.retry_after` in seconds |
| `InternalServerError` (5xx) | Server error, including 503 `intent_search_unavailable` (search is down) and `tool_mapping_unavailable` (the tool mapping failed or took over a minute) |
| `APIConnectionError` / `APITimeoutError` | No response |

Every `APIStatusError` carries `.status_code`, `.code` and `.request_id`. Quote the request id when reporting a problem.

The client retries connection errors, timeouts, 5xx responses and `rate_limited` up to `max_retries` times (default 2). It honours `Retry-After` up to 60 seconds and backs off with jitter otherwise. It never retries `quota_exceeded` or other 4xx errors. Retrying is safe: activities upsert by `external_id`, a retried claim reuses its claim token, a retried release can only end the same lease (after a lost response it may come back `not_held`), and `get_activity`, `search_intents` and `get_workflow` change nothing.

```python
from entrove import Entrove

client = Entrove(max_retries=5, timeout=30)
```

Each retry is logged at `INFO` on the `entrove` logger, with the error and its request id.

## Testing

`entrove.testing.FakeEntrove` has the same methods as `Entrove`, but sends nothing. It builds each request body exactly as `Entrove` would and records it. Posts upsert by `externalId` as the API does: `created` for a new id, `updated` for a known one, and `stale` (leaving it unchanged) for a `pending` or `failed` after a final status. `get_activity` returns what is stored, or raises `NotFoundError`. Only `status`, `mode` and `occurredAt` are kept; nothing else is stored or merged.

```python
from entrove.testing import FakeEntrove

fake = FakeEntrove()
my_agent.run(entrove=fake)
assert fake.posted[-1]["status"] == "done"  # activities in API (camelCase) field names
assert len(fake.batches) == 1  # one entry per post call
```

Set `fake.error` to an exception to make the next call raise it, or `fake.result` to an `ActivityBatchResult` to make the next post return it without storing anything (to test how your code handles rejected items, say). `fake.me_calls` counts `me()` calls. `entrove.testing.AsyncFakeEntrove` does the same for `AsyncEntrove`.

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

`claim()`, `claim_activity()`, `release_claim()` and posts follow the API's lease rule against `fake.activities`, with time from `fake.clock`: a winning claim stores its token and a lease of its own `lease_seconds`, another token is `held` until that lease runs out, a post neither sets nor renews a lease, a post without the live lease's token is `not_held`, and an activity posted as `pending` or released has no lease and is claimable at once. `fake.claims` and `fake.releases` record each claim and release sent, and `fake.posted` shows a claim's final or `failed` posts. To test that your agent skips a turn another worker holds, claim it under that worker's token first; to test a takeover, claim it with the clock set back:

```python
from datetime import UTC, datetime, timedelta

from entrove.testing import FakeEntrove

fake = FakeEntrove()
fake.claim_activity("zendesk:4822:1", lease_seconds=300, claim_token="other")  # another worker holds the turn
assert fake.claim_activity("zendesk:4822:1", lease_seconds=300).result == "held"

fake.clock = lambda: datetime.now(UTC) - timedelta(minutes=10)
fake.claim_activity("zendesk:4823:1", lease_seconds=300, claim_token="other")  # a claim abandoned 10 minutes ago
fake.clock = lambda: datetime.now(UTC)
assert fake.claim_activity("zendesk:4823:1", lease_seconds=300).result == "claimed"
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
