# Intents and workflows — overview

The SDK can report activities (`POST /activities`), but an agent can't yet ask Rhyme what to do. The Agent API is gaining two read endpoints. This series adds them to `Rhyme`, `AsyncRhyme`, the protocols and the fakes:

| Endpoint | Method | Returns |
|---|---|---|
| `POST /intents/search` | `search_intents(summary, *, limit=None)` | The intents to choose from for a request summary: all of the agent's intents when it has 20 or fewer, otherwise the best matches from a hybrid search, each with its current published workflow, if any |
| `POST /intents/{intentId}/workflow` | `get_workflow(intent_id, *, tools, version=None)` | The intent's published workflow, with the agent's tools mapped onto its steps, as a Markdown prompt and as a structured graph, plus the tools the agent may use |

Both need a key with the `workflows:read` scope. Without it the API returns 403, which raises `PermissionDeniedError`.

The intended agent loop: summarise the request (no personal details) → `search_intents(summary)` → classify the ticket into one of the candidates → `get_workflow(intent.id, tools=…)` → run `wf.prompt` with only the tools in `wf.tools` → `post_activity(Activity(intent=…, workflow=wf.workflow_ref(), …))`.

## Tickets

| # | Ticket | Depends on |
|---|---|---|
| 01 | [Types and client methods](01-types-and-client.md) | — |
| 02 | [Fakes and protocols](02-fakes-and-protocols.md) | 01 |
| 03 | [README, changelog, release 0.2.0](03-docs-and-release.md) | 01, 02 |

## API contract (what the SDK codes against)

`POST /intents/search` with body `{"summary": str (1–2000 chars, any language), "limit"?: int (1–100, default 20)}` → 200:

```json
{
  "requestId": "req_…",
  "strategy": "hybrid",
  "totalIntents": 140,
  "translated": false,
  "intents": [
    { "id": "gift-card-not-received", "name": "Gift card not received", "description": "…",
      "workflow": { "key": "gift-card-not-received", "version": 3, "versionId": "…", "status": "published" },
      "score": 0.0325 },
    { "id": "refund-request", "name": "Refund request", "description": "", "workflow": null, "score": 0.0161 }
  ]
}
```

- `strategy` is `"all"` when the agent has 20 or fewer intents (all are returned, `score` is `null`, `limit` is ignored), else `"hybrid"`.
- `translated` is true when the server translated a non-English summary to English before searching.
- The summary is request content: the server never logs or stores it. Any language works; leave out personal details.

`POST /intents/{intentId}/workflow` with body `{"tools": [{"name", "description", "parameters"}], "version"?: int}` → 200:

```json
{
  "requestId": "req_…",
  "intent": { "id": "…", "name": "…" },
  "workflow": { "key": "…", "version": 3, "versionId": "…", "name": "…", "status": "published" },
  "prompt": "# …",
  "promptFormat": "markdown",
  "promptVersion": "v1",
  "mappingVersion": "m1",
  "tools": ["get_order"],
  "graph": {
    "entryStep": "find-order",
    "rules": [{ "text": "…", "strength": "must" }],
    "slots": [{ "key": "order_status", "type": "enum", "values": ["pending", "delivered"], "description": "…" }],
    "steps": [{
      "key": "find-order", "position": 1, "description": "…", "executor": "agent", "mode": "agent", "stage": "Triage",
      "systems": [{ "name": "Orders", "access": "read" }],
      "rules": [{ "text": "…", "strength": "should" }],
      "tools": ["get_order"],
      "handover": null,
      "next": [{ "to": "reply", "kind": "conditional", "condition": "…" }, { "to": "escalate", "kind": "otherwise" }]
    }]
  },
  "warnings": [{ "code": "tool_missing", "field": "graph.steps[2]", "message": "…" }]
}
```

- Rhyme maps the offered tools onto the workflow's steps. `tools` is the union of the steps' tools, and may be fewer than were offered. An agent must expose only these.
- `handover` is `null`, `"human_step"` or `"tool_missing"`. The agent stops and escalates at such a step.
- A cache miss on the server makes an LLM call, so `get_workflow` can take up to about a minute the first time for a given workflow version and tool list. Later calls with the same tools are fast.

Errors use the existing envelope `{error, code, requestId, details?}`. New codes: 503 `intent_search_unavailable` (with `Retry-After`); 404 `intent_not_found`, `workflow_not_found`, `workflow_version_not_found`; 409 `workflow_not_published`; 503 `tool_mapping_unavailable` (with `Retry-After`).

Tool rules: names match `^[A-Za-z0-9_][A-Za-z0-9._:/-]{0,99}$` (the same as `ToolCall.name`) and are unique; 0–128 tools; `description` ≤ 2000 chars; `parameters` is a JSON object ≤ 16 KB serialised.

The contract is fixed when the server ships. If a field changes there, change it here before release.

## Decisions

| Topic | Decision |
|---|---|
| Version | 0.2.0, on top of 0.1.2 (`mode`). New methods on `RhymeClient` and `AsyncRhymeClient` break any third-party class that implements the protocols |
| Retries | Both calls are reads (POSTs, but they change nothing the caller can see), so both use the existing retry policy (connection errors, timeouts, 5xx including `tool_mapping_unavailable`, `rate_limited`). `get_workflow` is a POST but safe to retry: the server saves the mapping even if the client gives up, so a retry is fast |
| Timeout | `get_workflow` takes its own `timeout=` (default 90 s), separate from the client's `timeout` (10 s), because of the mapping's LLM call on a cache miss |
| Response models | Tolerate unknown fields (`_Response`), as today. Enum-like fields (`strategy`, `status`, `executor`, `mode`, `handover`, `kind`, `strength`, `access`, slot `type`) are typed `str`, not `Literal`, so a new server value never breaks an installed SDK |
| 409 | A new `ConflictError(APIStatusError)` for 409, mapped in `status_error_class`, like the existing per-status classes. 404 stays `NotFoundError`. Callers branch on `.code` |
