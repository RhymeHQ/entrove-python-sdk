"""The rule-based detectors for dates of birth, national ids and addresses, run with the patterns by `redact_text`."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from entrove.redaction import Redacted, RedactionSpec, redact_text

# Positive and negative cases per detector; agent-forge's regex layer has no such detectors, so this file is the SDK's.
CASES = json.loads((Path(__file__).parent / "fixtures/heuristic_cases.json").read_text())
EMPTY = RedactionSpec.from_dict({"version": 1, "shapes": []})


@pytest.mark.parametrize("case", CASES, ids=[f"{c['detector']}:{c['input']}" for c in CASES])
def test_heuristics(case):
    result = redact_text(case["input"])

    assert result.text == case["expected"]
    assert result.kinds == ({case["detector"]} if case["expected"] != case["input"] else set())
    # Placeholders never match, so redacting twice changes nothing.
    assert redact_text(case["expected"]) == Redacted(case["expected"], frozenset())
    # A spec and known values with nothing in them change nothing: the built-in rules run as without them.
    assert redact_text(case["input"], spec=EMPTY, known={"name": []}) == result


def test_patterns_and_heuristics_together():
    result = redact_text("Jane, DOB 12/03/1985, jane@example.com, SSN 123-45-6789, 12 Main Street")

    assert result == Redacted(
        "Jane, DOB [dob], [email], SSN [id], [address]", frozenset({"dob", "email", "id", "address"})
    )
