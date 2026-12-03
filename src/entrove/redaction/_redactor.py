"""The context redactor `redact_activity` runs after the patterns, and the errors it raises."""

from collections.abc import Callable

from .._exceptions import EntroveError

type Redactor = Callable[[list[str]], list[str]]
"""Masks the PII in each text: the same number of texts, in the same order. Raises `RedactionUnavailable` on failure."""


class RedactionUnavailable(EntroveError):
    """Text could not be redacted, so it must not be sent. The message never includes the text."""


class RedactionRefused(EntroveError):
    """An id field holds PII that can't be masked without breaking the id, so the activity must not be sent.

    `field` is the field's API path, such as `request.id`. Neither it nor the message includes the value.
    """

    def __init__(self, field: str) -> None:
        super().__init__(f"{field} contains personal data that can't be masked")
        self.field = field
