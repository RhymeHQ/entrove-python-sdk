"""Redact PII from what an agent sends to Entrove, before it is sent.

Call `redact_activity(activity, redactor=...)` on each activity before posting it, and `redact_text` on a
`search_intents` summary. Patterns (emails, phone numbers, card numbers, IBANs, URLs and IPv4 addresses) and rule-based
detectors (dates of birth, national ids, addresses, codes) run first; then an optional `redactor`, such as
`SpacyRedactor` from the `ner` extra, masks what rules can't catch, such as names. `redact_activity` raises
`RedactionRefused` when an id holds PII and `RedactionUnavailable` when the redactor fails: the caller decides what to
send. Entrove's own DLP on receipt is the fail-safe.
"""

from ._activity import redact_activity
from ._pii import PiiKind, Redacted, redact_text
from ._redactor import RedactionRefused, RedactionUnavailable, Redactor
from ._spacy import SpacyRedactor

__all__ = [
    "PiiKind",
    "Redacted",
    "RedactionRefused",
    "RedactionUnavailable",
    "Redactor",
    "SpacyRedactor",
    "redact_activity",
    "redact_text",
]
