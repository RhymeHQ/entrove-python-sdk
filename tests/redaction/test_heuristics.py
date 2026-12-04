"""The rule-based detectors for dates of birth, national ids and addresses, run with the patterns alone; and what
`redact_text` masks by default, with the generic layer on top."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from entrove.redaction import Redacted, RedactionSpec, redact_text
from entrove.redaction._pii import _redact

# Positive and negative cases per detector; agent-forge's regex layer has no such detectors, so this file is the SDK's.
CASES = json.loads((Path(__file__).parent / "fixtures/heuristic_cases.json").read_text())
EMPTY = RedactionSpec.from_dict({"version": 1, "shapes": []})


@pytest.mark.parametrize("case", CASES, ids=[f"{c['detector']}:{c['input']}" for c in CASES])
def test_heuristics(case):
    result = _redact(case["input"], heuristics=True)

    assert result.text == case["expected"]
    assert result.kinds == ({case["detector"]} if case["expected"] != case["input"] else set())
    # Placeholders never match, so redacting twice changes nothing.
    assert _redact(case["expected"], heuristics=True) == Redacted(case["expected"], frozenset())


def test_the_generic_layer_is_the_default():
    # Names and every region's detectors with no spec; a spec with nothing in it and no known values is the same.
    text = "Hi Jane Doe, DOB 12/03/1985, jane@example.com, ring 2789 9316, Bøgevej 12, 2200 København N, PIN 4821"
    expected = "Hi [name], DOB [dob], [email], ring [phone], [address], PIN [code]"

    assert redact_text(text) == Redacted(expected, frozenset({"name", "dob", "email", "phone", "address", "code"}))
    assert redact_text(text, spec=EMPTY, known={"name": []}) == redact_text(text)
    # A spec narrows the regions: without DK, a Danish national number isn't a phone.
    assert "2789 9316" in redact_text(text, spec=RedactionSpec.from_dict({"version": 1, "regions": ["GB"]})).text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # A gift card's brand next to it isn't a name, nor one in a brand field; a person after "for" still is.
        ("I bought a Ted Baker gift card for Jane Doe", "I bought a Ted Baker gift card for [name]"),
        ("kartę podarunkową Pandora, Brand: John Lewis", "kartę podarunkową Pandora, Brand: John Lewis"),
        # An upper-snake status isn't a bank word, so the number after it is kept.
        ("shows PAYOUT_ALREADY_REDEEMED, reissued under 80898209.", None),
        # A quoted code after a code word, in any of the languages.
        ("men koden «KBQGHLCDD» virker ikke, pincode 9412", "men koden «[code]» virker ikke, pincode [code]"),
    ],
)
def test_generic_rules(text, expected):
    assert redact_text(text).text == (text if expected is None else expected)
