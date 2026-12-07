from __future__ import annotations

import asyncio
import time
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta

import pytest
from conftest import intent, workflow_prompt

from entrove import (
    Activity,
    ActivityBatchResult,
    ActivityRequest,
    ActivityResult,
    AgentStopped,
    BatchCounts,
    ClaimCancelled,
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
    items = [
        {"externalId": "t1", "status": "finished"},
        {"status": "done"},
        {"externalId": "t1", "status": "cancelled"},
    ]
    batch = fake.post_activities(items)  # `cancelled` is set only by Entrove, never posted
    assert [r.result for r in batch.results] == ["rejected"] * 3 and batch.counts.rejected == 3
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


_ACKED = ("renew-cancelled", "agent-stopped-mid-turn")  # exit acknowledges the stop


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
    elif block in ("renew-cancelled", "finish-cancelled"):
        assert fake.cancel("t1") == "cancelled"
        with pytest.raises(ClaimCancelled):
            handle.renew() if block == "renew-cancelled" else handle.finish({"status": "done"})
    elif block == "agent-stopped-mid-turn":
        fake.stop_agent()  # the platform cancels the in-flight run
        with pytest.raises(ClaimCancelled):
            handle.renew()
    elif block.startswith("renew-agent-stopped"):  # the lease ran out, so the stop left the run pending
        fake.clock = lambda: T0 + timedelta(seconds=300)
        fake.stop_agent()
        with pytest.raises(ClaimCancelled) as exc:  # the renew is refused: the turn stops as for a cancel
            handle.renew()
        assert (exc.value.result, type(exc.value.__cause__)) == ("agent_stopped", AgentStopped)
        if block.endswith("finish"):  # the activity is still the claim's: a committed turn is recorded
            assert handle.finish({"status": "done"}).result == "updated"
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
        ("cancelled", 0, "finished", "finish", [], False, "cancelled"),
        (None, 0, "claimed", "raise-and-the-failed-post-fails", [], False, "pending"),
        (None, 0, "claimed", "release", [], True, "pending"),
        (None, 0, "claimed", "lost", [], False, "pending"),
        (None, 0, "claimed", "return-and-the-release-fails", [], False, "pending"),
        (None, 0, "claimed", "finish-rejected", ["done", "failed"], False, "failed"),
        (None, 0, "claimed", "finish-rejected-and-the-failed-post-fails", ["done"], False, "pending"),
        (None, 0, "claimed", "finish-raises", ["failed"], False, "failed"),
        (None, 0, "claimed", "finish-not-held", ["done"], False, "pending"),
        (None, 0, "claimed", "raise-when-taken-over", ["failed"], False, "pending"),
        (None, 0, "claimed", "renew-cancelled", ["failed"], False, "cancelled"),
        (None, 0, "claimed", "finish-cancelled", ["done"], False, "cancelled"),
        (None, 0, "claimed", "agent-stopped-mid-turn", ["failed"], False, "cancelled"),
        (None, 0, "claimed", "renew-agent-stopped", ["failed"], False, "failed"),  # plain failed, not acknowledged
        (None, 0, "claimed", "renew-agent-stopped-then-finish", ["done"], False, "done"),
    ],
    ids=[
        "new",
        "held",
        "raise-after-takeover",
        "return-releases",
        "finished",
        "already-cancelled",
        "failed-post-fails",
        "explicit-release",
        "lost",
        "release-fails",
        "finish-rejected",
        "finish-rejected-and-failed-post-fails",
        "finish-raised",
        "finish-not-held-is-lost",
        "failed-post-not-held-is-ignored",
        "renew-cancelled-is-acknowledged-at-exit",
        "finish-cancelled-is-written-then-lost",
        "agent-stopped-mid-turn",
        "renew-agent-stopped",
        "renew-agent-stopped-then-finish",
    ],
)
def test_fake_claim_exit_marks_raised_turns_failed_and_releases_unfinished_ones(
    before, age, result, block, posts, released, stored
):
    now = T0
    fake = FakeEntrove(clock=lambda: now)
    if before == "claim":
        fake.claim_activity("t1", lease_seconds=300, claim_token="other")  # another worker's lease
    elif before == "cancelled":
        fake.post_activity({"externalId": "t1", "status": "pending"})
        fake.cancel("t1")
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
            **({"metadata": {"cancelled": True}} if block in _ACKED else {}),
        }
    assert fake.get_activity("t1").status == stored
    # One release at most, under the claim's own token; then another worker can claim the turn at once.
    assert fake.releases == ([{"externalId": "t1", "claimToken": mine["claimToken"]}] if released else [])
    if released:
        assert fake.claim_activity("t1", lease_seconds=300).result == "claimed"


def test_fake_stopped_agent_refuses_every_claim_and_new_pending_activity_until_resumed():
    fake = FakeEntrove()
    fake.post_activities([{"externalId": s, "status": s} for s in ("pending", "failed", "done")])
    fake.claim_activity("held", lease_seconds=300, claim_token="other")
    fake.clock = lambda: datetime.now(UTC) - timedelta(minutes=10)
    fake.claim_activity("expired", lease_seconds=300, claim_token="mine")  # its lease ran out before the stop
    fake.clock = lambda: datetime.now(UTC)
    seeded = len(fake.posted)
    fake.stop_agent()  # cancels only the run under a live lease
    assert {k: str(a.status) for k, a in fake.activities.items()} == {
        "pending": "pending",
        "failed": "failed",
        "done": "done",
        "held": "cancelled",
        "expired": "pending",
    }
    for external_id in ("new", "failed", "pending"):  # would be claimed: refused, and leaving the block posts nothing
        with pytest.raises(AgentStopped) as exc, fake.claim(external_id, lease_seconds=300):
            pytest.fail("the block must not run")
        assert (exc.value.status_code, exc.value.code) == (409, "agent_stopped")
    afake = AsyncFakeEntrove()
    afake.stop_agent()

    async def aturn() -> None:
        async with afake.claim("new", lease_seconds=300):
            pytest.fail("the block must not run")

    with pytest.raises(AgentStopped):
        asyncio.run(aturn())
    assert (afake.activities, afake.posted, afake.releases) == ({}, [], [])
    with pytest.raises(AgentStopped):  # a renew under the lapsed lease's own token too
        fake.claim_activity("expired", lease_seconds=300, claim_token="mine")
    assert [fake.claim_activity(k, lease_seconds=300).result for k in ("held", "done")] == ["finished"] * 2
    assert "new" not in fake.activities and fake.get_activity("failed").status == "failed"
    assert (fake.posted[seeded:], fake.releases) == ([], [])

    batch = fake.post_activities(
        [
            {"externalId": "new", "status": "pending"},
            {"externalId": "reported", "status": "done"},  # a new final item: the work is done, so it is kept
            {"externalId": "held", "status": "done"},
            {"externalId": "expired", "status": "done", "claimToken": "mine"},
        ]
    )
    assert [(r.result, r.error and r.error.code, [w.code for w in r.warnings]) for r in batch.results] == [
        ("rejected", "agent_stopped", []),
        ("created", None, ["agent_stopped"]),
        ("updated", None, ["cancelled"]),
        ("updated", None, []),
    ]
    assert [str(fake.get_activity(k).status) for k in ("held", "expired", "reported")] == ["cancelled", "done", "done"]
    fake.resume_agent()
    assert [fake.claim_activity(k, lease_seconds=300).result for k in ("new", "pending")] == ["claimed"] * 2
    assert fake.get_activity("held").status == "cancelled"  # stays cancelled after resume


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


async def _beats(fake, n):
    """Wait until `n` more claims (the heartbeat's renewals) have reached the fake, however slow the runner."""
    target = len(fake.claims) + n
    while len(fake.claims) < target:
        await asyncio.sleep(0.001)


# The heartbeat stops only the turn it beats for: the worker goes on to its next ticket. A cancel from outside still
# cancels the worker, a renewal that fails is retried while the turn goes on, and a release ends the beats at once.
# A finish waits for a renewal already in flight, so it can't land after the finish and claim the turn again.
@pytest.mark.parametrize(
    ("stop", "outcomes", "stored"),
    [
        ("cancel", ["ClaimCancelled", "done"], "cancelled"),
        ("agent-stopped", ["ClaimCancelled", "done"], "failed"),  # a refused beat stops the turn, not acknowledged
        ("takeover", ["ClaimLost", "done"], "pending"),
        ("renew-fails", ["done", "done"], "done"),
        ("release", ["released", "done"], "pending"),
        ("in-flight", ["done", "done"], "done"),
        ("outside", None, "failed"),
    ],
)
def test_async_heartbeat_stops_only_the_turn_it_beats_for(stop, outcomes, stored):
    now = T0
    fake = AsyncFakeEntrove(clock=lambda: now)

    async def worker() -> list[str]:
        nonlocal now
        done = []
        for ticket in ("t1", "t2"):
            if ticket == "t2" and stop == "agent-stopped":
                fake.resume_agent()
            try:
                async with fake.claim(ticket, lease_seconds=60, heartbeat=0.001) as handle:
                    if ticket == "t1" and stop == "cancel":
                        assert fake.cancel("t1") == "cancelled"
                    elif ticket == "t1" and stop == "takeover":
                        now = T0 + timedelta(seconds=60)
                        assert (await fake.claim_activity("t1", lease_seconds=60)).result == "claimed"
                    elif ticket == "t1" and stop == "agent-stopped":  # the lease ran out, so the stop left it pending
                        now = T0 + timedelta(seconds=60)
                        fake.stop_agent()
                    elif ticket == "t1" and stop == "renew-fails":
                        fake.error = InternalServerError("boom", status_code=503)
                    elif ticket == "t1" and stop == "release":
                        claims = len(fake.claims)

                        async def slow_release(*args, **kwargs):  # in flight for ten beats, as over a network
                            await asyncio.sleep(0.01)
                            return await AsyncFakeEntrove.release_claim(fake, *args, **kwargs)

                        fake.release_claim = slow_release
                        await handle.release()
                        await asyncio.sleep(0.01)
                        assert len(fake.claims) == claims  # no beat once the release was tried
                        done.append("released")
                        continue
                    elif ticket == "t1" and stop == "in-flight":
                        landed, sent = [], asyncio.Event()

                        async def slow_renew(*args, landed=landed, sent=sent, **kwargs):
                            sent.set()
                            await asyncio.sleep(0.01)
                            landed.append(len(fake.posted))  # how many posts were made before the renewal landed
                            return await AsyncFakeEntrove.claim_activity(fake, *args, **kwargs)

                        fake.claim_activity = slow_renew
                        await sent.wait()
                        await handle.finish({"status": "done"})
                        del fake.claim_activity
                        assert landed == [0]
                        done.append("done")
                        continue
                    await _beats(fake, 2)  # the turn's work, over a few beats
                    await handle.finish({"status": "done"})
                done.append("done")
            except ClaimLost as e:
                done.append(type(e).__name__)
        # Every heartbeat stopped at its claim's exit, and its cancel was taken back, as asyncio.timeout does.
        assert not [t for t in asyncio.all_tasks() if t.get_name() == "entrove-claim-heartbeat"]
        assert (task := asyncio.current_task()) is not None and task.cancelling() == 0
        return done

    async def run() -> list[str]:
        task = asyncio.create_task(worker())
        if stop == "outside":
            await _beats(fake, 2)
            task.cancel()
        return await asyncio.wait_for(task, 5)

    with pytest.raises(asyncio.CancelledError) if outcomes is None else nullcontext():
        assert asyncio.run(run()) == outcomes
    assert fake.activities["t1"].status == stored
    if stop in (
        "cancel",
        "agent-stopped",
        "takeover",
    ):  # a stop is acknowledged by the exit's one post; a takeover gets none
        t1 = [(p["status"], p.get("metadata")) for p in fake.posted if p["externalId"] == "t1"]
        assert t1 == {"cancel": [("failed", {"cancelled": True})], "agent-stopped": [("failed", None)]}.get(stop, [])
    if stop == "release":  # handed back with no lease: another worker claims it at once
        assert asyncio.run(fake.claim_activity("t1", lease_seconds=60)).result == "claimed"


@pytest.mark.parametrize("stop", ["cancel", "agent-stopped"])
def test_sync_heartbeat_flags_a_stop_that_renew_raises_without_a_request(stop):
    now = T0
    fake, claims = FakeEntrove(clock=lambda: now), 0
    with pytest.raises(ClaimCancelled):
        with fake.claim("t1", lease_seconds=60, heartbeat=0.001) as handle:
            if stop == "cancel":
                fake.cancel("t1")
            else:  # the lease ran out, so the stop leaves the run pending and the next beat is refused
                assert handle._beat is not None
                with handle._beat._busy:  # no beat renews the lease in between
                    now = T0 + timedelta(seconds=60)
                    fake.stop_agent()
            deadline = time.monotonic() + 5  # a regression fails the test instead of hanging it
            while handle._stop is None and time.monotonic() < deadline:  # the heartbeat thread only sets the flag
                time.sleep(0.001)
            claims = len(fake.claims)
            handle.renew()
    # No request for the renew; the exit's one post acknowledges a cancel, or is a plain `failed` after a refused beat.
    acks = [{"cancelled": True}] if stop == "cancel" else [None]
    assert len(fake.claims) == claims and [p.get("metadata") for p in fake.posted] == acks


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
