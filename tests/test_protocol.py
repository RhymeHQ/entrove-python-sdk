from __future__ import annotations

import asyncio

from conftest import API_KEY, BASE_URL, intent, workflow_prompt

from entrove import AsyncEntrove, AsyncEntroveClient, Entrove, EntroveClient
from entrove.testing import AsyncFakeEntrove, FakeEntrove

# Type-checked in CI (pyright): if a client drifts from its protocol, these assignments fail.
_real: EntroveClient = Entrove(api_key=API_KEY, base_url=BASE_URL)
_fake: EntroveClient = FakeEntrove()
_async_real: AsyncEntroveClient = AsyncEntrove(api_key=API_KEY, base_url=BASE_URL)
_async_fake: AsyncEntroveClient = AsyncFakeEntrove()


def _report(client: EntroveClient) -> str:
    if client.claim_activity("t1", lease_seconds=60).result == "claimed":
        client.post_activity({"externalId": "t1", "status": "done", "action": "reply"})
    return client.get_activity("t1").status


async def _async_report(client: AsyncEntroveClient) -> str:
    if (await client.claim_activity("t1", lease_seconds=60)).result == "claimed":
        await client.post_activity({"externalId": "t1", "status": "done", "action": "reply"})
    return (await client.get_activity("t1")).status


def _choose(client: EntroveClient) -> list[str]:
    chosen = client.search_intents("Customer wants a refund").intents[0]
    return client.get_workflow(chosen.id, tools=[], timeout=30.0).tools


async def _async_choose(client: AsyncEntroveClient) -> list[str]:
    chosen = (await client.search_intents("Customer wants a refund")).intents[0]
    return (await client.get_workflow(chosen.id, tools=[], timeout=30.0)).tools


def test_fake_usable_where_client_expected():
    assert _report(FakeEntrove()) == "done"


def test_async_fake_usable_where_client_expected():
    fake = AsyncFakeEntrove()
    assert asyncio.run(_async_report(fake)) == "done"
    assert fake.posted[0]["status"] == "done"


def test_fakes_serve_intents_and_workflows_where_client_expected():
    intents, workflows = [intent()], {"gift-card-not-received": workflow_prompt()}
    assert _choose(FakeEntrove(intents=intents, workflows=workflows)) == ["get_order"]
    assert asyncio.run(_async_choose(AsyncFakeEntrove(intents=intents, workflows=workflows))) == ["get_order"]
