"""`Entrove` and `AsyncEntrove` subclasses that redact every activity before sending it."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable

from .._async_client import AsyncEntrove
from .._base_client import ActivityInput
from .._client import Entrove
from .._exceptions import APIConnectionError, APIStatusError, EntroveError
from ..types import Activity, ActivityBatchResult
from ._activity import redact_activity

logger = logging.getLogger("entrove.redaction")

# The placeholder kinds agent-forge can name in a `pii_redacted` warning; nothing else from its message is logged.
_SERVER_KINDS = {"email", "phone", "card", "iban", "name", "address", "dob", "ip", "id", "url"}


def _redacted(activities: Iterable[ActivityInput]) -> list[Activity]:
    """Redact each activity; mappings are validated into `Activity` first, so they are redacted too."""
    return [redact_activity(a if isinstance(a, Activity) else Activity.model_validate(a)) for a in activities]


def _retried(err: EntroveError) -> bool:
    """Whether the client retries this kind of error, so raising it means the batch failed after its retries."""
    if isinstance(err, APIStatusError):
        return err.status_code >= 500 or err.status_code == 429
    return isinstance(err, APIConnectionError)


def _log_dropped(batch: list[Activity], err: EntroveError) -> None:
    if _retried(err):
        logger.warning(
            "Entrove batch dropped after retries: %d activities %s, status %s, code %s",
            len(batch),
            [a.external_id for a in batch],
            getattr(err, "status_code", None),
            getattr(err, "code", None),
        )


def _log_server_redactions(batch: ActivityBatchResult) -> None:
    """Log each `pii_redacted` warning by id, field and kinds only: its message may quote what was redacted."""
    for item in batch.results:
        for warning in item.warnings:
            if warning.code == "pii_redacted":
                kinds = sorted(_SERVER_KINDS.intersection(re.findall(r"[a-z]+", warning.message or "")))
                logger.warning(
                    "Entrove redacted PII the client missed: external_id %s, field %s, kinds %s",
                    item.external_id,
                    warning.field,
                    ", ".join(kinds),
                )


class RedactingEntrove(Entrove):
    """An `Entrove` whose posts send `redact_activity(activity)` instead of the activity.

    It takes the same arguments as `Entrove`. `post_activity` and `post_all` both send through `post_activities`, so
    redacting there covers every post. Results and exceptions are the client's own.
    """

    def post_activities(self, activities: Iterable[ActivityInput]) -> ActivityBatchResult:
        """Redact 1–100 activities and upsert them; see `Entrove.post_activities`."""
        clean = _redacted(activities)
        try:
            batch = super().post_activities(clean)
        except EntroveError as err:
            _log_dropped(clean, err)
            raise
        _log_server_redactions(batch)
        return batch


class AsyncRedactingEntrove(AsyncEntrove):
    """An `AsyncEntrove` whose posts send `redact_activity(activity)` instead of the activity; see `RedactingEntrove`."""

    async def post_activities(self, activities: Iterable[ActivityInput]) -> ActivityBatchResult:
        """Redact 1–100 activities and upsert them; see `AsyncEntrove.post_activities`."""
        clean = _redacted(activities)
        try:
            batch = await super().post_activities(clean)
        except EntroveError as err:
            _log_dropped(clean, err)
            raise
        _log_server_redactions(batch)
        return batch
