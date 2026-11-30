# 01 — Types and client methods

Add the models and the `search_intents` / `get_workflow` methods to `Rhyme` and `AsyncRhyme`. The contract is in [00-overview.md](00-overview.md).

## Types (`src/rhyme/types.py`)

Request models extend `_Request` (camelCase aliases, `extra="forbid"`). Response models extend `_Response` (`extra="allow"`). Enum-like response fields are `str` (00, Decisions).

| Model | Kind | Fields |
|---|---|---|
| `ToolDefinition` | request | `name` (the `ToolCall.name` pattern), `description: str` (≤ 2000), `parameters: dict[str, Any]` (a JSON Schema object; the validator checks it's a dict and ≤ 16 KB once serialised) |
| `WorkflowVersion` | response | `key`, `version: int`, `version_id`, `status`, `name: str \| None` |
| `Intent` | response | `id`, `name`, `description` (default `""`), `workflow: WorkflowVersion \| None`, `score: float \| None` |
| `IntentSearchResult` | response | `request_id`, `strategy`, `total_intents: int`, `translated: bool` (default False), `intents: list[Intent]` |
| `IntentRef` | response | `id`, `name` |
| `WorkflowRule` | response | `text`, `strength` |
| `WorkflowSystem` | response | `name`, `access` |
| `WorkflowEdge` | response | `to`, `kind`, `condition: str \| None` |
| `WorkflowStep` | response | `key`, `position: int`, `description`, `executor: str \| None`, `mode: str \| None`, `stage: str \| None`, `systems: list[WorkflowSystem]`, `rules: list[WorkflowRule]`, `tools: list[str]`, `handover: str \| None`, `next: list[WorkflowEdge]` |
| `WorkflowSlot` | response | `key`, `type`, `values: list[str] \| None`, `description` (default `""`) |
| `WorkflowGraph` | response | `entry_step`, `rules: list[WorkflowRule]`, `slots: list[WorkflowSlot]` (default `[]`), `steps: list[WorkflowStep]` |
| `WorkflowPrompt` | response | `request_id`, `intent: IntentRef`, `workflow: WorkflowVersion`, `prompt`, `prompt_format`, `prompt_version`, `mapping_version`, `tools: list[str]`, `graph: WorkflowGraph`, `warnings: list[ItemWarning]` |

- `WorkflowPrompt.workflow_ref() -> WorkflowRef`: the `WorkflowRef(key=…, version=…)` to put on the turn's `Activity`, so the activity links to the exact version that ran.
- `WorkflowGraph.step(key) -> WorkflowStep | None` and `WorkflowGraph.handovers -> list[WorkflowStep]` (steps whose `handover` is set), for agents that check where they must stop.
- `MAX_TOOLS = 128`, exported beside `MAX_BATCH`.
- Export every new public name from `rhyme/__init__.py` and `__all__`.

## Exceptions (`_exceptions.py`)

`ConflictError(APIStatusError)` for 409, added to `status_error_class` and exported.

## Client methods

On `Rhyme` (`_client.py`) and `AsyncRhyme` (`_async_client.py`), with matching signatures:

```python
WORKFLOW_TIMEOUT = 90.0


def search_intents(self, summary: str, *, limit: int | None = None) -> IntentSearchResult: ...


def get_workflow(
    self,
    intent_id: str,
    *,
    tools: Iterable[ToolDefinition | Mapping[str, Any]] = (),
    version: int | None = None,
    timeout: float = WORKFLOW_TIMEOUT,
) -> WorkflowPrompt: ...
```

- `summary` is stripped. Empty or over 2000 chars raises `ValueError` without sending a request. `limit`, when set, must be 1–100 and goes in the body. `MAX_INTENT_RESULTS = 100` is exported. The summary never appears in an exception message or a log line.
- `intent_id` is URL-path-encoded (`urllib.parse.quote(intent_id, safe="")`). An empty one raises `ValueError` without sending a request.
- `tools` works like activities: a `ToolDefinition` is serialised with `to_api()`, and a mapping is sent as given. The 0–128 bound and unique names are checked client-side (`ValueError`), and the list is built once so a retry resends the same body. Put the payload builder in `_base_client.py` beside `activity_payloads`, so the sync and async clients and the fakes share it.
- `version`, when set, must be ≥ 1 and goes in the body.
- `_request` gains an optional per-call `timeout` (default: the client's), used by `get_workflow`.
- Both go through the existing `_request` (retries, error mapping) and `parse_body`.
- Docstrings: one line each, saying what comes back and the scope needed. `get_workflow`'s docstring says the first call for a new version or tool list can be slow.

## Tests (red first)

In `tests/test_client.py` style (an `httpx2.MockTransport` through `conftest.respond`), for both clients:

- `search_intents` sends `POST /intents/search` with `{"summary": …}` (and `limit` only when given) and the auth headers. It parses both strategies, including `score: null`, `workflow: null` and an unknown extra field. An empty or 2001-char summary and `limit=0` or `limit=101` raise `ValueError` without a request, and the message doesn't contain the summary. A 503 `intent_search_unavailable` is retried.
- `get_workflow` sends `POST /intents/<encoded id>/workflow` with `{"tools": […]}` in API field names; `version` only when given; an id containing `/` and spaces is encoded. It parses the full graph, including slots, a `handover` step and an unknown `kind` value.
- `get_workflow` passes its `timeout` to the transport; `search_intents` uses the client's.
- Client-side `ValueError`: an empty id, 129 tools, duplicate names, a bad name, oversized `parameters`, `version=0`. None of them sends a request.
- 403 → `PermissionDeniedError` with `.code == "forbidden"`; 404 → `NotFoundError` with `.code == "intent_not_found"`; 409 → `ConflictError` with `.code == "workflow_not_published"`.
- 503 `tool_mapping_unavailable` with `Retry-After: 5` is retried after 5 s (fake `sleep`), then succeeds, and the retried body is identical.
- `workflow_ref()` returns a `WorkflowRef` that `Activity(workflow=…)` accepts; `graph.step()` and `graph.handovers` work.
- `tests/test_types.py`: `ToolDefinition` validation and aliases; response models accept extra fields.
- `uv run pyright` is clean.
