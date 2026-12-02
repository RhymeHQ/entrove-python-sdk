"""The redacting clients with a context redactor: patterns first, then the redactor, then the cut."""

from __future__ import annotations

import logging
from typing import Any

import pytest
from conftest import batch_body, respond

import entrove.redaction._client as redacting_client
from entrove import Activity, EntroveError, Reference
from entrove.redaction import AsyncRedactingEntrove, RedactingEntrove, RedactionUnavailable

EMAIL = "jane.doe@example.com"
# What the fake redactor "finds": stands in for a context redactor such as spaCy NER.
FINDINGS = {"Jane Doe": "[name]", "12 Rue de Rivoli": "[address]", "1 April 1990": "[dob]", "AB123456C": "[id]"}
INTENTS = {"requestId": "req_s", "strategy": "search", "totalIntents": 0, "intents": []}


@pytest.fixture
def client_classes():
    return RedactingEntrove, AsyncRedactingEntrove


class FakeRedactor:
    """Masks `FINDINGS` and records each call; `fail` makes every call raise it instead."""

    def __init__(self, fail: Exception | None = None, result: list[str] | None = None):
        self.calls: list[list[str]] = []
        self.fail = fail
        self.result = result

    def mask(self, texts: list[str]) -> list[str]:
        self.calls.append(list(texts))
        if self.fail:
            raise self.fail
        if self.result is not None:
            return self.result
        out = []
        for text in texts:
            for found, placeholder in FINDINGS.items():
                text = text.replace(found, placeholder)
            out.append(text)
        return out


@pytest.fixture
def make(make_client, request):
    """`make_client` with a redactor: a plain function for the sync client, a coroutine function for the async one."""
    is_async = request.node.callspec.params["make_client"] == "async"

    def _make(redactor: FakeRedactor | None, *responses: Any) -> tuple[Any, Any]:
        if redactor is None:
            return make_client(*responses, redactor=None)
        if is_async:

            async def amask(texts: list[str]) -> list[str]:
                return redactor.mask(texts)

            return make_client(*responses, redactor=amask)
        return make_client(*responses, redactor=redactor.mask)

    return _make


def _activity(**fields: Any) -> Activity:
    return Activity(external_id="a0", status="done", **fields)


def test_patterns_run_first_then_the_redactor_then_the_cut(make):
    redactor = FakeRedactor()
    client, transport = make(redactor, respond(200, batch_body("created")))

    client.post_activity(
        _activity(
            requester=f"Jane Doe <{EMAIL}>",
            ask="",
            output="Sent to Jane Doe at 12 Rue de Rivoli, born 1 April 1990, NI AB123456C. " + "x" * 4000,
            summary="Jane Doe asked for a refund",
            references=[Reference(system="Zendesk", ref="ticket from Jane Doe")],
            metadata={"note": "for Jane Doe", "contacts": ["Jane Doe", 3], "ok": True},
        )
    )

    # One call for every non-empty part; the patterns already ran, so the email never reaches the redactor.
    assert redactor.calls == [
        [
            "Jane Doe <[email]>",
            "Jane Doe asked for a refund",
            # The heuristics already masked the address, date of birth and id.
            "Sent to Jane Doe at [address], born [dob], NI [id]. " + "x" * 4000,
            "ticket from Jane Doe",
            "for Jane Doe",
            "Jane Doe",
        ]
    ]
    sent = transport.body()["activities"][0]
    assert sent["requester"] == "[name] <[email]>"
    assert sent["ask"] == ""
    assert sent["summary"] == "[name] asked for a refund"
    assert sent["output"].startswith("Sent to [name] at [address], born [dob], NI [id]. xxx")
    assert len(sent["output"]) == 4000 and sent["output"].endswith("…")
    assert sent["references"][0]["ref"] == "ticket from [name]"
    assert sent["metadata"] == {"note": "for [name]", "contacts": ["[name]", 3], "ok": True}


def test_one_redactor_call_per_batch(make):
    redactor = FakeRedactor()
    client, transport = make(redactor, respond(200, batch_body("created", "created")))

    client.post_activities([_activity(output="Hi Jane Doe"), Activity(external_id="a1", status="done", ask="Jane Doe")])

    assert redactor.calls == [["Hi Jane Doe", "Jane Doe"]]
    assert [a.get("output") or a.get("ask") for a in transport.body()["activities"]] == ["Hi [name]", "[name]"]


def test_no_text_parts_means_no_redactor_call(make):
    redactor = FakeRedactor()
    client, _ = make(redactor, respond(200, batch_body("created")))

    client.post_activity(_activity(output=""))

    assert redactor.calls == []


@pytest.mark.parametrize(
    ("redactor", "error"),
    [
        (FakeRedactor(fail=RedactionUnavailable("NER failed")), "RedactionUnavailable"),
        (FakeRedactor(fail=TimeoutError("Jane Doe")), "TimeoutError"),
        (FakeRedactor(result=[]), "RedactionUnavailable"),
    ],
    ids=["unavailable", "any-error", "wrong-length"],
)
def test_a_failed_redactor_strips_the_free_text_and_logs_no_text(make, caplog, redactor, error):
    client, transport = make(redactor, respond(200, batch_body("created")))
    activity = _activity(
        requester="Jane Doe",
        ask="Refund for Jane Doe",
        output=f"Sent to Jane Doe, {EMAIL}",
        input_text="I'm Jane Doe",
        summary=f"Refund to {EMAIL}",
        outcome="Refunded",
        references=[Reference(system="Zendesk", ref=f"from {EMAIL}")],
        metadata={"note": f"cc {EMAIL}"},
    )

    with caplog.at_level(logging.WARNING, logger="entrove.redaction"):
        client.post_activity(activity)

    # The free-text fields are left out (not cleared with null); the rest is sent pattern-redacted.
    assert transport.body()["activities"][0] == {
        "externalId": "a0",
        "status": "done",
        "summary": "Refund to [email]",
        "outcome": "Refunded",
        "references": [{"system": "Zendesk", "ref": "from [email]"}],
        "metadata": {"note": "cc [email]"},
    }
    [record] = [r for r in caplog.records if r.name == "entrove.redaction"]
    assert record.levelno == logging.WARNING
    assert record.getMessage() == (
        f"Context redaction failed, sending 1 activities ['a0'] without requester, ask, output, input_text: {error}"
    )
    assert "Jane" not in caplog.text and "jane" not in caplog.text


def test_search_intents_sends_the_redacted_summary(make):
    redactor = FakeRedactor()
    client, transport = make(redactor, respond(200, INTENTS))

    client.search_intents(f"  Jane Doe can't log in from {EMAIL}  ")

    assert redactor.calls == [["  Jane Doe can't log in from [email]  "]]
    assert transport.body() == {"summary": "[name] can't log in from [email]"}


@pytest.mark.parametrize(
    "fail", [RedactionUnavailable("NER failed"), ValueError("Jane Doe")], ids=["unavailable", "any"]
)
def test_search_intents_raises_rather_than_send_unredacted_text(make, fail):
    client, transport = make(FakeRedactor(fail=fail))

    with pytest.raises(RedactionUnavailable) as caught:
        client.search_intents("Jane Doe can't log in")

    assert transport.calls == []
    assert isinstance(caught.value, EntroveError)
    assert "Jane" not in str(caught.value)


def test_without_a_redactor_patterns_only_and_says_so_once(make, caplog, monkeypatch):
    monkeypatch.setattr(redacting_client, "_said_context_redaction_is_off", False)
    with caplog.at_level(logging.INFO, logger="entrove.redaction"):
        client, transport = make(None, respond(200, batch_body("created")), respond(200, INTENTS))
        make(None)

        client.post_activity(_activity(output=f"Sent to Jane Doe, {EMAIL}"))
        client.search_intents(f"Jane Doe, {EMAIL}")

    assert transport.body(0)["activities"][0]["output"] == "Sent to Jane Doe, [email]"
    assert transport.body(1) == {"summary": "Jane Doe, [email]"}
    assert [r.getMessage() for r in caplog.records if r.name == "entrove.redaction"] == [
        "Context redaction is off: only patterns are redacted before sending. Pass redactor= to mask names, "
        "addresses, dates of birth and national ids too."
    ]
