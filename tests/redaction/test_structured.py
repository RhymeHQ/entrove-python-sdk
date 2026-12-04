"""What a spec's `regions` add: phones, addresses, digit runs, usernames, bank details, links and dates of birth."""

from __future__ import annotations

from pathlib import Path

import pytest

from entrove.redaction import Redacted, RedactionSpec, redact_text

SPEC = RedactionSpec.load(Path(__file__).parents[2] / "examples/redaction/agentic_cs.json")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # Phones: grouped and valid for a region, or any digits after a phone word; dates and amounts aren't.
        ("ring 06 74 34 96 28, eller (020) 7946 0942", "ring [phone], eller [phone]"),
        ("Tlf. 27899316 / 602-698-042", "Tlf. [phone] / [phone]"),
        ("on 27-10-2026 for 1250 DKK, ticket 12345678", "on 27-10-2026 for 1250 DKK, ticket 12345678"),
        # A number stops at a line break.
        ("Tel. +45 27 89 93 16\n2200 people", "Tel. [phone]\n2200 people"),
        # Addresses: a street with its flat, floor, postcode and town, across a line break before the town.
        ("Min adresse er Bøgevej 121a, st. th, 2200 København N. Tak", "Min adresse er [address]. Tak"),
        ("Jo\nFlat 6, 42 Church Drive\nBristol BS7 9XY\n", "Jo\n[address]\n"),
        ("Mi dirección es Calle Mayor 53, 3ºIzq.", "Mi dirección es [address]."),
        ("address: Lange Voorhout 58-H", "address: [address]"),
        ("3 Musketeers Way, Spring 2024 at Gate 12", "3 Musketeers Way, Spring 2024 at Gate 12"),
        # Digit-group runs before the card rule: a closed-loop PAN, a serial, a bank account.
        ("card 7450 6291 7527 9475 321, serial 2656 3767 5940 2565 0866 9692", "card [card], serial [code]"),
        ("na konto 58 4634 1980 6217 4076 1401 9477", "na konto [code]"),
        ("numéro de sécurité sociale 2 80 09 2A 453 387 64", "numéro de sécurité sociale [id]"),
        # Usernames, handles, bank lines, links without a scheme.
        ("My username on the site is walshf, and @jo_doe85", "My username on the site is [id], and [id]"),
        ("the user is happy", "the user is happy"),
        ("payout to sort 12-34-56 acct 12345678", "payout to sort [id] acct [id]"),
        ("open payout.example.test/claim/Xk2pQ9wLm4Ab1 or example.com/help", "open [url] or example.com/help"),
        # Dates of birth after more keywords, any full date long ago, but not a recent one after a code keyword.
        ("fødselsdato er 16. november 1991; verified via 1975-03-02", "fødselsdato er [dob]; verified via [dob]"),
        ("gift card bought on 13-07-2026", "gift card bought on 13-07-2026"),
    ],
)
def test_structured_detectors(text, expected):
    result = redact_text(text, spec=SPEC)

    assert result.text == expected
    assert redact_text(expected, spec=SPEC) == Redacted(expected, frozenset())


def test_leftover_ids_mask_numbers_but_not_ticket_numbers():
    spec = RedactionSpec.from_dict({"version": 1, "regions": ["DK"], "leftover_ids": True})

    assert redact_text("reissued under 87329715, see ticket 4070311", spec=spec).text == (
        "reissued under [id], see ticket 4070311"
    )
