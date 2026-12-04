"""Opening one agent's runtime: its toolset's data and models, and its platform (Entrove, or offline)."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from entrove import AsyncEntrove
from entrove.testing import AsyncFakeEntrove

from .datasets import load_dataset, open_data
from .env import KEY_ENVS, Unsupported
from .models import build_models
from .pipeline import Runtime
from .tickets import TicketStore, state_dir
from .toolset import Toolset


def check_runnable(toolset: Toolset, agent: str) -> None:
    if agent not in toolset.agents:
        raise Unsupported(f"toolset {toolset.name} has no agent {agent!r}; it has: {', '.join(toolset.agents)}")
    if not toolset.supports_dry_run:
        raise Unsupported(
            f"toolset {toolset.name} does not declare supports_dry_run: the bench never makes real "
            "writes, so it does not run it"
        )


@asynccontextmanager
async def runtime(toolset: Toolset, agent: str, dataset: str | None = None) -> AsyncIterator[Runtime]:
    """The agent's runtime. An agent with a key runs on Entrove (ENTROVE_BASE_URL); one without runs offline on the
    toolset's recorded intents and workflows, with real models. Refuses a toolset it can't run safely."""
    check_runnable(toolset, agent)
    spec = toolset.agents[agent]
    if spec.key_env:
        KEY_ENVS.add(spec.key_env)
    data = load_dataset(toolset, dataset or spec.dataset)
    models = build_models(toolset)
    common = {
        "toolset": toolset,
        "agent": agent,
        "model": models.loop,
        "intake_model": models.intake,
        "data": open_data(toolset, data),
        "dataset": data,
        "store": TicketStore(state_dir(toolset)),
        "data_label": f"fixtures · {data.name}",
    }
    if spec.key_env is None:
        recorded = toolset.recordings(agent)
        if recorded is None:
            raise Unsupported(f"{toolset.name}/{agent} has no agent key and no recorded workflows to run offline")
        intents, workflows = recorded
        async with AsyncFakeEntrove(intents=intents, workflows=workflows) as client:
            yield Runtime(client=client, instance="offline", **common)
        return
    async with AsyncEntrove(api_key=os.environ[spec.key_env]) as client:
        yield Runtime(client=client, agent_id=(await client.me()).agent.id, instance=client.base_url, **common)
