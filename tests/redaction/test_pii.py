from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from entrove.redaction import Redacted, redact_text

# Shared with agent-forge, whose regex layer must give the same `expected`; keep its copy in step.
SHARED = [
    (c["input"], c["expected"]) for c in json.loads((Path(__file__).parent / "fixtures/pii_cases.json").read_text())
]
SDK_ONLY = [  # URL and IPv4 are the SDK's own
    ("See https://example.com/orders/7?ref=mail for details", "See [url] for details"),
    ("Open http://example.org/a/b.", "Open [url]."),
    ("the form (https://example.com/form)", "the form ([url])"),
    ("Go to www.example.net/help now", "Go to [url] now"),
    ("Login from 192.168.10.25 failed", "Login from [ip] failed"),
    ("Blocked 10.0.0.1.", "Blocked [ip]."),
    ("https://example.com/unsubscribe?u=jane@example.com", "[url][email]"),
    ("a@b.io, c@d.io, +1 555 123 4567", "[email], [email], [phone]"),
    ("build 256.1.1.1, sent via example.com", "build 256.1.1.1, sent via example.com"),
]


def _kinds(text: str) -> set[str]:
    return set(re.findall(r"\[([a-z]+)\]", text))


@pytest.mark.parametrize(("text", "expected"), SHARED + SDK_ONLY, ids=[t for t, _ in SHARED + SDK_ONLY])
def test_redact_text(text, expected):
    result = redact_text(text)

    assert (result.text, result.kinds) == (expected, _kinds(expected) - _kinds(text))
    # Placeholders never match, so redacting twice changes nothing.
    assert redact_text(expected) == Redacted(expected, frozenset())
