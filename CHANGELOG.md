# Changelog

## 0.3.0 (unreleased)

- `claim(external_id, lease_seconds=..., mode=None, occurred_at=None)` on `Entrove` (`with`) and `AsyncEntrove` (`async with`), so workers sharing tickets run each turn once. It yields a `Claim` (`AsyncClaim`) with `result`, `activity` and `ok`. Run the turn only if `ok`, then `finish(activity)` posts the final activity under the claimed external id, and `renew()` re-claims under the claim's own token (generated per `claim()`, never exposed) to restart the lease, raising the new `ClaimLost` if another worker took the turn over. A claimed turn that the block doesn't finish, because it raised or returned, is posted as `failed` on exit, unless the claim was lost. The block's own exception always propagates. See "Claiming a ticket" in the README.
- `claim_activity(external_id, lease_seconds=..., mode=None, occurred_at=None, claim_token=None)` on `Entrove` and `AsyncEntrove`, for `POST /activities/{externalId}/claim`. The low-level call under `claim()`: it atomically makes the activity `pending` with a lease, and returns an `ActivityClaim`, whose `result` is `claimed` (the turn is yours), `held` (another worker's lease is fresh) or `finished`, and whose `activity` is the activity after the claim. `lease_seconds` is 1 to `MAX_LEASE_SECONDS` (86,400). A claim with the current lease's `claim_token` renews it, a different token is `held` while the lease is fresh, and a takeover replaces it. Without one, each call generates a token and reuses it across its own retries, so a retry after a lost response is still `claimed`. See "Claiming a ticket" in the README.
- `get_activity` on `Entrove` and `AsyncEntrove`, for `GET /activities/{externalId}`: the stored activity as a `StoredActivity` (`id`, `status`, `mode`, `occurred_at` and `updated_at`), or `NotFoundError` (`activity_not_found`).
- `FakeEntrove` and `AsyncFakeEntrove` now upsert posted activities by `externalId`, as the API does: `created`, `updated`, or `stale` for a `pending` or `failed` after `done`, `handed_over` or `no_action`. They serve `get_activity`, `claim_activity` and `claim` (including the claim-token rule) from `fake.activities`, stamping `updated_at` from `clock=`, and record each claim in `fake.claims`. A scripted `result` is returned without storing anything. Code that asserted every post comes back `created` may need updating.
- Breaking for third-party implementations of `EntroveClient` and `AsyncEntroveClient`: the protocols gain `get_activity`, `claim_activity` and `claim`.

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
