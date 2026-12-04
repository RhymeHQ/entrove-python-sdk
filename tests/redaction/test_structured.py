"""What a spec's `regions` add: phones, addresses, digit runs, usernames, bank details, links and dates of birth."""

from __future__ import annotations

from pathlib import Path

import pytest

from entrove import Activity
from entrove.redaction import Redacted, RedactionSpec, redact_activity, redact_text

SPEC = RedactionSpec.load(Path(__file__).parents[2] / "examples/redaction/agentic_cs.json")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # Phones: grouped and valid for a region, or any digits after a phone word; dates and amounts aren't.
        ("ring 06 74 34 96 28, eller (020) 7946 0942", "ring [phone], eller [phone]"),
        ("Tlf. 27899316 / 602-698-042", "Tlf. [phone] / [phone]"),
        ("Tlf. 27 89 9316, [phone] then 2025-07-06", "Tlf. [phone], [phone] then 2025-07-06"),
        ("my phone is 27 89 9316, Tel nr (12-34-5678)", "my phone is [phone], Tel nr ([phone])"),
        ("on 27-10-2026 for 1250 DKK, ticket 12345678", "on 27-10-2026 for 1250 DKK, ticket 12345678"),
        # A phone number stops at a line break; a checked card still crosses one.
        ("Tel. +45 27 89 93 16\n2200 people", "Tel. [phone]\n2200 people"),
        ("kort 4111 1111\n1111 1111", "kort [card]"),
        # Currency words are whole words ("Monsieur" isn't EUR); a code keeps its two-digit groups and its "kr".
        ("Monsieur 06 74 34 96 28", "Monsieur [phone]"),
        ("verification code 10-11-12, voucher code 4821 kr", "verification code [code], voucher code [code] kr"),
        # Addresses: a street with its flat, floor, postcode and town, across a line break before the town.
        ("Min adresse er Bøgevej 121a, st. th, 2200 København N. Tak", "Min adresse er [address]. Tak"),
        ("Jo\nFlat 6, 42 Church Drive\nBristol BS7 9XY\n", "Jo\n[address]\n"),
        ("Mi dirección es Calle Mayor 53, 3ºIzq.", "Mi dirección es [address]."),
        ("address: Lange Voorhout 58-H; Meir 12, 2000 Antwerpen", "address: [address]; [address]"),
        ("Jeg bor på Kirkebakken 4. On March 12, 2026 I wrote", "Jeg bor på [address]. On March 12, 2026 I wrote"),
        ("send to Runa 500 DKK; 12 March 2026 My order", "send to Runa 500 DKK; 12 March 2026 My order"),
        ("ship to Germany 2 parcels", "ship to Germany 2 parcels"),
        ("Jan Smuts 12, 2000 Antwerpen or 1600 Pennsylvania Avenue, Washington, DC 20500", "[address] or [address]"),
        ("3 Musketeers Way, Spring 2024 at Gate 12", "3 Musketeers Way, Spring 2024 at Gate 12"),
        # Digit-group runs before the card rule: a closed-loop PAN, a serial, a bank account.
        ("card 7450 6291 7527 9475 321, serial 2656 3767 5940 2565 0866 9692", "card [card], serial [code]"),
        ("na konto 58 4634 1980 6217 4076 1401 9477", "na konto [code]"),
        ("numéro de sécurité sociale 2 80 09 2A 453 387 64", "numéro de sécurité sociale [id]"),
        # Usernames, handles, bank lines, links without a scheme.
        ("My username on the site is walshf, and @jo_doe85", "My username on the site is [id], and [id]"),
        ("the user is happy", "the user is happy"),
        ("Username: Mette Hansen", "Username: [name]"),
        ("Refund to my bank 12-34-56, 12345678", "Refund to my bank [id], [id]"),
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


def test_keys_are_checked_without_the_structured_detectors():
    activity = Activity(external_id="zd:1", status="done", intent="username update")

    assert redact_activity(activity, spec=SPEC).intent == "username update"
