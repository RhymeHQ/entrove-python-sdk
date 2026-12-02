"""Redact PII from activities before they leave the agent.

`RedactingEntrove` and `AsyncRedactingEntrove` are drop-in clients that send `redact_activity(activity)` on every post.
Patterns (emails, phone numbers, card numbers, IBANs, URLs and IPv4 addresses) and rule-based detectors (dates of birth,
national ids, addresses, codes) run first; then an optional `redactor`, such as `SpacyRedactor` from the `ner` extra,
masks what rules can't catch, such as names. Entrove's own DLP on receipt is the fail-safe.
"""

from ._activity import redact_activity
from ._client import AsyncRedactingEntrove, RedactingEntrove
from ._pii import PiiKind, Redacted, redact_text
from ._redactor import AsyncRedactor, RedactionUnavailable, Redactor
from ._spacy import AsyncSpacyRedactor, SpacyRedactor

__all__ = [
    "AsyncRedactingEntrove",
    "AsyncRedactor",
    "AsyncSpacyRedactor",
    "PiiKind",
    "Redacted",
    "RedactingEntrove",
    "RedactionUnavailable",
    "Redactor",
    "SpacyRedactor",
    "redact_activity",
    "redact_text",
]
