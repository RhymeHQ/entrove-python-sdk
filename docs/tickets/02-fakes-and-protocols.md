# 02 — Fakes and protocols

Agents type their code against `RhymeClient` / `AsyncRhymeClient` and test with `FakeRhyme` / `AsyncFakeRhyme`. Both need the new methods.

## Protocols

Add `search_intents` and `get_workflow` to `RhymeClient` (`_client.py`) and `AsyncRhymeClient` (`_async_client.py`) with the exact signatures from 01 (including `get_workflow`'s `timeout`).

## Fakes (`src/rhyme/testing.py`)

`_Recorder` gains:

| Attribute | Purpose |
|---|---|
| `intents: list[Intent]` | The agent's intents. Constructor keyword `intents=`, default `[]`. `search_intents()` returns all of them with `strategy="all"` (as the API does up to 20), unless `intent_search_result` is set |
| `intent_search_result: IntentSearchResult \| None` | Returned by the next `search_intents()` instead, to script a `hybrid` result |
| `workflows: dict[str, WorkflowPrompt]` | What `get_workflow(intent_id, …)` returns, keyed by intent id. Constructor keyword `workflows=`, default `{}` |
| `workflow_requests: list[dict[str, Any]]` | One entry per `get_workflow` call: `{"intentId": …, "tools": [… API field names …], "version": …}`, built exactly as the real client would build the body |
| `intent_searches: list[dict[str, Any]]` | One entry per `search_intents` call: `{"summary": …, "limit": …}`, as the real client would send it |

- A `get_workflow` for an intent not in `workflows` raises `NotFoundError(code="intent_not_found")`, as the API would.
- The fake returns the scripted `WorkflowPrompt` as is. It doesn't map tools: a test scripts the `tools` and `graph` it wants, including a `handover` step.
- `error` (raise on the next call) applies to the new methods too.
- The fake validates `tools` with the same client-side checks as the real client (shared builder from 01), so a test catches a bad tool list.
- The module docstring and the class docstrings mention the new attributes.

## Tests (red first)

- `tests/test_protocol.py`: `Rhyme`, `AsyncRhyme`, `FakeRhyme` and `AsyncFakeRhyme` satisfy the updated protocols (pyright and a runtime assignment check, as the existing tests do).
- `tests/test_testing.py`: `search_intents` returns all scripted intents with `strategy="all"`, or the scripted result, and records each search; `get_workflow` records the request in API names and returns the scripted prompt; an unknown intent raises `NotFoundError`; `error` raises on the new methods; a bad tool list raises `ValueError`.
