from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from entrove import ModelCall, ToolCall, ToolTrace
from entrove.types import INT32_MAX


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def test_offsets_durations_and_failures_from_one_clock():
    clock = Clock()
    trace = ToolTrace(clock=clock)
    with trace.model_call("m", step="find") as span:
        clock.now += 0.2
        span.input_tokens, span.output_tokens = 10, 2
    with pytest.raises(KeyError), trace.call("get_order", step="find", id="t1"):
        clock.now += 0.05
        raise KeyError
    with trace.call("refund") as call:
        clock.now += 0.01
        call.ok = False
    with trace.call("not_run", id="gone") as dropped:
        with trace.model_call("m2", parent_id="gone"):
            pass
        dropped.discard()  # its child keeps its bar but loses the parent_id
    clock.now += 0.04
    assert trace.model_calls == [
        ModelCall(model="m", offset_ms=0, duration_ms=200, step="find", input_tokens=10, output_tokens=2),
        ModelCall(model="m2", offset_ms=260, duration_ms=0),
    ]
    assert trace.calls == [
        ToolCall(name="get_order", ok=False, offset_ms=200, duration_ms=50, step="find", id="t1"),
        ToolCall(name="refund", ok=False, offset_ms=250, duration_ms=10),
    ]
    assert trace.elapsed_ms() == 300
    # Rounded on one origin, a call nested in another never ends after it.
    clock.now, trace = 0.0, ToolTrace(clock=clock)
    with trace.call("outer", id="o"):
        clock.now = 0.0006
        with trace.model_call("m", parent_id="o"):
            clock.now = 0.0014
    (outer,), (inner,) = trace.calls, trace.model_calls
    assert inner.offset_ms + inner.duration_ms <= (outer.offset_ms or 0) + (outer.duration_ms or 0)


@pytest.mark.parametrize(
    ("ago", "low", "high"), [(timedelta(seconds=2), 2000, 3000), (timedelta(days=30), INT32_MAX, INT32_MAX + 1)]
)
def test_started_at_in_the_past_shifts_offsets(ago, low, high):
    trace = ToolTrace(started_at=datetime.now(UTC) - ago)  # capped at what the API stores
    with trace.call("t"):
        pass
    assert low <= (trace.calls[0].offset_ms or 0) < high and trace.elapsed_ms() < high


def test_overlapping_async_calls_get_overlapping_intervals():
    trace = ToolTrace()

    async def call(name: str) -> None:
        async with trace.call(name):
            await asyncio.sleep(0.05)

    async def both() -> None:
        await asyncio.gather(call("a"), call("b"))

    asyncio.run(both())
    a, b = trace.calls
    assert (a.name, b.name) == ("a", "b")
    assert (b.offset_ms or 0) < (a.offset_ms or 0) + (a.duration_ms or 0)


def test_cap_keeps_the_first_calls_and_warns_once():
    trace = ToolTrace()
    with pytest.warns(UserWarning, match="first 500") as caught:
        for i in range(502):
            with trace.call(f"t{i}"):
                pass
    assert len(caught) == 1
    assert [c.name for c in trace.calls[-1:]] == ["t499"]
