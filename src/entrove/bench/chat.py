"""Chat trigger: type as a customer; each message lands in the local help desk and triggers one agent turn.

Usage: entrove-bench chat [--toolset <name>] [--agent <name>] [--data <dataset>] [--as <customer email>] [--env <name>]
The first message opens a ticket; later ones add a comment to it (a new turn, with a new claim key) until the agent
solves it, after which the next message opens a new ticket. Commands: /ticket N replays a dataset ticket, /new starts
a fresh ticket, /quit exits. Piped input works too, and is echoed so the transcript reads as a conversation.
`Chat` is also what the web chat (web.py) runs, one per browser tab: it reports through `on_event` and `say`.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import sys
from collections.abc import Callable
from typing import Any

from .datasets import Dataset
from .env import Unsupported
from .models import routes
from .pipeline import Runtime, run_ticket
from .printer import Printer
from .runtime import runtime
from .toolset import Toolset

FOLLOW = {
    "solved": "your next message opens a new ticket",
    "open": "it is with a person now: your next message is added for them, the agent does not reply",
    "hold": "it awaits approval: your next message is added for the approver, the agent does not reply",
}
HELP = "Type as the customer. /ticket N replays a dataset ticket, /new starts a fresh ticket, /quit exits."


def _who(dataset: Dataset, agent: str, email: str | None) -> tuple[str, str]:
    tickets = dataset.for_agent(agent) or dataset.tickets
    if email is None:
        return tickets[0].requester_email, tickets[0].requester_name
    known = {t.requester_email.lower(): t.requester_name for t in dataset.tickets}
    if email.lower() not in known:
        raise Unsupported(
            f"{email} is not a customer in the {dataset.name} dataset; pick one of: " + ", ".join(sorted(known))
        )
    return email, known[email.lower()]


def _print(line: str) -> None:
    print(f"  {line}", flush=True)


class Chat:
    """One customer conversation: which ticket a message goes to, and one agent turn per message.

    `on_event(kind, **data)` gets the turn's events (pipeline.run_ticket's, plus `ticket` with the ticket's number
    and status); `say(line)` gets the chat's own status lines. The CLI prints both; the web chat streams them.
    """

    def __init__(
        self,
        rt: Runtime,
        email: str,
        name: str,
        on_event: Callable[..., None] | None = None,
        say: Callable[[str], None] = _print,
    ) -> None:
        self.rt, self.email, self.name = rt, email, name
        first = rt.dataset.tickets[0].url if rt.dataset.tickets else "https://help.example.com/tickets/1"
        self.url_base = re.sub(r"\d+$", "", first)
        self.open: int | None = None
        self.on_event: Callable[..., Any] = on_event or Printer()
        self.say = say

    def _ticket(self, number: int) -> str:
        status = self.rt.store.tickets[number].status
        self.on_event("ticket", number=number, status=status)
        return status

    async def turn(self, number: int) -> None:
        outcome = await run_ticket(self.rt, number, self.on_event)
        status = self._ticket(number)
        self.open = None if status == "solved" else number
        self.say(
            f"ticket #{number} is {status}; {FOLLOW.get(status, 'your next message adds to it')}"
            + (f"  [{outcome.error}]" if outcome.error else "")
        )

    async def handle(self, line: str) -> bool:
        if line in ("/quit", "/exit"):
            return False
        if line == "/new":
            self.open = None
            self.say("next message opens a new ticket")
        elif line.startswith("/ticket"):
            await self.replay(line.removeprefix("/ticket").strip())
        elif line.startswith("/"):
            self.say(HELP)
        elif self.open is None:
            ticket = self.rt.store.create(
                url_base=self.url_base, email=self.email, name=self.name, subject=line[:60], body=line
            )
            self.say(f"opened ticket #{ticket.number}")
            await self.turn(ticket.number)
        else:
            self.rt.store.add_comment(self.open, "customer", line)
            self.say(f"added to ticket #{self.open}")
            # A handed-over (open) or held ticket belongs to a person: the agent never cuts across it.
            if self._ticket(self.open) in ("open", "hold"):
                self.say("not running the agent: a person has this ticket (/new starts a fresh one)")
            else:
                await self.turn(self.open)
        return True

    async def replay(self, arg: str) -> None:
        try:
            ticket = self.rt.dataset.ticket(int(arg))
        except (ValueError, Unsupported):
            self.say(f"no dataset ticket {arg!r}")
            return
        self.email, self.name = ticket.requester_email, ticket.requester_name
        self.rt.store.load_fixture(ticket)
        self.say(f"replaying #{ticket.number} as {self.email}: {ticket.messages[-1].body if ticket.messages else ''}")
        await self.turn(ticket.number)


async def main_async(toolset: Toolset, agent: str, dataset: str | None, email: str | None) -> None:
    piped = not sys.stdin.isatty()
    if not piped:
        with contextlib.suppress(ImportError):  # none on Windows
            import readline  # noqa: F401  (line editing and history for input())
    async with runtime(toolset, agent, dataset) as rt:
        email, name = _who(rt.dataset, agent, email)
        chat = Chat(rt, email, name)
        print(
            f"Entrove bench, a local testing tool: {toolset.name}/{agent} agent on {rt.instance}, data "
            f"{rt.data_label}; you are {name} <{email}>. {HELP}",
            flush=True,
        )
        while True:
            try:
                line = (await asyncio.to_thread(input, "" if piped else "you> ")).strip()
            except EOFError:
                break
            if not line:
                continue
            if piped:
                print(f"\nyou> {line}", flush=True)
            if not await chat.handle(line):
                break
        for r in routes():
            print(f"routing  {r['model']} → {r['upstream']}, {r['billing']}: {r['responses']} responses")
