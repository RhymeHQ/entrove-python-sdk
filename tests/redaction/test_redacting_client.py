from __future__ import annotations

import logging

import pytest
from conftest import batch_body, respond

from entrove import Activity, InternalServerError
from entrove.redaction import AsyncRedactingEntrove, RedactingEntrove

EMAIL = "jane.doe@example.com"


@pytest.fixture
def client_classes():
    return RedactingEntrove, AsyncRedactingEntrove


def _activity(n: int = 0) -> Activity:
    return Activity(external_id=f"a{n}", status="done", output=f"Sent to {EMAIL}")


@pytest.mark.parametrize(
    ("post", "batches"),
    [
        (lambda c: c.post_activity(_activity()), [1]),
        (lambda c: c.post_activity({"externalId": "a0", "status": "done", "output": f"Sent to {EMAIL}"}), [1]),
        (lambda c: c.post_activities([_activity(0), _activity(1)]), [2]),
        (lambda c: c.post_all([_activity(n) for n in range(3)], max_items=2), [2, 1]),
    ],
    ids=["post_activity", "mapping", "post_activities", "post_all"],
)
def test_every_post_sends_only_redacted_activities(make_client, post, batches):
    client, transport = make_client(*[respond(200, batch_body(*["created"] * n)) for n in batches])

    post(client)

    sent = [[a["output"] for a in transport.body(i)["activities"]] for i in range(len(transport.calls))]
    assert sent == [["Sent to [email]"] * n for n in batches]


def test_logs_server_redactions_and_dropped_batches_without_text(make_client, caplog):
    body = batch_body("created")
    body["results"][0]["warnings"] = [
        {"code": "pii_redacted", "field": "output", "message": f"Replaced name, email ({EMAIL}) with a placeholder"},
        {"code": "truncated", "field": "output", "message": "Cut to 4000 characters"},
    ]
    unavailable = respond(503, {"error": f"DLP failed on {EMAIL}", "code": "redaction_unavailable"})
    client, _ = make_client(respond(200, body), unavailable, unavailable, unavailable)

    with caplog.at_level(logging.WARNING, logger="entrove.redaction"):
        client.post_activity(_activity())
        with pytest.raises(InternalServerError):
            client.post_activity(_activity())

    assert [r.getMessage() for r in caplog.records if r.name == "entrove.redaction"] == [
        "Entrove redacted PII the client missed: external_id a0, field output, kinds email, name",
        "Entrove batch dropped after retries: 1 activities ['a0'], status 503, code redaction_unavailable",
    ]
    assert "jane" not in caplog.text
