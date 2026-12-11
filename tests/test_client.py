from __future__ import annotations

import asyncio
import logging
import re
from datetime import UTC, datetime
from typing import Any

import httpx2
import pytest
from conftest import API_KEY, BASE_URL, batch_body, respond, workflow_body, workflow_text_body

from entrove import (
    Activity,
    ActivityRequest,
    ActivityStatus,
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncEntrove,
    AuthenticationError,
    BadRequestError,
    ConflictError,
    Entrove,
    EntroveError,
    InternalServerError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
    StoredActivity,
    ToolDefinition,
    WorkflowPrompt,
    WorkflowRef,
)


def _activity(**kwargs) -> Activity:
    return Activity(external_id="zd:1:a", status=ActivityStatus.DONE, action="draft_reply", **kwargs)


def test_config_from_env(monkeypatch):
    monkeypatch.setenv("ENTROVE_API_KEY", API_KEY)
    monkeypatch.setenv("ENTROVE_BASE_URL", BASE_URL + "/")
    client = Entrove()
    assert client.base_url == BASE_URL


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"base_url": BASE_URL}, "API key"),
        ({"api_key": API_KEY}, "base URL"),
        ({"api_key": API_KEY, "base_url": "http://api.example.test"}, "https"),
    ],
)
def test_config_errors(monkeypatch, kwargs, match):
    monkeypatch.delenv("ENTROVE_API_KEY", raising=False)
    monkeypatch.delenv("ENTROVE_BASE_URL", raising=False)
    with pytest.raises(EntroveError, match=match):
        Entrove(**kwargs)


def test_http_allowed_for_localhost():
    assert Entrove(api_key=API_KEY, base_url="http://localhost:8080/api/agent/v1").base_url.startswith("http://")


def test_repr_hides_key():
    assert API_KEY not in repr(Entrove(api_key=API_KEY, base_url=BASE_URL))


def test_post_activities_sends_camel_case_and_omits_unset(make_client):
    client, transport = make_client(respond(200, batch_body("created", "not_held")))
    result = client.post_activities(
        [
            _activity(request=ActivityRequest(source="zendesk", id="1"), duration_ms=1200, summary=None),
            _activity(claim_token="worker-1:turn-7"),
        ]
    )

    call = transport.calls[0]
    assert call.method == "POST"
    assert str(call.url) == f"{BASE_URL}/activities"
    assert call.headers["Authorization"] == f"Bearer {API_KEY}"
    assert call.headers["User-Agent"].startswith("entrove-python/")
    assert transport.body() == {
        "activities": [
            {
                "externalId": "zd:1:a",
                "status": "done",
                "action": "draft_reply",
                "request": {"source": "zendesk", "id": "1"},
                "durationMs": 1200,
                "summary": None,
            },
            {"externalId": "zd:1:a", "status": "done", "action": "draft_reply", "claimToken": "worker-1:turn-7"},
        ]
    }
    assert result.counts.created == 1
    assert [r.result for r in result.rejected] == ["not_held"]  # another worker's live claim: not written


def test_mappings_are_sent_as_given(make_client):
    client, transport = make_client(respond(200, batch_body("updated")))
    client.post_activity({"externalId": "x", "status": "pending"})
    assert transport.body() == {"activities": [{"externalId": "x", "status": "pending"}]}


@pytest.mark.parametrize("n", [0, 101])
def test_batch_bounds(make_client, n):
    client, _ = make_client()
    with pytest.raises(ValueError):
        client.post_activities([_activity()] * n)


def test_me(make_client):
    client, transport = make_client(
        respond(
            200,
            {
                "agent": {"id": "a", "name": "Agent"},
                "orgId": "o",
                "key": {"prefix": "rhyme_ak1_00000000", "name": "k", "scopes": ["activities:write"]},
                "limits": {
                    "maxItems": 100,
                    "maxBodyBytes": 1048576,
                    "requestsPerMinute": 120,
                    "itemsPerMinute": 1000,
                    "dailyItems": 20000,
                },
                "usage": {"day": "2026-11-02", "items": 5},
                "serverTime": "2026-11-02T04:43:08.488Z",
            },
        )
    )
    me = client.me()
    assert transport.calls[0].method == "GET"
    assert me.limits.daily_items == 20000
    assert me.usage.items == 5


def test_get_activity_encodes_the_id_and_flattens_the_body(make_client):
    client, transport = make_client(
        respond(
            200,
            {
                "requestId": "req_g",
                "activity": {
                    "id": "4f9c",
                    "externalId": "zendesk:4822/1",
                    "status": "pending",
                    "mode": None,
                    "occurredAt": "2026-11-02T04:43:08Z",
                    "updatedAt": "2026-11-02T04:44:00.123Z",
                },
            },
        )
    )
    activity = client.get_activity("zendesk:4822/1")
    call = transport.calls[0]
    assert (call.method, str(call.url)) == ("GET", f"{BASE_URL}/activities/zendesk%3A4822%2F1")
    assert isinstance(activity, StoredActivity)
    assert (activity.request_id, activity.status, activity.mode) == ("req_g", ActivityStatus.PENDING, None)
    assert activity.updated_at.microsecond == 123000 and activity.updated_at.tzinfo is not None
    with pytest.raises(ValueError):
        client.get_activity("..")  # only dots: a path segment that names another route, so never sent
    assert len(transport.calls) == 1


def _stored_activity_body() -> dict[str, Any]:
    return {
        "id": "4f9c",
        "externalId": "zendesk:4822:1",
        "status": "pending",
        "mode": "shadow",
        "occurredAt": "2026-11-02T04:43:08Z",
        "updatedAt": "2026-11-02T04:44:00Z",
    }


@pytest.mark.parametrize(
    ("request_arg", "sent"),
    [
        (None, {}),  # the body servers without `request` accept
        (
            ActivityRequest(source="zendesk", id="4822", url="https://acme.zendesk.com/4822"),
            {"request": {"source": "zendesk", "id": "4822", "url": "https://acme.zendesk.com/4822"}},
        ),
        ({"source": "zendesk", "id": "4822"}, {"request": {"source": "zendesk", "id": "4822"}}),
    ],
    ids=["no-request", "model", "mapping"],
)
def test_claim_activity_sends_the_lease_and_parses_the_claim(make_client, request_arg, sent):
    activity = _stored_activity_body()
    client, transport = make_client(respond(200, {"requestId": "req_c", "result": "claimed", "activity": activity}))
    occurred = datetime(2026, 11, 2, 4, 43, 8, tzinfo=UTC)
    claim = client.claim_activity(
        "zendesk:4822:1",
        lease_seconds=300,
        mode="shadow",
        occurred_at=occurred,
        claim_token="worker-1:turn-7",
        request=request_arg,
    )
    call = transport.calls[0]
    assert (call.method, str(call.url)) == ("POST", f"{BASE_URL}/activities/zendesk%3A4822%3A1/claim")
    assert transport.body() == {
        "leaseSeconds": 300,
        "mode": "shadow",
        "occurredAt": "2026-11-02T04:43:08Z",
        "claimToken": "worker-1:turn-7",
        **sent,
    }
    assert (claim.result, claim.activity.status, claim.activity.request_id) == ("claimed", "pending", "req_c")


def test_claim_activity_generates_a_token_per_call_and_reuses_it_across_retries(make_client, sleeps):
    body = {"requestId": "req_c", "result": "claimed", "activity": _stored_activity_body()}
    client, transport = make_client(httpx2.ConnectError("reset"), respond(200, body), respond(200, body))
    client.claim_activity("zendesk:4822:1", lease_seconds=300)
    client.claim_activity("zendesk:4822:1", lease_seconds=300)
    tokens = [transport.body(i)["claimToken"] for i in range(3)]
    assert len(sleeps) == 1
    assert tokens[0] == tokens[1] != tokens[2]
    assert re.fullmatch(r"[0-9a-f]{32}", tokens[0])


@pytest.mark.parametrize(
    ("lease_seconds", "claim_token", "ticket"),
    [
        (0, None, None),
        (86_401, None, None),
        (300, "", None),
        (300, "has space", None),
        (300, "x" * 101, None),
        (300, None, {"source": "zendesk"}),  # a request without its id
    ],
)
def test_claim_activity_rejects_bad_arguments_without_a_request(make_client, lease_seconds, claim_token, ticket):
    client, transport = make_client()
    with pytest.raises(ValueError):
        client.claim_activity("zendesk:4822:1", lease_seconds=lease_seconds, claim_token=claim_token, request=ticket)
    assert transport.calls == []


@pytest.mark.parametrize("result", ["released", "not_held", "finished"])
def test_release_claim_sends_the_token_and_parses_the_result(make_client, result):
    client, transport = make_client(respond(200, {"requestId": "req_r", "result": result}))
    release = client.release_claim("zendesk:4822:1", claim_token="worker-1:turn-7")
    call = transport.calls[0]
    assert (call.method, str(call.url)) == ("POST", f"{BASE_URL}/activities/zendesk%3A4822%3A1/release")
    assert transport.body() == {"claimToken": "worker-1:turn-7"}
    assert (release.request_id, release.result) == ("req_r", result)


def test_get_activity_not_found(make_client, sleeps):
    client, transport = make_client(respond(404, {"error": "nope", "code": "activity_not_found"}))
    with pytest.raises(NotFoundError) as exc:
        client.get_activity("zendesk:1:1")
    assert exc.value.code == "activity_not_found"
    assert len(transport.calls) == 1 and sleeps == []


def test_status_error_parsing(make_client):
    client, _ = make_client(
        respond(
            400,
            {
                "error": "Invalid request body",
                "code": "invalid_request",
                "requestId": "req_x",
                "details": [{"code": "invalid_field", "field": "activities", "message": "too many"}],
            },
        )
    )
    with pytest.raises(BadRequestError) as exc:
        client.post_activity(_activity())
    assert exc.value.code == "invalid_request"
    assert exc.value.request_id == "req_x"
    assert exc.value.details[0].field == "activities"


def test_auth_error_not_retried(make_client, sleeps):
    client, transport = make_client(respond(401, {"error": "Invalid API key", "code": "unauthorized"}))
    with pytest.raises(AuthenticationError):
        client.me()
    assert len(transport.calls) == 1
    assert sleeps == []


def test_rate_limit_retried_after_retry_after(make_client, sleeps):
    client, transport = make_client(
        respond(429, {"error": "Too many requests", "code": "rate_limited", "retryAfter": 3}),
        respond(200, batch_body("created")),
    )
    assert client.post_activity(_activity()).result == "created"
    assert sleeps == [3.0]
    assert len(transport.calls) == 2


def test_quota_exceeded_not_retried(make_client, sleeps):
    client, _ = make_client(
        respond(429, {"error": "Daily limit", "code": "quota_exceeded"}, headers={"Retry-After": "3600"})
    )
    with pytest.raises(RateLimitError) as exc:
        client.post_activity(_activity())
    assert exc.value.retry_after == 3600
    assert sleeps == []


def test_long_retry_after_not_waited(make_client, sleeps):
    client, _ = make_client(respond(429, {"code": "rate_limited"}, headers={"Retry-After": "120"}))
    with pytest.raises(RateLimitError):
        client.me()
    assert sleeps == []


@pytest.mark.parametrize(
    ("body", "headers"),
    [
        ({"code": "rate_limited", "retryAfter": "abc"}, {}),
        ({"code": "rate_limited", "retryAfter": -5}, {}),
        ({"code": "rate_limited", "retryAfter": True}, {}),
        ({"code": "rate_limited"}, {"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}),
    ],
)
def test_malformed_retry_after_ignored(make_client, sleeps, body, headers):
    client, _ = make_client(respond(429, body, headers=headers), respond(200, batch_body("created")))
    assert client.post_activity(_activity()).result == "created"
    assert len(sleeps) == 1 and sleeps[0] <= 0.5  # jittered backoff, not the bad value


def test_retry_after_from_body_is_parsed_from_string_and_float(make_client, sleeps):
    client, _ = make_client(
        respond(429, {"code": "rate_limited", "retryAfter": "4"}),
        respond(429, {"code": "rate_limited", "retryAfter": 1.2}),
        respond(200, batch_body("created")),
    )
    client.post_activity(_activity())
    assert sleeps == [4.0, 2.0]


@pytest.mark.parametrize("results", [(), ("created", "created")])
def test_post_activity_needs_exactly_one_result(make_client, results):
    client, _ = make_client(respond(200, batch_body(*results)))
    with pytest.raises(EntroveError, match="results for 1 activity"):
        client.post_activity(_activity())


def test_server_error_retried_then_raised(make_client, sleeps):
    client, transport = make_client(*[respond(500, {"code": "internal_error"}, headers={"X-Request-Id": "r"})] * 3)
    with pytest.raises(InternalServerError) as exc:
        client.post_activity(_activity())
    assert exc.value.request_id == "r"
    assert len(transport.calls) == 3
    assert len(sleeps) == 2


def test_connection_errors_retried(make_client, sleeps):
    client, _ = make_client(
        httpx2.ConnectError("reset"),
        httpx2.ReadTimeout("slow"),
        respond(200, batch_body("updated")),
    )
    assert client.post_activity(_activity()).result == "updated"
    assert len(sleeps) == 2


def test_timeout_raised_when_retries_exhausted(make_client):
    client, _ = make_client(httpx2.ReadTimeout("slow"), max_retries=0)
    with pytest.raises(APITimeoutError):
        client.me()


def test_connection_error_type(make_client):
    client, _ = make_client(httpx2.ConnectError("reset"), max_retries=0)
    with pytest.raises(APIConnectionError):
        client.me()


def test_redirect_not_followed(make_client):
    client, transport = make_client(respond(302, headers={"Location": "https://elsewhere.test/"}))
    with pytest.raises(APIStatusError) as exc:
        client.me()
    assert exc.value.status_code == 302
    assert len(transport.calls) == 1


def test_non_json_success_body(make_client):
    client, _ = make_client(respond(200))
    with pytest.raises(EntroveError, match="non-JSON"):
        client.me()


def test_close_only_owned_http_client():
    owned = Entrove(api_key=API_KEY, base_url=BASE_URL)
    owned.close()
    assert owned._http.is_closed

    http = httpx2.Client()
    with Entrove(api_key=API_KEY, base_url=BASE_URL, http_client=http):
        pass
    assert not http.is_closed


def test_async_close_only_owned_http_client():
    async def run() -> None:
        owned = AsyncEntrove(api_key=API_KEY, base_url=BASE_URL)
        await owned.aclose()
        assert owned._http.is_closed

        http = httpx2.AsyncClient()
        async with AsyncEntrove(api_key=API_KEY, base_url=BASE_URL, http_client=http):
            pass
        assert not http.is_closed

    asyncio.run(run())


def test_unexpected_success_body_raises_entrove_error(make_client):
    client, _ = make_client(respond(200, {"counts": "nope"}))
    with pytest.raises(EntroveError, match="unexpected body"):
        client.post_activity(_activity())


def test_malformed_details_do_not_hide_the_error(make_client):
    client, _ = make_client(
        respond(400, {"error": "bad", "code": "invalid_request", "details": [{"field": "x"}, "junk", {"code": "c"}]})
    )
    with pytest.raises(BadRequestError) as exc:
        client.post_activity(_activity())
    assert [d.code for d in exc.value.details] == ["c"]


def test_retry_is_logged(make_client, caplog):
    client, _ = make_client(
        respond(500, {"code": "internal_error"}, headers={"X-Request-Id": "req_r"}),
        respond(200, batch_body("created")),
    )
    with caplog.at_level(logging.INFO, logger="entrove"):
        client.post_activity(_activity())
    [record] = caplog.records
    assert "Retrying POST /activities" in record.getMessage() and "req_r" in record.getMessage()


SUMMARY = "Customer says their gift card never arrived"


def _intent_search_body(strategy: str = "hybrid") -> dict[str, Any]:
    hybrid = strategy == "hybrid"
    return {
        "requestId": "req_s",
        "strategy": strategy,
        "totalIntents": 140 if hybrid else 2,
        "intents": [
            {
                "id": "gift-card-not-received",
                "name": "Gift card not received",
                "description": "The card never arrived",
                "workflow": {"key": "gift-card-not-received", "version": 3},
                "score": 0.0325 if hybrid else None,
                "somethingNew": True,
            },
            {"id": "refund-request", "name": "Refund request", "description": "", "workflow": None, "score": None},
        ],
    }


def _tool(name: str = "get_order", parameters: dict[str, Any] | None = None) -> ToolDefinition:
    return ToolDefinition(
        name=name,
        description="Look up an order",
        parameters=parameters or {"type": "object", "properties": {"id": {"type": "string"}}},
    )


@pytest.mark.parametrize("strategy", ["hybrid", "all"])
def test_search_intents(make_client, strategy):
    client, transport = make_client(respond(200, _intent_search_body(strategy)))
    result = client.search_intents(f"  {SUMMARY}\n")

    call = transport.calls[0]
    assert call.method == "POST"
    assert str(call.url) == f"{BASE_URL}/intents/search"
    assert call.headers["Authorization"] == f"Bearer {API_KEY}"
    assert call.headers["User-Agent"].startswith("entrove-python/")
    assert transport.body() == {"summary": SUMMARY}
    assert result.request_id == "req_s"
    assert result.strategy == strategy
    first, second = result.intents
    assert first.workflow is not None and (first.workflow.key, first.workflow.version) == ("gift-card-not-received", 3)
    assert first.score == (0.0325 if strategy == "hybrid" else None)
    assert first.model_extra == {"somethingNew": True}
    assert second.workflow is None and second.score is None and second.description == ""


def test_search_intents_sends_limit_when_given(make_client):
    client, transport = make_client(respond(200, _intent_search_body()))
    client.search_intents(SUMMARY, limit=5)
    assert transport.body() == {"summary": SUMMARY, "limit": 5}


@pytest.mark.parametrize(
    ("summary", "limit"),
    [("", None), ("   ", None), ("x" * 2001, None), (SUMMARY, 0), (SUMMARY, 101)],
)
def test_search_intents_rejects_bad_arguments_without_a_request(make_client, summary, limit):
    client, transport = make_client()
    with pytest.raises(ValueError) as exc:
        client.search_intents(summary, limit=limit)
    assert transport.calls == []
    if summary.strip():
        assert summary not in str(exc.value)


def test_search_intents_retries_when_unavailable(make_client, sleeps, caplog):
    client, transport = make_client(
        respond(
            503, {"error": "Search unavailable", "code": "intent_search_unavailable"}, headers={"Retry-After": "2"}
        ),
        respond(200, _intent_search_body()),
    )
    with caplog.at_level(logging.DEBUG, logger="entrove"):
        assert client.search_intents(SUMMARY).total_intents == 140
    assert sleeps == [2.0]
    assert transport.body(0) == transport.body(1)
    assert caplog.records and all(SUMMARY not in r.getMessage() for r in caplog.records)


def test_search_intents_uses_the_client_timeout(make_client):
    client, transport = make_client(respond(200, _intent_search_body()), timeout=3.0)
    client.search_intents(SUMMARY)
    assert transport.calls[0].extensions["timeout"]["read"] == 3.0


def test_get_workflow(make_client):
    client, transport = make_client(respond(200, workflow_body()))
    wf = client.get_workflow(
        "gift-card-not-received",
        tools=[_tool(), {"name": "send_reply", "description": "Reply", "parameters": {"type": "object"}}],
    )

    call = transport.calls[0]
    assert call.method == "POST"
    assert str(call.url) == f"{BASE_URL}/intents/gift-card-not-received/workflow"
    assert call.headers["Authorization"] == f"Bearer {API_KEY}"
    assert transport.body() == {
        "tools": [
            {
                "name": "get_order",
                "description": "Look up an order",
                "parameters": {"type": "object", "properties": {"id": {"type": "string"}}},
            },
            {"name": "send_reply", "description": "Reply", "parameters": {"type": "object"}},
        ]
    }
    assert wf.intent.id == "gift-card-not-received"
    assert wf.workflow.name == "Gift card not received"
    assert wf.prompt_format == "markdown"
    assert wf.tools == ["get_order"]
    assert wf.warnings[0].code == "tool_missing"

    graph = wf.graph
    assert graph.entry_step == "find-order"
    assert (graph.rules[0].type, graph.rules[0].applies_when) == ("guardrail", "always")
    assert graph.slots[0].values == ["pending", "delivered"]
    find = graph.step("find-order")
    assert find is not None
    assert find.systems[0].access == "read"
    assert (find.rules[0].strength, find.rules[0].condition) == ("should", None)
    assert [(e.to, e.kind, e.condition) for e in find.next] == [
        ("reply", "conditional", "delivered"),
        ("escalate", "otherwise", None),
        ("reply", "parallel", None),
    ]
    assert graph.step("missing") is None
    assert [s.key for s in graph.handovers] == ["escalate"]
    assert graph.handovers[0].handover_roles == ["Tier 2 support"]


def test_get_workflow_sends_version_and_encodes_the_id(make_client):
    client, transport = make_client(respond(200, workflow_body()))
    client.get_workflow("billing/refund request", version=2)
    assert str(transport.calls[0].url) == f"{BASE_URL}/intents/billing%2Frefund%20request/workflow"
    assert transport.body() == {"tools": [], "version": 2}


def test_get_workflow_serves_a_pinned_superseded_version(make_client):
    body = workflow_body()
    body["workflow"].update(version=2, versionId="v2", status="superseded")
    client, _ = make_client(respond(200, body))
    wf = client.get_workflow("gift-card-not-received", version=2)
    assert wf.workflow.status == "superseded"
    assert wf.workflow_ref() == WorkflowRef(key="gift-card-not-received", version=2)


def test_get_workflow_sends_tools_without_description_or_parameters_as_given(make_client):
    client, transport = make_client(respond(200, workflow_body()))
    client.get_workflow("i", tools=[ToolDefinition(name="close_ticket")])
    assert transport.body() == {"tools": [{"name": "close_ticket"}]}


def test_get_workflow_timeout(make_client):
    client, transport = make_client(respond(200, workflow_body()), respond(200, workflow_body()))
    client.get_workflow("i")
    client.get_workflow("i", timeout=30.0)
    assert transport.calls[0].extensions["timeout"]["read"] == 90.0
    assert transport.calls[1].extensions["timeout"]["read"] == 30.0


def test_workflow_ref_links_the_activity_to_the_version():
    ref = WorkflowPrompt.model_validate(workflow_body()).workflow_ref()
    assert ref == WorkflowRef(key="gift-card-not-received", version=3)
    assert _activity(workflow=ref).to_api()["workflow"] == {"key": "gift-card-not-received", "version": 3}


@pytest.mark.parametrize(
    "call",
    [
        lambda c: c.get_workflow(""),
        lambda c: c.get_workflow("i", tools=[_tool(f"t{n}") for n in range(129)]),
        lambda c: c.get_workflow("i", tools=[_tool(), {"name": "get_order", "description": "", "parameters": {}}]),
        lambda c: c.get_workflow("i", tools=[_tool("has space")]),
        lambda c: c.get_workflow("i", tools=[_tool(parameters={"x": "y" * 16 * 1024})]),
        lambda c: c.get_workflow("i", version=0),
    ],
    ids=["empty-id", "too-many-tools", "duplicate-names", "bad-name", "oversized-parameters", "version-0"],
)
def test_get_workflow_rejects_bad_arguments_without_a_request(make_client, call):
    client, transport = make_client()
    with pytest.raises(ValueError):
        call(client)
    assert transport.calls == []


@pytest.mark.parametrize(
    ("status", "code", "error"),
    [
        (403, "forbidden", PermissionDeniedError),
        (404, "intent_not_found", NotFoundError),
        (409, "workflow_not_published", ConflictError),
    ],
)
def test_get_workflow_errors(make_client, sleeps, status, code, error):
    client, transport = make_client(respond(status, {"error": "nope", "code": code, "requestId": "req_e"}))
    with pytest.raises(error) as exc:
        client.get_workflow("i")
    assert exc.value.code == code
    assert len(transport.calls) == 1
    assert sleeps == []


def test_get_workflow_retries_tool_mapping_unavailable_with_the_same_body(make_client, sleeps):
    client, transport = make_client(
        respond(
            503, {"error": "Mapping unavailable", "code": "tool_mapping_unavailable"}, headers={"Retry-After": "5"}
        ),
        respond(200, workflow_body()),
    )
    tools = (t for t in [_tool(), _tool("send_reply")])
    assert client.get_workflow("i", tools=tools).tools == ["get_order"]
    assert sleeps == [5.0]
    assert len(transport.calls) == 2
    assert transport.body(0) == transport.body(1)
    assert [t["name"] for t in transport.body(1)["tools"]] == ["get_order", "send_reply"]


def test_read_workflow(make_client):
    client, transport = make_client(respond(200, workflow_text_body()), timeout=3.0)
    wf = client.read_workflow("gift-card-not-received")

    call = transport.calls[0]
    assert call.method == "GET" and call.content == b""
    assert str(call.url) == f"{BASE_URL}/intents/gift-card-not-received/workflow"
    assert call.headers["Authorization"] == f"Bearer {API_KEY}"
    # The client's own timeout: there is no model call to wait on.
    assert call.extensions["timeout"]["read"] == 3.0
    assert wf.prompt == "# Gift card not received (v3)\n"
    assert wf.agent_prompt.startswith("## Rules for every workflow\n")
    assert (wf.prompt_format, wf.prompt_version) == ("markdown", "v3")
    assert wf.workflow_ref() == WorkflowRef(key="gift-card-not-received", version=3)


def test_read_workflow_pins_a_version_encodes_the_id_and_accepts_an_empty_agent_prompt(make_client):
    client, transport = make_client(respond(200, workflow_text_body(agent_prompt="")))
    assert client.read_workflow("billing/refund request", version=2).agent_prompt == ""
    assert str(transport.calls[0].url) == f"{BASE_URL}/intents/billing%2Frefund%20request/workflow?version=2"


@pytest.mark.parametrize(
    "call",
    [
        lambda c: c.read_workflow(""),
        lambda c: c.read_workflow("i", version=0),
        lambda c: c.read_workflow("i", version=-1),
    ],
    ids=["empty-id", "version-0", "version-negative"],
)
def test_read_workflow_rejects_bad_arguments_without_a_request(make_client, call):
    client, transport = make_client()
    with pytest.raises(ValueError):
        call(client)
    assert transport.calls == []


@pytest.mark.parametrize(
    ("status", "code", "error"),
    [
        (400, "invalid_query", BadRequestError),
        (403, "forbidden", PermissionDeniedError),
        (404, "intent_not_found", NotFoundError),
        (404, "workflow_not_found", NotFoundError),
        (404, "workflow_version_not_found", NotFoundError),
        (409, "workflow_not_published", ConflictError),
        # An instance that doesn't serve the route yet.
        (404, "not_found", NotFoundError),
    ],
)
def test_read_workflow_errors(make_client, sleeps, status, code, error):
    client, transport = make_client(respond(status, {"error": "nope", "code": code, "requestId": "req_e"}))
    with pytest.raises(error) as exc:
        client.read_workflow("i")
    assert exc.value.code == code
    assert len(transport.calls) == 1
    assert sleeps == []


def test_read_workflow_retries_a_server_error(make_client, sleeps):
    client, transport = make_client(
        respond(500, {"error": "boom", "code": "internal_error"}), respond(200, workflow_text_body())
    )
    assert client.read_workflow("i", version=3).workflow.version == 3
    assert len(transport.calls) == 2 and len(sleeps) == 1
    assert str(transport.calls[1].url) == f"{BASE_URL}/intents/i/workflow?version=3"
