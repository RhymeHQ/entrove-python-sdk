from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from entrove import (
    Activity,
    ActivityMode,
    ActivityRequest,
    ActivityResult,
    ActivityStatus,
    AgentRule,
    Intent,
    IntentSearchResult,
    IntentWorkflow,
    ModelCall,
    ModelUsage,
    Reference,
    StepRef,
    StepRule,
    ToolCall,
    ToolDefinition,
    WorkflowEdge,
    WorkflowGraph,
    WorkflowRef,
    WorkflowStep,
    WorkflowVersion,
)
from entrove.types import INT32_MAX


def test_workflow_one_of():
    assert WorkflowRef(key="runbook-X", version=2).to_api() == {"key": "runbook-X", "version": 2}
    assert WorkflowRef(id="5f0c").to_api() == {"id": "5f0c"}
    with pytest.raises(ValidationError):
        WorkflowRef()
    with pytest.raises(ValidationError):
        WorkflowRef(key="a", id="b")
    with pytest.raises(ValidationError):
        WorkflowRef(id="b", version=1)
    with pytest.raises(ValidationError):
        StepRef()


def test_cached_tokens_within_input():
    with pytest.raises(ValidationError):
        ModelUsage(model="m", input_tokens=10, output_tokens=1, cached_input_tokens=11)


def test_occurred_at_needs_offset_and_serializes_rfc3339():
    with pytest.raises(ValidationError):
        Activity(external_id="a", status="done", occurred_at=datetime(2026, 11, 5, 9, 0))
    a = Activity(external_id="a", status="done", occurred_at=datetime(2026, 11, 5, 9, 0, tzinfo=UTC))
    assert a.to_api()["occurredAt"] == "2026-11-05T09:00:00Z"
    parsed = Activity.model_validate({"externalId": "a", "status": "done", "occurredAt": "2026-11-05T10:00:00+01:00"})
    assert parsed.to_api()["occurredAt"] == "2026-11-05T10:00:00+01:00"


def test_activity_rejects_unknown_fields_and_bad_ids():
    with pytest.raises(ValidationError):
        Activity(external_id="a", status="done", sumary="typo")  # pyright: ignore[reportCallIssue]
    with pytest.raises(ValidationError):
        Activity(external_id="has space", status="done")
    with pytest.raises(ValidationError):
        Activity(external_id="..", status="done")  # only dots: a path segment that names another route
    with pytest.raises(ValidationError):
        Activity(external_id="a", status="done", run_id="..")  # run ids follow the external id's rules
    with pytest.raises(ValidationError):
        Activity(external_id="a", status="done", action="DraftReply")


def test_shadow_mode():
    assert Activity(external_id="a", status="done", mode=ActivityMode.SHADOW).to_api()["mode"] == "shadow"
    assert Activity(external_id="a", status="done", mode="live").mode == ActivityMode.LIVE
    assert "mode" not in Activity(external_id="a", status="done").to_api()
    with pytest.raises(ValidationError):
        Activity.model_validate({"externalId": "a", "status": "done", "mode": "replay"})
    with pytest.raises(ValidationError):
        Activity(external_id="a", status="done", mode=None)


def test_no_action_status():
    assert Activity(external_id="a", status=ActivityStatus.NO_ACTION).to_api()["status"] == "no_action"
    assert Activity.model_validate({"externalId": "a", "status": "no_action"}).status == ActivityStatus.NO_ACTION


def test_activity_accepts_camel_case_input():
    a = Activity.model_validate({"externalId": "a", "status": "pending", "escalationReason": "x"})
    assert a.escalation_reason == "x"


def test_response_tolerates_new_fields():
    r = ActivityResult.model_validate({"index": 0, "result": "created", "somethingNew": 1})
    assert r.ok


@pytest.mark.parametrize(
    ("model", "kwargs"),
    [
        (Activity, {"external_id": "a", "status": "done", "action": None}),
        (Activity, {"external_id": "a", "status": "done", "occurred_at": None}),
        (Activity, {"external_id": "a", "status": "done", "request": None}),
        (Activity, {"external_id": "a", "status": "done", "workflow": None}),
        (Activity, {"external_id": "a", "status": "done", "step": None}),
        (Activity, {"external_id": "a", "status": "done", "intent": None}),
        (Activity, {"external_id": "a", "status": "done", "references": None}),
        (Activity, {"external_id": "a", "status": "done", "metadata": None}),
        (ActivityRequest, {"source": "zendesk", "id": "1", "url": None}),
        (WorkflowRef, {"key": "k", "version": None}),
        (StepRef, {"key": "k", "id": None}),
        (ModelUsage, {"model": "m", "input_tokens": 1, "output_tokens": 1, "cached_input_tokens": None}),
        (ToolCall, {"name": "t", "ok": None}),
        (ToolCall, {"name": "t", "duration_ms": None}),
    ],
)
def test_explicit_null_rejected_where_api_forbids_it(model, kwargs):
    with pytest.raises(ValidationError, match="cannot be null"):
        model(**kwargs)


def test_explicit_null_clears_nullable_fields():
    a = Activity(
        external_id="a",
        status="done",
        summary=None,
        output=None,
        input_text=None,
        duration_ms=None,
        usage=None,
        tools=None,
        references=[Reference(system="s", ref="r", url=None)],
    )
    assert a.to_api() == {
        "externalId": "a",
        "status": "done",
        "summary": None,
        "output": None,
        "inputText": None,
        "durationMs": None,
        "usage": None,
        "tools": None,
        "references": [{"system": "s", "ref": "r", "url": None}],
    }


def test_integers_capped_at_int32():
    Activity(external_id="a", status="done", duration_ms=INT32_MAX)
    with pytest.raises(ValidationError):
        Activity(external_id="a", status="done", duration_ms=INT32_MAX + 1)
    with pytest.raises(ValidationError):
        ModelUsage(model="m", input_tokens=INT32_MAX + 1, output_tokens=0)


def test_tool_definition_serializes_parameters_as_given():
    schema = {"type": "object", "properties": {"order_id": {"type": "string"}}, "additionalProperties": False}
    tool = ToolDefinition(name="orders.get:v2/x-1", description="Look up an order", parameters=schema)
    assert tool.to_api() == {"name": "orders.get:v2/x-1", "description": "Look up an order", "parameters": schema}
    assert ToolDefinition.model_validate(tool.to_api()) == tool


@pytest.mark.parametrize(
    "kwargs",
    [
        {"name": "has space"},
        {"name": "-leading-dash"},
        {"name": "x" * 101},
        {"description": "x" * 2001},
        {"parameters": ["not", "an", "object"]},
        {"parameters": {"x": "y" * 16 * 1024}},
        {"parameters": {"x": "é" * 8 * 1024}},  # 16 KB counts UTF-8 bytes, not characters
        {"parameters": {"x": object()}},  # not JSON
        {"descripton": "typo"},
    ],
)
def test_tool_definition_validation(kwargs):
    with pytest.raises(ValidationError):
        ToolDefinition(**{"name": "get_order", "description": "", "parameters": {}, **kwargs})


def test_tool_definition_leaves_unset_description_and_parameters_to_the_server():
    tool = ToolDefinition(name="close_ticket")
    assert (tool.description, tool.parameters) == ("", {})
    assert tool.to_api() == {"name": "close_ticket"}


def test_tool_definition_parameters_up_to_16_kb():
    ToolDefinition(name="t", description="x" * 2000, parameters={"x": "y" * (16 * 1024 - 8)})


@pytest.mark.parametrize(
    ("model", "data"),
    [
        (WorkflowVersion, {"key": "k", "version": 1, "versionId": "v", "status": "draft", "new": 1}),
        (IntentWorkflow, {"key": "k", "version": 1, "new": 1}),
        (AgentRule, {"text": "t", "type": "policy", "appliesWhen": None, "new": 1}),
        (StepRule, {"text": "t", "strength": "never", "new": 1}),
        (Intent, {"id": "i", "name": "I", "workflow": None, "score": None, "new": 1}),
        (IntentSearchResult, {"requestId": "r", "strategy": "semantic", "totalIntents": 0, "intents": [], "new": 1}),
        (WorkflowEdge, {"to": "s", "kind": "loop", "new": 1}),
        (
            WorkflowStep,
            {
                "key": "s",
                "position": 1,
                "description": None,
                "executor": "robot",
                "systems": [],
                "rules": [],
                "tools": [],
                "next": [],
                "new": 1,
            },
        ),
        (WorkflowGraph, {"entryStep": None, "rules": [], "steps": [], "new": 1}),
    ],
)
def test_workflow_responses_tolerate_new_fields_and_values(model, data):
    assert model.model_validate(data).model_extra == {"new": 1}


def test_call_timing_serializes_in_camel_case():
    a = Activity(
        external_id="a",
        status="done",
        tools=[ToolCall(name="get_order", ok=True, duration_ms=5, offset_ms=10, step="find", id="t1", parent_id="m1")],
        model_calls=[ModelCall(model="m", offset_ms=0, duration_ms=9, id="m1", input_tokens=3)],
    )
    assert a.to_api()["tools"] == [
        {"name": "get_order", "ok": True, "durationMs": 5, "offsetMs": 10, "step": "find", "id": "t1", "parentId": "m1"}
    ]
    assert a.to_api()["modelCalls"] == [{"model": "m", "offsetMs": 0, "durationMs": 9, "id": "m1", "inputTokens": 3}]
    # The run and the step's end, sent only when set.
    step = StepRef(key="ask", completed=True, stop_reason="awaiting_reply")
    resumed = Activity(external_id="t:2", status="done", step=step, run_id="t:1", resumed_from="t:1").to_api()
    sent = (resumed["step"], resumed["runId"], resumed["resumedFrom"])
    assert sent == ({"key": "ask", "completed": True, "stopReason": "awaiting_reply"}, "t:1", "t:1")


@pytest.mark.parametrize(
    ("tools", "model_calls"),
    [
        ([{"name": "t", "offset_ms": -1}], []),
        ([{"name": "t", "offset_ms": INT32_MAX + 1}], []),
        ([{"name": "t", "step": None}], []),
        ([{"name": "t", "id": "x"}], [{"id": "x"}]),  # ids are shared across both lists
        ([{"name": "t", "parent_id": "nope"}], [{"id": "x"}]),
        ([], [{"parent_id": "x"}]),
        ([{"name": "t", "step": "x" * 201}], []),
        ([], [{"input_tokens": 1, "cached_input_tokens": 2}]),
    ],
)
def test_call_timing_validation(tools, model_calls):
    with pytest.raises(ValidationError):
        Activity.model_validate(
            {
                "external_id": "a",
                "status": "done",
                "tools": tools,
                "model_calls": [{"model": "m", "offset_ms": 0, "duration_ms": 0, **m} for m in model_calls],
            }
        )
