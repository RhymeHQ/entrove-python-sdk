from __future__ import annotations

import asyncio

from conftest import API_KEY, BASE_URL, intent, workflow_prompt

from rhyme import AsyncRhyme, AsyncRhymeClient, Rhyme, RhymeClient
from rhyme.testing import AsyncFakeRhyme, FakeRhyme

# Type-checked in CI (pyright): if a client drifts from its protocol, these assignments fail.
_real: RhymeClient = Rhyme(api_key=API_KEY, base_url=BASE_URL)
_fake: RhymeClient = FakeRhyme()
_async_real: AsyncRhymeClient = AsyncRhyme(api_key=API_KEY, base_url=BASE_URL)
_async_fake: AsyncRhymeClient = AsyncFakeRhyme()


def _report(client: RhymeClient) -> str:
    return client.post_activity({"externalId": "t1", "status": "done", "action": "reply"}).result


async def _async_report(client: AsyncRhymeClient) -> str:
    return (await client.post_activity({"externalId": "t1", "status": "done", "action": "reply"})).result


def _choose(client: RhymeClient) -> list[str]:
    chosen = client.search_intents("Customer wants a refund").intents[0]
    return client.get_workflow(chosen.id, tools=[], timeout=30.0).tools


async def _async_choose(client: AsyncRhymeClient) -> list[str]:
    chosen = (await client.search_intents("Customer wants a refund")).intents[0]
    return (await client.get_workflow(chosen.id, tools=[], timeout=30.0)).tools


def test_fake_usable_where_client_expected():
    assert _report(FakeRhyme()) == "created"


def test_async_fake_usable_where_client_expected():
    fake = AsyncFakeRhyme()
    assert asyncio.run(_async_report(fake)) == "created"
    assert fake.posted[0]["status"] == "done"


def test_fakes_serve_intents_and_workflows_where_client_expected():
    intents, workflows = [intent()], {"gift-card-not-received": workflow_prompt()}
    assert _choose(FakeRhyme(intents=intents, workflows=workflows)) == ["get_order"]
    assert asyncio.run(_async_choose(AsyncFakeRhyme(intents=intents, workflows=workflows))) == ["get_order"]
