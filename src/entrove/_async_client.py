from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from contextlib import AbstractAsyncContextManager
from datetime import datetime
from typing import Any, Protocol

import httpx2

from ._base_client import (
    DEFAULT_MAX_RETRIES,
    DEFAULT_TIMEOUT,
    WORKFLOW_TIMEOUT,
    ActivityInput,
    BaseClient,
    RequestInput,
    ToolInput,
    activity_path,
    activity_payloads,
    claim_request,
    intent_search_body,
    json_body,
    only_result,
    parse_activity_claim,
    parse_body,
    parse_stored_activity,
    release_request,
    status_error,
    transport_error,
    workflow_request,
)
from ._claim import AsyncClaim, aclaim_context
from ._post_all import apost_all
from .types import (
    MAX_BATCH,
    ActivityBatchResult,
    ActivityClaim,
    ActivityMode,
    ActivityModeName,
    ActivityResult,
    ClaimRelease,
    IntentSearchResult,
    Me,
    PostAllResult,
    StoredActivity,
    WorkflowPrompt,
)


class AsyncEntroveClient(Protocol):
    """What `AsyncEntrove` and `entrove.testing.AsyncFakeEntrove` both provide; annotate with this to accept either."""

    async def me(self) -> Me: ...

    async def post_activities(self, activities: Iterable[ActivityInput]) -> ActivityBatchResult: ...

    async def post_activity(self, activity: ActivityInput) -> ActivityResult: ...

    async def post_all(self, activities: Iterable[ActivityInput], *, max_items: int = MAX_BATCH) -> PostAllResult: ...

    async def get_activity(self, external_id: str) -> StoredActivity: ...

    async def claim_activity(
        self,
        external_id: str,
        *,
        lease_seconds: int,
        mode: ActivityMode | ActivityModeName | None = None,
        occurred_at: datetime | None = None,
        claim_token: str | None = None,
        request: RequestInput | None = None,
    ) -> ActivityClaim: ...

    async def release_claim(self, external_id: str, *, claim_token: str) -> ClaimRelease: ...

    def claim(
        self,
        external_id: str,
        *,
        lease_seconds: int,
        mode: ActivityMode | ActivityModeName | None = None,
        occurred_at: datetime | None = None,
        request: RequestInput | None = None,
        heartbeat: float | None = None,
    ) -> AbstractAsyncContextManager[AsyncClaim]: ...

    async def search_intents(self, summary: str, *, limit: int | None = None) -> IntentSearchResult: ...

    async def get_workflow(
        self,
        intent_id: str,
        *,
        tools: Iterable[ToolInput] = (),
        version: int | None = None,
        timeout: float = WORKFLOW_TIMEOUT,
    ) -> WorkflowPrompt: ...


class AsyncEntrove(BaseClient):
    """Async client for the Entrove Agent API (`GET /me`, activities, intents and workflows)."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
        http_client: httpx2.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        super().__init__(api_key=api_key, base_url=base_url, timeout=timeout, max_retries=max_retries)
        self._owns_http = http_client is None
        self._http = http_client or httpx2.AsyncClient()
        self._sleep = sleep

    async def __aenter__(self) -> AsyncEntrove:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the HTTP client, unless it was passed in."""
        if self._owns_http:
            await self._http.aclose()

    async def me(self) -> Me:
        """Describe the calling key, its limits and today's usage; a good smoke test for a new key."""
        return parse_body(Me, await self._request("GET", "/me"), "GET", "/me")

    async def post_activities(self, activities: Iterable[ActivityInput]) -> ActivityBatchResult:
        """Upsert 1–100 activities. Rejected items come back in the result, not as an exception."""
        body = {"activities": activity_payloads(activities)}
        return parse_body(ActivityBatchResult, await self._request("POST", "/activities", body), "POST", "/activities")

    async def post_activity(self, activity: ActivityInput) -> ActivityResult:
        """Upsert one activity and return its item result."""
        return only_result(await self.post_activities([activity]))

    async def post_all(self, activities: Iterable[ActivityInput], *, max_items: int = MAX_BATCH) -> PostAllResult:
        """Post any number of activities, `max_items` per request; see `PostAllResult` and `PostAllError`.

        A batch the API refuses as too large (413) or invalid (400) is split in half and retried; an activity it still
        refuses on its own is skipped and returned in `dropped`. Any other error raises `PostAllError`.
        """
        return await apost_all(self.post_activities, activities, max_items)

    async def get_activity(self, external_id: str) -> StoredActivity:
        """The stored activity for `external_id`, with its status and when a post last wrote it.

        Raises `NotFoundError` (`activity_not_found`) if nothing was posted under that id.
        """
        path = activity_path(external_id)
        return parse_stored_activity(await self._request("GET", path), path)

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
        """Atomically take the turn as a `pending` activity, unless another worker's lease is fresh or it finished.

        Run the turn only when `result` is `claimed`, then post its final status. `mode` and `occurred_at` are used only
        if the activity is new. Claiming again with the same `claim_token` renews your lease; without one, each call
        generates its own, reused across its retries. `request` is the ticket the claim is for, so the claim can be
        traced to it; it is sent only when given. Raises `AgentStopped` if the agent is stopped from the platform.
        """
        path, body = claim_request(external_id, lease_seconds, mode, occurred_at, claim_token, request)
        return parse_activity_claim(await self._request("POST", path, body), path)

    async def release_claim(self, external_id: str, *, claim_token: str) -> ClaimRelease:
        """End the lease held under `claim_token` without finishing the turn, so another worker can claim it at once.

        The activity stays `pending`. `result` is `released` if the token held the lease, `not_held` if another token
        holds it or there is no live claim, and `finished` if the activity is final. Raises `NotFoundError`
        (`activity_not_found`) if nothing was posted or claimed under that id.
        """
        path, body = release_request(external_id, claim_token)
        return parse_body(ClaimRelease, await self._request("POST", path, body), "POST", path)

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
        """Claim the turn for the `async with` block; see `AsyncClaim`.

        Run the turn only if the handle is `ok`, and end it with `finish()`, or with `release()` to hand it back. If the
        block raises in a turn it claimed, or returns after a `finish()` the server rejected, exit posts `failed`; if it
        returns without trying to finish or release, exit releases the claim. Either way the next worker can claim the
        turn at once. `request` is sent with the claim and
        with that `failed` post, so both can be traced to the ticket. After a stop from the platform that no `finish()`
        posted, exit posts that `failed` once with `metadata.cancelled`, to acknowledge it; after a takeover, nothing.
        If the agent is stopped from the platform, entering raises `AgentStopped`: nothing was claimed, so nothing is
        posted or released.

        With `heartbeat=` (seconds, less than `lease_seconds`), a task renews the lease that often while the block runs.
        When a renewal finds the run cancelled from the platform (or is refused with `AgentStopped`) or
        taken over, it cancels the task that entered the
        block, as `asyncio.timeout` does, and the block exits with `ClaimCancelled` or `ClaimLost` instead of
        `CancelledError`: only this turn stops, and a task looping over turns goes on to the next. A cancel from
        anywhere else still raises `CancelledError`. A renewal that fails (network, 5xx, 429) is logged and tried at the
        next beat; the turn goes on. The heartbeat stops when the block exits.
        """
        return aclaim_context(self, external_id, lease_seconds, mode, occurred_at, request, heartbeat)

    async def search_intents(self, summary: str, *, limit: int | None = None) -> IntentSearchResult:
        """The intents to choose from for a request summary (`workflows:read`).

        Write the summary in the language of the agent's documents and workflows (English for now): it is searched as
        given, never translated. Leave out personal details.
        """
        body = intent_search_body(summary, limit)
        data = await self._request("POST", "/intents/search", body)
        return parse_body(IntentSearchResult, data, "POST", "/intents/search")

    async def get_workflow(
        self,
        intent_id: str,
        *,
        tools: Iterable[ToolInput] = (),
        version: int | None = None,
        timeout: float = WORKFLOW_TIMEOUT,
    ) -> WorkflowPrompt:
        """The workflow prompt, graph and tools (`workflows:read`); the first call per version and tool list is slow."""
        path, body = workflow_request(intent_id, tools, version)
        return parse_body(WorkflowPrompt, await self._request("POST", path, body, timeout=timeout), "POST", path)

    async def _request(self, method: str, path: str, body: Any = None, *, timeout: float | None = None) -> Any:
        timeout = self.timeout if timeout is None else timeout
        attempt = 0
        while True:
            try:
                resp = await self._http.request(
                    method, f"{self.base_url}{path}", json=body, headers=self._headers, timeout=timeout
                )
            except httpx2.RequestError as e:
                err = transport_error(method, path, e)
            else:
                if resp.is_success:
                    return json_body(method, path, resp)
                err = status_error(resp)

            delay = self._retry_delay(err, attempt)
            if delay is None:
                raise err
            self._log_retry(method, path, delay, attempt, err)
            await self._sleep(delay)
            attempt += 1
