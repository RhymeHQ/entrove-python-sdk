"""Deprecated alias of `entrove.testing`; `FakeRhyme` and `AsyncFakeRhyme` are `FakeEntrove` and `AsyncFakeEntrove`."""

from entrove.testing import AsyncFakeEntrove, FakeEntrove

FakeRhyme = FakeEntrove
AsyncFakeRhyme = AsyncFakeEntrove

__all__ = ["AsyncFakeEntrove", "AsyncFakeRhyme", "FakeEntrove", "FakeRhyme"]
