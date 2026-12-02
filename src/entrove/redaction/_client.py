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
from ..types import Activity, ActivityBatchResult, IntentSearchResult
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


def _redacted(activities: Iterable[ActivityInput], redactor: Redactor | None) -> list[Activity]:
    items = _taken_apart(activities)
    todo = _to_redact(items) if redactor else []
    masked: list[str] | Exception = []
    if redactor and todo:
        try:
            masked = _checked(redactor([item.texts[i] for item, i in todo]), len(todo))
        except Exception as e:
            masked = e
    return _rebuilt(items, todo, masked)


async def _aredacted(activities: Iterable[ActivityInput], redactor: AsyncRedactor | None) -> list[Activity]:
    items = _taken_apart(activities)
    todo = _to_redact(items) if redactor else []
    masked: list[str] | Exception = []
    if redactor and todo:
        try:
            masked = _checked(await redactor([item.texts[i] for item, i in todo]), len(todo))
        except Exception as e:
            masked = e
    return _rebuilt(items, todo, masked)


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
    `GoogleDlpRedactor`. Without one only patterns are redacted. `post_activity` and `post_all` both send through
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
        """Redact 1–100 activities and upsert them; see `Entrove.post_activities`."""
        clean = _redacted(activities, self.redactor)
        try:
            batch = super().post_activities(clean)
        except EntroveError as err:
            _log_dropped(clean, err)
            raise
        _log_server_redactions(batch)
        return batch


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
        clean = await _aredacted(activities, self.redactor)
        try:
            batch = await super().post_activities(clean)
        except EntroveError as err:
            _log_dropped(clean, err)
            raise
        _log_server_redactions(batch)
        return batch
