from __future__ import annotations

import asyncio
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta

import pytest
from conftest import intent, workflow_prompt

from entrove import (
    Activity,
    ActivityBatchResult,
    ActivityRequest,
    ActivityResult,
    BatchCounts,
    ClaimLost,
    IntentSearchResult,
    InternalServerError,
    ItemError,
    NotFoundError,
    ToolDefinition,
)
from entrove.testing import AsyncFakeEntrove, FakeEntrove


def test_fake_records_payloads_as_the_client_sends_them():
    fake = FakeEntrove()
    fake.post_activity(
        Activity(external_id="t1", status="done", action="reply", request=ActivityRequest(source="zd", id="1"))
    )
    fake.post_activities(
        [{"externalId": "t2", "status": "pending", "anything": 1}, Activity(external_id="t3", status="done")]
    )

    assert fake.batches == [
        [{"externalId": "t1", "status": "done", "action": "reply", "request": {"source": "zd", "id": "1"}}],
        [{"externalId": "t2", "status": "pending", "anything": 1}, {"externalId": "t3", "status": "done"}],
    ]
    assert [item["externalId"] for item in fake.posted] == ["t1", "t2", "t3"]


def test_fake_returns_created_for_every_item_by_default():
    result = FakeEntrove().post_activities([Activity(external_id=f"t{i}", status="done") for i in range(3)])
    assert [r.result for r in result.results] == ["created"] * 3
    assert [r.external_id for r in result.results] == ["t0", "t1", "t2"]
    assert result.counts.created == 3 and result.rejected == []
    assert all(r.resolved is not None for r in result.results)


T0, T1 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC), datetime(2026, 12, 1, 9, 5, tzinfo=UTC)
TICKET = {"source": "zendesk", "id": "4822"}


@pytest.mark.parametrize(
    ("first", "then", "result", "stored"),
    [
        ("pending", "pending", "updated", "pending"),
        ("failed", "done", "updated", "done"),
        ("handed_over", "done", "updated", "done"),
        ("done", "pending", "stale", "done"),
        ("no_action", "failed", "stale", "no_action"),
    ],
)
def test_fake_upserts_by_external_id_like_the_api(first, then, result, stored):
    times = iter([T0, T1])
    fake = FakeEntrove(clock=lambda: next(times))
    created = fake.post_activity(Activity(external_id="t1", status=first, mode="shadow"))
    assert created.result == "created"
    batch = fake.post_activities([{"externalId": "t1", "status": then}])
    assert batch.results[0].result == result and getattr(batch.counts, result) == 1
    assert batch.results[0].activity_id == created.activity_id
    got = fake.get_activity("t1")
    assert (got.id, got.status, got.mode, got.occurred_at) == (created.activity_id, stored, "shadow", T0)
    assert got.updated_at == (T1 if result == "updated" else T0)
    assert got.request_id.startswith("req_fake_")


def test_fake_get_activity_raises_not_found_and_rejected_items_are_not_stored():
    fake = FakeEntrove()
    batch = fake.post_activities([{"externalId": "t1", "status": "finished"}, {"status": "done"}])
    assert [r.result for r in batch.results] == ["rejected", "rejected"] and batch.counts.rejected == 2
    with pytest.raises(NotFoundError) as exc:
        fake.get_activity("t1")
    assert exc.value.code == "activity_not_found"


@pytest.mark.parametrize(
    ("before", "age", "lease", "token", "result"),
    [
        (None, 0, 300, "b", "claimed"),
        ("pending", 0, 300, "b", "claimed"),
        ("claim", 300, 300, "b", "claimed"),
        ("failed", 0, 300, "b", "claimed"),
        ("no_action", 0, 300, "b", "finished"),
        ("claim", 299, 300, "a", "claimed"),
        ("claim", 299, 300, "b", "held"),
        ("claim", 0, 300, "a", "claimed"),
        ("claim", 30, 10, "b", "held"),
        ("claim-then-post", 300, 300, "b", "claimed"),
    ],
    ids=[
        "new",
        "posted-pending-has-no-lease",
        "takeover-after-expiry",
        "failed",
        "finished",
        "same-token-renews",
        "other-token-held",
        "retry-after-lost-response",
        "short-lease-cant-cut-the-holders",
        "a-post-doesnt-renew-the-lease",
    ],
)
def test_fake_claim_follows_the_lease_and_token_rule(before, age, lease, token, result):
    now = T0
    fake = FakeEntrove(clock=lambda: now)
    if before in ("claim", "claim-then-post"):
        fake.claim_activity("t1", lease_seconds=300, claim_token="a")  # a 300 s lease held under token "a"
    elif before is not None:
        fake.post_activity({"externalId": "t1", "status": before})
    if before == "claim-then-post":
        now = T0 + timedelta(seconds=200)
        fake.post_activity({"externalId": "t1", "status": "pending", "claimToken": "a"})
    written = now
    now = T0 + timedelta(seconds=age)
    claim = fake.claim_activity("t1", lease_seconds=lease, mode="shadow", claim_token=token)
    assert claim.result == result
    assert fake.claims[-1] == {"externalId": "t1", "leaseSeconds": lease, "mode": "shadow", "claimToken": token}
    stored_status = before if before in ("failed", "no_action") else "pending"
    status, updated_at = ("pending", now) if result == "claimed" else (stored_status, written)
    assert (claim.activity.status, claim.activity.updated_at) == (status, updated_at)
    assert fake.get_activity("t1").updated_at == updated_at
    if result == "claimed":  # the lease is now under this token, so any other is held
        assert fake.claim_activity("t1", lease_seconds=300, claim_token=f"not-{token}").result == "held"


@pytest.mark.parametrize(
    ("posts", "age", "results", "stored"),
    [
        ([{"status": "done"}], 0, ["not_held"], "pending"),
        ([{"status": "done", "claimToken": "b"}], 0, ["not_held"], "pending"),
        ([{"status": "pending", "claimToken": "a"}, {"status": "done"}], 0, ["updated", "not_held"], "pending"),
        ([{"status": "failed", "claimToken": "a"}, {"status": "pending"}], 0, ["updated", "updated"], "pending"),
        ([{"status": "done"}], 300, ["updated"], "done"),
    ],
    ids=["no-token", "other-token", "holders-pending-keeps-the-lease", "leaving-pending-clears-it", "lease-ran-out"],
)
def test_fake_posts_need_the_live_leases_claim_token(posts, age, results, stored):
    now = T0
    fake = FakeEntrove(clock=lambda: now)
    fake.claim_activity("t1", lease_seconds=300, claim_token="a")
    now = T0 + timedelta(seconds=age)
    batch = fake.post_activities([{"externalId": "t1", **p} for p in posts])
    assert [r.result for r in batch.results] == results
    assert [r.result for r in batch.rejected] == [r for r in results if r == "not_held"]  # not written: not ok
    assert fake.get_activity("t1").status == stored


@pytest.mark.parametrize(
    ("status", "age", "token", "result"),
    [
        ("pending", 0, "a", "released"),
        ("pending", 0, "b", "not_held"),
        ("pending", 300, "a", "not_held"),
        ("failed", 0, "a", "not_held"),
        ("done", 0, "a", "finished"),
    ],
    ids=["holder", "other-token", "lease-ran-out", "failed", "final"],
)
def test_fake_release_ends_only_the_live_holders_lease(status, age, token, result):
    now = T0
    fake = FakeEntrove(clock=lambda: now)
    fake.claim_activity("t1", lease_seconds=300, claim_token="a")
    if status != "pending":
        fake.post_activity({"externalId": "t1", "status": status, "claimToken": "a"})
    now = T0 + timedelta(seconds=age)
    assert fake.release_claim("t1", claim_token=token).result == result
    if result == "released":  # the next claim gets it at once
        assert fake.claim_activity("t1", lease_seconds=300, claim_token="b").result == "claimed"


def _turn(handle, fake, block):
    """What an agent's `with` block does with its claim."""
    if not handle.ok:
        return
    if block == "finish":
        handle.finish({"status": "done", "summary": "Replied"})
    elif block == "release":
        assert handle.release().result == "released"
        with pytest.raises(RuntimeError):
            handle.finish({"status": "done"})
    elif block in ("lost", "finish-not-held", "raise-when-taken-over"):
        fake.clock = lambda: T0 + timedelta(seconds=300)
        assert fake.claim_activity("t1", lease_seconds=300).result == "claimed"  # another worker takes over
        if block == "raise-when-taken-over":
            raise ValueError("the turn broke")
        with pytest.raises(ClaimLost):
            handle.renew() if block == "lost" else handle.finish({"status": "done"})
    elif block == "finish-raises":
        fake.error = InternalServerError("boom", status_code=500)
        with pytest.raises(InternalServerError):
            handle.finish({"status": "done"})
    elif block.startswith("finish-rejected"):
        fake.result = ActivityBatchResult(
            request_id="req_x",
            counts=BatchCounts(received=1, created=0, updated=0, stale=0, rejected=1),
            results=[
                ActivityResult(index=0, external_id="t1", result="rejected", error=ItemError(code="invalid_field"))
            ],
        )
        assert not handle.finish({"status": "done"}).ok
        if block == "finish-rejected-and-the-failed-post-fails":
            fake.error = InternalServerError("boom", status_code=500)
    elif block == "return-and-the-release-fails":
        fake.error = InternalServerError("boom", status_code=500)
    elif block.startswith("raise"):
        if block == "raise-and-the-failed-post-fails":
            fake.error = InternalServerError("boom", status_code=500)
        raise ValueError("the turn broke")


@pytest.mark.parametrize(
    ("before", "age", "result", "block", "posts", "released", "stored"),
    [
        (None, 0, "claimed", "finish", ["done"], False, "done"),
        ("claim", 299, "held", "finish", [], False, "pending"),
        ("claim", 300, "claimed", "raise", ["failed"], False, "failed"),
        ("failed", 0, "claimed", "return", [], True, "pending"),
        ("no_action", 0, "finished", "finish", [], False, "no_action"),
        (None, 0, "claimed", "raise-and-the-failed-post-fails", [], False, "pending"),
        (None, 0, "claimed", "release", [], True, "pending"),
        (None, 0, "claimed", "lost", [], False, "pending"),
        (None, 0, "claimed", "return-and-the-release-fails", [], False, "pending"),
        (None, 0, "claimed", "finish-rejected", ["done", "failed"], False, "failed"),
        (None, 0, "claimed", "finish-rejected-and-the-failed-post-fails", ["done"], False, "pending"),
        (None, 0, "claimed", "finish-raises", ["failed"], False, "failed"),
        (None, 0, "claimed", "finish-not-held", ["done"], False, "pending"),
        (None, 0, "claimed", "raise-when-taken-over", ["failed"], False, "pending"),
    ],
    ids=[
        "new",
        "held",
        "raise-after-takeover",
        "return-releases",
        "finished",
        "failed-post-fails",
        "explicit-release",
        "lost",
        "release-fails",
        "finish-rejected",
        "finish-rejected-and-failed-post-fails",
        "finish-raised",
        "finish-not-held-is-lost",
        "failed-post-not-held-is-ignored",
    ],
)
def test_fake_claim_exit_marks_raised_turns_failed_and_releases_unfinished_ones(
    before, age, result, block, posts, released, stored
):
    now = T0
    fake = FakeEntrove(clock=lambda: now)
    if before == "claim":
        fake.claim_activity("t1", lease_seconds=300, claim_token="other")  # another worker's lease
    elif before is not None:
        fake.post_activity({"externalId": "t1", "status": before})
    now = T0 + timedelta(seconds=age)
    seen = len(fake.posted)
    with pytest.raises(ValueError, match="the turn broke") if block.startswith("raise") else nullcontext():
        with fake.claim("t1", lease_seconds=300, mode="shadow", request=TICKET) as handle:
            _turn(handle, fake, block)

    assert (handle.result, handle.ok) == (result, result == "claimed")
    mine = fake.claims[1 if before == "claim" else 0]
    assert mine["request"] == TICKET
    if before is None:  # the claim created the activity, so it keeps the ticket
        assert (fake.get_activity("t1").model_extra or {})["request"] == TICKET
    # Every status post carries the claim's token, so it is written only while the claim holds the lease.
    assert [(p["status"], p["claimToken"]) for p in fake.posted[seen:]] == [(s, mine["claimToken"]) for s in posts]
    if posts[-1:] == ["failed"]:
        mode = handle.activity.mode  # the stored mode
        assert fake.posted[-1] == {
            "externalId": "t1",
            "status": "failed",
            "claimToken": mine["claimToken"],
            "mode": mode,
            "request": TICKET,
        }
    assert fake.get_activity("t1").status == stored
    # One release at most, under the claim's own token; then another worker can claim the turn at once.
    assert fake.releases == ([{"externalId": "t1", "claimToken": mine["claimToken"]}] if released else [])
    if released:
        assert fake.claim_activity("t1", lease_seconds=300).result == "claimed"


def test_fake_claim_finish_posts_once_under_the_claimed_id():
    fake = FakeEntrove()
    with fake.claim("t1", lease_seconds=300) as handle:
        with pytest.raises(ValueError):
            handle.finish(Activity(external_id="t2", status="done"))
        assert handle.finish(Activity(external_id="t1", status="done")).result == "updated"
        with pytest.raises(RuntimeError):
            handle.finish({"status": "done"})
    assert [p["externalId"] for p in fake.posted] == ["t1"]


def test_fake_claim_renew_reclaims_with_its_hidden_token():
    now = T0
    fake = FakeEntrove(clock=lambda: now)
    with fake.claim("t1", lease_seconds=300) as handle:
        now = T1
        assert handle.renew().result == "claimed"
        assert handle.activity.updated_at == fake.get_activity("t1").updated_at == T1
        assert fake.claim_activity("t1", lease_seconds=300).result == "held"  # a rival
        handle.finish({"status": "done"})
    token = fake.claims[0]["claimToken"]
    assert fake.claims[1]["claimToken"] == token
    assert token not in repr(handle) and all(token not in repr(getattr(handle, n)) for n in dir(handle) if n[0] != "_")
    assert [p["status"] for p in fake.posted] == ["done"]


def test_fake_claim_renew_after_a_takeover_raises_claim_lost():
    now = T0
    fake = FakeEntrove(clock=lambda: now)
    with pytest.raises(ClaimLost) as exc:
        with fake.claim("t1", lease_seconds=300) as handle:
            now = T0 + timedelta(seconds=300)
            assert fake.claim_activity("t1", lease_seconds=300).result == "claimed"  # another worker takes over
            handle.renew()
    assert exc.value.result == "held"
    assert fake.posted == []  # no `failed` over the other worker's lease


@pytest.mark.parametrize("raises", [True, False])
def test_async_fake_claim_marks_a_raised_turn_failed_and_releases_a_returned_one(raises):
    fake = AsyncFakeEntrove()

    async def run() -> None:
        async with fake.claim("t1", lease_seconds=300) as handle:
            assert handle.ok
            if raises:
                raise ValueError("the turn broke")

    with pytest.raises(ValueError) if raises else nullcontext():
        asyncio.run(run())
    assert [(p["status"], p["mode"]) for p in fake.posted] == ([("failed", "live")] if raises else [])
    assert [r["externalId"] for r in fake.releases] == ([] if raises else ["t1"])


def test_fake_returns_a_scripted_result_once():
    fake = FakeEntrove()
    scripted = ActivityBatchResult(
        request_id="req_x",
        counts=BatchCounts(received=1, created=0, updated=0, stale=0, rejected=1),
        results=[ActivityResult(index=0, external_id="t1", result="rejected", error=ItemError(code="invalid_field"))],
    )
    fake.result = scripted
    assert fake.post_activities([Activity(external_id="t1", status="done")]) is scripted
    assert fake.post_activity(Activity(external_id="t1", status="done")).result == "created"
    assert len(fake.batches) == 2


def test_fake_raises_a_scripted_error_once_without_recording():
    fake = FakeEntrove()
    fake.error = InternalServerError("boom", status_code=500)
    with pytest.raises(InternalServerError):
        fake.post_activity(Activity(external_id="t1", status="done"))
    assert fake.batches == []
    fake.post_activity(Activity(external_id="t1", status="done"))
    assert len(fake.batches) == 1


def test_fake_checks_batch_size_like_the_client():
    with pytest.raises(ValueError):
        FakeEntrove().post_activities([])


def test_fake_me():
    fake = FakeEntrove()
    assert "activities:write" in fake.me().key.scopes
    assert fake.me_calls == 1


def test_fake_search_intents_returns_every_intent():
    intents = [intent("gift-card-not-received"), intent("refund-request")]
    fake = FakeEntrove(intents=intents)
    result = fake.search_intents("  Customer wants a refund ", limit=5)
    assert result.strategy == "all"
    assert result.total_intents == 2
    assert result.intents == intents
    assert result.request_id.startswith("req_fake_")
    assert fake.search_intents("Where is my card").intents == intents
    assert fake.intent_searches == [{"summary": "Customer wants a refund", "limit": 5}, {"summary": "Where is my card"}]


def test_fake_search_intents_with_no_intents():
    result = FakeEntrove().search_intents("Customer wants a refund")
    assert result.intents == [] and result.total_intents == 0


def test_fake_search_intents_returns_a_scripted_result_once():
    fake = FakeEntrove(intents=[intent()])
    scripted = IntentSearchResult(
        request_id="req_x",
        strategy="hybrid",
        total_intents=140,
        intents=[intent("refund-request").model_copy(update={"score": 0.03})],
    )
    fake.intent_search_result = scripted
    assert fake.search_intents("Kunde möchte eine Rückerstattung") is scripted
    assert fake.search_intents("Customer wants a refund").strategy == "all"
    assert len(fake.intent_searches) == 2


def test_fake_get_workflow_records_the_request_and_returns_the_scripted_prompt():
    wf = workflow_prompt()
    fake = FakeEntrove(workflows={"gift-card-not-received": wf})
    tools = [
        ToolDefinition(name="get_order", description="Look up an order", parameters={"type": "object"}),
        {"name": "send_reply", "description": "Reply", "parameters": {}},
    ]
    assert fake.get_workflow("gift-card-not-received", tools=tools) is wf
    assert fake.get_workflow("gift-card-not-received", version=2, timeout=5.0) is wf
    assert fake.workflow_requests == [
        {
            "intentId": "gift-card-not-received",
            "tools": [
                {"name": "get_order", "description": "Look up an order", "parameters": {"type": "object"}},
                {"name": "send_reply", "description": "Reply", "parameters": {}},
            ],
        },
        {"intentId": "gift-card-not-received", "tools": [], "version": 2},
    ]
    assert [s.key for s in wf.graph.handovers] == ["escalate"]


def test_fake_get_workflow_for_an_unknown_intent_raises_not_found():
    fake = FakeEntrove(workflows={"gift-card-not-received": workflow_prompt()})
    with pytest.raises(NotFoundError) as exc:
        fake.get_workflow("refund-request")
    assert exc.value.status_code == 404
    assert exc.value.code == "intent_not_found"
    assert fake.workflow_requests == [{"intentId": "refund-request", "tools": []}]


@pytest.mark.parametrize(
    "call",
    [lambda f: f.search_intents("Customer wants a refund"), lambda f: f.get_workflow("gift-card-not-received")],
    ids=["search_intents", "get_workflow"],
)
def test_fake_raises_a_scripted_error_once_on_intent_and_workflow_calls(call):
    fake = FakeEntrove(intents=[intent()], workflows={"gift-card-not-received": workflow_prompt()})
    fake.error = InternalServerError("boom", status_code=500)
    with pytest.raises(InternalServerError):
        call(fake)
    assert fake.intent_searches == [] and fake.workflow_requests == []
    call(fake)
    assert len(fake.intent_searches) + len(fake.workflow_requests) == 1


@pytest.mark.parametrize(
    "call",
    [
        lambda f: f.search_intents("   "),
        lambda f: f.search_intents("Customer wants a refund", limit=0),
        lambda f: f.get_workflow(""),
        lambda f: f.get_workflow("gift-card-not-received", version=0),
        lambda f: f.get_workflow(
            "gift-card-not-received", tools=[{"name": "get_order", "description": "", "parameters": {}}] * 2
        ),
        lambda f: f.get_workflow(
            "gift-card-not-received", tools=[{"name": f"t{n}", "description": "", "parameters": {}} for n in range(129)]
        ),
    ],
    ids=["blank-summary", "limit-0", "empty-id", "version-0", "duplicate-tools", "too-many-tools"],
)
def test_fake_checks_intent_and_workflow_arguments_like_the_client(call):
    fake = FakeEntrove(workflows={"gift-card-not-received": workflow_prompt()})
    with pytest.raises(ValueError):
        call(fake)
    assert fake.intent_searches == [] and fake.workflow_requests == []


def test_async_fake_intents_and_workflows():
    wf = workflow_prompt()
    fake = AsyncFakeEntrove(intents=[intent()], workflows={"gift-card-not-received": wf})

    async def run() -> None:
        assert (await fake.search_intents("Customer wants a refund")).intents == [intent()]
        assert await fake.get_workflow("gift-card-not-received") is wf

    asyncio.run(run())
    assert fake.intent_searches == [{"summary": "Customer wants a refund"}]
    assert fake.workflow_requests == [{"intentId": "gift-card-not-received", "tools": []}]


def test_fakes_work_as_context_managers_like_the_clients():
    with FakeEntrove() as fake:
        assert fake.me_calls == 0

    async def run() -> None:
        async with AsyncFakeEntrove() as afake:
            assert (await afake.me()).key.scopes

    asyncio.run(run())


def test_fake_latest_activity_serves_the_newest_turn_on_the_request_like_the_api():
    fake = FakeEntrove(workflows={"gift-card-not-received": workflow_prompt()})
    ticket = {"source": "zendesk", "id": "1"}
    # Each turn claims with its request, then posts its end; a later post keeps the first step unless it completes one
    # or says why it stopped.
    turns = [
        ("zd:1:a", "live", 1, {"key": "ask", "completed": True, "stopReason": "awaiting_reply"}, ticket),
        ("zd:1:b", "shadow", 2, {"key": "ask", "completed": True, "stopReason": "awaiting_reply"}, ticket),
        ("zd:1:c", "live", 3, {"key": "act", "completed": False, "stopReason": "step_cap"}, ticket),
        ("zd:2:a", "live", 4, {"key": "act"}, {"source": "zendesk", "id": "2"}),
    ]
    for external_id, mode, minute, step, request in turns:
        occurred = datetime(2026, 12, 4, 10, minute, tzinfo=UTC)
        fake.claim_activity(
            external_id, lease_seconds=60, mode=mode, occurred_at=occurred, claim_token="t", request=request
        )
        tools = [{"name": "get_order", "ok": True, "step": step["key"]}, {"name": "triage", "ok": True}]
        tools.append({"name": "lookup", "ok": minute != 1, "step": "find-order"})
        # A check nested in a tool call is never listed, at the end step nor in the run, as on the server; a call nested
        # under a model call is the model's own and is.
        tools.append({"name": "validate", "ok": True, "id": "v"})
        tools += [{"name": "get_order", "ok": False, "step": s, "parentId": "v"} for s in (step["key"], "find-order")]
        tools.append({"name": "refund", "ok": True, "step": step["key"], "parentId": "m1"})
        # zd:1:c resumes zd:1:a's run; zd:1:a, the run's first turn, has no run id of its own.
        run = (
            {"runId": "zd:1:a"}
            if external_id == "zd:1:c"
            else {}
            if external_id == "zd:1:a"
            else {"runId": external_id}
        )
        fake.post_activity(
            {
                "externalId": external_id,
                "status": "done",
                "step": step,
                "workflow": {"key": "gift-card-not-received", "version": 3},
                "tools": tools,
                "claimToken": "t",
                **run,
            }
        )
    fake.post_activity({"externalId": "zd:1:c", "status": "done", "step": {"key": "other"}, "runId": "zd:1:x"})
    fake.post_activity({"externalId": "zd:2:a", "status": "done", "step": {"key": "ask", "stopReason": "error"}})
    # A newer turn the agent chose not to act on doesn't hide the paused run.
    later = datetime(2026, 12, 4, 11, tzinfo=UTC)
    fake.claim_activity("zd:1:d", lease_seconds=60, occurred_at=later, claim_token="t", request=ticket)
    fake.post_activity({"externalId": "zd:1:d", "status": "no_action", "claimToken": "t"})

    latest = fake.latest_activity(ticket)
    assert latest is not None and latest.step is not None
    assert (latest.external_id, latest.step.key, latest.run_id, latest.resumable) == ("zd:1:c", "act", "zd:1:a", False)
    assert [c.name for c in latest.step_calls] == ["get_order", "refund"]  # only the end step's calls
    # Its run: the same request and mode, oldest first, only calls at a step key of the turn's workflow version.
    assert latest.run is not None and not latest.run.truncated
    assert [(t.external_id, [(c.name, c.ok, c.step) for c in t.calls]) for t in latest.run.turns] == [
        ("zd:1:a", [("lookup", False, "find-order")]),
        ("zd:1:c", [("lookup", True, "find-order")]),
    ]
    shadow = fake.latest_activity(ticket, mode="shadow")
    assert shadow is not None and (shadow.external_id, shadow.resumable) == ("zd:1:b", True)
    older = fake.latest_activity(ticket, mode="live", exclude_external_id="zd:1:c")
    assert older is not None and older.external_id == "zd:1:a" and older.run is None  # no run id of its own
    other = fake.latest_activity({"source": "zendesk", "id": "2"})
    assert other is not None and other.step is not None and (other.step.key, other.resumable) == ("ask", True)
    assert fake.latest_activity({"source": "zendesk", "id": "9"}) is None
    assert fake.latest_reads[1] == {"request": ticket, "mode": "shadow"}
    assert asyncio.run(AsyncFakeEntrove().latest_activity(ticket)) is None
