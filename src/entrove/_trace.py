"""ToolTrace: times a turn's tool calls and model requests on one monotonic clock, as offsets from its start."""

from __future__ import annotations

import threading
import time
import warnings
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import TracebackType
from typing import Any, Self

from .types import INT32_MAX, MAX_MODEL_CALLS, MAX_TOOL_CALLS, ModelCall, ToolCall


@dataclass
class CallSpan:
    """One call being timed, returned by `ToolTrace.call` and `ToolTrace.model_call`; set its fields inside the block.

    `ok` is for tool calls (set it False for a call that failed without raising). `model` and the token counts are for
    model calls: set the tokens once the response is in, and `model` if the response names a different one.
    """

    _trace: ToolTrace = field(repr=False)
    _keys: dict[str, str] = field(repr=False)
    name: str | None = None
    model: str | None = None
    ok: bool = True
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_input_tokens: int | None = None
    _start: float = field(default=0.0, repr=False)
    _duration_ms: int | None = field(default=None, repr=False)

    def __enter__(self) -> Self:
        self._trace._begin(self)
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        if exc_type is not None:
            self.ok = False
        self._trace._end(self)

    async def __aenter__(self) -> Self:
        return self.__enter__()

    def discard(self) -> None:
        """Leave this call out of the trace, as if it never ran."""
        self._trace._discard(self)

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        self.__exit__(exc_type, exc, tb)


class ToolTrace:
    """Records a turn's tool calls and model requests, timed from `started_at` on a monotonic clock, in start order.

    Send `trace.started_at` as the activity's `occurred_at`, and `trace.calls` and `trace.model_calls` as its `tools`
    and `model_calls`. Pass `started_at=` when the turn began before the trace was made (such as at ticket pickup):
    offsets then count from it. Calls work in `with` and `async with`, and overlapping calls each keep their own start,
    so `asyncio.gather` shows as parallel bars. Each list keeps the first 500 calls, as many as an activity takes, and warns once past that.
    """

    def __init__(self, *, started_at: datetime | None = None, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        now = datetime.now(UTC)
        self.started_at = started_at or now
        self._origin = clock() - max(0.0, (now - self.started_at).total_seconds())
        self._lock = threading.Lock()
        self._tools: list[CallSpan] = []
        self._models: list[CallSpan] = []
        self._warned: set[str] = set()

    def call(
        self, name: str, *, step: str | None = None, id: str | None = None, parent_id: str | None = None
    ) -> CallSpan:
        """Time a tool call: `with trace.call("get_order", step="find-order"):`. An exception inside records `ok=False`."""
        return CallSpan(self, _given(step=step, id=id, parent_id=parent_id), name=name)

    def model_call(
        self, model: str, *, step: str | None = None, id: str | None = None, parent_id: str | None = None
    ) -> CallSpan:
        """Time a model request: `with trace.model_call("claude-sonnet-4-6", step=...) as span:`."""
        return CallSpan(self, _given(step=step, id=id, parent_id=parent_id), model=model)

    def elapsed_ms(self) -> int:
        """Milliseconds from `started_at` to now: the turn's `duration_ms` when read at its end."""
        return self._ms(self._clock())

    @property
    def calls(self) -> list[ToolCall]:
        """The finished tool calls, in the order they started; a `parent_id` naming no kept call is dropped."""
        calls, model_calls = self._tool_calls(), self._model_calls()
        return without_orphans(calls, {c.id for c in [*calls, *model_calls]})

    @property
    def model_calls(self) -> list[ModelCall]:
        """The finished model requests, in the order they started; a `parent_id` naming no kept call is dropped."""
        calls, model_calls = self._tool_calls(), self._model_calls()
        return without_orphans(model_calls, {c.id for c in [*calls, *model_calls]})

    def _tool_calls(self) -> list[ToolCall]:
        with self._lock:
            spans = [s for s in self._tools if s._duration_ms is not None]
        return [
            ToolCall(name=s.name or "", ok=s.ok, offset_ms=self._ms(s._start), duration_ms=s._duration_ms, **s._keys)
            for s in spans
        ]

    def _model_calls(self) -> list[ModelCall]:
        with self._lock:
            spans = [s for s in self._models if s._duration_ms is not None]
        return [
            ModelCall(
                model=s.model or "",
                offset_ms=self._ms(s._start),
                duration_ms=s._duration_ms or 0,
                **s._keys,
                **_given(
                    input_tokens=s.input_tokens,
                    output_tokens=s.output_tokens,
                    cached_input_tokens=s.cached_input_tokens,
                ),
            )
            for s in spans
        ]

    def _ms(self, t: float) -> int:
        return min(INT32_MAX, max(0, round((t - self._origin) * 1000)))

    def _begin(self, span: CallSpan) -> None:
        spans, kind = (self._tools, "tool calls") if span.model is None else (self._models, "model calls")
        cap = MAX_TOOL_CALLS if span.model is None else MAX_MODEL_CALLS
        with self._lock:
            span._start = self._clock()
            if len(spans) < cap:
                spans.append(span)
                return
            warn, self._warned = kind not in self._warned, self._warned | {kind}
        if warn:
            warnings.warn(f"ToolTrace keeps the first {cap} {kind}; later ones are not recorded", stacklevel=3)

    def _discard(self, span: CallSpan) -> None:
        with self._lock:
            for spans in (self._tools, self._models):
                spans[:] = [s for s in spans if s is not span]

    def _end(self, span: CallSpan) -> None:
        # Both ends rounded on the one origin, so a call nested in another never ends after it.
        span._duration_ms = max(0, self._ms(self._clock()) - self._ms(span._start))


def without_orphans[CallT: (ToolCall, ModelCall)](calls: list[CallT], ids: set[str | None]) -> list[CallT]:
    """Return `calls`, with the `parent_id` dropped from each whose parent is not among `ids`."""
    return [
        c
        if c.parent_id is None or c.parent_id in ids
        else type(c)(**c.model_dump(exclude={"parent_id"}, exclude_unset=True))
        for c in calls
    ]


def _given(**fields: Any) -> dict[str, Any]:
    return {k: v for k, v in fields.items() if v is not None}
