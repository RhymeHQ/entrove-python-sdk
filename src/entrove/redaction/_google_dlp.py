"""Context redaction by Google Cloud DLP, as agent-forge's fail-safe does it, in the agent's own project and region.

Needs the `dlp` extra (`pip install 'entrove-sdk[dlp]'`) for Application Default Credentials. Requests go over HTTPX2,
the SDK's own HTTP stack, to DLP's REST `content:deidentify`. The info types, the name-in-email rule, the placeholders,
the separator and the request cap match agent-forge `backend/src/ingestion/redact.ts` and
`backend/src/lib/redaction/index.ts`, so both layers write the same text.
"""

from __future__ import annotations

import asyncio
import os
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Self

import httpx2

from .._exceptions import EntroveError
from ._redactor import RedactionUnavailable

PROJECT_ENV = "ENTROVE_DLP_PROJECT"
LOCATION_ENV = "ENTROVE_DLP_LOCATION"
DLP_TIMEOUT = 10.0
DLP_MAX_RETRIES = 2
_SCOPES = ["https://www.googleapis.com/auth/cloud-platform"]
_CONCURRENCY = 4

# DLP caps a content request at 0.5 MB; this leaves room for the JSON around the text.
MAX_REQUEST_BYTES = 400_000
# DLP leaves it alone, so parts joined by it split back.
PART_SEPARATOR = "\n␞\n"
_SEPARATOR_BYTES = len(PART_SEPARATOR.encode())
_LINES = re.compile(r"(?<=\n)")

# The info types asked for, as the placeholders agents and agent-forge write.
DLP_PLACEHOLDERS: dict[str, str] = {
    "PERSON_NAME": "name",
    "EMAIL_ADDRESS": "email",
    "PHONE_NUMBER": "phone",
    "STREET_ADDRESS": "address",
    "DATE_OF_BIRTH": "dob",
    "CREDIT_CARD_NUMBER": "card",
    "IBAN_CODE": "iban",
    "IP_ADDRESS": "ip",
    "PASSPORT": "id",
    "US_SOCIAL_SECURITY_NUMBER": "id",
    "UK_NATIONAL_INSURANCE_NUMBER": "id",
    "FRANCE_NIR": "id",
    "ITALY_FISCAL_CODE": "id",
    "SPAIN_NIF_NUMBER": "id",
}
_INFO_TYPE_TOKEN = re.compile(r"\[([A-Z_]+)\]")

# DLP also finds the name in "jane.doe@example.com", which would split it into [PERSON_NAME][EMAIL_ADDRESS][...].
_NAMES_IN_EMAILS_ARE_EMAILS = [
    {
        "infoTypes": [{"name": "PERSON_NAME"}],
        "rules": [
            {
                "exclusionRule": {
                    "excludeInfoTypes": {"infoTypes": [{"name": "EMAIL_ADDRESS"}]},
                    "matchingType": "MATCHING_TYPE_PARTIAL_MATCH",
                }
            }
        ],
    }
]


def _deidentify_body(text: str) -> dict[str, Any]:
    return {
        "item": {"value": text},
        "inspectConfig": {
            "infoTypes": [{"name": name} for name in DLP_PLACEHOLDERS],
            "ruleSet": _NAMES_IN_EMAILS_ARE_EMAILS,
        },
        "deidentifyConfig": {
            "infoTypeTransformations": {
                "transformations": [{"primitiveTransformation": {"replaceWithInfoTypeConfig": {}}}]
            }
        },
    }


def _to_placeholders(text: str) -> str:
    """DLP's [INFO_TYPE] tokens as placeholders; `[email]` and other placeholders already there are left alone."""
    return _INFO_TYPE_TOKEN.sub(lambda m: f"[{DLP_PLACEHOLDERS[m[1]]}]" if m[1] in DLP_PLACEHOLDERS else m[0], text)


def _split_by_bytes(text: str) -> list[str]:
    pieces: list[str] = []
    current: list[str] = []
    size = 0
    for char in text:
        char_size = len(char.encode())
        if size + char_size > MAX_REQUEST_BYTES:
            pieces.append("".join(current))
            current, size = [], 0
        current.append(char)
        size += char_size
    if current:
        pieces.append("".join(current))
    return pieces


def _request_pieces(text: str) -> list[str]:
    """Pieces under the request cap, split at line breaks where possible, that join back to `text`."""
    pieces: list[str] = []
    current = ""
    size = 0
    for line in _LINES.split(text):
        line_size = len(line.encode())
        if size + line_size > MAX_REQUEST_BYTES and current:
            pieces.append(current)
            current, size = "", 0
        if line_size > MAX_REQUEST_BYTES:
            pieces += _split_by_bytes(line)
            continue
        current += line
        size += line_size
    if current:
        pieces.append(current)
    return pieces


@dataclass(frozen=True)
class _Request:
    """Whole parts joined by the separator, or the pieces of one part too big for a request."""

    parts: list[str] | None = None
    pieces: list[str] | None = None


def plan_requests(texts: list[str]) -> list[_Request]:
    """As few requests as fit under the cap; split only at part boundaries, unless one part alone is over it."""
    requests: list[_Request] = []
    current: list[str] = []
    size = 0
    for text in texts:
        pieces = _request_pieces(text)
        if len(pieces) > 1:
            if current:
                requests.append(_Request(parts=current))
            current, size = [], 0
            requests.append(_Request(pieces=pieces))
            continue
        text_size = len(text.encode())
        if current and size + _SEPARATOR_BYTES + text_size > MAX_REQUEST_BYTES:
            requests.append(_Request(parts=current))
            current, size = [], 0
        size += (_SEPARATOR_BYTES if current else 0) + text_size
        current.append(text)
    if current:
        requests.append(_Request(parts=current))
    return requests


def _config(project: str, location: str) -> tuple[str, str]:
    if not project:
        raise EntroveError(f"Google DLP needs a project: pass project= or set {PROJECT_ENV}")
    if not location or location.lower() == "global":
        raise EntroveError(
            "Google DLP needs a regional location such as europe-west1, not global, so text is processed where the "
            f"agent runs: pass location= or set {LOCATION_ENV}"
        )
    return project, location


def _env() -> tuple[str, str]:
    project, location = os.environ.get(PROJECT_ENV, ""), os.environ.get(LOCATION_ENV, "")
    if not project or not location:
        raise EntroveError(f"Set {PROJECT_ENV} and {LOCATION_ENV} (a region such as europe-west1) to use Google DLP")
    return project, location


def _require_google_auth() -> None:
    try:
        import google.auth  # noqa: F401
    except ImportError as e:
        raise ImportError("Google DLP needs the dlp extra: pip install 'entrove-sdk[dlp]'") from e


def _default_credentials() -> Any:
    import google.auth

    credentials, _ = google.auth.default(scopes=_SCOPES)
    return credentials


class _DlpFailure(Exception):
    """Why a DLP call failed, with no text from the request or response."""


def _auth_request(http: httpx2.Client) -> Any:
    """A `google.auth.transport.Request` over HTTPX2, for refreshing credentials."""
    from google.auth import exceptions, transport

    class _Response(transport.Response):
        def __init__(self, resp: httpx2.Response) -> None:
            self._resp = resp

        @property
        def status(self) -> int:
            return self._resp.status_code

        @property
        def headers(self) -> Any:
            return dict(self._resp.headers)

        @property
        def data(self) -> bytes:
            return self._resp.content

    class _AuthRequest(transport.Request):
        def __call__(
            self,
            url: str,
            method: str = "GET",
            body: Any = None,
            headers: Any = None,
            timeout: Any = None,
            **kwargs: Any,
        ) -> transport.Response:
            try:
                resp = http.request(method, url, content=body, headers=headers, timeout=timeout or DLP_TIMEOUT)
            except httpx2.HTTPError as e:
                raise exceptions.TransportError(type(e).__name__) from e
            return _Response(resp)

    return _AuthRequest()


def _deidentified(resp: httpx2.Response) -> str:
    if resp.status_code != 200:
        raise _DlpFailure(f"HTTP {resp.status_code}")
    try:
        value = resp.json()["item"]["value"]
    except (ValueError, KeyError, TypeError):
        value = None
    if not isinstance(value, str):
        raise _DlpFailure("returned no redacted text")
    return value


def _retryable(err: Exception | None, resp: httpx2.Response | None) -> bool:
    if err is not None:
        return isinstance(err, httpx2.TransportError)
    return resp is not None and (resp.status_code == 429 or resp.status_code >= 500)


def _unavailable(err: Exception) -> RedactionUnavailable:
    reason = str(err) if isinstance(err, _DlpFailure) else type(err).__name__
    return RedactionUnavailable(f"PII redaction is unavailable: Google DLP {reason}")


def _plan(texts: list[str]) -> tuple[list[int], list[_Request]]:
    todo = [i for i, text in enumerate(texts) if text]
    return todo, plan_requests([texts[i] for i in todo])


def _merge(texts: list[str], todo: list[int], redacted: list[str]) -> list[str]:
    out = list(texts)
    for i, text in zip(todo, redacted, strict=True):
        out[i] = _to_placeholders(text)
    return out


class _Base:
    def __init__(self, project: str, location: str, credentials: Any, timeout: float, max_retries: int) -> None:
        self.project, self.location = _config(project, location)
        _require_google_auth()
        self.timeout = timeout
        self.max_retries = max_retries
        self._credentials = credentials
        self._url = (
            f"https://dlp.googleapis.com/v2/projects/{self.project}/locations/{self.location}/content:deidentify"
        )


class GoogleDlpRedactor(_Base):
    """Masks names, addresses, dates of birth, national ids and contact details with Google Cloud DLP.

    A `Redactor` for `RedactingEntrove(redactor=...)`. DLP runs in `project` at `location`, which must be a region
    (such as `europe-west1`), never `global`, so text is processed where the agent runs. Credentials are Application
    Default Credentials unless `credentials` is given. Raises `RedactionUnavailable`, with no text in it, when DLP
    can't be reached or keeps failing; quota and server errors are retried `max_retries` times first.
    """

    def __init__(
        self,
        project: str,
        location: str,
        *,
        credentials: Any = None,
        http_client: httpx2.Client | None = None,
        timeout: float = DLP_TIMEOUT,
        max_retries: int = DLP_MAX_RETRIES,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        super().__init__(project, location, credentials, timeout, max_retries)
        self._owns_http = http_client is None
        self._http = http_client or httpx2.Client()
        self._sleep = sleep

    @classmethod
    def from_env(cls, **kwargs: Any) -> Self:
        """A redactor for `ENTROVE_DLP_PROJECT` and `ENTROVE_DLP_LOCATION`; other arguments as for the constructor."""
        return cls(*_env(), **kwargs)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        """Close the HTTP client, unless it was passed in."""
        if self._owns_http:
            self._http.close()

    def __call__(self, texts: list[str]) -> list[str]:
        """`texts` with what DLP finds replaced by placeholders, in the same order; empty texts are not sent."""
        try:
            todo, requests = _plan(texts)
            redacted: list[str] = []
            for request in requests:
                redacted += self._run(request)
            return _merge(texts, todo, redacted)
        except Exception as e:
            raise _unavailable(e) from None

    def _run(self, request: _Request) -> list[str]:
        if request.pieces is not None:
            return ["".join(self._deidentify(piece) for piece in request.pieces)]
        parts = request.parts or []
        split = self._deidentify(PART_SEPARATOR.join(parts)).split(PART_SEPARATOR)
        return split if len(split) == len(parts) else [self._deidentify(part) for part in parts]

    def _deidentify(self, text: str) -> str:
        if self._credentials is None:
            self._credentials = _default_credentials()
        attempt = 0
        while True:
            headers: dict[str, str] = {}
            self._credentials.before_request(_auth_request(self._http), "POST", self._url, headers)
            err, resp = None, None
            try:
                resp = self._http.post(self._url, json=_deidentify_body(text), headers=headers, timeout=self.timeout)
            except httpx2.HTTPError as e:
                err = e
            if attempt < self.max_retries and _retryable(err, resp):
                attempt += 1
                self._sleep(0.5 * 2 ** (attempt - 1))
                continue
            if err is not None:
                raise err
            assert resp is not None
            return _deidentified(resp)


class AsyncGoogleDlpRedactor(_Base):
    """`GoogleDlpRedactor` for `AsyncRedactingEntrove`; credentials are loaded and refreshed off the event loop."""

    def __init__(
        self,
        project: str,
        location: str,
        *,
        credentials: Any = None,
        http_client: httpx2.AsyncClient | None = None,
        timeout: float = DLP_TIMEOUT,
        max_retries: int = DLP_MAX_RETRIES,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        super().__init__(project, location, credentials, timeout, max_retries)
        self._owns_http = http_client is None
        self._http = http_client or httpx2.AsyncClient()
        self._sleep = sleep
        self._auth_http: httpx2.Client | None = None
        self._lock: asyncio.Lock | None = None

    @classmethod
    def from_env(cls, **kwargs: Any) -> Self:
        """A redactor for `ENTROVE_DLP_PROJECT` and `ENTROVE_DLP_LOCATION`; other arguments as for the constructor."""
        return cls(*_env(), **kwargs)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the HTTP clients, unless the async one was passed in."""
        if self._auth_http is not None:
            self._auth_http.close()
        if self._owns_http:
            await self._http.aclose()

    async def __call__(self, texts: list[str]) -> list[str]:
        """`texts` with what DLP finds replaced by placeholders, in the same order; empty texts are not sent."""
        try:
            todo, requests = _plan(texts)
            limit = asyncio.Semaphore(_CONCURRENCY)
            results = await asyncio.gather(*(self._run(request, limit) for request in requests))
            return _merge(texts, todo, [text for result in results for text in result])
        except Exception as e:
            raise _unavailable(e) from None

    async def _run(self, request: _Request, limit: asyncio.Semaphore) -> list[str]:
        if request.pieces is not None:
            return ["".join(await self._each(request.pieces, limit))]
        parts = request.parts or []
        async with limit:
            joined = await self._deidentify(PART_SEPARATOR.join(parts))
        split = joined.split(PART_SEPARATOR)
        return split if len(split) == len(parts) else await self._each(parts, limit)

    async def _each(self, texts: list[str], limit: asyncio.Semaphore) -> list[str]:
        async def one(text: str) -> str:
            async with limit:
                return await self._deidentify(text)

        return list(await asyncio.gather(*(one(text) for text in texts)))

    async def _headers(self) -> dict[str, str]:
        # Loading and refreshing credentials is blocking I/O (the metadata server or an OAuth endpoint), so it runs in a
        # thread, one refresh at a time.
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            if self._credentials is None:
                self._credentials = await asyncio.to_thread(_default_credentials)
            if not self._credentials.valid:
                if self._auth_http is None:
                    self._auth_http = httpx2.Client()
                await asyncio.to_thread(self._credentials.refresh, _auth_request(self._auth_http))
        headers: dict[str, str] = {}
        self._credentials.apply(headers)
        return headers

    async def _deidentify(self, text: str) -> str:
        attempt = 0
        while True:
            headers = await self._headers()
            err, resp = None, None
            try:
                resp = await self._http.post(
                    self._url, json=_deidentify_body(text), headers=headers, timeout=self.timeout
                )
            except httpx2.HTTPError as e:
                err = e
            if attempt < self.max_retries and _retryable(err, resp):
                attempt += 1
                await self._sleep(0.5 * 2 ** (attempt - 1))
                continue
            if err is not None:
                raise err
            assert resp is not None
            return _deidentified(resp)
