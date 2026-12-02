from __future__ import annotations

import pytest

from entrove import Activity, ActivityRequest, Reference
from entrove.redaction import redact_activity

EMAIL = "jane.doe@example.com"
TEXT_FIELDS = ["requester", "ask", "summary", "outcome", "escalation_reason", "output", "input_text"]


def _activity(**fields) -> Activity:
    return Activity(external_id="turn-1", status="done", **fields)


@pytest.mark.parametrize("field", TEXT_FIELDS)
def test_redacts_each_text_field(field):
    assert getattr(redact_activity(_activity(**{field: f"to {EMAIL}"})), field) == "to [email]"


def test_redacts_references_urls_and_metadata_only_and_leaves_the_original_alone():
    url = f"https://support.example.com/tickets?requester={EMAIL}"
    activity = _activity(
        ask=None,
        request=ActivityRequest(source="zendesk", id="4111111111111111", url=url),
        intent=f"refund for {EMAIL}",
        references=[Reference(system="Zendesk", ref=f"ticket from {EMAIL}", url=url)],
        metadata={"note": f"cc {EMAIL}", "contacts": [EMAIL, "+1 555 123 4567", 3, None], "ok": True},
    )
    original = activity.to_api()

    clean = redact_activity(activity).to_api()

    assert activity.to_api() == original
    # Unset fields stay unset and null stays null: a null clears the stored value.
    # URLs keep their scheme, host and path; query values and the fragment are redacted.
    clean_url = "https://support.example.com/tickets?requester=%5Bemail%5D"
    assert clean == {
        **original,
        "request": {"source": "zendesk", "id": "4111111111111111", "url": clean_url},
        "references": [{"system": "Zendesk", "ref": "ticket from [email]", "url": clean_url}],
        "metadata": {"note": "cc [email]", "contacts": ["[email]", "[phone]", 3, None], "ok": True},
    }


@pytest.mark.parametrize(
    ("field", "text", "expected"),
    [
        ("requester", "a" * 200, "a" * 200),
        ("requester", "a" * 201, "a" * 199 + "…"),
        ("output", "a" * 4001, "a" * 3999 + "…"),
        ("input_text", "a" * 5000, "a" * 5000),
        # Redacted before it is cut, so a long email can't be cut in half and slip through.
        ("output", "x" * 3990 + " " + EMAIL, "x" * 3990 + " [email]"),
        ("summary", "a" * 495 + f" {EMAIL} and more text", "a" * 495 + " …"),
        # The server counts UTF-16 units: an emoji is two, and is never split.
        ("summary", "😀" * 250, "😀" * 250),
        ("summary", "a" + "😀" * 250, "a" + "😀" * 249 + "…"),
    ],
)
def test_cuts_to_the_server_limit(field, text, expected):
    assert getattr(redact_activity(_activity(**{field: text})), field) == expected
