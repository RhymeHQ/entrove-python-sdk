"""`claim()`: run one ticket turn under a claimed lease, marking it `failed` if the turn doesn't finish."""

from __future__ import annotations

import logging
import uuid
from collections.abc import AsyncIterator, Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime
from typing import TYPE_CHECKING, Any

from ._base_client import ActivityInput, RequestInput, activity_payload
from ._exceptions import ClaimLost
from .types import ActivityClaim, ActivityMode, ActivityModeName, ActivityRequest, ActivityResult, StoredActivity

if TYPE_CHECKING:
    from ._async_client import AsyncEntroveClient
    from ._client import EntroveClient

logger = logging.getLogger("entrove")


class _ClaimHandle:
    def __init__(
        self,
        external_id: str,
        lease_seconds: int,
        mode: ActivityMode | ActivityModeName | None,
        token: str,
        claim: ActivityClaim,
        request: ActivityRequest | None,
    ) -> None:
        self.external_id = external_id
        self._lease_seconds = lease_seconds
        # The lease's claim token: kept off the public surface so it can't leak into logs or another worker.
        self._token = token
        self._claim = claim
        self._lost = False
        # The stored mode wins: the server sets it once, when the activity is created.
        chosen = claim.activity.mode if claim.activity.mode is not None else mode
        self._mode = None if chosen is None else str(chosen)
        self._finished = False
        # The ticket, in API names, for the exit's `failed` post; `finish()` posts the caller's own activity instead.
        self._ticket = None if request is None else request.to_api()

    @property
    def result(self) -> str:
        """`claimed`, `held` or `finished`, as `claim_activity` returned it."""
        return self._claim.result

    @property
    def activity(self) -> StoredActivity:
        """The activity after the claim."""
        return self._claim.activity

    @property
    def ok(self) -> bool:
        """True only if this worker claimed the turn: run it only then."""
        return self._claim.result == "claimed"

    def __repr__(self) -> str:
        return f"{type(self).__name__}(external_id={self.external_id!r}, result={self.result!r})"

    def _check_open(self, action: str) -> None:
        if not self.ok:
            raise RuntimeError(f"cannot {action} a claim that came back {self.result!r}")
        if self._lost:
            raise RuntimeError(f"cannot {action} a lost claim")
        if self._finished:
            raise RuntimeError(f"cannot {action} a finished claim")

    def _renew_args(self) -> dict[str, Any]:
        self._check_open("renew")
        return {"lease_seconds": self._lease_seconds, "claim_token": self._token}

    def _after_renew(self, claim: ActivityClaim) -> ActivityClaim:
        if claim.result != "claimed":
            self._lost = True
            raise ClaimLost(self.external_id, claim.result)
        self._claim = claim
        return claim

    def _status_item(self, status: str) -> dict[str, Any]:
        item: dict[str, Any] = {"externalId": self.external_id, "status": status}
        if self._mode is not None:
            item["mode"] = self._mode
        if self._ticket is not None:
            item["request"] = self._ticket
        return item

    def _finish_item(self, activity: ActivityInput) -> dict[str, Any]:
        self._check_open("finish")
        if isinstance(activity, Mapping):
            activity = {"externalId": self.external_id, **activity}
        item = activity_payload(activity)
        if item.get("externalId") != self.external_id:
            raise ValueError(f"finish() posts under the claimed external id {self.external_id!r}")
        return item

    def _after_finish(self, result: ActivityResult) -> ActivityResult:
        # A rejected final post leaves the turn unrecorded, so exit still marks it `failed`.
        self._finished = result.ok
        return result

    def _needs_failed_post(self) -> bool:
        # After a lost claim the activity is another worker's, so posting `failed` would clobber its lease.
        return self.ok and not self._finished and not self._lost


class Claim(_ClaimHandle):
    """The handle `Entrove.claim()` yields: run the turn only if `ok`, then `finish()` it."""

    def __init__(self, client: EntroveClient, *args: Any) -> None:
        super().__init__(*args)
        self._client = client

    def finish(self, activity: ActivityInput) -> ActivityResult:
        """Post the turn's final activity under the claimed external id (a mapping may leave out `externalId`)."""
        item = self._finish_item(activity)
        return self._after_finish(self._client.post_activity(item))

    def renew(self) -> ActivityClaim:
        """Claim the turn again under this claim's token, restarting the lease; raises `ClaimLost` if it was taken over.

        Also a cheap check before a write outside Entrove, such as replying to the customer.
        """
        return self._after_renew(self._client.claim_activity(self.external_id, **self._renew_args()))


class AsyncClaim(_ClaimHandle):
    """The handle `AsyncEntrove.claim()` yields: run the turn only if `ok`, then `await finish()` it."""

    def __init__(self, client: AsyncEntroveClient, *args: Any) -> None:
        super().__init__(*args)
        self._client = client

    async def finish(self, activity: ActivityInput) -> ActivityResult:
        """Post the turn's final activity under the claimed external id (a mapping may leave out `externalId`)."""
        item = self._finish_item(activity)
        return self._after_finish(await self._client.post_activity(item))

    async def renew(self) -> ActivityClaim:
        """Claim the turn again under this claim's token, restarting the lease; raises `ClaimLost` if it was taken over.

        Also a cheap check before a write outside Entrove, such as replying to the customer.
        """
        return self._after_renew(await self._client.claim_activity(self.external_id, **self._renew_args()))


def _log_masked(err: BaseException) -> None:
    # Only the type: the error's text can carry request content, and the turn's own exception is what matters.
    logger.warning("Could not mark an unfinished claim failed: %s", type(err).__name__)


@contextmanager
def claim_context(
    client: EntroveClient,
    external_id: str,
    lease_seconds: int,
    mode: ActivityMode | ActivityModeName | None,
    occurred_at: datetime | None,
    request: RequestInput | None,
) -> Iterator[Claim]:
    token = uuid.uuid4().hex
    # Validated once, so a bad request raises before the claim and the exit posts the same ticket.
    ticket = None if request is None else ActivityRequest.model_validate(request)
    result = client.claim_activity(
        external_id, lease_seconds=lease_seconds, mode=mode, occurred_at=occurred_at, claim_token=token, request=ticket
    )
    handle = Claim(client, external_id, lease_seconds, mode, token, result, ticket)
    try:
        yield handle
    except BaseException:
        if handle._needs_failed_post():
            try:
                client.post_activity(handle._status_item("failed"))
            except Exception as post_err:
                _log_masked(post_err)
        raise
    if handle._needs_failed_post():
        client.post_activity(handle._status_item("failed"))


@asynccontextmanager
async def aclaim_context(
    client: AsyncEntroveClient,
    external_id: str,
    lease_seconds: int,
    mode: ActivityMode | ActivityModeName | None,
    occurred_at: datetime | None,
    request: RequestInput | None,
) -> AsyncIterator[AsyncClaim]:
    token = uuid.uuid4().hex
    # Validated once, so a bad request raises before the claim and the exit posts the same ticket.
    ticket = None if request is None else ActivityRequest.model_validate(request)
    result = await client.claim_activity(
        external_id, lease_seconds=lease_seconds, mode=mode, occurred_at=occurred_at, claim_token=token, request=ticket
    )
    handle = AsyncClaim(client, external_id, lease_seconds, mode, token, result, ticket)
    try:
        yield handle
    except BaseException:
        if handle._needs_failed_post():
            try:
                await client.post_activity(handle._status_item("failed"))
            except Exception as post_err:
                _log_masked(post_err)
        raise
    if handle._needs_failed_post():
        await client.post_activity(handle._status_item("failed"))
