"""Redact PII from activities before they leave the agent.

`RedactingEntrove` and `AsyncRedactingEntrove` are drop-in clients that send `redact_activity(activity)` on every post.
Redaction is by pattern only (emails, phone numbers, card numbers, IBANs, URLs and IPv4 addresses); Entrove's own
DLP on receipt is the fail-safe for what patterns can't catch, such as names.
"""

from ._activity import redact_activity
from ._client import AsyncRedactingEntrove, RedactingEntrove
from ._pii import PiiKind, Redacted, redact_text

__all__ = ["AsyncRedactingEntrove", "PiiKind", "Redacted", "RedactingEntrove", "redact_activity", "redact_text"]
