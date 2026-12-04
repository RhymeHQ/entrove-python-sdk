"""Configuration, payloads, retry policy and error mapping shared by `Entrove` and `AsyncEntrove`."""

from __future__ import annotations

import logging
import math
import os
import random
import uuid
import warnings
from collections import Counter
from collections.abc import Iterable, Mapping
from datetime import datetime
from importlib.metadata import PackageNotFoundError, version
from typing import Any
from urllib.parse import quote, urlparse

import httpx2
from pydantic import BaseModel, ValidationError

from ._exceptions import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    EntroveError,
    RateLimitError,
    status_error_class,
)
from .types import (
    MAX_BATCH,
    MAX_INTENT_RESULTS,
    MAX_SUMMARY_LENGTH,
    MAX_TOOLS,
    Activity,
    ActivityBatchResult,
    ActivityClaim,
    ActivityMode,
    ActivityModeName,
    ActivityRequest,
    ActivityResult,
    ClaimRequest,
    ItemError,
    LatestActivity,
    LatestActivityRequest,
    ReleaseRequest,
    RequestKey,
    StoredActivity,
    ToolDefinition,
    check_external_id,
)

logger = logging.getLogger("entrove")

DEFAULT_TIMEOUT = 10.0
# On a cache miss the server maps the tools onto the workflow with an LLM call, which can take about a minute.
WORKFLOW_TIMEOUT = 90.0
DEFAULT_MAX_RETRIES = 2
# Longer waits are surfaced to the caller instead of blocking (a `quota_exceeded` waits until 00:00 UTC).
MAX_RETRY_WAIT = 60.0

ActivityInput = Activity | Mapping[str, Any]
ToolInput = ToolDefinition | Mapping[str, Any]
RequestInput = ActivityRequest | Mapping[str, Any]

try:
    _VERSION = version("entrove-sdk")
except PackageNotFoundError:  # pragma: no cover - running from a source tree
    _VERSION = "0+unknown"


def activity_payload(activity: ActivityInput) -> dict[str, Any]:
    """The JSON body for one activity; mappings are sent as given, in API (camelCase) field names."""
    return activity.to_api() if isinstance(activity, Activity) else dict(activity)


def activity_payloads(activities: Iterable[ActivityInput]) -> list[dict[str, Any]]:
    """The JSON items for one `POST /activities`, checking the 1–100 item bound.

    Builds a list, so a generator is read once and every retry resends the same items.
    """
    items = [activity_payload(a) for a in activities]
    if not 1 <= len(items) <= MAX_BATCH:
        raise ValueError(f"post_activities takes 1 to {MAX_BATCH} activities, got {len(items)}")
    return items


def intent_search_body(summary: str, limit: int | None) -> dict[str, Any]:
    """The JSON body for `POST /intents/search`, stripping the summary and checking it and `limit`.

    The summary is request content, so an error gives its length, never its text.
    """
    summary = summary.strip()
    if not 1 <= len(summary) <= MAX_SUMMARY_LENGTH:
        raise ValueError(f"summary must be 1 to {MAX_SUMMARY_LENGTH} characters once stripped, got {len(summary)}")
    body: dict[str, Any] = {"summary": summary}
    if limit is not None:
        if not 1 <= limit <= MAX_INTENT_RESULTS:
            raise ValueError(f"limit must be 1 to {MAX_INTENT_RESULTS}, got {limit}")
        body["limit"] = limit
    return body


def tool_payloads(tools: Iterable[ToolInput]) -> list[dict[str, Any]]:
    """The JSON tools for `get_workflow`, checking the 0–128 bound and unique names; mappings are sent as given.

    Builds a list, so a generator is read once and every retry resends the same tools.
    """
    items = [t.to_api() if isinstance(t, ToolDefinition) else dict(t) for t in tools]
    if len(items) > MAX_TOOLS:
        raise ValueError(f"get_workflow takes 0 to {MAX_TOOLS} tools, got {len(items)}")
    repeated = sorted(str(name) for name, n in Counter(t.get("name") for t in items).items() if n > 1)
    if repeated:
        raise ValueError(f"tool names must be unique; repeated: {', '.join(repeated)}")
    return items


def workflow_request(intent_id: str, tools: Iterable[ToolInput], version: int | None) -> tuple[str, dict[str, Any]]:
    """The path and JSON body for `POST /intents/{intentId}/workflow`, checking the id, tools and version."""
    if not intent_id:
        raise ValueError("intent_id must not be empty")
    body: dict[str, Any] = {"tools": tool_payloads(tools)}
    if version is not None:
        if version < 1:
            raise ValueError(f"version must be at least 1, got {version}")
        body["version"] = version
    return f"/intents/{quote(intent_id, safe='')}/workflow", body


def _env(name: str) -> str:
    """`ENTROVE_<name>`, else the pre-rename `RHYME_<name>` with a `DeprecationWarning`, else empty."""
    value = os.environ.get(f"ENTROVE_{name}", "")
    if value.strip():
        return value
    legacy = os.environ.get(f"RHYME_{name}", "")
    if legacy.strip():
        warnings.warn(f"RHYME_{name} is deprecated; set ENTROVE_{name} instead", DeprecationWarning, stacklevel=4)
    return legacy


def activity_path(external_id: str) -> str:
    """The path for `GET /activities/{externalId}`, with the id URL-encoded."""
    if not external_id:
        raise ValueError("external_id must not be empty")
    return f"/activities/{quote(check_external_id(external_id), safe='')}"


def parse_stored_activity(data: Any, path: str) -> StoredActivity:
    """Flatten a `GET /activities/{externalId}` body (`requestId` beside `activity`) into a `StoredActivity`."""
    if isinstance(data, dict) and isinstance(data.get("activity"), dict):
        data = {**data["activity"], "requestId": data.get("requestId")}
    return parse_body(StoredActivity, data, "GET", path)


def claim_request(
    external_id: str,
    lease_seconds: int,
    mode: ActivityMode | ActivityModeName | None,
    occurred_at: datetime | None,
    claim_token: str | None,
    request: RequestInput | None,
) -> tuple[str, dict[str, Any]]:
    """The path and JSON body for `POST /activities/{externalId}/claim`, checking the arguments.

    Without a `claim_token` it generates one. The body is built once per call, so the call's own retries send the same
    token, and a retry after a lost response is `claimed` again rather than `held` by its own lease.
    """
    fields: dict[str, Any] = {
        "lease_seconds": lease_seconds,
        "claim_token": uuid.uuid4().hex if claim_token is None else claim_token,
    }
    if mode is not None:
        fields["mode"] = mode
    if occurred_at is not None:
        fields["occurred_at"] = occurred_at
    if request is not None:
        fields["request"] = request
    return f"{activity_path(external_id)}/claim", ClaimRequest(**fields).to_api()


def parse_activity_claim(data: Any, path: str) -> ActivityClaim:
    """Parse a claim body, giving its `activity` the response's `requestId` as `get_activity` does."""
    if isinstance(data, dict) and isinstance(data.get("activity"), dict):
        data = {**data, "activity": {**data["activity"], "requestId": data.get("requestId")}}
    return parse_body(ActivityClaim, data, "POST", path)


def release_request(external_id: str, claim_token: str) -> tuple[str, dict[str, Any]]:
    """The path and JSON body for `POST /activities/{externalId}/release`, checking the arguments."""
    return f"{activity_path(external_id)}/release", ReleaseRequest(claim_token=claim_token).to_api()


LATEST_ACTIVITY_PATH = "/activities/latest"


def latest_activity_body(
    request: RequestInput, mode: ActivityMode | ActivityModeName | None, exclude_external_id: str | None
) -> dict[str, Any]:
    """The JSON body for `POST /activities/latest`, checking the arguments: the request's source and id only."""
    key = request if isinstance(request, ActivityRequest) else ActivityRequest.model_validate(request)
    fields: dict[str, Any] = {"request": RequestKey(source=key.source, id=key.id)}
    if mode is not None:
        fields["mode"] = mode
    if exclude_external_id is not None:
        fields["exclude_external_id"] = check_external_id(exclude_external_id)
    return LatestActivityRequest(**fields).to_api()


def parse_latest_activity(data: Any) -> LatestActivity | None:
    """Parse a `POST /activities/latest` body: its `activity`, given the response's `requestId`, or None."""
    if isinstance(data, dict) and "activity" in data:
        if data["activity"] is None:
            return None
        if isinstance(data["activity"], dict):
            data = {**data["activity"], "requestId": data.get("requestId")}
    return parse_body(LatestActivity, data, "POST", LATEST_ACTIVITY_PATH)


def _is_local(host: str | None) -> bool:
    return host in {"localhost", "127.0.0.1", "::1"}


class BaseClient:
    """Configuration, headers and retry policy shared by the sync and async clients."""

    def __init__(self, *, api_key: str | None, base_url: str | None, timeout: float, max_retries: int) -> None:
        api_key = (api_key or _env("API_KEY")).strip()
        if not api_key:
            raise EntroveError("No API key: pass api_key= or set ENTROVE_API_KEY")
        # No default on purpose: where activity data is sent (and its region) is the caller's decision.
        base_url = (base_url or _env("BASE_URL")).strip()
        if not base_url:
            raise EntroveError("No base URL: pass base_url= or set ENTROVE_BASE_URL, e.g. https://<host>/api/agent/v1")
        parsed = urlparse(base_url)
        if parsed.scheme != "https" and not (parsed.scheme == "http" and _is_local(parsed.hostname)):
            raise EntroveError("base_url must use https (http is allowed only for localhost)")

        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.max_retries = max_retries
        self._headers = {
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
            "User-Agent": f"entrove-python/{_VERSION}",
        }

    def __repr__(self) -> str:
        return f"{type(self).__name__}(base_url={self.base_url!r})"

    def _retry_delay(self, err: EntroveError, attempt: int) -> float | None:
        if attempt >= self.max_retries:
            return None
        if isinstance(err, APIStatusError):
            if isinstance(err, RateLimitError) and err.code == "quota_exceeded":
                return None
            if err.status_code != 429 and err.status_code < 500:
                return None
            if err.retry_after is not None:
                return float(err.retry_after) if err.retry_after <= MAX_RETRY_WAIT else None
        return min(0.5 * 2**attempt, 8.0) * (0.5 + random.random() / 2)

    def _log_retry(self, method: str, path: str, delay: float, attempt: int, err: EntroveError) -> None:
        logger.info(
            "Retrying %s %s in %.1fs (retry %d of %d): %s", method, path, delay, attempt + 1, self.max_retries, err
        )


def transport_error(method: str, path: str, e: httpx2.RequestError) -> EntroveError:
    if isinstance(e, httpx2.TimeoutException):
        err: EntroveError = APITimeoutError(f"{method} {path} timed out")
    else:
        err = APIConnectionError(f"{method} {path} failed: {e}")
    err.__cause__ = e
    return err


def json_body(method: str, path: str, resp: httpx2.Response) -> Any:
    try:
        return resp.json()
    except ValueError as e:
        raise EntroveError(f"{method} {path} returned a non-JSON body") from e


def parse_body[M: BaseModel](model: type[M], data: Any, method: str, path: str) -> M:
    """Validate a 2xx body, raising `EntroveError` (not pydantic's error) if it isn't the expected shape."""
    try:
        return model.model_validate(data)
    except ValidationError as e:
        raise EntroveError(f"{method} {path} returned an unexpected body") from e


def only_result(batch: ActivityBatchResult) -> ActivityResult:
    """The item result of a one-activity post."""
    if len(batch.results) != 1:
        raise EntroveError(f"POST /activities returned {len(batch.results)} results for 1 activity")
    return batch.results[0]


def _retry_after(value: Any) -> int | None:
    """Seconds from a `retryAfter` field or `Retry-After` header; None if missing or not a non-negative number."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip()
        return int(value) if value.isdigit() else None
    if isinstance(value, int | float) and value >= 0 and value != float("inf"):
        return math.ceil(value)
    return None


def _item_errors(raw: Any) -> list[ItemError]:
    errors = []
    for d in raw if isinstance(raw, list) else []:
        try:
            errors.append(ItemError.model_validate(d))
        except ValidationError:
            continue  # a malformed detail must not hide the error it belongs to
    return errors


def status_error(resp: httpx2.Response) -> APIStatusError:
    try:
        body = resp.json()
    except ValueError:
        body = None
    data = body if isinstance(body, dict) else {}
    retry_after = _retry_after(data.get("retryAfter"))
    if retry_after is None:
        retry_after = _retry_after(resp.headers.get("Retry-After"))
    details = _item_errors(data.get("details"))
    return status_error_class(resp.status_code)(
        data.get("error") or resp.reason_phrase or "request failed",
        status_code=resp.status_code,
        code=data.get("code"),
        request_id=data.get("requestId") or resp.headers.get("X-Request-Id"),
        retry_after=retry_after,
        details=details,
        body=body,
    )
