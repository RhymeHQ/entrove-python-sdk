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
  `finished` for a done, handed_over or no_action activity.

A claim that creates an activity keeps its `request`. For `latest_activity`, a post also keeps what that read returns
(`request`, `action`, `intent`, `workflow`, `tools`, the step with the server's rule: the first key, unless a post with
`completed` or `stopReason` moves it, and `runId` and `resumedFrom` set once), as extra fields of the stored activity.
The read takes the newest by `occurred_at` on the request, of the same mode when one is given, leaving out
`exclude_external_id` and `no_action` turns; its `resumable` comes from `RESUMABLE_STOP_REASONS`, the fake's copy of
agent-forge's list, and is false for a `cancelled` turn. Its `run` holds the same request's turns of that run and mode (`runId`, or the root turn's own `externalId`) up to it, with the same exclusions, oldest first, capped as on the server; a turn's calls are those at a step key of its workflow version, known only from the `workflows` entry with that key and version (none without one). Nothing else is modelled (a takeover of a `failed` activity
doesn't reset the per-run fields), `search_intents` returns all of `intents`, and `get_workflow` returns the `workflows` entry as is (it doesn't map
tools).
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
    latest_activity_body,
    only_result,
    release_request,
    workflow_request,
)
from ._claim import AsyncClaim, Claim, aclaim_context, claim_context
from ._exceptions import NotFoundError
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
    LatestActivity,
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

_FINAL = {ActivityStatus.DONE, ActivityStatus.HANDED_OVER, ActivityStatus.NO_ACTION}
_NOT_FINAL = {ActivityStatus.PENDING, ActivityStatus.FAILED}
# The fake's copy of agent-forge's list of stop reasons a run can resume from. The SDK itself never decides this: it
# trusts the server's `resumable`.
RESUMABLE_STOP_REASONS = frozenset({"awaiting_reply", "handed_over", "error", "output_retries", "output_token_limit"})
# What a post keeps for `latest_activity`, latest value wins; `step`, `runId` and `resumedFrom` have their own rules.
_KEPT = ("request", "action", "intent", "workflow", "tools")
MAX_RUN_TURNS = 20  # the newest turns of a run that `latest_activity` returns, as on the server
MAX_RUN_CALLS = 50  # the first calls of each of them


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
        # One entry per `latest_activity` call: the body as sent, in API names.
        self.latest_reads: list[dict[str, Any]] = []
        # One entry per `release_claim` call: the external id (`externalId`) and the body as sent, in API names.
        self.releases: list[dict[str, Any]] = []
        # Each claimed activity's lease, as the server keeps it (never returned): its claim token and when it ends.
        # None of an activity's: no lease, so claimable at once.
        self._leases: dict[str, tuple[str, datetime]] = {}
        # The activities posted or claimed so far, by `externalId`, as `get_activity` returns them (apart from `request_id`).
        self.activities: dict[str, StoredActivity] = {}
        # Stamps `updated_at` (and `occurred_at` when a new activity has none); pass your own to age a claim.
        self.clock = clock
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
        elif stored.status in _FINAL and status in _NOT_FINAL:
            result = "stale"
        else:
            stored = stored.model_copy(update={"status": status, "updated_at": now})
            result = "updated"
        if result != "stale":
            stored = stored.model_copy(update=_kept(stored, item))
        if stored.status != ActivityStatus.PENDING:
            self._leases.pop(external_id, None)
        self.activities[external_id] = stored
        return ActivityResult(
            index=index, external_id=external_id, result=result, activity_id=stored.id, resolved=ResolvedLinks()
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
            result = "claimed"
        elif stored.status in _FINAL:
            result = "finished"
        elif self._live_lease(external_id, now) not in (None, token):
            result = "held"
        else:
            stored = stored.model_copy(update={"status": ActivityStatus.PENDING, "updated_at": now})
            result = "claimed"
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

    def _latest(
        self, request: RequestInput, mode: ActivityMode | ActivityModeName | None, exclude_external_id: str | None
    ) -> LatestActivity | None:
        self._raise_pending_error()
        body = latest_activity_body(request, mode, exclude_external_id)
        self.latest_reads.append(body)
        key = (body["request"]["source"], body["request"]["id"])

        def on_request(a: StoredActivity) -> bool:
            asked = (a.model_extra or {}).get("request") or {}
            return (asked.get("source"), asked.get("id")) == key

        candidates = [
            a
            for a in self.activities.values()
            # A `no_action` turn (the agent chose not to act) never hides the run before it, as on the server.
            if on_request(a)
            and a.external_id != exclude_external_id
            and (mode is None or a.mode == mode)
            and a.status != ActivityStatus.NO_ACTION
        ]
        if not candidates:
            return None
        newest = max(candidates, key=lambda a: a.occurred_at)
        extra = newest.model_extra or {}
        step, intent = extra.get("step"), extra.get("intent")
        return LatestActivity.model_validate(
            {
                "requestId": self._request_id(),
                "externalId": newest.external_id,
                "status": newest.status,
                "mode": newest.mode,
                "occurredAt": newest.occurred_at,
                "action": extra.get("action"),
                "intent": {"id": intent} if intent else None,
                "workflow": extra.get("workflow"),
                "step": step,
                "runId": extra.get("runId"),
                "resumedFrom": extra.get("resumedFrom"),
                # A cancelled run is never resumable, as on the server.
                "resumable": bool(step)
                and step.get("stopReason") in RESUMABLE_STOP_REASONS
                and newest.status != ActivityStatus.CANCELLED,
                "stepCalls": [
                    {"name": c.get("name"), "ok": c.get("ok"), "step": c.get("step")}
                    for c in _top_level(extra.get("tools"))
                    if step and c.get("step") == step.get("key")
                ],
                "run": self._run(newest, candidates),
            }
        )

    def _run(self, newest: StoredActivity, candidates: list[StoredActivity]) -> dict[str, Any] | None:
        """The newest turn's run, as the server reads it: see `RunTrace`."""
        run_id = (newest.model_extra or {}).get("runId")
        if not run_id:
            return None

        def in_run(a: StoredActivity) -> bool:
            own = (a.model_extra or {}).get("runId")
            return own == run_id or (own is None and a.external_id == run_id)

        older = [
            a
            for a in candidates
            if a is not newest and a.mode == newest.mode and a.occurred_at <= newest.occurred_at and in_run(a)
        ]
        members = [*sorted(older, key=lambda a: a.occurred_at), newest]
        truncated = len(members) > MAX_RUN_TURNS
        turns = []
        for a in members[-MAX_RUN_TURNS:]:
            extra = a.model_extra or {}
            keys = self._step_keys(extra.get("workflow"))
            calls = [c for c in _top_level(extra.get("tools")) if c.get("step") in keys]
            truncated |= len(calls) > MAX_RUN_CALLS
            turns.append(
                {
                    "externalId": a.external_id,
                    "status": a.status,
                    "action": extra.get("action"),
                    "occurredAt": a.occurred_at,
                    "step": extra.get("step"),
                    "resumedFrom": extra.get("resumedFrom"),
                    "calls": [
                        {"name": c.get("name"), "ok": c.get("ok"), "step": c.get("step")} for c in calls[:MAX_RUN_CALLS]
                    ],
                }
            )
        return {"turns": turns, "truncated": truncated}

    def _step_keys(self, workflow: Any) -> set[str]:
        """The step keys of a turn's workflow version, from the `workflows` entry serving it; none if no entry does."""
        if not isinstance(workflow, dict):
            return set()
        key, version = workflow.get("key"), workflow.get("version")  # a post without a version: the one served
        served = (w for w in self.workflows.values() if w.workflow.key == key and version in (None, w.workflow.version))
        return {s.key for w in served for s in w.graph.steps}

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


def _top_level(tools: Any) -> list[dict[str, Any]]:
    """A post's tool calls without those nested in another tool call (`parentId` naming one of `tools`, itself
    included), as the server reads a run's calls; one nested under a model call stays."""
    ids = {c.get("id") for c in tools or [] if c.get("id") is not None}
    return [c for c in tools or [] if c.get("parentId") not in ids]


def _kept(stored: StoredActivity, item: dict[str, Any]) -> dict[str, Any]:
    """The fields a post keeps for `latest_activity`, merged with what `stored` already has."""
    extra = stored.model_extra or {}
    kept = {k: item[k] for k in _KEPT if k in item}
    for k in ("runId", "resumedFrom"):  # set once
        if k in item and extra.get(k) is None:
            kept[k] = item[k]
    step = item.get("step")
    if isinstance(step, dict) and (extra.get("step") is None or "completed" in step or "stopReason" in step):
        kept["step"] = step
    return kept


class FakeEntrove(_Recorder):
    """Recording `Entrove`: see `batches`, `posted`, `claims`, `releases`, `latest_reads`, `me_calls`, `intent_searches` and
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

    def latest_activity(
        self,
        request: RequestInput,
        *,
        mode: ActivityMode | ActivityModeName | None = None,
        exclude_external_id: str | None = None,
    ) -> LatestActivity | None:
        return self._latest(request, mode, exclude_external_id)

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
    ) -> AbstractContextManager[Claim]:
        return claim_context(self, external_id, lease_seconds, mode, occurred_at, request)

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
    """Recording `AsyncEntrove`: see `batches`, `posted`, `claims`, `releases`, `latest_reads`, `me_calls`, `intent_searches` and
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

    async def latest_activity(
        self,
        request: RequestInput,
        *,
        mode: ActivityMode | ActivityModeName | None = None,
        exclude_external_id: str | None = None,
    ) -> LatestActivity | None:
        return self._latest(request, mode, exclude_external_id)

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
    ) -> AbstractAsyncContextManager[AsyncClaim]:
        return aclaim_context(self, external_id, lease_seconds, mode, occurred_at, request)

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
