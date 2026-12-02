# Changelog

## 0.3.0 (unreleased)

- Tool call waterfall. `ToolCall` gains `offset_ms` (from the activity's `occurred_at`), `step`, `id` and `parent_id`; the new `ModelCall` and `Activity.model_calls` (up to 500) time each model request, with its own token counts. `ModelCall` refuses `cached_input_tokens` above `input_tokens`; `step`, `id` and `parent_id` are 1–200 characters. `Activity` refuses ids repeated across `tools` and `model_calls` and a `parent_id` naming no call in them. `occurred_at` now means the start of the turn, with `duration_ms` the whole turn.
- `ToolTrace` records them: `trace.call(name, step=...)` and `trace.model_call(model, step=...)` time a block (`with` or `async with`, concurrency-safe) on a monotonic clock from `trace.started_at`, record `ok=False` when the block raises, and keep the first 500 of each (as many as the server takes) with a warning.
- **Don't send the new fields to a server that predates them**: it rejects the activity rather than ignoring them. Wait until agent-forge's waterfall contract is deployed.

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
