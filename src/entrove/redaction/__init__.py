"""Redact PII from activities before they leave the agent.

`RedactingEntrove` and `AsyncRedactingEntrove` are drop-in clients that send `redact_activity(activity)` on every post.
Patterns (emails, phone numbers, card numbers, IBANs, URLs and IPv4 addresses) run first; then an optional `redactor`,
such as `GoogleDlpRedactor` from the `dlp` extra, masks what patterns can't catch, such as names and addresses.
Entrove's own DLP on receipt is the fail-safe.
"""

from ._activity import redact_activity
from ._client import AsyncRedactingEntrove, RedactingEntrove
from ._google_dlp import AsyncGoogleDlpRedactor, GoogleDlpRedactor
from ._pii import PiiKind, Redacted, redact_text
from ._redactor import AsyncRedactor, RedactionUnavailable, Redactor

__all__ = [
    "AsyncGoogleDlpRedactor",
    "AsyncRedactingEntrove",
    "AsyncRedactor",
    "GoogleDlpRedactor",
    "PiiKind",
    "Redacted",
    "RedactingEntrove",
    "RedactionUnavailable",
    "Redactor",
    "redact_activity",
    "redact_text",
]
