"""`redact_activity`: patterns, rules, then the redactor over every text slot, cut to the limits; ids with PII refused."""

from __future__ import annotations

import logging
from typing import Any

import pytest

from entrove import Activity, ActivityRequest, EntroveError, Reference, StepRef, ToolCall, WorkflowRef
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
        references=[Reference(system="Zendesk", ref=f"ticket from {EMAIL}", url=url)],
        metadata={"note": f"cc {EMAIL}", "contacts": [EMAIL, "+1 555 123 4567", 3, None], "ok": True},
    )
    original = activity.to_api()

    clean = redact_activity(activity).to_api()

    assert activity.to_api() == original
    # URLs keep their scheme, host and path; query values and the fragment are redacted.
    clean_url = "https://support.example.com/tickets?requester=%5Bemail%5D"
    assert clean == {
        **original,
        **{field: "to [email]" for field in ["requester", "ask", "summary", "outcome", "output"]},
        "escalationReason": "to [email]",
        "inputText": "to [email]",
        "request": {"source": "zendesk", "id": "4111111111111111", "url": clean_url},
        "references": [{"system": "Zendesk", "ref": "ticket from [email]", "url": clean_url}],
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
        # The server counts UTF-16 units: an emoji is two, and is never split.
        ("summary", "a" + "😀" * 250, "a" + "😀" * 249 + "…"),
    ],
)
def test_cuts_to_the_server_limit(field, text, expected):
    assert getattr(redact_activity(_activity(**{field: text})), field) == expected


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://acme.zendesk.com/agent/tickets/12345?", "https://acme.zendesk.com/agent/tickets/12345?"),
        (
            f"https://x.example/t/7?email={EMAIL}&tab=open&q=call+%2B44+7700+900123#from={EMAIL}",
            "https://x.example/t/7?email=%5Bemail%5D&tab=open&q=call%20%5Bphone%5D#from=%5Bemail%5D",
        ),
        ("https://x.example/t?jane%40example.com", "https://x.example/t?%5Bemail%5D"),
        # The path is the ticket's address: it is never touched.
        (f"https://x.example/users/{EMAIL}/t", f"https://x.example/users/{EMAIL}/t"),
    ],
    ids=["empty-query", "query-and-fragment", "bare-value", "path"],
)
def test_url_query_values_and_fragment_are_redacted(url, expected):
    clean = redact_activity(_activity(request=ActivityRequest(source="zendesk", id="1", url=url)))

    assert clean.request is not None and clean.request.url == expected


def test_metadata_keys_are_redacted_and_a_collision_keeps_the_first(caplog):
    activity = _activity(metadata={EMAIL: "v1", "ok": 1, "a@b.io": "v2", "DOB 12/03/1985": True})

    with caplog.at_level(logging.WARNING, logger="entrove.redaction"):
        clean = redact_activity(activity)

    assert clean.metadata == {"[email]": "v1", "ok": 1, "DOB [dob]": True}
    assert [r.getMessage() for r in caplog.records if r.name == "entrove.redaction"] == [
        "Metadata keys of activity a0 collided once redacted; kept the first of each"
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

    # One call over every non-empty text, URL query values and fragment included, already pattern-redacted.
    assert calls == [
        ["Jane Doe <[email]>", "Sent to Jane Doe at [address], born [dob]. " + "x" * 4000, "Jane Doe", "Jane Doe"]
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
        ({"workflow": WorkflowRef(key="refund-DE89 3704 0044 0532 0130 00")}, "workflow.key"),
        ({"step": StepRef(key="check 123-45-6789")}, "step.key"),
        ({"tools": [ToolCall(name="ok"), ToolCall(name="lookup_AB123456C")]}, "tools[1].name"),
    ],
    ids=["externalId", "request.id", "intent", "workflow.key", "step.key", "tool"],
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
    for value in ["jane", "7700", "DE89", "123-45", "AB123456C"]:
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
        Activity(external_id="GCSYN-7Q4F-9K2M-X3PL", status="done", intent="gift card code 4821"),
    ],
    ids=["typical", "luhn-valid", "nir-shaped", "code-shaped"],
)
def test_ids_without_pii_pass_unchanged(activity):
    assert redact_activity(activity).to_api() == activity.to_api()
