"""`claim()`: run one ticket turn under a claimed lease, marking it `failed` if the turn raises and releasing it if
the turn returns without finishing.

Every status post the handle makes carries its claim token, so the server writes it only while this claim holds the
lease (or no live lease holds the activity), and answers `not_held` otherwise.

With `heartbeat=`, a background task (a thread for the sync client) renews the lease every `heartbeat` seconds. When a
renewal finds the run cancelled from the platform (or is refused with `AgentStopped`, which counts as a cancel) or
taken over, the async heartbeat cancels the task that entered the claim, as `asyncio.timeout` does, and the claim's
exit raises `ClaimCancelled` or `ClaimLost` in place of that `CancelledError`; the sync heartbeat can only set a flag,
which `renew()` and the engine check.

A stop that no `finish()` acknowledged is acknowledged at exit by one `failed` post with `metadata.cancelled`; a
takeover posts nothing. After a refused renewal the activity is still this claim's (the platform left it `pending`), so
`finish()` posts as usual and, if no finish reached the server, the exit posts its plain `failed`. A finish, a release
or the exit's post first waits for a renewal already in flight, so none lands after it."""

from __future__ import annotations

import asyncio
import logging
import threading
import uuid
from collections.abc import AsyncIterator, Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from datetime import datetime
from typing import TYPE_CHECKING, Any, NoReturn

from ._base_client import ActivityInput, RequestInput, activity_payload
from ._exceptions import AgentStopped, ClaimCancelled, ClaimLost
from .types import (
    ActivityClaim,
    ActivityMode,
    ActivityModeName,
    ActivityRequest,
    ActivityResult,
    ActivityStatus,
    ClaimRelease,
    StoredActivity,
)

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
        # What a renewal found, the heartbeat's or `renew()`'s: the run cancelled, or the claim taken over.
        self._stop: ClaimLost | None = None
        # The stored mode wins: the server sets it once, when the activity is created.
        chosen = claim.activity.mode if claim.activity.mode is not None else mode
        self._mode = None if chosen is None else str(chosen)
        self._finished = False
        # A `finish()` tried without success (rejected, or it raised): the turn ran but may be unrecorded, so exit
        # posts `failed`, not a release. Set before the post, cleared once it succeeds.
        self._finish_failed = False
        self._released = False
        self._release_tried = False  # the heartbeat stops once a release is tried, as for a finish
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
        if self._finished:
            raise RuntimeError(f"cannot {action} a finished claim")
        if self._released:
            raise RuntimeError(f"cannot {action} a released claim")
        # `_lost` before `_stop`, the reverse of the heartbeat thread's writes: lost means the stop is already set.
        lost = self._lost
        if (stop := self._stop) is not None:
            # A cancelled run's final post is still written: it is how the platform learns the run saw the stop. After
            # a refused renewal the activity is still this claim's, so the turn's record is posted as usual.
            if action == "finish" and isinstance(stop, ClaimCancelled):
                return
            raise type(stop)(self.external_id, stop.result)
        if lost:
            raise RuntimeError(f"cannot {action} a lost claim")

    def _renew_args(self) -> dict[str, Any]:
        self._check_open("renew")
        return {"lease_seconds": self._lease_seconds, "claim_token": self._token}

    def _after_renew(self, claim: ActivityClaim) -> ActivityClaim:
        if claim.result != "claimed":
            cancelled = claim.activity.status == ActivityStatus.CANCELLED
            # `_stop` before `_lost`: the sync heartbeat sets both from its thread, and `_lost` alone reads as a used claim.
            self._stop = (ClaimCancelled if cancelled else ClaimLost)(self.external_id, claim.result)
            self._lost = True
            raise self._stop
        self._claim = claim
        return claim

    def _refused(self, err: AgentStopped) -> NoReturn:
        """A renewal refused because the agent is stopped from the platform: the turn stops, as for a cancel.

        The platform answers so only for an activity it left `pending` (its lease had run out before the stop), and it
        never cancels that one later. So the activity is still this claim's: `finish()` posts, and the exit posts a
        plain `failed` if no finish reached the server, both under this claim's token (`not_held` if another worker
        has claimed it since). Not `_lost`, which would post nothing and leave a committed turn to be run again.
        """
        self._stop = ClaimCancelled(self.external_id, _REFUSED)
        raise self._stop from err

    def _release_args(self) -> dict[str, Any]:
        self._check_open("release")
        self._release_tried = True
        return {"claim_token": self._token}

    def _after_release(self, release: ClaimRelease) -> ClaimRelease:
        # Whatever the result, the lease is no longer this handle's: `not_held` and `finished` mean it already wasn't.
        self._released = True
        return release

    def _status_item(self, status: str) -> dict[str, Any]:
        item: dict[str, Any] = {"externalId": self.external_id, "status": status, "claimToken": self._token}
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
        self._finish_failed = True  # until the post succeeds: one that raises still counts as tried
        return {**item, "claimToken": self._token}

    def _after_finish(self, result: ActivityResult) -> ActivityResult:
        if result.result == "not_held":
            # Another worker's lease holds the turn: nothing was written, and exit must post nothing over it.
            self._lost = True
            raise ClaimLost(self.external_id, result.result)
        if any(w.code == "cancelled" for w in result.warnings):
            # Cancelled from the platform: the post was written, but the activity stays `cancelled`; post nothing more.
            self._lost = self._finished = True
            self._finish_failed = False
            raise ClaimCancelled(self.external_id, result.result)
        # A rejected final post leaves the turn unrecorded, so exit still marks it `failed`.
        self._finished = result.ok
        self._finish_failed = not result.ok
        return result

    def _exit_item(self, raised: bool) -> dict[str, Any] | None:
        """What leaving the block posts: `failed`, or nothing (then a held claim is released)."""
        if self.ok and _acknowledges(self._stop) and not self._finished and not self._released:
            # Stopped from the platform and not yet acknowledged: this post is the acknowledgement. The server keeps
            # `cancelled` and answers with a `cancelled` warning, which is expected. Not after a takeover (`ClaimLost`).
            return {**self._status_item("failed"), "metadata": {"cancelled": True}}
        # A refused renewal (the only stop that leaves the claim held) stopped the turn: not handed back, `failed`.
        if self._held() and (raised or self._finish_failed or self._stop is not None):
            return self._status_item("failed")
        return None

    def _held(self) -> bool:
        # After a lost claim the activity is another worker's, so posting `failed` would clobber its lease.
        return self.ok and not self._finished and not self._lost and not self._released

    def _beating(self) -> bool:
        # Once a finish or release is tried the heartbeat stops for good: a renewal racing a finish would read the
        # turn's own `done` as lost, and one landing after a release would claim the turn again.
        return self._held() and self._stop is None and not self._finish_failed and not self._release_tried


class Claim(_ClaimHandle):
    """The handle `Entrove.claim()` yields: run the turn only if `ok`, then `finish()` or `release()` it."""

    def __init__(self, client: EntroveClient, *args: Any) -> None:
        super().__init__(*args)
        self._client = client
        self._beat: _ThreadBeat | None = None

    def _settle(self) -> None:
        if self._beat is not None:
            self._beat.settle()

    def finish(self, activity: ActivityInput) -> ActivityResult:
        """Post the turn's final activity under the claimed external id (a mapping may leave out `externalId`).

        Sent with the claim's token; raises `ClaimLost` if another worker's lease holds the turn (`not_held`), and
        `ClaimCancelled` if the run was cancelled from the platform.
        """
        item = self._finish_item(activity)
        self._settle()
        return self._after_finish(self._client.post_activity(item))

    def renew(self) -> ActivityClaim:
        """Claim the turn again under this claim's token, restarting the lease; raises `ClaimLost` if it was taken over.

        Raises `ClaimCancelled` (a `ClaimLost`) if the run was cancelled because the agent was stopped from the
        platform, also should the claim be refused with `AgentStopped` (its `__cause__`). Also a cheap check before a
        write outside Entrove, such as replying to the customer.
        """
        args = self._renew_args()
        try:
            claim = self._client.claim_activity(self.external_id, **args)
        except AgentStopped as err:
            self._refused(err)
        return self._after_renew(claim)

    def release(self) -> ClaimRelease:
        """End the lease without finishing the turn, so another worker can claim it at once; the handle is then done."""
        args = self._release_args()
        self._settle()
        return self._after_release(self._client.release_claim(self.external_id, **args))


class AsyncClaim(_ClaimHandle):
    """The handle `AsyncEntrove.claim()` yields: run the turn only if `ok`, then `await finish()` or `release()` it."""

    def __init__(self, client: AsyncEntroveClient, *args: Any) -> None:
        super().__init__(*args)
        self._client = client
        self._beat: _TaskBeat | None = None

    async def _settle(self) -> None:
        if self._beat is not None:
            await self._beat.settle()

    async def finish(self, activity: ActivityInput) -> ActivityResult:
        """Post the turn's final activity under the claimed external id (a mapping may leave out `externalId`).

        Sent with the claim's token; raises `ClaimLost` if another worker's lease holds the turn (`not_held`), and
        `ClaimCancelled` if the run was cancelled from the platform.
        """
        item = self._finish_item(activity)
        await self._settle()
        return self._after_finish(await self._client.post_activity(item))

    async def renew(self) -> ActivityClaim:
        """Claim the turn again under this claim's token, restarting the lease; raises `ClaimLost` if it was taken over.

        Raises `ClaimCancelled` (a `ClaimLost`) if the run was cancelled because the agent was stopped from the
        platform, also should the claim be refused with `AgentStopped` (its `__cause__`). Also a cheap check before a
        write outside Entrove, such as replying to the customer.
        """
        args = self._renew_args()
        try:
            claim = await self._client.claim_activity(self.external_id, **args)
        except AgentStopped as err:
            self._refused(err)
        return self._after_renew(claim)

    async def release(self) -> ClaimRelease:
        """End the lease without finishing the turn, so another worker can claim it at once; the handle is then done."""
        args = self._release_args()
        await self._settle()
        return self._after_release(await self._client.release_claim(self.external_id, **args))


class _Beat:
    """A claim's heartbeat: renews its lease every `interval` seconds until the claim's block exits."""

    def __init__(self, handle: _ClaimHandle, interval: float) -> None:
        self.handle, self.interval = handle, interval
        self.error: ClaimLost | None = None  # what stopped the run, once a renewal found it
        self.closed = False

    def _beat_failed(self, err: Exception) -> None:
        # Network, 5xx, 429: the lease outlives a missed beat, so the turn goes on and the next beat tries again.
        logger.warning("Heartbeat could not renew the claim; retrying at the next beat: %s", type(err).__name__)

    def _renewed(self, claim: ActivityClaim | AgentStopped) -> bool:
        """Take a renewal's answer; return whether to keep beating. `AgentStopped` stops the run as a cancel does."""
        if self.closed or not self.handle._beating():
            return False
        try:
            if isinstance(claim, AgentStopped):
                self.handle._refused(claim)
            self.handle._after_renew(claim)
        except ClaimLost as err:
            self.error = err
            return False
        return True


class _ThreadBeat(_Beat):
    """The sync heartbeat: a thread can't interrupt the turn, so a stop only sets `error` (and the handle's flag)."""

    def __init__(self, handle: Claim, interval: float) -> None:
        super().__init__(handle, interval)
        self._client = handle._client
        self._wake = threading.Event()
        self._busy = threading.Lock()  # held while a renewal is in flight
        self._thread = threading.Thread(target=self._run, name="entrove-claim-heartbeat", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        handle = self.handle
        while not self._wake.wait(self.interval):
            with self._busy:
                if self.closed or not handle._beating():
                    return
                try:
                    claim = self._client.claim_activity(handle.external_id, **handle._renew_args())
                except AgentStopped as err:
                    claim = err
                except Exception as err:
                    self._beat_failed(err)
                    continue
            if not self._renewed(claim):
                return

    def settle(self) -> None:
        """Wait for a renewal already in flight; called once the handle stopped beating, so none starts after."""
        with self._busy:
            pass

    def close(self) -> None:
        self.closed = True
        self._wake.set()
        self._thread.join()


class _TaskBeat(_Beat):
    """The async heartbeat: a stop cancels the task that entered the claim, as `asyncio.timeout` does."""

    def __init__(self, handle: AsyncClaim, interval: float) -> None:
        super().__init__(handle, interval)
        self._client = handle._client
        task = asyncio.current_task()
        assert task is not None  # checked before the claim
        self.task, self._cancelling = task, task.cancelling()
        self.cancelled = False  # whether this heartbeat cancelled the task
        self.protected = 0  # depth of `protected()` blocks running: a stop waits for them
        self._busy = asyncio.Lock()  # held while a renewal is in flight
        self._beat = asyncio.create_task(self._run(), name="entrove-claim-heartbeat")

    async def _run(self) -> None:
        handle = self.handle
        while True:
            await asyncio.sleep(self.interval)
            async with self._busy:
                if self.closed or not handle._beating():
                    return
                try:
                    claim = await self._client.claim_activity(handle.external_id, **handle._renew_args())
                except AgentStopped as err:
                    claim = err
                except Exception as err:
                    self._beat_failed(err)
                    continue
            if not self._renewed(claim):
                if self.error is not None and not self.protected:
                    self.cancel()
                return

    def cancel(self) -> None:
        if not self.closed and not self.cancelled:
            self.cancelled = True
            self.task.cancel()

    async def settle(self) -> None:
        """Wait for a renewal already in flight, so it can't reach the server after the post or release that follows.

        Cancelling it would not recall a request already sent. Called once the handle stopped beating.
        """
        async with self._busy:
            pass

    async def close(self) -> bool:
        """Stop beating; return whether this heartbeat's cancel is the only one the task has had since entry."""
        self.closed = True
        await self.settle()
        self._beat.cancel()
        await asyncio.wait([self._beat])
        return self.cancelled and self.task.uncancel() <= self._cancelling


_current_beat: ContextVar[_Beat | None] = ContextVar("entrove_claim_beat", default=None)


@asynccontextmanager
async def protected() -> AsyncIterator[None]:
    """Hold off the current claim's heartbeat cancel until the block returns, so its writes are never cut in half.

    The cancel then lands as the block returns; if the block raised, its own exception goes on instead.
    """
    beat = _current_beat.get()
    if not isinstance(beat, _TaskBeat):
        yield
        return
    beat.protected += 1
    try:
        yield
    finally:
        beat.protected -= 1
    if not beat.protected and beat.error is not None and not beat.cancelled and not beat.closed:
        beat.cancel()
        await asyncio.sleep(0)  # the cancel is delivered here


def claim_stopped() -> ClaimLost | None:
    """What stopped the current claim's run, once its heartbeat found it; the sync heartbeat's flag."""
    beat = _current_beat.get()
    return None if beat is None else beat.error


_REFUSED = "agent_stopped"  # `ClaimCancelled.result` for a renewal refused with `AgentStopped`


def _acknowledges(stop: ClaimLost | None) -> bool:
    """Whether a stop is acknowledged by a `metadata.cancelled` post: a cancel the server reported, not a takeover or a
    refused renewal (after which the exit posts its plain `failed`)."""
    return isinstance(stop, ClaimCancelled) and stop.result != _REFUSED


def _check_heartbeat(heartbeat: float | None, lease_seconds: int) -> None:
    if heartbeat is not None and not 0 < heartbeat < lease_seconds:
        raise ValueError("heartbeat must be more than 0 and less than lease_seconds, so the lease never runs out")


def _log_masked(action: str, err: BaseException) -> None:
    # Only the type: the error's text can carry request content, and the turn's own exception is what matters.
    logger.warning("Could not %s an unfinished claim: %s", action, type(err).__name__)


def _check_failed_post(result: ActivityResult) -> None:
    # `not_held`: another worker's lease holds the turn now, so not writing `failed` over it is right.
    if result.result == "not_held":
        logger.warning("Did not mark an unfinished claim failed: not_held")


@contextmanager
def claim_context(
    client: EntroveClient,
    external_id: str,
    lease_seconds: int,
    mode: ActivityMode | ActivityModeName | None,
    occurred_at: datetime | None,
    request: RequestInput | None,
    heartbeat: float | None = None,
) -> Iterator[Claim]:
    _check_heartbeat(heartbeat, lease_seconds)
    token = uuid.uuid4().hex
    # Validated once, so a bad request raises before the claim and the exit posts the same ticket.
    ticket = None if request is None else ActivityRequest.model_validate(request)
    result = client.claim_activity(
        external_id, lease_seconds=lease_seconds, mode=mode, occurred_at=occurred_at, claim_token=token, request=ticket
    )
    handle = Claim(client, external_id, lease_seconds, mode, token, result, ticket)
    beat = handle._beat = _ThreadBeat(handle, heartbeat) if heartbeat is not None and handle.ok else None
    reset = _current_beat.set(beat)
    try:
        try:
            yield handle
        except BaseException:
            if beat is not None:
                beat.close()
            # Record the failure (`failed` can be claimed again at once), or acknowledge a stop.
            if (item := handle._exit_item(raised=True)) is not None:
                try:
                    _check_failed_post(client.post_activity(item))
                except Exception as post_err:
                    _log_masked("mark failed", post_err)
            raise
        if beat is not None:
            beat.close()
        if (item := handle._exit_item(raised=False)) is not None:
            try:
                _check_failed_post(client.post_activity(item))
            except Exception as post_err:
                _log_masked("mark failed", post_err)
        # Returned without trying to finish: hand the turn back untouched.
        elif handle._held():
            try:
                handle.release()
            except Exception as release_err:
                _log_masked("release", release_err)
        if beat is not None and beat.error is not None:  # the block returned without seeing the stop it flagged
            raise beat.error
    finally:
        _current_beat.reset(reset)


@asynccontextmanager
async def aclaim_context(
    client: AsyncEntroveClient,
    external_id: str,
    lease_seconds: int,
    mode: ActivityMode | ActivityModeName | None,
    occurred_at: datetime | None,
    request: RequestInput | None,
    heartbeat: float | None = None,
) -> AsyncIterator[AsyncClaim]:
    _check_heartbeat(heartbeat, lease_seconds)
    if heartbeat is not None and asyncio.current_task() is None:
        raise RuntimeError("claim(heartbeat=...) must be entered in an asyncio task")
    token = uuid.uuid4().hex
    # Validated once, so a bad request raises before the claim and the exit posts the same ticket.
    ticket = None if request is None else ActivityRequest.model_validate(request)
    result = await client.claim_activity(
        external_id, lease_seconds=lease_seconds, mode=mode, occurred_at=occurred_at, claim_token=token, request=ticket
    )
    handle = AsyncClaim(client, external_id, lease_seconds, mode, token, result, ticket)
    beat = handle._beat = _TaskBeat(handle, heartbeat) if heartbeat is not None and handle.ok else None
    reset = _current_beat.set(beat)
    try:
        try:
            yield handle
        except BaseException as exc:
            # Only this turn stops: the heartbeat's own cancel becomes its error, an outside cancel goes on as it is.
            ours = beat is not None and await beat.close()
            # Record the failure (`failed` can be claimed again at once), or acknowledge a stop.
            if (item := handle._exit_item(raised=True)) is not None:
                try:
                    _check_failed_post(await client.post_activity(item))
                except Exception as post_err:
                    _log_masked("mark failed", post_err)
            if ours and isinstance(exc, asyncio.CancelledError):
                assert beat is not None and beat.error is not None
                raise beat.error from exc
            raise
        if beat is not None:
            await beat.close()
        if (item := handle._exit_item(raised=False)) is not None:
            try:
                _check_failed_post(await client.post_activity(item))
            except Exception as post_err:
                _log_masked("mark failed", post_err)
        # Returned without trying to finish: hand the turn back untouched.
        elif handle._held():
            try:
                await handle.release()
            except Exception as release_err:
                _log_masked("release", release_err)
        if beat is not None and beat.error is not None:  # the block caught the stop's cancel and returned
            raise beat.error
    finally:
        _current_beat.reset(reset)
