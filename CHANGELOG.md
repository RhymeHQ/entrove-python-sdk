# Changelog

## 0.3.0 (unreleased)

- `entrove.redaction`: redact PII on the agent's side before it is sent. `RedactingEntrove` and `AsyncRedactingEntrove` take the same arguments as `Entrove` and `AsyncEntrove`, plus `redactor=`. Every post (`post_activity`, `post_activities`, `post_all`) sends a redacted copy of each activity, and `search_intents` sends a redacted summary. Emails, phone numbers, card numbers, IBANs, URLs and IPv4 addresses in the text fields (including `input_text`), reference `ref`s, `metadata` strings and the summary become placeholders such as `[email]`. A `redactor` then masks the rest in one call per batch, and text is cut to the server's limits last. If it fails, activities are sent without `requester`, `ask`, `output` and `input_text`, and `search_intents` raises the new `RedactionUnavailable` (an `EntroveError`). `GoogleDlpRedactor` and `AsyncGoogleDlpRedactor`, in the new `dlp` extra (`pip install 'entrove-sdk[dlp]'`, which adds `google-auth`), use Google Cloud DLP in the agent's own project and region with Application Default Credentials, and the same info types and placeholders as Entrove's fail-safe (`[name]`, `[address]`, `[dob]`, `[id]`, ...). The location must be a region, never `global`; `from_env()` reads `ENTROVE_DLP_PROJECT` and `ENTROVE_DLP_LOCATION`. Without a redactor only patterns run, which is logged once at `INFO`. A failed redactor, a `pii_redacted` warning from the server and a batch dropped after its retries are logged at `WARNING` on the `entrove.redaction` logger, with ids, codes, kinds and error classes only. `redact_text`, `redact_activity` and the `Redactor` and `AsyncRedactor` types are exported too. Replaces the `rhyme-redaction` package from agent-python-template.

## 0.2.0 (2026-12-02)

- Renamed to Entrove: the package is `entrove-sdk`, imported as `entrove`, with `Entrove`, `AsyncEntrove`, `EntroveClient`, `AsyncEntroveClient`, `EntroveError`, `FakeEntrove` and `AsyncFakeEntrove`. The environment variables are `ENTROVE_API_KEY` and `ENTROVE_BASE_URL`, the logger is `entrove` and the User-Agent is `entrove-python/<version>`. `RHYME_*` variables still work with a `DeprecationWarning`. `rhyme-sdk` 0.2.0, its last release before it is archived, is a deprecated package that installs `entrove-sdk` (any 0.x from 0.2.0) and a `rhyme` alias for it, so `pip install -U rhyme-sdk` keeps old code working (`import rhyme` and the old names, with a `DeprecationWarning`). The alias will be removed in a later release. See the README's migration steps.
- `search_intents` and `get_workflow` on `Entrove` and `AsyncEntrove`, for `POST /intents/search` and `POST /intents/{intentId}/workflow`. Both need a key with the `workflows:read` scope. `get_workflow` takes its own `timeout=` (90 s by default), since the first call for a new workflow version or tool list can take about a minute.
- The summary for `search_intents` goes in the language of the agent's documents and workflows (English for now). The server searches it as given and never translates it.
- New types: `ToolDefinition` for the tools an agent offers (`description` and `parameters` optional); `IntentSearchResult`, `Intent` and `IntentWorkflow` (the published `key` and `version` serving an intent); `WorkflowPrompt`, whose `workflow_ref()` links an activity to the version that ran, with its `WorkflowVersion` (`published`, or `superseded` when pinned), `WorkflowGraph`, `WorkflowStep` (with `handover_roles` and `missing_action`), `AgentRule`, `StepRule` and related models. New constants `WORKFLOW_TIMEOUT`, `MAX_INTENT_RESULTS` and `MAX_TOOLS`.
- `ConflictError` for a 409, such as `workflow_not_published`.
- `FakeEntrove` and `AsyncFakeEntrove` take `intents=` and `workflows=`, record `intent_searches` and `workflow_requests`, and return `intent_search_result` from the next search if set. They also work in `with` / `async with` blocks, as the clients do.
- New activity field `input_text`: the requester's message(s) the turn answered, PII-redacted by the agent, for review in the Evaluator. Clear it with `None`.
- Breaking for third-party implementations of `EntroveClient` and `AsyncEntroveClient`: the protocols gain `search_intents` and `get_workflow`.
- New activity field `mode` (`ActivityMode.LIVE` or `ActivityMode.SHADOW`), set once. A shadow activity records what the agent would have done; it stays out of Live Activity and is reviewed in the Evaluator.

## 0.1.1 (2026-11-09)

- New activity status `no_action` (`ActivityStatus.NO_ACTION`), for a turn where the agent decided to do nothing.

## 0.1.0 (2026-11-05)

- First release: `Rhyme` and `AsyncRhyme` clients for `GET /me` and `POST /activities`, built on HTTPX2. Typed models, retries with `Retry-After`, `post_all` for posting any number of activities in batches, `rhyme.testing.FakeRhyme` and `AsyncFakeRhyme`, and the `RhymeClient` and `AsyncRhymeClient` protocols that the real and fake clients satisfy.
- Models refuse an explicit `None` on fields the API can't store as null, and integers above 2³¹−1.
- `post_all` splits a batch the API refuses as too large or invalid and returns any single activity it will never accept in `dropped`. On any other error it raises `PostAllError` with the batches already posted and the activities still unsent.
- A malformed response body (including a `post_activity` response without exactly one result) raises `RhymeError` instead of a pydantic error or `IndexError`; a malformed `retryAfter` is ignored. Retries are logged on the `rhyme` logger.
