"""`Entrove` and `AsyncEntrove` subclasses that redact every activity before sending it."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable, Iterable

import httpx2

from .._async_client import AsyncEntrove
from .._base_client import DEFAULT_MAX_RETRIES, DEFAULT_TIMEOUT, ActivityInput
from .._client import Entrove
from .._exceptions import APIConnectionError, APIStatusError, EntroveError
from ..types import MAX_BATCH, Activity, ActivityBatchResult, ActivityResult, BatchCounts, IntentSearchResult, ItemError
from ._activity import FREE_TEXT, ActivityText
from ._pii import redact_text
from ._redactor import AsyncRedactor, RedactionUnavailable, Redactor

logger = logging.getLogger("entrove.redaction")

# The placeholder kinds agent-forge can name in a `pii_redacted` warning; nothing else from its message is logged.
_SERVER_KINDS = {"email", "phone", "card", "iban", "name", "address", "dob", "ip", "id", "url"}


_said_context_redaction_is_off = False


def _say_if_context_redaction_is_off(redactor: object) -> None:
    global _said_context_redaction_is_off
    if redactor is None and not _said_context_redaction_is_off:
        _said_context_redaction_is_off = True
        logger.info(
            "Context redaction is off: only patterns are redacted before sending. Pass redactor= to mask names, "
            "addresses, dates of birth and national ids too."
        )


def _taken_apart(activities: Iterable[ActivityInput]) -> list[ActivityText]:
    """Each activity pattern-redacted, by slot; mappings are validated into `Activity` first, so they are redacted too."""
    return [ActivityText.of(a if isinstance(a, Activity) else Activity.model_validate(a)) for a in activities]


def _to_redact(items: list[ActivityText]) -> list[tuple[ActivityText, int]]:
    """The slots worth sending to the redactor: every non-empty one, across the batch."""
    return [(item, i) for item in items for i, text in enumerate(item.texts) if text]


def _checked(texts: list[str], expected: int) -> list[str]:
    if not isinstance(texts, list) or len(texts) != expected:
        raise RedactionUnavailable("PII redaction is unavailable: the redactor returned the wrong number of texts")
    return texts


def _rebuilt(
    items: list[ActivityText], todo: list[tuple[ActivityText, int]], masked: list[str] | Exception
) -> list[Activity]:
    """The activities to send; if the redactor failed, without their free text, logging ids and error class only."""
    if isinstance(masked, Exception):
        logger.warning(
            "Context redaction failed, sending %d activities %s without %s: %s",
            len(items),
            [item.data["external_id"] for item in items],
            ", ".join(FREE_TEXT),
            type(masked).__name__,
        )
        return [item.build(free_text=False) for item in items]
    for (item, i), text in zip(todo, masked, strict=True):
        item.texts[i] = text
    return [item.build() for item in items]


def _redacted(items: list[ActivityText], redactor: Redactor | None) -> list[Activity]:
    todo = _to_redact(items) if redactor else []
    masked: list[str] | Exception = []
    if redactor and todo:
        try:
            masked = _checked(redactor([item.texts[i] for item, i in todo]), len(todo))
        except Exception as e:
            masked = e
    return _rebuilt(items, todo, masked)


async def _aredacted(items: list[ActivityText], redactor: AsyncRedactor | None) -> list[Activity]:
    todo = _to_redact(items) if redactor else []
    masked: list[str] | Exception = []
    if redactor and todo:
        try:
            masked = _checked(await redactor([item.texts[i] for item, i in todo]), len(todo))
        except Exception as e:
            masked = e
    return _rebuilt(items, todo, masked)


REFUSED_CODE = "redaction_refused"
_REFUSED_MESSAGE = "Contains personal data and can't be masked"


class _Batch:
    """A batch taken apart: the activities to send, and those refused for PII in an id, by their index."""

    def __init__(self, activities: Iterable[ActivityInput]) -> None:
        items = _taken_apart(activities)
        if not 1 <= len(items) <= MAX_BATCH:
            raise ValueError(f"post_activities takes 1 to {MAX_BATCH} activities, got {len(items)}")
        self.size = len(items)
        self.refused: dict[int, ActivityResult] = {}
        self.to_send: list[ActivityText] = []
        self.sent_at: list[int] = []
        for index, item in enumerate(items):
            field = item.refused_field()
            if field is None:
                self.to_send.append(item)
                self.sent_at.append(index)
                continue
            external_id = item.data["external_id"]
            # The external id itself may be what holds the PII, so it isn't logged then.
            logger.warning(
                "Refused to send activity %s: %s contains personal data that can't be masked",
                f"at index {index}" if field == "externalId" else external_id,
                field,
            )
            self.refused[index] = ActivityResult(
                index=index,
                external_id=external_id,
                result="rejected",
                error=ItemError(code=REFUSED_CODE, field=field, message=_REFUSED_MESSAGE),
                retryable=False,
            )

    def merged(self, sent: ActivityBatchResult | None) -> ActivityBatchResult:
        """The server's result with the refused items put back, in the original order, indexes and counts."""
        if sent is not None and not self.refused:
            return sent
        results = dict(self.refused)
        for result in sent.results if sent else []:
            index = self.sent_at[result.index] if 0 <= result.index < len(self.sent_at) else result.index
            results[index] = result.model_copy(update={"index": index})
        counts = sent.counts if sent else BatchCounts(received=0, created=0, updated=0, stale=0, rejected=0)
        refused = len(self.refused)
        counts = counts.model_copy(
            update={"received": counts.received + refused, "rejected": counts.rejected + refused}
        )
        return ActivityBatchResult(
            request_id=sent.request_id if sent else "",
            counts=counts,
            results=[results[i] for i in sorted(results)],
        )


def _unavailable(err: Exception) -> RedactionUnavailable:
    if isinstance(err, RedactionUnavailable):
        return err
    return RedactionUnavailable(f"PII redaction is unavailable: the redactor raised {type(err).__name__}")


def _summary(summary: str, redactor: Redactor | None) -> str:
    text = redact_text(summary).text
    if redactor is None or not text.strip():
        return text
    try:
        return _checked(redactor([text]), 1)[0]
    except Exception as e:
        raise _unavailable(e) from None


async def _asummary(summary: str, redactor: AsyncRedactor | None) -> str:
    text = redact_text(summary).text
    if redactor is None or not text.strip():
        return text
    try:
        return _checked(await redactor([text]), 1)[0]
    except Exception as e:
        raise _unavailable(e) from None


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
    """An `Entrove` that redacts every activity it posts and every summary it searches.

    It takes the same arguments as `Entrove`, plus `redactor`: run after the patterns over every text part, such as a
    `SpacyRedactor`. Without one only patterns are redacted. `post_activity` and `post_all` both send through
    `post_activities`, so redacting there covers every post. If the redactor fails, activities are sent without their
    free text and `search_intents` raises `RedactionUnavailable`. The client doesn't close the redactor.
    """

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
        http_client: httpx2.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        redactor: Redactor | None = None,
    ) -> None:
        super().__init__(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout,
            max_retries=max_retries,
            http_client=http_client,
            sleep=sleep,
        )
        self.redactor = redactor
        _say_if_context_redaction_is_off(redactor)

    def search_intents(self, summary: str, *, limit: int | None = None) -> IntentSearchResult:
        """Redact the summary, then search; see `Entrove.search_intents`. Raises `RedactionUnavailable` if it can't."""
        return super().search_intents(_summary(summary, self.redactor), limit=limit)

    def post_activities(self, activities: Iterable[ActivityInput]) -> ActivityBatchResult:
        """Redact 1–100 activities and upsert them; see `Entrove.post_activities`.

        An activity with PII in an id field (`externalId`, `request.id`, `intent`, workflow and step keys, tool names)
        isn't sent: it comes back rejected with the code `redaction_refused`, among the server's results.
        """
        split = _Batch(activities)
        if not split.to_send:
            return split.merged(None)
        clean = _redacted(split.to_send, self.redactor)
        try:
            batch = super().post_activities(clean)
        except EntroveError as err:
            _log_dropped(clean, err)
            raise
        _log_server_redactions(batch)
        return split.merged(batch)


class AsyncRedactingEntrove(AsyncEntrove):
    """An `AsyncEntrove` that redacts what it sends; see `RedactingEntrove`. `redactor` is an async one."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
        http_client: httpx2.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        redactor: AsyncRedactor | None = None,
    ) -> None:
        super().__init__(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout,
            max_retries=max_retries,
            http_client=http_client,
            sleep=sleep,
        )
        self.redactor = redactor
        _say_if_context_redaction_is_off(redactor)

    async def search_intents(self, summary: str, *, limit: int | None = None) -> IntentSearchResult:
        """Redact the summary, then search; see `AsyncEntrove.search_intents`. Raises `RedactionUnavailable` if it can't."""
        return await super().search_intents(await _asummary(summary, self.redactor), limit=limit)

    async def post_activities(self, activities: Iterable[ActivityInput]) -> ActivityBatchResult:
        """Redact 1–100 activities and upsert them; see `AsyncEntrove.post_activities`."""
        split = _Batch(activities)
        if not split.to_send:
            return split.merged(None)
        clean = await _aredacted(split.to_send, self.redactor)
        try:
            batch = await super().post_activities(clean)
        except EntroveError as err:
            _log_dropped(clean, err)
            raise
        _log_server_redactions(batch)
        return split.merged(batch)
