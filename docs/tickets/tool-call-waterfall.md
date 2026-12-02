# DONE — Tool call waterfall

Status: done in the SDK (0.3.0, `feat/waterfall-fields`). **Not to be sent until agent-forge's `feat/waterfall-contract` is deployed** (see [Depends on](#depends-on)).

Changed from the plan below by the waterfall contract (2026-12-02):

- `occurred_at` is now the turn's **start**, not its end; `duration_ms` stays the whole turn, and every offset counts from `occurred_at`.
- Model requests are a new `ModelCall` in `Activity.model_calls` (`model`, `offset_ms`, `duration_ms`, optional `step`, `id`, `parent_id` and per-call `input_tokens`, `output_tokens`, `cached_input_tokens`; up to 500), not `offset_ms`/`duration_ms` on `ModelUsage`. `usage` is unchanged.
- `id` is unique across `tools` and `model_calls`, and `parent_id` must name an `id` in either list (not only an earlier one).
- The server (agent-forge #271) accepts up to 500 of each list but stores the first 100 with a `truncated` warning, so `ToolTrace` keeps 100. `step`, `id` and `parent_id` are 1–200 characters, and a `ModelCall`'s `cached_input_tokens` is at most its `input_tokens`.
- `ToolTrace` also times model requests: `trace.model_call(model, step=...)`, a span whose token counts are set inside the block. `trace.elapsed_ms()` gives the turn's `duration_ms`.

## Why

The Evaluator should show a turn's tool calls as a waterfall: one bar per call, placed by when it started and sized by how long it took, grouped by workflow step. Today `ToolCall` is `{name, ok, duration_ms}` in list order. That gives a list, not a timeline: it can't show calls that ran in parallel, or the model's time between calls.

## SDK changes

All additive and optional, so existing callers are unaffected.

| Model | New field | Type | Notes |
|---|---|---|---|
| `ToolCall` | `offset_ms` | `int \| None`, 0 to 2³¹−1 | Milliseconds from the activity's start (`occurred_at`) to the call's start. An offset, not a timestamp: smaller, and immune to clock skew between hosts |
| `ToolCall` | `step` | `str \| None` | The workflow step key the call ran in (a `key` from `wf.graph.steps`), so the waterfall can group calls by step |
| `ToolCall` | `id`, `parent_id` | `str \| None` | Optional, for nested calls (a tool that runs a sub-agent). `parent_id` must name an earlier call's `id` in the same activity |
| `ModelUsage` | `offset_ms`, `duration_ms` | `int \| None` | So model calls show as bars between tool calls; without them the gaps are unexplained |

- The list order stays the order calls started.
- Follow the existing null rules: `offset_ms`, `step`, `id` and `parent_id` are optional but not nullable (use `_not_null`), unless the server decides otherwise.
- Only timing and keys. Never tool arguments, results or error messages.

### Recording helper

A small helper so agents don't compute offsets by hand. Something like:

```python
from entrove import ToolTrace

trace = ToolTrace()  # starts the clock; pass started_at= to align with occurred_at

with trace.call("get_order", step="find-order"):
    order = get_order(order_id)  # ok=False is recorded if this raises, and the exception propagates

activity = Activity(..., occurred_at=trace.started_at, tools=trace.calls)
```

- Sync context manager and an `async with` variant; safe for concurrent calls (each call records its own start), so `asyncio.gather` shows as parallel bars.
- Uses a monotonic clock for offsets and durations.
- Caps at the server's limit on kept calls and says so (a warning, not an exception).

## Depends on

The server must accept the new keys first. Its `tools[]` item schema is strict, so today an unknown key **rejects the item** (`invalid_field`) rather than being dropped with an `unknown_field` warning. Sending these fields before the server ships would break activity posting, so the SDK change ships only after:

1. The activity contract (OpenAPI spec and docs) adds `offsetMs`, `step`, `id`, `parentId` to `tools[]` and `offsetMs`, `durationMs` to `usage[]`, with the same validation as here.
2. The server stores them (the calls are already stored as JSON, so likely no schema migration).
3. The Evaluator reads and renders them. Calls without `offset_ms` fall back to being laid end to end in list order.

## Tests

- Serialisation: the new fields in camelCase; unset fields omitted; explicit `None` refused where not nullable; bounds (`offset_ms` ≥ 0, ≤ 2³¹−1).
- `parent_id` naming an unknown or later `id` is refused by `Activity` validation.
- `ToolTrace`: offsets and durations from an injected clock; `ok=False` and re-raise on exception; overlapping async calls get overlapping intervals; the cap.
- A README example using `ToolTrace`, run by `tests/test_readme.py`.

## Docs and release

- README: a "Tool calls" subsection under Activities, with the `ToolTrace` example and what the Evaluator shows.
- CHANGELOG entry and a minor version bump.
