"""`GoogleDlpRedactor` and `AsyncGoogleDlpRedactor` against a fake DLP `content:deidentify` endpoint."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
from typing import Any

import httpx2
import pytest

from entrove import EntroveError
from entrove.redaction import AsyncGoogleDlpRedactor, GoogleDlpRedactor, RedactionUnavailable
from entrove.redaction._google_dlp import DLP_PLACEHOLDERS, MAX_REQUEST_BYTES, PART_SEPARATOR, plan_requests

URL = "https://dlp.googleapis.com/v2/projects/runa-prod/locations/europe-west1/content:deidentify"
# What the fake DLP "finds", by info type.
FINDINGS = {
    "Jane Doe": "PERSON_NAME",
    "12 Rue de Rivoli": "STREET_ADDRESS",
    "1 April 1990": "DATE_OF_BIRTH",
    "AB123456C": "UK_NATIONAL_INSURANCE_NUMBER",
}


class FakeCredentials:
    """Stands in for Application Default Credentials; records the thread each refresh ran on."""

    def __init__(self, valid: bool = True):
        self.valid = valid
        self.refresh_threads: list[int] = []

    def refresh(self, request: Any) -> None:
        self.refresh_threads.append(threading.get_ident())
        self.valid = True

    def before_request(self, request: Any, method: str, url: str, headers: dict[str, str]) -> None:
        if not self.valid:
            self.refresh(request)
        self.apply(headers)

    def apply(self, headers: dict[str, str], token: str | None = None) -> None:
        headers["authorization"] = "Bearer token"


class FakeDlp:
    """Answers `content:deidentify` the way DLP does: each finding becomes its [INFO_TYPE].

    `responses` are served first, in order; `swallow` drops the separator between parts, as a finding spanning it would.
    """

    def __init__(self, *responses: httpx2.Response | Exception, swallow: bool = False):
        self.responses = list(responses)
        self.swallow = swallow
        self.requests: list[httpx2.Request] = []

    @property
    def texts(self) -> list[str]:
        return [json.loads(r.content)["item"]["value"] for r in self.requests]

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if self.responses:
            nxt = self.responses.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            return nxt
        text = json.loads(request.content)["item"]["value"]
        for found, info_type in FINDINGS.items():
            text = text.replace(found, f"[{info_type}]")
        if self.swallow:
            text = text.replace(PART_SEPARATOR, " ")
        return httpx2.Response(200, json={"item": {"value": text}, "overview": {}})


@pytest.fixture(params=["sync", "async"])
def make_redactor(request):
    """A redactor over a `FakeDlp`, and a function that runs it to completion."""
    runner = asyncio.Runner()
    request.addfinalizer(runner.close)

    def _make(dlp: FakeDlp, credentials: Any = None, **kwargs: Any) -> Any:
        credentials = credentials or FakeCredentials()
        transport = httpx2.MockTransport(dlp)
        if request.param == "sync":
            sync = GoogleDlpRedactor(
                "runa-prod",
                "europe-west1",
                credentials=credentials,
                http_client=httpx2.Client(transport=transport),
                sleep=lambda _: None,
                **kwargs,
            )
            return sync

        async def no_sleep(_: float) -> None:
            return None

        redactor = AsyncGoogleDlpRedactor(
            "runa-prod",
            "europe-west1",
            credentials=credentials,
            http_client=httpx2.AsyncClient(transport=transport),
            sleep=no_sleep,
            **kwargs,
        )
        return lambda texts: runner.run(redactor(texts))

    return _make


def test_masks_names_addresses_dates_of_birth_and_ids_as_placeholders(make_redactor):
    dlp = FakeDlp()
    redact = make_redactor(dlp)

    assert redact(["Jane Doe, 12 Rue de Rivoli", "born 1 April 1990, NI AB123456C"]) == [
        "[name], [address]",
        "born [dob], NI [id]",
    ]


def test_one_request_with_googles_config_for_many_parts_skipping_empty_ones(make_redactor):
    dlp = FakeDlp()
    redact = make_redactor(dlp)

    assert redact(["Hi Jane Doe", "", "Jane Doe <[email]>"]) == ["Hi [name]", "", "[name] <[email]>"]

    [request] = dlp.requests
    assert str(request.url) == URL
    assert request.headers["authorization"] == "Bearer token"
    assert json.loads(request.content) == {
        "item": {"value": "Hi Jane Doe\n␞\nJane Doe <[email]>"},
        "inspectConfig": {
            "infoTypes": [{"name": name} for name in DLP_PLACEHOLDERS],
            # A name inside an email is part of the email, not [name] around [email].
            "ruleSet": [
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
            ],
        },
        "deidentifyConfig": {
            "infoTypeTransformations": {
                "transformations": [{"primitiveTransformation": {"replaceWithInfoTypeConfig": {}}}]
            }
        },
    }


def test_no_parts_no_request(make_redactor):
    dlp = FakeDlp()

    assert make_redactor(dlp)(["", ""]) == ["", ""]
    assert dlp.requests == []


def test_maps_every_info_type_and_leaves_placeholders_and_unknown_tokens_alone(make_redactor):
    tokens = " ".join(f"[{info_type}]" for info_type in DLP_PLACEHOLDERS)
    dlp = FakeDlp(httpx2.Response(200, json={"item": {"value": f"{tokens} [email] [url] [OTHER_TYPE]"}}))

    [out] = make_redactor(dlp)(["anything"])

    assert out == "[name] [email] [phone] [address] [dob] [card] [iban] [ip] [id] [id] [id] [id] [id] [id] " + (
        "[email] [url] [OTHER_TYPE]"
    )
    assert set(DLP_PLACEHOLDERS) == {
        "PERSON_NAME",
        "EMAIL_ADDRESS",
        "PHONE_NUMBER",
        "STREET_ADDRESS",
        "DATE_OF_BIRTH",
        "CREDIT_CARD_NUMBER",
        "IBAN_CODE",
        "IP_ADDRESS",
        "PASSPORT",
        "US_SOCIAL_SECURITY_NUMBER",
        "UK_NATIONAL_INSURANCE_NUMBER",
        "FRANCE_NIR",
        "ITALY_FISCAL_CODE",
        "SPAIN_NIF_NUMBER",
    }


def test_redacts_each_part_on_its_own_when_the_parts_no_longer_split_back(make_redactor):
    dlp = FakeDlp(swallow=True)

    assert make_redactor(dlp)(["Hi Jane Doe", "Bye Jane Doe"]) == ["Hi [name]", "Bye [name]"]
    assert dlp.texts == ["Hi Jane Doe\n␞\nBye Jane Doe", "Hi Jane Doe", "Bye Jane Doe"]


def test_splits_requests_over_the_cap_at_part_boundaries_then_line_breaks(make_redactor):
    half = "a" * (MAX_REQUEST_BYTES // 2)
    line = "Jane Doe " + "b" * (MAX_REQUEST_BYTES // 2) + "\n"
    big = line * 3
    dlp = FakeDlp()

    out = make_redactor(dlp)([half, half, "Jane Doe", big])

    assert out == [half, half, "[name]", big.replace("Jane Doe", "[name]")]
    # Two halves do not fit with the separator; the big part goes alone, in pieces cut at its line breaks.
    assert dlp.texts == [half, f"{half}\n␞\nJane Doe", line, line, line]
    assert all(len(t.encode()) <= MAX_REQUEST_BYTES for t in dlp.texts)


def test_plan_cuts_a_single_line_over_the_cap_by_bytes():
    text = "é" * MAX_REQUEST_BYTES  # two bytes each

    [request] = plan_requests([text])

    assert request.pieces == ["é" * (MAX_REQUEST_BYTES // 2)] * 2


def test_retries_quota_and_server_errors(make_redactor):
    dlp = FakeDlp(httpx2.Response(503), httpx2.Response(429))

    assert make_redactor(dlp)(["Jane Doe"]) == ["[name]"]
    assert len(dlp.requests) == 3


@pytest.mark.parametrize(
    ("responses", "reason"),
    [
        (lambda: [httpx2.Response(503, json={"error": {"message": "Jane Doe"}}) for _ in range(3)], "HTTP 503"),
        (lambda: [httpx2.Response(400, json={"error": {"message": "Jane Doe"}})], "HTTP 400"),
        (lambda: [httpx2.ConnectTimeout("timed out") for _ in range(3)], "ConnectTimeout"),
        (lambda: [httpx2.Response(200, json={"item": {}})], "returned no redacted text"),
    ],
    ids=["5xx", "4xx", "timeout", "malformed"],
)
def test_failures_raise_redaction_unavailable_without_text(make_redactor, responses, reason):
    dlp = FakeDlp(*responses())

    with pytest.raises(RedactionUnavailable) as caught:
        make_redactor(dlp)(["Jane Doe"])

    assert str(caught.value) == f"PII redaction is unavailable: Google DLP {reason}"
    assert "Jane" not in str(caught.value)


def test_credentials_failure_is_redaction_unavailable(make_redactor):
    class Broken(FakeCredentials):
        def refresh(self, request: Any) -> None:
            raise RuntimeError("no credentials for Jane Doe")

    with pytest.raises(RedactionUnavailable, match="Google DLP RuntimeError$"):
        make_redactor(FakeDlp(), credentials=Broken(valid=False))(["Jane Doe"])


def test_async_refreshes_credentials_off_the_event_loop():
    credentials = FakeCredentials(valid=False)
    redactor = AsyncGoogleDlpRedactor(
        "runa-prod",
        "europe-west1",
        credentials=credentials,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(FakeDlp())),
    )

    assert asyncio.run(redactor(["Jane Doe"])) == ["[name]"]
    assert credentials.refresh_threads and credentials.refresh_threads[0] != threading.get_ident()


@pytest.mark.parametrize("cls", [GoogleDlpRedactor, AsyncGoogleDlpRedactor])
@pytest.mark.parametrize(
    ("project", "location", "message"),
    [
        ("runa-prod", "global", "a regional location such as europe-west1, not global"),
        ("runa-prod", "", "a regional location such as europe-west1, not global"),
        ("", "europe-west1", "a project"),
    ],
)
def test_refuses_global_or_missing_config(cls, project, location, message):
    with pytest.raises(EntroveError, match=message):
        cls(project, location, credentials=FakeCredentials())


@pytest.mark.parametrize("cls", [GoogleDlpRedactor, AsyncGoogleDlpRedactor])
def test_from_env(cls, monkeypatch):
    monkeypatch.setenv("ENTROVE_DLP_PROJECT", "runa-prod")
    monkeypatch.setenv("ENTROVE_DLP_LOCATION", "europe-west4")

    redactor = cls.from_env(credentials=FakeCredentials())

    assert (redactor.project, redactor.location) == ("runa-prod", "europe-west4")

    monkeypatch.delenv("ENTROVE_DLP_LOCATION")
    with pytest.raises(EntroveError, match="ENTROVE_DLP_LOCATION"):
        cls.from_env(credentials=FakeCredentials())


@pytest.mark.parametrize("cls", [GoogleDlpRedactor, AsyncGoogleDlpRedactor])
def test_needs_the_dlp_extra(cls, monkeypatch):
    monkeypatch.setitem(sys.modules, "google.auth", None)

    with pytest.raises(ImportError, match=r"entrove-sdk\[dlp\]"):
        cls("runa-prod", "europe-west1")
