"""The rule-based detectors for dates of birth, national ids and addresses, as `redact_text` runs them, with the generic
layer."""

from __future__ import annotations

import json
import re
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
    assert result.kinds == set(re.findall(r"\[([a-z]+)\]", case["expected"])) - set(
        re.findall(r"\[([a-z]+)\]", case["input"])
    )
    # Placeholders never match, so redacting twice changes nothing.
    assert redact_text(case["expected"]) == Redacted(case["expected"], frozenset())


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
        # A well-known brand isn't a name, nor one in a brand field; a person next to a gift-card word still is.
        ("I bought a Tim Hortons gift card for Jane Doe", "I bought a Tim Hortons gift card for [name]"),
        ("Re: the Jane Doe gift card", "Re: the [name] gift card"),
        ("Brand: John Lewis. Store: Jane Doe called", "Brand: John Lewis. Store: [name] called"),
        ("the voucher Anna Müller received", "the voucher [name] received"),
        # An upper-snake status isn't a bank word, so the number after it is kept; a snake_case key is one.
        ("shows PAYOUT_ALREADY_REDEEMED, reissued under 80898209.", None),
        ("account_number=12345678, PAYOUT_ACCOUNT 12345678", "account_number=[id], PAYOUT_ACCOUNT [id]"),
        # A keyword window takes its longest keyword: "serial number" isn't "serial" and a word.
        ("The serial number of the machine is 1234567890123456", "The serial number of the machine is [code]"),
        # A quoted code after a code word, in any of the languages.
        ("men koden «KBQGHLCDD» virker ikke, pincode 9412", "men koden «[code]» virker ikke, pincode [code]"),
        # An IBAN check passing by chance doesn't start inside a dashed code or take in the words after it.
        ("gavekortkoden KD6W-FC56-3X5A-TGQC virker ikke", "gavekortkoden [code] virker ikke"),
        # A value in reply to a question for a PIN, past an amount; not after "error" or "page", nor a question for an
        # error's code, a statement, or the older message quoted below the question.
        (
            "Agent: What is the PIN?\nCustomer: I paid 250 EUR, it is 4821\nAgent: Any error PIN message?\n"
            "Customer: yes, 404\nCustomer: I need a new PIN.\nAgent: see page 404\n"
            "Can you confirm the PIN?\nOn Tue, Jane wrote:\n> Terminal 4471 is blank",
            "Agent: What is the PIN?\nCustomer: I paid 250 EUR, it is [code]\nAgent: Any error PIN message?\n"
            "Customer: yes, 404\nCustomer: I need a new PIN.\nAgent: see page 404\n"
            "Can you confirm the PIN?\nOn Tue, [name] wrote:\n> Terminal 4471 is blank",
        ),
        # A random-looking token; not a timestamp, a word with a number, or one after an order word.
        (
            "tried k3j9x2m1p0 at 20261103T120000Z on iPhone15Pro, order 4F7K2M9Q1X",
            "tried [code] at 20261103T120000Z on iPhone15Pro, order 4F7K2M9Q1X",
        ),
    ],
)
def test_generic_rules(text, expected):
    assert redact_text(text).text == (text if expected is None else expected)
