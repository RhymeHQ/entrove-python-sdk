"""`redact_activity`: patterns, rules, then the redactor over every text slot, cut to the limits; ids with PII refused."""

from __future__ import annotations

import logging
import time
from typing import Any

import pytest

from entrove import Activity, ActivityRequest, EntroveError, ModelUsage, Reference, StepRef, ToolCall, WorkflowRef
from entrove.redaction import RedactionRefused, RedactionUnavailable, redact_activity

EMAIL = "jane.doe@example.com"


def _activity(**fields: Any) -> Activity:
    return Activity(external_id="a0", status="done", **fields)


def _names(texts: list[str]) -> list[str]:
    """Stands in for a context redactor such as `SpacyRedactor`."""
    return [t.replace("Jane Doe", "[name]") for t in texts]


def test_pii_is_masked_in_every_free_text_field():
    url = f"https://support.example.com/tickets?requester={EMAIL}"
    texts = ["requester", "ask", "summary", "outcome", "escalation_reason", "output", "input_text"]
    activity = _activity(
        **{field: f"to {EMAIL}" for field in texts},
        request=ActivityRequest(source="zendesk", id="4111111111111111", url=url),
        references=[
            Reference(system="Zendesk", ref=f"ticket from {EMAIL}", url=url),
            Reference(system=EMAIL, ref="r1"),
        ],
        metadata={"note": f"cc {EMAIL}", "contacts": [EMAIL, "+1 555 123 4567", 3, None], "ok": True},
    )
    original = activity.to_api()

    clean = redact_activity(activity).to_api()

    assert activity.to_api() == original
    clean_url = "https://support.example.com/tickets?requester=%5Bemail%5D"
    assert clean == {
        **original,
        **{field: "to [email]" for field in ["requester", "ask", "summary", "outcome", "output"]},
        "escalationReason": "to [email]",
        "inputText": "to [email]",
        "request": {"source": "zendesk", "id": "4111111111111111", "url": clean_url},
        "references": [
            {"system": "Zendesk", "ref": "ticket from [email]", "url": clean_url},
            {"system": "[email]", "ref": "r1"},
        ],
        "metadata": {"note": "cc [email]", "contacts": ["[email]", "[phone]", 3, None], "ok": True},
    }


@pytest.mark.parametrize(
    ("field", "text", "expected"),
    [
        ("requester", "a" * 200, "a" * 200),
        ("requester", "a" * 201, "a" * 199 + "…"),
        ("input_text", "a" * 5000, "a" * 5000),
        # Redacted before it is cut, so a long email can't be cut in half and slip through.
        ("output", "x" * 3990 + " " + EMAIL, "x" * 3990 + " [email]"),
        ("summary", "a" * 495 + f" {EMAIL} and more text", "a" * 495 + " …"),
        # Cut before redaction too: the card split there is dropped, though the redacted text is under the limit.
        ("summary", f"{EMAIL} " * 24 + "x" * 50 + " 4111 1111 1111 1111", "[email] " * 23 + "…"),
        # The server counts UTF-16 units: an emoji is two, and is never split.
        ("summary", "a" + "😀" * 250, "a" + "😀" * 249 + "…"),
        # A reference at its limit that redaction lengthens is cut, not refused by validation.
        ("ref", "x " * 97 + "a@b.co", "x " * 97 + "…"),
    ],
)
def test_cuts_to_the_server_limit(field, text, expected):
    if field == "ref":
        clean = redact_activity(_activity(references=[Reference(system="Zendesk", ref=text)]))
        assert clean.references is not None and clean.references[0].ref == expected
    else:
        assert getattr(redact_activity(_activity(**{field: text})), field) == expected


@pytest.mark.parametrize("unit", ["AB1-", "code ", "a.", "1-"])
def test_a_field_at_its_limit_redacts_quickly(unit):
    # Inputs that once took seconds: every pattern does bounded work at each position, and a field is cut to its
    # limit plus a little before it is redacted, so a longer one costs no more.
    activity = _activity(output=unit * 2000, input_text=(unit * 1000)[:4000])

    start = time.perf_counter()
    redact_activity(activity)

    assert time.perf_counter() - start < 0.1


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://acme.zendesk.com/agent/tickets/12345?", "https://acme.zendesk.com/agent/tickets/12345?"),
        (
            f"https://x.example/t/7?email={EMAIL}&tab=open&q=call+%2B44+7700+900123#from={EMAIL}",
            "https://x.example/t/7?email=%5Bemail%5D&tab=open&q=call%20%5Bphone%5D#from=%5Bemail%5D",
        ),
        ("https://x.example/t?jane%40example.com", "https://x.example/t?%5Bemail%5D"),
        # Decoded with `+` as a plus too, whichever masks more, and until it stops changing.
        (
            "https://x.example/s?phone=+447700900123&e=jane%2540example.com&f=jane.doe+cards@example.com",
            "https://x.example/s?phone=%5Bphone%5D&e=%5Bemail%5D&f=%5Bemail%5D",
        ),
        (
            f"https://jane:hunter22@x.example/users/{EMAIL}/t?jane.doe%40example.com=1",
            "https://x.example/users/%5Bemail%5D/t?%5Bemail%5D=1",
        ),
        # Over the limit once redacted: the scheme and host alone, never a head that still holds the path.
        (f"https://x.example/c/{EMAIL}?q={EMAIL}" + "+a" * 900, "https://x.example"),
    ],
    ids=["empty-query", "query-and-fragment", "bare-value", "decoded-both-ways", "userinfo-path-and-key", "over-limit"],
)
def test_url_parts_are_redacted(url, expected):
    clean = redact_activity(_activity(request=ActivityRequest(source="zendesk", id="1", url=url)))

    assert clean.request is not None and clean.request.url == expected


def test_metadata_keys_are_redacted_and_a_collision_keeps_the_first(caplog):
    activity = _activity(metadata={EMAIL: "v1", "ok": 1, "a@b.io": "v2", "DOB 12/03/1985": True})

    with caplog.at_level(logging.WARNING, logger="entrove.redaction"):
        clean = redact_activity(activity)

    assert clean.metadata == {"[email]": "v1", "ok": 1, "DOB [dob]": True}
    assert [r.getMessage() for r in caplog.records if r.name == "entrove.redaction"] == [
        "1 metadata keys collided with another once redacted; kept the first of each"
    ]
    assert "jane" not in caplog.text and "v1" not in caplog.text


def test_patterns_and_rules_run_first_then_the_redactor_then_the_cut():
    calls: list[list[str]] = []

    def redactor(texts: list[str]) -> list[str]:
        calls.append(list(texts))
        return _names(texts)

    clean = redact_activity(
        _activity(
            requester=f"Jane Doe <{EMAIL}>",
            ask="",
            output="Sent to Jane Doe at 12 Rue de Rivoli, born 1 April 1990. " + "x" * 4000,
            request=ActivityRequest(source="zendesk", id="1", url="https://x.example/t?name=Jane+Doe#Jane%20Doe"),
        ),
        redactor=redactor,
    )

    # One call over every non-empty text, the URL's path, query and fragment included, already pattern-redacted.
    assert calls == [
        [
            "Jane Doe <[email]>",
            "Sent to Jane Doe at [address], born [dob]. " + "x" * 4000,
            "t",
            "name",
            "Jane Doe",
            "Jane Doe",
        ]
    ]
    assert (clean.requester, clean.ask) == ("[name] <[email]>", "")
    assert clean.output is not None and clean.output.startswith("Sent to [name] at [address], born [dob]. xxx")
    assert len(clean.output) == 4000 and clean.output.endswith("…")
    assert clean.request is not None and clean.request.url == "https://x.example/t?name=%5Bname%5D#%5Bname%5D"


def _raise(err: Exception) -> Any:
    def redactor(texts: list[str]) -> list[str]:
        raise err

    return redactor


@pytest.mark.parametrize(
    ("redactor", "message"),
    [
        (_raise(RedactionUnavailable("NER failed")), "NER failed"),
        (_raise(TimeoutError("Jane Doe")), "PII redaction is unavailable: the redactor raised TimeoutError"),
        (lambda texts: [], "PII redaction is unavailable: the redactor returned the wrong number of texts"),
    ],
    ids=["unavailable", "any-error", "wrong-length"],
)
def test_a_failed_redactor_raises_unavailable_without_the_text(redactor, message):
    with pytest.raises(RedactionUnavailable) as caught:
        redact_activity(_activity(output="Hi Jane Doe"), redactor=redactor)

    assert isinstance(caught.value, EntroveError)
    assert str(caught.value) == message


@pytest.mark.parametrize(
    ("fields", "field"),
    [
        ({"external_id": "ssn:123-45-6789"}, "externalId"),
        ({"request": ActivityRequest(source="zendesk", id=EMAIL)}, "request.id"),
        ({"intent": "call +44 7700 900123"}, "intent"),
        # A key refuses PII of any kind, digits alone included.
        ({"intent": "gift card GCSYN-7Q4F-9K2M-X3PL"}, "intent"),
        ({"step": StepRef(key="4111111111111111")}, "step.key"),
        ({"usage": [ModelUsage(model=EMAIL, input_tokens=1, output_tokens=1)]}, "usage[0].model"),
        ({"workflow": WorkflowRef(key="refund-DE89 3704 0044 0532 0130 00")}, "workflow.key"),
        ({"step": StepRef(key="check 123-45-6789")}, "step.key"),
        ({"tools": [ToolCall(name="ok"), ToolCall(name="lookup_AB123456C")]}, "tools[1].name"),
    ],
    ids=[
        "externalId",
        "request.id",
        "intent",
        "intent-code",
        "step.key-digits",
        "usage.model",
        "workflow.key",
        "step.key",
        "tool",
    ],
)
def test_an_id_with_pii_is_refused_without_its_value(caplog, fields, field):
    # Colliding metadata keys would log the external id, if the refusal didn't come first.
    activity = Activity.model_validate(
        {"external_id": "a0", "status": "done", "metadata": {EMAIL: 1, "a@b.io": 2}, **fields}
    )

    with caplog.at_level(logging.DEBUG), pytest.raises(RedactionRefused) as caught:
        redact_activity(activity, redactor=_names)

    assert caught.value.field == field
    assert str(caught.value) == f"{field} contains personal data that can't be masked"
    for value in ["jane", "7700", "DE89", "123-45", "AB123456C", "GCSYN", "4111"]:
        assert value not in repr(caught.value.args) and value not in caplog.text


@pytest.mark.parametrize(
    "activity",
    [
        Activity(
            external_id="zd:12345:67890",
            status="done",
            request=ActivityRequest(source="zendesk", id="12345", url="https://acme.zendesk.com/agent/tickets/12345"),
            intent="gift-card-not-received",
            workflow=WorkflowRef(key="gift-card-not-received", version=3),
            step=StepRef(key="find-order"),
            tools=[ToolCall(name="get_order"), ToolCall(name="zendesk:tickets/update")],
        ),
        # Digits alone are a ticket or order id, even when Luhn-valid or shaped like a NIR.
        *(_activity(request=ActivityRequest(source="zendesk", id=i)) for i in ["4111111111111111", "185057800608491"]),
        # `[code]` is masked in text, but it isn't an id kind: an id shaped like a gift card code is sent as given.
        Activity(external_id="GCSYN-7Q4F-9K2M-X3PL", status="done"),
        # A UUID is never refused, though one in 1,500 or so holds a phone-shaped run of digits.
        Activity(
            external_id="05102333-898e-4e2f-9cc2-a59b72cec3bd",
            status="done",
            workflow=WorkflowRef(id="05102333-898e-4e2f-9cc2-a59b72cec3bd"),
        ),
    ],
    ids=["typical", "luhn-valid", "nir-shaped", "code-shaped", "uuid"],
)
def test_ids_without_pii_pass_unchanged(activity):
    assert redact_activity(activity).to_api() == activity.to_api()
