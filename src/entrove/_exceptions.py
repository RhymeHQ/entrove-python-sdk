from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .types import ActivityBatchResult, ItemError

if TYPE_CHECKING:
    from ._base_client import ActivityInput
    from .types import DroppedActivity


class EntroveError(Exception):
    """Base class for API, network and configuration errors.

    Invalid arguments raise `ValueError` instead (pydantic's `ValidationError` is one).
    """


class APIConnectionError(EntroveError):
    """The request never got a response (DNS, TLS, connection reset, ...)."""


class APITimeoutError(APIConnectionError):
    """The request timed out."""


class APIStatusError(EntroveError):
    """The API answered with a 4xx or 5xx status."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int,
        code: str | None = None,
        request_id: str | None = None,
        retry_after: int | None = None,
        details: list[ItemError] | None = None,
        body: Any = None,
    ) -> None:
        super().__init__(
            f"{status_code} {code or 'error'}: {message}" + (f" (request {request_id})" if request_id else "")
        )
        self.message = message
        self.status_code = status_code
        self.code = code
        self.request_id = request_id
        self.retry_after = retry_after
        self.details = details or []
        self.body = body


class BadRequestError(APIStatusError):
    """400: `invalid_request` or `invalid_json`; see `details`."""


class AuthenticationError(APIStatusError):
    """401: missing, malformed, unknown or revoked key, or a disabled org."""


class PermissionDeniedError(APIStatusError):
    """403: the key lacks the scope for this call."""


class NotFoundError(APIStatusError):
    """404."""


class ConflictError(APIStatusError):
    """409: e.g. `workflow_not_published`; see `code`."""


class AgentStopped(ConflictError):
    """409 `agent_stopped`: the agent is stopped from the platform, so the claim was refused and nothing was claimed,
    created or changed.

    Raised by `claim_activity` and on entering `claim()`, which then posts and releases nothing (the API answers it
    only to claims; any call answered 409 `agent_stopped` raises it). Stop claiming until the agent is resumed: it
    applies to every activity, not just this one. Runs in flight under a live lease when the agent was stopped are
    cancelled, and learn it as `ClaimCancelled`; one whose lease had run out stays `pending`, and its `claim_activity`
    renewal raises this (`renew()` raises `ClaimCancelled` with the `AgentStopped` as its `__cause__`).
    """


class PayloadTooLargeError(APIStatusError):
    """413: the body is over 1 MB; split the batch."""


class UnsupportedMediaTypeError(APIStatusError):
    """415."""


class RateLimitError(APIStatusError):
    """429: `rate_limited` (per-minute) or `quota_exceeded` (daily)."""


class InternalServerError(APIStatusError):
    """5xx: safe to retry, since activities upsert by `externalId`."""


class ClaimLost(EntroveError):
    """`Claim.renew()` found the lease gone (another worker took the turn over, or it was finished), or
    `Claim.finish()` came back `not_held` (another worker's lease holds the turn, so the post was not written).

    Stop the turn before writing anything outside Entrove. Leaving the `claim()` block posts nothing more for it.
    """

    def __init__(self, external_id: str, result: str) -> None:
        super().__init__(f"lost the claim on {external_id!r}: the server answered {result!r}")
        self.external_id = external_id
        self.result = result


class ClaimCancelled(ClaimLost):
    """The run was cancelled because its agent was stopped from the platform: `Claim.renew()` found the activity
    `cancelled`, or `Claim.finish()`'s post came back with a `cancelled` warning (the post was written, and the activity
    stays `cancelled`).

    A `ClaimLost`, so code that stops on `ClaimLost` stops here too. If no `finish()` was posted, leaving the `claim()`
    block posts `failed` once, with `metadata.cancelled`, to acknowledge the stop (the activity stays `cancelled`);
    otherwise it posts nothing more.
    `result` is the server's answer to the call that found it (`finished` from `renew()`, the post's result from
    `finish()`), or `agent_stopped` when a renewal was refused with `AgentStopped` (its `__cause__` where it was
    raised). The platform refuses a renewal only for a run it left `pending` (its lease had run out before the stop),
    so the activity is still this claim's: stop the turn, but `finish()` still posts (a turn whose writes were made is
    recorded), and if no finish reached the server, leaving the block posts a plain `failed` (no acknowledgement).
    """

    def __init__(self, external_id: str, result: str) -> None:
        EntroveError.__init__(self, f"the run on {external_id!r} was cancelled from the platform")
        self.external_id = external_id
        self.result = result


class PostAllError(EntroveError):
    """`post_all` stopped on an error splitting can't fix (network, 5xx, 429, auth); the error is `__cause__`.

    `batch_results` and `dropped` are as in `PostAllResult`, for what happened before it stopped. `unsent` holds every
    activity neither posted nor dropped, in input order, so you can retry exactly those.
    """

    def __init__(
        self,
        message: str,
        *,
        batch_results: list[ActivityBatchResult],
        dropped: list[DroppedActivity],
        unsent: list[ActivityInput],
    ) -> None:
        super().__init__(message)
        self.batch_results = batch_results
        self.dropped = dropped
        self.unsent = unsent


_BY_STATUS: dict[int, type[APIStatusError]] = {
    400: BadRequestError,
    401: AuthenticationError,
    403: PermissionDeniedError,
    404: NotFoundError,
    409: ConflictError,
    413: PayloadTooLargeError,
    415: UnsupportedMediaTypeError,
    429: RateLimitError,
}


def status_error_class(status_code: int, code: str | None = None) -> type[APIStatusError]:
    if status_code == 409 and code == "agent_stopped":
        return AgentStopped
    if status_code >= 500:
        return InternalServerError
    return _BY_STATUS.get(status_code, APIStatusError)
