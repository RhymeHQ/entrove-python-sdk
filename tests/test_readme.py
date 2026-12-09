"""Runs every ```python block in README.md against the fakes, so the examples stay correct.

`entrove.Entrove` and `entrove.AsyncEntrove` are swapped for factories that return a fake, so a block that constructs a client
gets one. Each block runs on its own, with the names the README leaves to the reader's own code (`client`, `activities`,
`my_agent`, ...) defined in `reader_names`. A block with a top-level `await` runs on an event loop.
"""

from __future__ import annotations

import ast
import asyncio
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import intent, workflow_prompt, workflow_text
from pydantic_ai.models.test import TestModel

import entrove
from entrove import Activity, ActivityRequest, EntroveClient, ToolDefinition
from entrove.testing import AsyncFakeEntrove, FakeEntrove

README = Path(__file__).parent.parent / "README.md"


def blocks() -> list[Any]:
    text = README.read_text()
    params = []
    for m in re.finditer(r"^```python\n(.*?)^```$", text, re.MULTILINE | re.DOTALL):
        line = text.count("\n", 0, m.start(1)) + 1
        params.append(pytest.param(m.group(1), line, id=f"README.md:{line}"))
    return params


def reader_names(client: FakeEntrove) -> dict[str, Any]:
    activity = Activity(external_id="zendesk:1:1", status="done", request=ActivityRequest(source="zendesk", id="1"))

    def run_my_agent(entrove: EntroveClient) -> None:
        intents = entrove.search_intents("Gift card not received").intents
        if intents:
            tool = ToolDefinition(name="get_order", description="Look up an order", parameters={"type": "object"})
            entrove.get_workflow(intents[0].id, tools=[tool])
        entrove.post_activity(activity)

    return {
        "client": client,
        "activity": activity,
        "activities": [activity],
        "my_agent": SimpleNamespace(run=run_my_agent),
        "save_for_later": lambda unsent: None,
        "classify": lambda intents: intents[0],
        "run_agent": lambda prompt, tools: workflow_prompt().graph.entry_step,
        "saved_json": workflow_prompt().model_dump_json(),
        "run_turn": lambda: None,
        "model": TestModel(),
    }


@pytest.mark.parametrize(("source", "line"), blocks())
def test_readme_example(source: str, line: int, monkeypatch: pytest.MonkeyPatch):
    client = FakeEntrove(
        intents=[intent()], workflows={intent().id: workflow_prompt()}, workflow_texts={intent().id: workflow_text()}
    )
    monkeypatch.setattr(entrove, "Entrove", lambda **_: client)
    monkeypatch.setattr(entrove, "AsyncEntrove", lambda **_: AsyncFakeEntrove())
    # Leading newlines make tracebacks point at the README's own line numbers.
    code = compile("\n" * (line - 1) + source, README, "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
    pending = eval(code, reader_names(client))  # a coroutine if the block awaits, else None
    if pending is not None:
        asyncio.run(pending)
