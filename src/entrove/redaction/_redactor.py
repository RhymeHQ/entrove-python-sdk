"""The context redactor a redacting client runs after the patterns, and the error it raises."""

from collections.abc import Awaitable, Callable

from .._exceptions import EntroveError

type Redactor = Callable[[list[str]], list[str]]
"""Masks the PII in each text: the same number of texts, in the same order. Raises `RedactionUnavailable` on failure."""

type AsyncRedactor = Callable[[list[str]], Awaitable[list[str]]]
"""`Redactor` for the async client."""


class RedactionUnavailable(EntroveError):
    """Text could not be redacted, so it was not sent. The message never includes the text."""
