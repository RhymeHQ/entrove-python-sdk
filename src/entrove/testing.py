"""Stand-ins for `entrove.Entrove` and `entrove.AsyncEntrove` that record what would be sent, for testing code that reports
activities and runs workflows.

The fakes build each request body exactly as the real clients do and record it, and follow the API's lease rule
against the same store and `clock`:

- Posts upsert by `externalId`: `created`, `updated`, or `stale` for a `pending` or `failed` after a final status.
  While a claim's lease is live on a `pending` activity, an item without its `claimToken` is `not_held` and not
  written. A post never sets or renews a lease, and one that moves the activity out of `pending` clears it.
- A claim that wins (`claimed`) stores its token and a lease of its own `lease_seconds` from now. Another token is
  `held` until that lease runs out, whatever its own `lease_seconds`; an activity posted as `pending`, or released,
  has no lease and is claimable at once.
- `release_claim` ends the live lease of the token that holds it (`released`); otherwise it is `not_held`, or
  `finished` for a done, handed_over, no_action or cancelled activity.
- A `cancelled` activity (its agent was stopped) stays `cancelled`: a claim is `finished`, and a post is written
  (`updated`) without changing the status, with a `cancelled` warning. `cancel(external_id)` cancels one run as the
  platform does when it stops the agent.
- `stop_agent()` stops the agent from the platform, as Entrove does: every `pending` activity under a live lease becomes
  `cancelled`, its lease ended. A `pending` activity with no lease, or one that ran out, stays `pending`. Until
  `resume_agent()`, a claim that would be `claimed` or `held` raises `AgentStopped` and changes nothing (also a renew
  under its own token; one on a final or cancelled activity is still `finished`). A post that would create an activity
  is `rejected` with code `agent_stopped` if its status is `pending`; with any other status it is created, with an
  `agent_stopped` warning. Posts to existing activities are written as usual. After
  `resume_agent()` cancelled activities stay cancelled, and the ones left `pending` can be claimed again.

A claim that creates an activity keeps its `request`. Nothing else is modelled: no other field is stored or merged
(so a takeover of a `failed` activity has no per-run fields to reset), `search_intents` returns all of `intents`, and
`get_workflow` returns the `workflows` entry as is (it doesn't map tools).
"""

from __future__ import annotations

import itertools
import uuid
from collections.abc import Callable, Iterable, Mapping
from contextlib import AbstractAsyncContextManager, AbstractContextManager
from datetime import UTC, datetime, timedelta
from typing import Any

from ._base_client import (
    WORKFLOW_TIMEOUT,
    ActivityInput,
    RequestInput,
    ToolInput,
    activity_path,
    activity_payloads,
    claim_request,
    intent_search_body,
    only_result,
    release_request,
    workflow_request,
)
from ._claim import AsyncClaim, Claim, aclaim_context, claim_context
from ._exceptions import AgentStopped, NotFoundError
from ._post_all import apost_all, post_all
from .types import (
    MAX_BATCH,
    ActivityBatchResult,
    ActivityClaim,
    ActivityMode,
    ActivityModeName,
    ActivityResult,
    ActivityStatus,
    BatchCounts,
    ClaimRelease,
    Intent,
    IntentSearchResult,
    ItemError,
    ItemWarning,
    Me,
    MeAgent,
    MeKey,
    MeLimits,
    MeUsage,
    PostAllResult,
    ResolvedLinks,
    StoredActivity,
    WorkflowPrompt,
    check_postable_status,
)

_FINAL = {ActivityStatus.DONE, ActivityStatus.HANDED_OVER, ActivityStatus.NO_ACTION, ActivityStatus.CANCELLED}
_NOT_FINAL = {ActivityStatus.PENDING, ActivityStatus.FAILED}


class _Recorder:
    """Records each call and returns a canned response."""

    def __init__(
        self,
        *,
        me: Me | None = None,
        intents: Iterable[Intent] = (),
        workflows: Mapping[str, WorkflowPrompt] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        # One entry per `post_activities` / `post_activity` call: the activities as JSON, in API (camelCase) names.
        self.batches: list[list[dict[str, Any]]] = []
        self.me_calls = 0
        # One entry per `search_intents` call: the body as sent.
        self.intent_searches: list[dict[str, Any]] = []
        # One entry per `get_workflow` call: the intent id (`intentId`) and the body as sent, in API names.
        self.workflow_requests: list[dict[str, Any]] = []
        # The agent's intents: `search_intents` returns them all, as the API does for 20 or fewer.
        self.intents = list(intents)
        # What `get_workflow` returns, by intent id; an id not here raises `NotFoundError` (`intent_not_found`).
        self.workflows = dict(workflows or {})
        # One entry per `claim_activity` call: the external id (`externalId`) and the body as sent, in API names.
        self.claims: list[dict[str, Any]] = []
        # One entry per `release_claim` call: the external id (`externalId`) and the body as sent, in API names.
        self.releases: list[dict[str, Any]] = []
        # Each claimed activity's lease, as the server keeps it (never returned): its claim token and when it ends.
        # None of an activity's: no lease, so claimable at once.
        self._leases: dict[str, tuple[str, datetime]] = {}
        # The activities posted or claimed so far, by `externalId`, as `get_activity` returns them (apart from `request_id`).
        self.activities: dict[str, StoredActivity] = {}
        # Stamps `updated_at` (and `occurred_at` when a new activity has none); pass your own to age a claim.
        self.clock = clock
        # Set by `stop_agent()`, cleared by `resume_agent()`: the agent is stopped from the platform.
        self._stopped = False
        # Raised by the next call instead of recording it.
        self.error: Exception | None = None
        # Returned by the next post instead of upserting; `activities` is left as it was.
        self.result: ActivityBatchResult | None = None
        # Returned by the next `search_intents` instead of all of `intents`, e.g. to script a `hybrid` result.
        self.intent_search_result: IntentSearchResult | None = None
        self.me_result = me or Me(
            agent=MeAgent(id=str(uuid.uuid4()), name="Test agent"),
            org_id=str(uuid.uuid4()),
            key=MeKey(prefix="rhyme_ak1_00000000", name="test", scopes=["activities:write"]),
            limits=MeLimits(
                max_items=MAX_BATCH,
                max_body_bytes=1_048_576,
                requests_per_minute=120,
                items_per_minute=1000,
                daily_items=20000,
            ),
            usage=MeUsage(day=datetime.now(UTC).date(), items=0),
            server_time=datetime.now(UTC),
        )
        self._request_ids = itertools.count(1)

    @property
    def posted(self) -> list[dict[str, Any]]:
        """Every activity posted, across all calls, in order."""
        return [item for batch in self.batches for item in batch]

    def _me(self) -> Me:
        self._raise_pending_error()
        self.me_calls += 1
        return self.me_result

    def _post(self, activities: Iterable[ActivityInput]) -> ActivityBatchResult:
        self._raise_pending_error()
        items = activity_payloads(activities)
        self.batches.append(items)
        if self.result is not None:
            result, self.result = self.result, None
            return result
        results = [self._upsert(i, item) for i, item in enumerate(items)]
        outcomes = [r.result for r in results]  # `not_held` is counted only in `received`, as the API does
        return ActivityBatchResult(
            request_id=self._request_id(),
            counts=BatchCounts(
                received=len(items),
                created=outcomes.count("created"),
                updated=outcomes.count("updated"),
                stale=outcomes.count("stale"),
                rejected=outcomes.count("rejected"),
            ),
            results=results,
        )

    def _upsert(self, index: int, item: dict[str, Any]) -> ActivityResult:
        """Store one item as the API would; only `status`, `mode` and `occurredAt` are kept."""
        external_id = item.get("externalId")
        try:
            status = ActivityStatus(check_postable_status(item.get("status")))
        except ValueError:
            error = ItemError(code="invalid_field", field="status", message="Unknown status")
            return ActivityResult(index=index, external_id=external_id, result="rejected", error=error)
        if not isinstance(external_id, str) or not external_id:
            error = ItemError(code="invalid_field", field="externalId", message="Missing externalId")
            return ActivityResult(index=index, external_id=None, result="rejected", error=error)

        now = self.clock()
        stored = self.activities.get(external_id)
        if stored is not None and self._live_lease(external_id, now) not in (None, item.get("claimToken")):
            return ActivityResult(index=index, external_id=external_id, result="not_held")
        if stored is None and self._stopped and status == ActivityStatus.PENDING:
            error = ItemError(code="agent_stopped", message="The agent is stopped")
            return ActivityResult(index=index, external_id=external_id, result="rejected", error=error)
        # A new item with any status but `pending`, while stopped: the work is done, so it is written, with a warning.
        created_stopped = stored is None and self._stopped
        if stored is None:
            occurred_at = item.get("occurredAt")
            stored = StoredActivity(
                request_id="",
                id=str(uuid.uuid4()),
                external_id=external_id,
                status=status,
                mode=item.get("mode") or ActivityMode.LIVE,
                occurred_at=datetime.fromisoformat(occurred_at) if occurred_at else now,
                updated_at=now,
            )
            result = "created"
        elif stored.status == ActivityStatus.CANCELLED:
            # Stopped from the platform: the post is written, but the status stays `cancelled`.
            stored = stored.model_copy(update={"updated_at": now})
            result = "updated"
        elif stored.status in _FINAL and status in _NOT_FINAL:
            result = "stale"
        else:
            stored = stored.model_copy(update={"status": status, "updated_at": now})
            result = "updated"
        if stored.status != ActivityStatus.PENDING:
            self._leases.pop(external_id, None)
        self.activities[external_id] = stored
        warnings = [ItemWarning(code="cancelled")] if stored.status == ActivityStatus.CANCELLED else []
        if created_stopped:
            warnings.append(ItemWarning(code="agent_stopped"))
        return ActivityResult(
            index=index,
            external_id=external_id,
            result=result,
            activity_id=stored.id,
            resolved=ResolvedLinks(),
            warnings=warnings,
        )

    def _claim(
        self,
        external_id: str,
        lease_seconds: int,
        mode: ActivityMode | ActivityModeName | None,
        occurred_at: datetime | None,
        claim_token: str | None,
        request: RequestInput | None,
    ) -> ActivityClaim:
        self._raise_pending_error()
        _, body = claim_request(external_id, lease_seconds, mode, occurred_at, claim_token, request)
        self.claims.append({"externalId": external_id, **body})
        token = body["claimToken"]
        now = self.clock()
        stored = self.activities.get(external_id)
        if stored is not None and stored.status in _FINAL:
            result = "finished"
        elif stored is not None and self._live_lease(external_id, now) not in (None, token):
            result = "held"
        else:
            result = "claimed"
        if self._stopped and result != "finished":
            # Refused before anything is created or changed.
            raise AgentStopped(
                "The agent is stopped", status_code=409, code="agent_stopped", request_id=self._request_id()
            )
        if stored is None:
            stored = StoredActivity(
                request_id="",
                id=str(uuid.uuid4()),
                external_id=external_id,
                status=ActivityStatus.PENDING,
                mode=ActivityMode(mode or ActivityMode.LIVE),
                occurred_at=occurred_at or now,
                updated_at=now,
            )
            if "request" in body:
                stored = stored.model_copy(update={"request": body["request"]})
        elif result == "claimed":
            stored = stored.model_copy(update={"status": ActivityStatus.PENDING, "updated_at": now})
        if result == "claimed":
            self._leases[external_id] = (token, now + timedelta(seconds=lease_seconds))
        self.activities[external_id] = stored
        request_id = self._request_id()
        return ActivityClaim(
            request_id=request_id, result=result, activity=stored.model_copy(update={"request_id": request_id})
        )

    def _release(self, external_id: str, claim_token: str) -> ClaimRelease:
        self._raise_pending_error()
        _, body = release_request(external_id, claim_token)
        self.releases.append({"externalId": external_id, **body})
        stored = self._stored(external_id)
        if stored.status in _FINAL:
            result = "finished"
        elif self._live_lease(external_id, self.clock()) == claim_token:
            del self._leases[external_id]
            result = "released"
        else:
            result = "not_held"
        return ClaimRelease(request_id=self._request_id(), result=result)

    def cancel(self, external_id: str) -> str:
        """Cancel one run, as Entrove does to each run under a live lease when the agent is stopped: a `pending`
        activity becomes `cancelled`, its lease ended. A test helper: the platform itself cancels runs only by stopping
        the agent.

        Returns `cancelled`, `finished` if the activity isn't `pending`, or `not_found`.
        """
        stored = self.activities.get(external_id)
        if stored is None:
            return "not_found"
        if stored.status != ActivityStatus.PENDING:
            return "finished"
        self.activities[external_id] = stored.model_copy(
            update={"status": ActivityStatus.CANCELLED, "updated_at": self.clock()}
        )
        self._leases.pop(external_id, None)
        return "cancelled"

    def stop_agent(self) -> None:
        """Stop the agent from the platform, as Entrove does: every `pending` activity under a live lease becomes
        `cancelled`, its lease ended (the others stay `pending`), and claims and posts that would create a `pending`
        activity are refused until `resume_agent()` (a new final one is created, with an `agent_stopped` warning)."""
        self._stopped = True
        now = self.clock()
        for external_id in list(self.activities):
            if self._live_lease(external_id, now) is not None:
                self.cancel(external_id)

    def resume_agent(self) -> None:
        """Resume the agent: claims and posts work again. Activities `stop_agent()` cancelled stay `cancelled`; the
        `pending` ones it left can be claimed again."""
        self._stopped = False

    def _live_lease(self, external_id: str, now: datetime) -> str | None:
        """The claim token of the `pending` activity's lease, if it hasn't run out."""
        stored = self.activities.get(external_id)
        lease = self._leases.get(external_id)
        if stored is None or stored.status != ActivityStatus.PENDING or lease is None or lease[1] <= now:
            return None
        return lease[0]

    def _get_activity(self, external_id: str) -> StoredActivity:
        self._raise_pending_error()
        activity_path(external_id)
        return self._stored(external_id).model_copy(update={"request_id": self._request_id()})

    def _stored(self, external_id: str) -> StoredActivity:
        stored = self.activities.get(external_id)
        if stored is None:
            raise NotFoundError(
                "Activity not found", status_code=404, code="activity_not_found", request_id=self._request_id()
            )
        return stored

    def _search_intents(self, summary: str, limit: int | None) -> IntentSearchResult:
        self._raise_pending_error()
        self.intent_searches.append(intent_search_body(summary, limit))
        if self.intent_search_result is not None:
            result, self.intent_search_result = self.intent_search_result, None
            return result
        return IntentSearchResult(
            request_id=self._request_id(),
            strategy="all",
            total_intents=len(self.intents),
            intents=list(self.intents),
        )

    def _get_workflow(self, intent_id: str, tools: Iterable[ToolInput], version: int | None) -> WorkflowPrompt:
        self._raise_pending_error()
        _, body = workflow_request(intent_id, tools, version)
        self.workflow_requests.append({"intentId": intent_id, **body})
        workflow = self.workflows.get(intent_id)
        if workflow is None:
            raise NotFoundError(
                "Intent not found", status_code=404, code="intent_not_found", request_id=self._request_id()
            )
        return workflow

    def _request_id(self) -> str:
        return f"req_fake_{next(self._request_ids)}"

    def _raise_pending_error(self) -> None:
        if self.error is not None:
            err, self.error = self.error, None
            raise err


class FakeEntrove(_Recorder):
    """Recording `Entrove`: see `batches`, `posted`, `claims`, `releases`, `me_calls`, `intent_searches` and
    `workflow_requests`.

    Seed `activities`, script responses with `intents` and `workflows`, and the next call with `error`, `result` or
    `intent_search_result`.
    """

    def __enter__(self) -> FakeEntrove:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        """Does nothing; here so the fake can stand in for `Entrove` in a `with` block."""

    def me(self) -> Me:
        return self._me()

    def post_activities(self, activities: Iterable[ActivityInput]) -> ActivityBatchResult:
        return self._post(activities)

    def post_activity(self, activity: ActivityInput) -> ActivityResult:
        return only_result(self._post([activity]))

    def post_all(self, activities: Iterable[ActivityInput], *, max_items: int = MAX_BATCH) -> PostAllResult:
        return post_all(self.post_activities, activities, max_items)

    def get_activity(self, external_id: str) -> StoredActivity:
        return self._get_activity(external_id)

    def claim_activity(
        self,
        external_id: str,
        *,
        lease_seconds: int,
        mode: ActivityMode | ActivityModeName | None = None,
        occurred_at: datetime | None = None,
        claim_token: str | None = None,
        request: RequestInput | None = None,
    ) -> ActivityClaim:
        return self._claim(external_id, lease_seconds, mode, occurred_at, claim_token, request)

    def release_claim(self, external_id: str, *, claim_token: str) -> ClaimRelease:
        return self._release(external_id, claim_token)

    def claim(
        self,
        external_id: str,
        *,
        lease_seconds: int,
        mode: ActivityMode | ActivityModeName | None = None,
        occurred_at: datetime | None = None,
        request: RequestInput | None = None,
        heartbeat: float | None = None,
    ) -> AbstractContextManager[Claim]:
        return claim_context(self, external_id, lease_seconds, mode, occurred_at, request, heartbeat)

    def search_intents(self, summary: str, *, limit: int | None = None) -> IntentSearchResult:
        return self._search_intents(summary, limit)

    def get_workflow(
        self,
        intent_id: str,
        *,
        tools: Iterable[ToolInput] = (),
        version: int | None = None,
        timeout: float = WORKFLOW_TIMEOUT,
    ) -> WorkflowPrompt:
        return self._get_workflow(intent_id, tools, version)


class AsyncFakeEntrove(_Recorder):
    """Recording `AsyncEntrove`: see `batches`, `posted`, `claims`, `releases`, `me_calls`, `intent_searches` and
    `workflow_requests`.

    Seed `activities`, script responses with `intents` and `workflows`, and the next call with `error`, `result` or
    `intent_search_result`.
    """

    async def __aenter__(self) -> AsyncFakeEntrove:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Does nothing; here so the fake can stand in for `AsyncEntrove` in an `async with` block."""

    async def me(self) -> Me:
        return self._me()

    async def post_activities(self, activities: Iterable[ActivityInput]) -> ActivityBatchResult:
        return self._post(activities)

    async def post_activity(self, activity: ActivityInput) -> ActivityResult:
        return only_result(self._post([activity]))

    async def post_all(self, activities: Iterable[ActivityInput], *, max_items: int = MAX_BATCH) -> PostAllResult:
        return await apost_all(self.post_activities, activities, max_items)

    async def get_activity(self, external_id: str) -> StoredActivity:
        return self._get_activity(external_id)

    async def claim_activity(
        self,
        external_id: str,
        *,
        lease_seconds: int,
        mode: ActivityMode | ActivityModeName | None = None,
        occurred_at: datetime | None = None,
        claim_token: str | None = None,
        request: RequestInput | None = None,
    ) -> ActivityClaim:
        return self._claim(external_id, lease_seconds, mode, occurred_at, claim_token, request)

    async def release_claim(self, external_id: str, *, claim_token: str) -> ClaimRelease:
        return self._release(external_id, claim_token)

    def claim(
        self,
        external_id: str,
        *,
        lease_seconds: int,
        mode: ActivityMode | ActivityModeName | None = None,
        occurred_at: datetime | None = None,
        request: RequestInput | None = None,
        heartbeat: float | None = None,
    ) -> AbstractAsyncContextManager[AsyncClaim]:
        return aclaim_context(self, external_id, lease_seconds, mode, occurred_at, request, heartbeat)

    async def search_intents(self, summary: str, *, limit: int | None = None) -> IntentSearchResult:
        return self._search_intents(summary, limit)

    async def get_workflow(
        self,
        intent_id: str,
        *,
        tools: Iterable[ToolInput] = (),
        version: int | None = None,
        timeout: float = WORKFLOW_TIMEOUT,
    ) -> WorkflowPrompt:
        return self._get_workflow(intent_id, tools, version)
