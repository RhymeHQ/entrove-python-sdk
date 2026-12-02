"""Stand-ins for `entrove.Entrove` and `entrove.AsyncEntrove` that record what would be sent, for testing code that reports
activities and runs workflows.

The fakes build each request body exactly as the real clients do, record it and return a canned response. They don't
model the API: every item comes back `created` unless you set `result`, `search_intents` returns all of `intents`,
`get_workflow` returns the `workflows` entry as is (it doesn't map tools), and nothing is stored or merged.
"""

from __future__ import annotations

import itertools
import uuid
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

from ._base_client import (
    WORKFLOW_TIMEOUT,
    ActivityInput,
    ToolInput,
    activity_payloads,
    intent_search_body,
    only_result,
    workflow_request,
)
from ._exceptions import NotFoundError
from ._post_all import apost_all, post_all
from .types import (
    MAX_BATCH,
    ActivityBatchResult,
    ActivityResult,
    BatchCounts,
    Intent,
    IntentSearchResult,
    Me,
    MeAgent,
    MeKey,
    MeLimits,
    MeUsage,
    PostAllResult,
    ResolvedLinks,
    WorkflowPrompt,
)


class _Recorder:
    """Records each call and returns a canned response."""

    def __init__(
        self,
        *,
        me: Me | None = None,
        intents: Iterable[Intent] = (),
        workflows: Mapping[str, WorkflowPrompt] | None = None,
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
        # Raised by the next call instead of recording it.
        self.error: Exception | None = None
        # Returned by the next post instead of the default all-`created` result.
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
        return ActivityBatchResult(
            request_id=self._request_id(),
            counts=BatchCounts(received=len(items), created=len(items), updated=0, stale=0, rejected=0),
            results=[
                ActivityResult(
                    index=i,
                    external_id=item.get("externalId"),
                    result="created",
                    activity_id=str(uuid.uuid4()),
                    resolved=ResolvedLinks(),
                )
                for i, item in enumerate(items)
            ],
        )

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
    """Recording `Entrove`: see `batches`, `posted`, `me_calls`, `intent_searches` and `workflow_requests`.

    Script responses with `intents` and `workflows`, and the next call with `error`, `result` or `intent_search_result`.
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
    """Recording `AsyncEntrove`: see `batches`, `posted`, `me_calls`, `intent_searches` and `workflow_requests`.

    Script responses with `intents` and `workflows`, and the next call with `error`, `result` or `intent_search_result`.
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
