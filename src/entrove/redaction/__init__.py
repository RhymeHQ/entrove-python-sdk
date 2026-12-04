"""Redact PII from what an agent sends to Entrove, before it is sent.

Call `redact_activity(activity)` on each activity before posting it, and `redact_text` on a `search_intents` summary.
Both run regex patterns (emails, phone numbers, card numbers, IBANs, URLs and IPv4 addresses) and then a generic layer
of rule-based detectors (`_defaults`, every region by default): dates of birth, national ids, addresses, codes, and
names after cues, chat speakers, quote attributions, titles, initials, given names from a word list and names in email
addresses, each wherever else it appears. Pass `known` values (the requester's name, say) for what the rules can't
tell, and a `RedactionSpec`, loaded from the client's own JSON or Markdown file, for its own id shapes, keyword
windows, values to keep, name cues and vocabulary, and to narrow the regions; all model-free.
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
