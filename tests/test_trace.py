from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from entrove import ModelCall, ToolCall, ToolTrace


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
    with trace.call("not_run") as dropped:
        dropped.discard()
    clock.now += 0.04
    assert trace.model_calls == [
        ModelCall(model="m", offset_ms=0, duration_ms=200, step="find", input_tokens=10, output_tokens=2)
    ]
    assert trace.calls == [
        ToolCall(name="get_order", ok=False, offset_ms=200, duration_ms=50, step="find", id="t1"),
        ToolCall(name="refund", ok=False, offset_ms=250, duration_ms=10),
    ]
    assert trace.elapsed_ms() == 300


def test_started_at_in_the_past_shifts_offsets():
    trace = ToolTrace(started_at=datetime.now(UTC) - timedelta(seconds=2))
    with trace.call("t"):
        pass
    assert 2000 <= (trace.calls[0].offset_ms or 0) < 3000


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
