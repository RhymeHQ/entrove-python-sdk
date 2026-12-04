"""Redact PII from what an agent sends to Entrove, before it is sent.

Call `redact_activity(activity)` on each activity before posting it, and `redact_text` on a `search_intents` summary.
Both run regex patterns (emails, phone numbers, card numbers, IBANs, URLs and IPv4 addresses) and then rule-based
detectors (dates of birth, national ids, addresses, codes). No built-in rule catches names; pass `known` values (the
requester's name, say) and a `RedactionSpec` for those: with a spec, names after its cues, chat speakers, quote
attributions, titles, initials, given names from a word list and names in email addresses are masked, each wherever
else it appears. A spec, loaded from the client's own JSON or Markdown file, adds its own id shapes, keyword windows,
values to keep and vocabulary, all model-free.
A `Vault` swaps PII for same-shape dummies on the way into a model and back on the way out (see `entrove.engine`).
`redact_activity` raises `RedactionRefused` when an id holds PII: the caller decides what to send. Entrove's own DLP on
receipt is the fail-safe.
"""

from ._activity import RedactionRefused, redact_activity
from ._pii import PiiKind, Redacted, redact_text
from ._spec import RedactionSpec, RedactionSpecError
from ._vault import Vault, VaultError

__all__ = [
    "PiiKind",
    "Redacted",
    "RedactionRefused",
    "RedactionSpec",
    "RedactionSpecError",
    "Vault",
    "VaultError",
    "redact_activity",
    "redact_text",
]
