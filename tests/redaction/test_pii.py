from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from entrove.redaction import Redacted, redact_text
from entrove.redaction._pii import redact_patterns

# Shared with agent-forge, whose regex layer must give the same `expected` as `redact_patterns`; keep its copy
# byte-identical. The SDK's own rules run on top in `redact_text` (a gift card code, say), so they're left out here.
SHARED = [
    (c["input"], c["expected"], redact_patterns)
    for c in json.loads((Path(__file__).parent / "fixtures/pii_cases.json").read_text())
]
SDK_ONLY = [  # URL and IPv4 are the SDK's own
    ("See https://example.com/orders/7?ref=mail for details", "See [url] for details", redact_text),
    ("Open http://example.org/a/b.", "Open [url].", redact_text),
    ("the form (https://example.com/form)", "the form ([url])", redact_text),
    ("Go to www.example.net/help now", "Go to [url] now", redact_text),
    ("Login from 192.168.10.25 failed", "Login from [ip] failed", redact_text),
    ("Blocked 10.0.0.1.", "Blocked [ip].", redact_text),
    ("https://example.com/unsubscribe?u=jane@example.com", "[url][email]", redact_text),
    ("a@b.io, c@d.io, +1 555 123 4567", "[email], [email], [phone]", redact_text),
    ("build 256.1.1.1, sent via example.com", "build 256.1.1.1, sent via example.com", redact_text),
]


def _kinds(text: str) -> set[str]:
    return set(re.findall(r"\[([a-z]+)\]", text))


@pytest.mark.parametrize(("text", "expected", "redact"), SHARED + SDK_ONLY, ids=[t for t, _, _ in SHARED + SDK_ONLY])
def test_redact_text(text, expected, redact):
    result = redact(text)

    assert (result.text, result.kinds) == (expected, _kinds(expected) - _kinds(text))
    # Placeholders never match, so redacting twice changes nothing.
    assert redact(expected) == Redacted(expected, frozenset())
