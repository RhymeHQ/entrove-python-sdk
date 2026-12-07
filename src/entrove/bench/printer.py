"""Printing a turn compactly as its events arrive, for the chat CLI and the batch runner."""

from __future__ import annotations

import sys
from typing import Any, TextIO

from pydantic import BaseModel

from .env import describe_error, scrub


def _short(text: str, n: int = 400) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1] + "…"


class Printer:
    """Prints a turn compactly as its events arrive."""

    def __init__(self, out: TextIO = sys.stdout) -> None:
        self.out = out
        self.step: str | None = None

    def __call__(self, kind: str, **d: Any) -> None:
        def p(s: str) -> None:
            print(s, file=self.out, flush=True)

        if kind == "claim":
            p(f"  claim {d['external_id']}: {d['result']}  ({d['ms']} ms)")
            self.step = None
        elif kind == "intent":
            p(f"  intent  {d['intent']}   (of {d['candidates']} candidates; summary: {_short(d['summary'], 160)})")
        elif kind == "workflow":
            if "error" in d:
                p(f"  workflow  not served: {d['error']}")
            else:
                p(f"  workflow  {d['key']} v{d['version']}   tools in play: {', '.join(d['tools']) or 'none'}")
        elif kind == "call":
            call = d["call"]
            if call.parent_id:  # a check inside validate, or a model call inside a tool
                return
            if call.step and call.step != self.step:
                self.step = call.step
                p(f"  step  {call.step}")
            flag = "" if call.ok is not False else "  FAILED"
            p(f"      {call.name:<38} {call.duration_ms:>6} ms{flag}")
        elif kind == "posted":
            p(f"  activity  {d['activity_id']} ({d['result']}, {d['ms']} ms)")
        elif kind == "failed":
            e, text = d["error"], describe_error(d["error"])
            if text == type(e).__name__:  # no plain description: the terminal shows the message to debug it
                text += f": {_short(scrub(str(e)), 160)}"
            p(f"  turn failed: {text}  (activity marked failed)")
        elif kind == "final":
            o = d["outcome"]
            p(
                f"  final  {o.final_action} at step {o.step or '-'}  ({o.status}, {o.duration_ms} ms)"
                + (f"  error {o.error}" if o.error else "")
            )
            fields = o.terminal.model_dump() if isinstance(o.terminal, BaseModel) else {}
            for name, value in fields.items():
                if isinstance(value, str) and value:
                    p(f"  {name}: {_short(value)}")
