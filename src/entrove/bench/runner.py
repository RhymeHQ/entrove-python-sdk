"""Batch trigger: run one agent over its dataset's tickets.

Usage: entrove-bench run [--toolset <name>] [--agent <name>] [--data <dataset>] [--ticket N] [--out <file>.json]
Each run reloads the dataset ticket into the local help desk, so the customer's message gets a new comment id and the
turn a new claim key.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from .datasets import DatasetTicket
from .models import routes
from .pipeline import TurnOutcome, run_ticket
from .printer import Printer
from .runtime import runtime
from .toolset import Toolset


def _row(t: DatasetTicket, o: TurnOutcome, wall_ms: int) -> dict[str, Any]:
    return {
        "ticket": t.number,
        "agents": t.agents,
        "seed": t.source,
        "expect": t.expect,
        "external_id": o.external_id,
        "claim": o.claim,
        "intent": o.intent,
        "workflow": o.workflow,
        "version": o.version,
        "final_action": o.final_action,
        "status": o.status,
        "step": o.step,
        "steps": o.steps,
        "tools": [{"name": c.name, "step": c.step, "ms": c.duration_ms, "ok": c.ok} for c in o.tools or []],
        "terminal": o.terminal.model_dump() if o.terminal is not None else None,
        "activity_id": o.activity_id,
        "duration_ms": o.duration_ms,
        "timings": o.timings,
        "wall_ms": wall_ms,
        "error": o.error,
    }


def _expected(t: DatasetTicket) -> str:
    seed = f"seed: {t.source['workflow']} → {t.source['step']}, " if t.source and "workflow" in t.source else ""
    return f"[{seed}expect {t.expect or '?'}]"


async def main_async(toolset: Toolset, agent: str, dataset: str | None, ticket: int | None, out: str | None) -> None:
    async with runtime(toolset, agent, dataset) as rt:
        print(f"Entrove bench, a local testing tool: {toolset.name}/{agent} on {rt.instance}, data {rt.data_label}")
        tickets = [rt.dataset.ticket(ticket)] if ticket is not None else rt.dataset.for_agent(agent)
        rows, printer = [], Printer()
        for t in tickets:
            print(f"\n#{t.number}  {t.subject}   {_expected(t)}")
            rt.store.load_fixture(t)
            started = time.perf_counter()
            o = await run_ticket(rt, t.number, printer)
            rows.append(_row(t, o, round((time.perf_counter() - started) * 1000)))
        for r in routes():
            print(f"routing  {r['model']} → {r['upstream']}, {r['billing']}: {r['responses']} responses")
        if out:
            path = Path(out)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(
                    {"toolset": toolset.name, "agent": agent, "routes": routes(), "rows": rows}, indent=1, default=str
                )
            )
            print(f"\nwrote {path}")
