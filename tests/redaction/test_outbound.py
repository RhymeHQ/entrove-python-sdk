"""Every string the redacting clients send is either redacted or on an allowlist; ids with PII in them are refused."""

from __future__ import annotations

import logging
import types
import typing
from enum import Enum
from typing import Any

import pytest
from conftest import batch_body, respond
from pydantic import BaseModel

from entrove import Activity, ActivityRequest, Reference, StepRef, ToolCall, ToolDefinition, WorkflowRef
from entrove.redaction import AsyncRedactingEntrove, RedactingEntrove, redact_activity
from entrove.redaction._activity import text_slots

EMAIL = "jane.doe@example.com"


@pytest.fixture
def client_classes():
    return RedactingEntrove, AsyncRedactingEntrove


def _activity(n: int = 0, **fields: Any) -> Activity:
    return Activity(external_id=f"a{n}", status="done", **fields)


# --- URLs ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://acme.zendesk.com/agent/tickets/12345", "https://acme.zendesk.com/agent/tickets/12345"),
        ("https://acme.zendesk.com/agent/tickets/12345?", "https://acme.zendesk.com/agent/tickets/12345?"),
        (
            f"https://x.example/t/7?email={EMAIL}&tab=open&q=call+%2B44+7700+900123#from={EMAIL}",
            "https://x.example/t/7?email=%5Bemail%5D&tab=open&q=call%20%5Bphone%5D#from=%5Bemail%5D",
        ),
        ("https://x.example/t?jane%40example.com", "https://x.example/t?%5Bemail%5D"),
        # The path is the ticket's address: it is never touched.
        (f"https://x.example/users/{EMAIL}/t", f"https://x.example/users/{EMAIL}/t"),
    ],
    ids=["no-query", "empty-query", "query-and-fragment", "bare-value", "path"],
)
def test_url_query_values_and_fragment_are_redacted(url, expected):
    activity = _activity(
        request=ActivityRequest(source="zendesk", id="12345", url=url),
        references=[Reference(system="Zendesk", ref="t", url=url)],
    )

    clean = redact_activity(activity)

    assert clean.request is not None and clean.request.url == expected
    assert clean.references is not None and clean.references[0].url == expected


def test_url_slots_are_listed():
    data = _activity(
        request=ActivityRequest(source="zendesk", id="1", url="https://x.example/?a=b"),
        references=[
            Reference(system="Zendesk", ref="t"),
            Reference(system="Zendesk", ref="u", url="https://y.example"),
        ],
    ).model_dump(by_alias=False, exclude_unset=True)

    paths = [slot.path for slot in text_slots(data)]

    assert ("request", "url") in paths and ("references", 1, "url") in paths
    assert ("references", 0, "url") not in paths


def test_url_query_values_go_through_the_redactor(make_client, request):
    calls: list[list[str]] = []

    def mask(texts: list[str]) -> list[str]:
        calls.append(list(texts))
        return [t.replace("Jane Doe", "[name]") for t in texts]

    async def amask(texts: list[str]) -> list[str]:
        return mask(texts)

    is_async = request.node.callspec.params["make_client"] == "async"
    client, transport = make_client(respond(200, batch_body("created")), redactor=amask if is_async else mask)

    client.post_activity(
        _activity(request=ActivityRequest(source="zendesk", id="1", url="https://x.example/t?name=Jane+Doe#Jane%20Doe"))
    )

    assert calls == [["Jane Doe", "Jane Doe"]]
    assert transport.body()["activities"][0]["request"]["url"] == "https://x.example/t?name=%5Bname%5D#%5Bname%5D"


# --- metadata keys --------------------------------------------------------------------------------------------------


def test_metadata_keys_are_redacted_and_a_collision_keeps_the_first(caplog):
    activity = _activity(metadata={EMAIL: "v1", "ok": 1, "a@b.io": "v2", "DOB 12/03/1985": True})

    with caplog.at_level(logging.WARNING, logger="entrove.redaction"):
        clean = redact_activity(activity)

    assert clean.metadata == {"[email]": "v1", "ok": 1, "DOB [dob]": True}
    assert [r.getMessage() for r in caplog.records if r.name == "entrove.redaction"] == [
        "Metadata keys of activity a0 collided once redacted; kept the first of each"
    ]
    assert "jane" not in caplog.text and "v1" not in caplog.text


# --- id-like fields -------------------------------------------------------------------------------------------------

REFUSED = {
    "result": "rejected",
    "activityId": None,
    "resolved": None,
    "warnings": [],
    "error": {
        "code": "redaction_refused",
        "field": "request.id",
        "message": "Contains personal data and can't be masked",
    },
    "retryable": False,
}


@pytest.mark.parametrize(
    ("fields", "field"),
    [
        ({"request": ActivityRequest(source="zendesk", id=EMAIL)}, "request.id"),
        ({"intent": "call +44 7700 900123"}, "intent"),
        ({"workflow": WorkflowRef(key="refund-DE89 3704 0044 0532 0130 00")}, "workflow.key"),
        ({"step": StepRef(key="check 123-45-6789")}, "step.key"),
        ({"tools": [ToolCall(name="ok"), ToolCall(name="lookup_AB123456C")]}, "tools[1].name"),
    ],
    ids=["request.id", "intent", "workflow.key", "step.key", "tool"],
)
def test_an_id_with_pii_is_refused_without_a_request(make_client, caplog, fields, field):
    client, transport = make_client()

    with caplog.at_level(logging.WARNING, logger="entrove.redaction"):
        result = client.post_activity(_activity(**fields))

    assert transport.calls == []
    assert result.model_dump(by_alias=True, exclude={"index", "external_id"}) == {
        **REFUSED,
        "error": {**REFUSED["error"], "field": field, "sqlstate": None},
    }
    assert (result.index, result.external_id, result.ok) == (0, "a0", False)
    assert [r.getMessage() for r in caplog.records if r.name == "entrove.redaction"] == [
        f"Refused to send activity a0: {field} contains personal data that can't be masked"
    ]
    assert "jane" not in caplog.text and "7700" not in caplog.text


def test_a_mixed_batch_sends_the_rest_and_keeps_order_indexes_and_counts(make_client):
    body = batch_body("created", "updated")
    body["results"][0]["externalId"], body["results"][1]["externalId"] = "a1", "a3"
    client, transport = make_client(respond(200, body))

    batch = client.post_activities(
        [
            _activity(0, request=ActivityRequest(source="zendesk", id=EMAIL)),
            _activity(1),
            _activity(2, intent=EMAIL),
            _activity(3),
        ]
    )

    assert [a["externalId"] for a in transport.body()["activities"]] == ["a1", "a3"]
    assert [(r.index, r.external_id, r.result) for r in batch.results] == [
        (0, "a0", "rejected"),
        (1, "a1", "created"),
        (2, "a2", "rejected"),
        (3, "a3", "updated"),
    ]
    assert [r.error.field for r in batch.rejected if r.error] == ["request.id", "intent"]
    assert batch.request_id == "req_1"
    assert batch.counts.model_dump() == {"received": 4, "created": 1, "updated": 1, "stale": 0, "rejected": 2}


def test_an_all_refused_batch_makes_no_request(make_client):
    client, transport = make_client()

    batch = client.post_activities([_activity(0, intent=EMAIL), _activity(1, intent=EMAIL)])

    assert transport.calls == []
    assert batch.request_id == ""
    assert [(r.index, r.external_id, r.result) for r in batch.results] == [(0, "a0", "rejected"), (1, "a1", "rejected")]
    assert batch.counts.model_dump() == {"received": 2, "created": 0, "updated": 0, "stale": 0, "rejected": 2}


def test_post_all_returns_refused_items_as_rejected(make_client):
    body = batch_body("created")
    body["results"][0]["externalId"] = "a1"
    client, transport = make_client(respond(200, body))

    result = client.post_all([_activity(0, intent=EMAIL), _activity(1)], max_items=2)

    assert [a["externalId"] for a in transport.body()["activities"]] == ["a1"]
    [batch] = result.batch_results
    assert [(r.external_id, r.result) for r in batch.results] == [("a0", "rejected"), ("a1", "created")]
    assert result.dropped == []


def test_typical_ids_pass_unchanged(make_client):
    client, transport = make_client(respond(200, batch_body("created")))
    url = "https://acme.zendesk.com/agent/tickets/12345"
    activity = Activity(
        external_id="zd:12345:67890",
        status="done",
        request=ActivityRequest(source="zendesk", id="12345", url=url),
        intent="gift-card-not-received",
        workflow=WorkflowRef(key="gift-card-not-received", version=3),
        step=StepRef(key="find-order"),
        tools=[ToolCall(name="get_order"), ToolCall(name="zendesk:tickets/update")],
    )

    result = client.post_activity(activity)

    assert result.ok
    assert transport.body() == {"activities": [activity.to_api()]}


@pytest.mark.parametrize(
    "request_id",
    ["4111111111111111", "00012345", "215467891234567", "185057800608491"],
    ids=["luhn-valid", "leading-zero", "long", "nir-shaped"],
)
def test_numeric_ids_are_ids_not_pii(make_client, request_id):
    client, _ = make_client(respond(200, batch_body("created")))

    assert client.post_activity(_activity(request=ActivityRequest(source="zendesk", id=request_id))).ok


def test_code_shaped_ids_are_ids_not_pii(make_client):
    # `[code]` is masked in text, but it isn't an id kind: an id shaped like a gift card code is sent as given.
    client, transport = make_client(respond(200, batch_body("created")))
    activity = Activity(
        external_id="GCSYN-7Q4F-9K2M-X3PL",
        status="done",
        request=ActivityRequest(source="zendesk", id="AB12-CD34-EF56"),
        intent="gift card code 4821",
    )

    assert client.post_activity(activity).ok
    assert transport.body() == {"activities": [activity.to_api()]}


# --- the allowlist --------------------------------------------------------------------------------------------------

# Every string in a request body that is sent as given, and why. Anything else must be a redaction slot, so a new
# field can never skip redaction silently: add it to `text_slots` or, if it is an id or an enum, here.
ALLOWED: dict[str, str] = {
    "Activity.external_id": "id: refused if it holds PII",
    "Activity.action": "machine name, ^[a-z][a-z0-9_]*$",
    "Activity.intent": "id: refused if it holds PII",
    "Activity.request.source": "machine name, ^[a-z0-9-]*$",
    "Activity.request.id": "id: refused if it holds PII",
    "Activity.workflow.key": "id: refused if it holds PII",
    "Activity.workflow.id": "id: refused if it holds PII",
    "Activity.step.key": "id: refused if it holds PII",
    "Activity.step.id": "id: refused if it holds PII",
    "Activity.references.*.system": "system name, such as Zendesk",
    "Activity.usage.*.model": "model name",
    "Activity.tools.*.name": "id: refused if it holds PII",
    "ToolDefinition.name": "the agent's own tool, written by its developer",
    "ToolDefinition.description": "the agent's own tool, written by its developer",
}
# The intent search body is {"summary": ..., "limit": ...}: the summary is redacted by `search_intents`.
SEARCH_BODY_STRINGS = {"summary"}


def _strings(annotation: Any, path: str) -> list[str]:
    """The paths of the plain `str` values a field holds; enums and literals are not free text."""
    origin = typing.get_origin(annotation)
    if origin is typing.Annotated:
        return _strings(typing.get_args(annotation)[0], path)
    if origin in (typing.Union, types.UnionType):
        return [p for arg in typing.get_args(annotation) for p in _strings(arg, path)]
    if origin is list:
        return _strings(typing.get_args(annotation)[0], f"{path}.*")
    if origin is dict:
        return _strings(typing.get_args(annotation)[1], f"{path}.*")
    if isinstance(annotation, typing.TypeAliasType):
        return _strings(annotation.__value__, path)
    if annotation is str:
        return [path]
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return [p for name, f in annotation.model_fields.items() for p in _strings(f.annotation, f"{path}.{name}")]
    assert annotation is None or origin is typing.Literal or isinstance(annotation, type), annotation
    assert not (isinstance(annotation, type) and issubclass(annotation, str) and not issubclass(annotation, Enum))
    return []


def _slot_paths() -> set[str]:
    """The slots of an activity with every field set, as `Activity.<path>` with indexes and keys as `*`."""
    texts = {f: "x" for f in ["requester", "ask", "summary", "outcome", "escalation_reason", "output", "input_text"]}
    data = Activity.model_validate(
        {
            "external_id": "a0",
            "status": "done",
            **texts,
            "request": {"source": "zendesk", "id": "1", "url": "https://x.example/?a=b"},
            "references": [{"system": "Zendesk", "ref": "t", "url": "https://x.example/?a=b"}],
            "metadata": {"k": "v", "l": ["v"]},
        }
    ).model_dump(by_alias=False, exclude_unset=True)
    paths = set()
    for slot in text_slots(data):
        parts = [
            "*" if isinstance(p, int) or slot.path[0] == "metadata" and i > 0 else str(p)
            for i, p in enumerate(slot.path)
        ]
        paths.add(".".join(["Activity", *parts]))
    return paths


def test_every_outbound_string_is_redacted_or_allowed():
    strings = _strings(Activity, "Activity") + _strings(ToolDefinition, "ToolDefinition")
    slots = _slot_paths()

    unaccounted = [p for p in strings if p not in slots and p not in ALLOWED]
    assert unaccounted == [], "redact these in text_slots, or allow them as ids or enums"
    assert sorted(p for p in ALLOWED if p in slots) == []
    assert sorted(p for p in slots | set(ALLOWED) if p not in strings) == []
    # Metadata keys aren't fields, so they're redacted separately; see test_metadata_keys_are_redacted...
    assert {"summary"} == SEARCH_BODY_STRINGS
