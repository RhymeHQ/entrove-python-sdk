"""Redact PII from what an agent sends to Entrove, before it is sent.

Call `redact_activity(activity)` on each activity before posting it, and `redact_text` on a `search_intents` summary.
Both run regex patterns (emails, phone numbers, card numbers, IBANs, URLs and IPv4 addresses) and then rule-based
detectors (dates of birth, national ids, addresses, codes). Names can't be caught by rule, so they aren't masked.
`redact_activity` raises `RedactionRefused` when an id holds PII: the caller decides what to send. Entrove's own DLP on
receipt is the fail-safe.
"""

from ._activity import RedactionRefused, redact_activity
from ._pii import PiiKind, Redacted, redact_text

__all__ = [
    "PiiKind",
    "Redacted",
    "RedactionRefused",
    "redact_activity",
    "redact_text",
]
