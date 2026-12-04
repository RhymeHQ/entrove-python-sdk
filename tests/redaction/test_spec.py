"""A client's redaction spec and known values: the mask compiler, load-time checks, and the example spec end to end."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from entrove import Activity, ActivityRequest
from entrove.redaction import (
    Redacted,
    RedactionRefused,
    RedactionSpec,
    RedactionSpecError,
    redact_activity,
    redact_text,
)
from entrove.redaction._mask import VALIDATORS, MaskError, compile_mask
from entrove.redaction._spec import _from_markdown

EXAMPLES = Path(__file__).parents[2] / "examples/redaction"
SPEC = RedactionSpec.load(EXAMPLES / "agentic_cs.json")


@pytest.mark.parametrize(
    ("mask", "text", "found"),
    [
        ("[EO]-{[0-9A-HJKMNP-TV-Z]:4}", "E-AB12 O-ZZ99 E-AB1 X-AB12 E-AB12C E-ABI2", ["E-AB12", "O-ZZ99"]),
        ("{9:6}-?{9:4}", "010190-1234, 0101901234, 1.010190-1234, 010190-12345", ["010190-1234", "0101901234"]),
        ("{a:1}{x:2-4}:{9:2}", "ab1:12 xyz:99 1ab:12 abcdef:12", ["ab1:12", "xyz:99"]),
        ("AB\\{{X:2}", "AB{C3 AB{c3", ["AB{C3"]),
        ("{x:1-32}{x:1-32}{x:1-32}", "", "too many ways to split"),
        # An optional element between two classes joins them; separate runs multiply.
        ("a?".join(["{9:0-8}"] * 10) + "{9:2}Z", "", "too many ways to split"),
        ("-".join(["{9:1-4}{9:1-4}"] * 4) + "Z", "", "too many ways to split"),
        ("{9:65}", "", "bad count"),
        ("{9:64}{9:64}{9:1}", "", "at most 128"),
        ("{Z:2}", "", "unknown class"),
        ("{[a-z!]:2}", "", "character set"),
        ("{9:2}?", "", "? follows"),
        ("a(b)*", "", None),
        ("[]", "", "empty character set"),
    ],
)
def test_mask_compiler(mask, text, found):
    if isinstance(found, list):
        assert [m[0] for m in compile_mask(mask).pattern.finditer(text)] == found
    elif found is None:  # no raw regex: ( ) * are literals
        assert compile_mask(mask).pattern.search("a(b)*") and not compile_mask(mask).pattern.search("abbb")
    else:
        with pytest.raises(MaskError, match=re.escape(found)):
            compile_mask(mask)


@pytest.mark.parametrize(
    ("validator", "good", "bad"),
    [
        ("luhn", "4111 1111 1111 1111", "4111 1111 1111 1112"),
        ("mod97", "DE89370400440532013000"[4:] + "131489", "1234"),
        ("mod11", "12345674", "12345675"),
        ("dk_cpr", "290200-4000", "290201-4000"),  # 29 Feb in a leap year only
        ("se_personnummer", "900161-0006", "900101-0001"),  # day + 60: a samordningsnummer
        ("pl_pesel", "44051401359", "44051401358"),
        ("nl_bsn", "111000002", "000000000"),
        ("de_steuer_id", "38 273 301 463", "11 273 301 463"),  # one digit repeated, as issued; not two
        ("fr_nir", "2 80 09 2A 453 387 64", "2 80 09 2A 453 387 65"),  # Corsica's 2A counts as 19
    ],
)
def test_validators(validator, good, bad):
    assert VALIDATORS[validator](good) and not VALIDATORS[validator](bad)


def _spec(**fields: object) -> dict[str, object]:
    shape = {"name": "s", "kind": "id", "examples": ["AB-1234"], "mask": "AB-{9:4}", **fields}
    return {"version": 1, "shapes": [{k: v for k, v in shape.items() if v is not None}]}


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (_spec(examples=["AB-12345"]), "shape 's': example 1 doesn't match its mask"),
        (_spec(mask="{9:4}", validate="luhn", examples=["5551"]), "shape 's': example 1 is not masked"),
        (_spec(after=["pin"]), "either mask"),
        (
            _spec(mask=None, after=["badge"], within_words=1, value="{9:4}", examples=["my badge is maybe 4821"]),
            "shape 's': example 1 is not masked",
        ),
        (_spec(**{"not": ["call AB-5551"]}), "shape 's': not 1 is masked"),
        (_spec(validate="mod13"), "unknown validator"),
        (_spec(kind="secret"), "kind is one of"),
        (_spec(mask="{9:9999}"), "bad mask"),
        (_spec(regex="AB-\\d+"), "unknown keys ['regex']"),
        ({"version": 1, "shapes": [], "keep": [{"mask": "{9:4}", "examples": ["4111"]}]}, "needs a literal"),
        ({"version": 1, "shapes": [], "keep": [{"mask": "RE{9:4}", "examples": ["RE4111111111111111"]}]}, "keep 1"),
        ({"version": 2, "shapes": []}, "version must be 1"),
        ({"version": 1, "vocabulary": ["x"]}, "vocabulary entries are at most 100 characters"),
        ({"version": 1, "regions": ["XX"]}, "1 unknown regions"),
        (_spec(asked=["pin"], value="{9:4}"), "a reply shape gives asked and value, and no mask or after"),
        ({"version": 1, "regions": [], "leftover_ids": True}, "leftover_ids needs regions"),
    ],
)
def test_a_bad_spec_fails_at_load_without_quoting_examples(data, message):
    with pytest.raises(RedactionSpecError, match=re.escape(message)) as caught:
        RedactionSpec.from_dict(data)

    for leaked in ["1234", "4821", "5551", "jane", "4111"]:
        assert leaked not in str(caught.value)


@pytest.mark.parametrize(
    ("known", "text", "expected"),
    [
        # Case, accents and parts, a hyphenated part, and a possessive, whose "s" stays.
        (
            {"name": ["José Doe-Smith"]},
            "JOSE DOE-SMITH wrote; ask Doe about jose's card, or Smiths",
            "[name] wrote; ask [name] about [name]'s card, or [name]s",
        ),
        # A part that is a common word is masked only capitalised; placeholders are never matched.
        ({"name": ["Will Hart"]}, "Will said he will call [name] Hart", "[name] said he will call [name] [name]"),
        ({"name": ["Søren"]}, "hej soren, SØREN og Sørensen", "hej [name], [name] og Sørensen"),
        (
            {"id": ["E-01KY4F1WQNJ1"], "email": ["Jane@Example.com"]},
            "e-01ky4f1wqnj1 to jane@example.COM",
            "[id] to [email]",
        ),
        # A capitalised word next to a known name is the rest of it, but not a word that only starts the sentence.
        (
            {"name": ["Jane"]},
            "Kind regards,\nJane Thompson. From: Kwame Jane. Yesterday Jane wrote. Jane Ann Bea Cat Dot",
            # "Ann Bea Cat Dot" is taken by the generic layer's given names
            "Kind regards,\n[name] [name]. From: [name] [name]. Yesterday [name] wrote. [name] [name]",
        ),
        # Nor a chat timestamp's zone, a noun after a possessive, or a label: only a given name joins from before.
        (
            {"name": ["Jane"]},
            "14:02 CET Jane: hi. Janes Bruder. Kontoinhaber Jane van Dijk. Unfortunately Jane. Ama Jane,",
            "14:02 CET [name]: hi. [name]s Bruder. Kontoinhaber [name] [name]. Unfortunately [name]. [name] [name],",
        ),
        # A part that is a common word only where a name stands, a given name first in a sentence too; a handle built
        # from a name is an [id].
        (
            {"name": ["Mark Card", "Jane Doe", "Alan Berg"]},
            "My gift card was declined. Card Services said to mark it. Ok Mark, call me. Efternavn: Card\n"
            "Login: janed84 or jane.doe, not balance_due",
            "My gift card was declined. Card Services said to mark it. Ok [name], call me. Efternavn: [name]\n"
            "Login: [id] or [id], not balance_due",
        ),
        # A part shorter than four letters only capitalised: "do" and "an" stay words.
        ({"name": ["Đỗ Văn An"]}, "do you have an update, An? Do", "do you have an update, [name]? [name]"),
    ],
)
def test_known_values(known, text, expected):
    result = redact_text(text, known=known)

    assert result.text == expected
    assert redact_text(expected, known=known) == Redacted(expected, frozenset())


# Names without a client's cue (`_names`): structure, word lists, emails and propagation.
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # Chat speakers after a timestamp or a role, a quote attribution, a title, initials.
        (
            "14:02 CET Jane Doe: hi\n14:03 sam: ok\nVisitor (Ama): yo",
            "14:02 CET [name]: hi\n14:03 [name]: ok\nVisitor ([name]): yo",
        ),
        ("On 3 Dec, Lotte de Vries <a@b.example> wrote:", "On 3 Dec, [name] <[email]> wrote:"),
        ("Am 3. Dez. schrieb Jonas Weber:", "Am 3. Dez. schrieb [name]:"),
        ("C'est la carte de Mme Moreau. Many thanks\nJ. Ashworth", "C'est la carte de Mme [name]. Many thanks\n[name]"),
        # A given name with its surname; a name that is also a word only with one; a lowercase name after a sign-off.
        ("I think Siobhan redeemed it for Ngozi Fernando.", "I think [name] redeemed it for [name]."),
        ("Will you check? On 3 June, Grace Hopper paid.", "Will you check? On 3 June, [name] paid."),
        ("Cheers, ayşe", "Cheers, [name]"),
        # Found once, masked everywhere, in any case; a name from an email address too.
        (
            "Hi Priya,\nis priya's card ok? mail jens.berg@x.example, Berg",
            "Hi [name],\nis [name]'s card ok? mail [email], [name]",
        ),
        # A name holding a brand or a stop word is still whole after a cue; a signature line may go on.
        (
            "Hi Zara Ahmed, Dear Ms Holder\nRegards,\nJane Price, Finance",
            "Hi [name], Dear Ms [name]\nRegards,\n[name], Finance",
        ),
        # Not names: numbered steps, all-capital acronyms, a word after "this is", a one-part email local part.
        (
            "1. Restart: now\nMS Teams. this is ridiculous\nbookings@x.example Bookings",
            "1. Restart: now\nMS Teams. this is ridiculous\n[email] Bookings",
        ),
        # Not names: a brand in the vocabulary, labels, a new paragraph after a greeting, a town district.
        ("Ted Baker card. Date of birth: x\nHej,\n\nDet er Min sag. 8000 Aarhus C. Udbetalingen", None),
    ],
)
def test_names_without_a_cue(text, expected):
    expected = text if expected is None else expected
    result = redact_text(text, spec=SPEC)

    assert result.text == expected
    assert redact_text(expected, spec=SPEC).text == expected


@pytest.mark.parametrize(
    ("known", "error"),
    [
        ({"secret": ["x"]}, ValueError),
        ({"Jane Doe": "name"}, ValueError),  # written the wrong way round: the key is never echoed
        ({"name": "Jane Doe"}, TypeError),
        ({"name": ["Jane", 7]}, TypeError),
    ],
)
def test_bad_known_values_raise_without_the_values(known, error):
    with pytest.raises(error) as caught:
        redact_text("hi", known=known)

    assert "Jane" not in str(caught.value)


TICKET = """Dear Mr van Dijk this is Bob Lee From: Ann,
Order E-01KY4F1WQNJ1WAAZMJFSS56NJ6 (fakeshop:123456) failed with RE4012 / CARD_DECLINED.
Card 6036123456789012, serial 12345678901234567890, PIN for the return: 482. Link: spend.example.com/-/Xk2pQ9wLm4
CPR 010190-1234 (not 010190-1234@example.com or 5261-081238-4637), BSN 111000002, PESEL 44051401359, NL90 250524442116.45322346382. Sort code 12-34-56, account number 12345678.
Venlig hilsen
Runa van der Berg
Thanks Runa, ticket 4412, 25.00 EUR, v1.2.3.
Agent: What is the code on the gift card?
Customer: KQ7M-P2XR-9TDF, I log in as jane_d92; gavekortet «ZX9K-Q2MP-7TAB» virker ikke, error code 5003."""
CLEAN = """Dear Mr [name] this is [name] From: [name],
Order [id] ([id]) failed with RE4012 / CARD_DECLINED.
Card [card], serial [code], PIN for the return: [code]. Link: [url]
CPR [id] (not [email] or [card]), BSN [id], PESEL [id], [iban].[id]. Sort code [code], account number [code].
Venlig hilsen
[name]
Thanks Runa, ticket 4412, 25.00 EUR, v1.2.3.
Agent: What is the code on the gift card?
Customer: [code], I log in as [id]; gavekortet «[code]» virker ikke, error code 5003."""


def test_the_example_spec_redacts_a_synthetic_ticket():
    # The Markdown form is the same spec.
    assert _from_markdown((EXAMPLES / "agentic_cs.md").read_text()) == json.loads(
        (EXAMPLES / "agentic_cs.json").read_text()
    )
    result = redact_text(TICKET, spec=EXAMPLES / "agentic_cs.md")

    assert result.text == CLEAN
    # A shape with a validator runs before the built-in phone rule, so the dashed CPR is [id]; never inside an email
    # or a checked card number; it runs again after them, for a PESEL the IBAN beside it hid from the early pass.
    assert result.kinds == {"name", "id", "card", "code", "url", "email", "iban"}
    assert redact_text(CLEAN, spec=SPEC) == Redacted(CLEAN, frozenset())


def test_redact_activity_takes_the_spec_and_known_values():
    known = {"name": ["Mette Jørgensen", "Tô Đỗ"], "address": ["Box 44051401359 Warszawa"]}
    activity = Activity(
        external_id="zd:1:2",
        status="done",
        intent="do_not_contact",  # keys are checked without known values: "do" is no reason to refuse
        ask="mette asks about E-01KY4F1WQNJ1WAAZMJFSS56NJ6 at Box 44051401359 Warszawa",
        request=ActivityRequest(source="zendesk", id="1", url="https://x.example/t?who=Mette+J%C3%B8rgensen"),
        metadata={"Hi Lars": "fakeshop:123456"},
    )

    clean = redact_activity(activity, spec=SPEC, known=known).to_api()

    # A validated shape (PESEL) never cuts into a known value, which is masked whole.
    assert clean["ask"] == "[name] asks about [id] at [address]"
    assert clean["request"]["url"] == "https://x.example/t?who=%5Bname%5D"
    assert clean["metadata"] == {"Hi [name]": "[id]"}
    assert clean["intent"] == "do_not_contact"
    # A shape marked refuse_in_ids refuses an id that holds it, digits alone included.
    with pytest.raises(RedactionRefused) as caught:
        redact_activity(Activity(external_id="198112180008", status="done"), spec=SPEC)
    assert caught.value.field == "externalId"
