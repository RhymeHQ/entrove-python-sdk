"""The bench's local help desk: tickets and comments in <state>/tickets.json, and the dry-run sink commit writes
through (replies, notes and statuses here; every other write to <state>/writes.jsonl).

Dataset tickets are loaded into it, the chats add tickets and comments to it, and commit writes the agent's replies,
notes and statuses to it. Nothing here calls a real help desk.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field

try:
    import fcntl
except ImportError:  # Windows: one process at a time
    fcntl = None

from .datasets import DatasetTicket
from .env import Unsupported

if TYPE_CHECKING:
    from .toolset import Toolset


def state_dir(toolset: Toolset) -> Path:
    """<TOOLSET>_STATE (e.g. HELLO_STATE), read when a store is made (after .env is loaded), else
    ./.entrove-bench/<toolset> under the working directory."""
    return Path(os.environ.get(f"{toolset.env_prefix()}_STATE") or Path.cwd() / ".entrove-bench" / toolset.name)


class Comment(BaseModel):
    id: int
    author: Literal["customer", "agent"]
    body: str
    public: bool = True
    attachments: list[str] = Field(default_factory=list)
    at: datetime


class StoredTicket(BaseModel):
    number: int
    url: str
    requester_email: str
    requester_name: str
    subject: str
    status: str = "new"
    tags: list[str] = Field(default_factory=list)
    comments: list[Comment] = Field(default_factory=list)

    def latest_customer_comment(self) -> Comment:
        found = next((c for c in reversed(self.comments) if c.author == "customer"), None)
        if found is None:
            raise Unsupported(f"ticket {self.number} has no customer message")
        return found


class TicketStore:
    """The local help desk, in one JSON file. Processes may share it (a runner and a chat): every change reloads the
    file under an exclusive lock and replaces it atomically, so no process overwrites another's tickets."""

    def __init__(self, directory: Path) -> None:
        self.dir = directory
        self.path = directory / "tickets.json"
        self._load()

    def _load(self) -> None:
        raw = json.loads(self.path.read_text()) if self.path.exists() else {}
        self.tickets = {int(k): StoredTicket.model_validate(v) for k, v in raw.get("tickets", {}).items()}
        self.next_comment = raw.get("next_comment", 1)

    @contextmanager
    def _change(self) -> Iterator[None]:
        self.dir.mkdir(parents=True, exist_ok=True)
        with (self.dir / ".lock").open("w") as lock:
            if fcntl is not None:
                fcntl.flock(lock, fcntl.LOCK_EX)
            self._load()
            yield
            self.save()

    def save(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        body = {
            "next_comment": self.next_comment,
            "tickets": {str(n): t.model_dump(mode="json") for n, t in sorted(self.tickets.items())},
        }
        tmp = self.path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(body, indent=1))
        os.replace(tmp, self.path)

    def load_fixture(self, ticket: DatasetTicket) -> StoredTicket:
        """Reset a dataset ticket to its first state: its messages only."""
        with self._change():
            stored = StoredTicket(
                number=ticket.number,
                url=ticket.url,
                requester_email=ticket.requester_email,
                requester_name=ticket.requester_name,
                subject=ticket.subject,
            )
            self.tickets[ticket.number] = stored
            for m in ticket.messages:
                self._comment(stored, m.author, m.body, attachments=m.attachments)
        return stored

    def create(self, *, url_base: str, email: str, name: str, subject: str, body: str) -> StoredTicket:
        with self._change():
            number = max([n for n in self.tickets if n >= 900_000] or [900_000]) + 1
            stored = StoredTicket(
                number=number, url=f"{url_base}{number}", requester_email=email, requester_name=name, subject=subject
            )
            self.tickets[number] = stored
            self._comment(stored, "customer", body)
        return stored

    def add_comment(
        self,
        number: int,
        author: Literal["customer", "agent"],
        body: str,
        *,
        public: bool = True,
        attachments: list[str] | None = None,
    ) -> Comment:
        with self._change():
            return self._comment(self.tickets[number], author, body, public=public, attachments=attachments or [])

    def update(self, number: int, *, status: str | None = None, tags: list[str] | None = None) -> None:
        with self._change():
            ticket = self.tickets[number]
            if status:
                ticket.status = status
            ticket.tags = sorted({*ticket.tags, *(tags or [])})

    def log_write(self, external_id: str, write: dict[str, Any]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        with (self.dir / "writes.jsonl").open("a") as f:
            f.write(json.dumps({"at": datetime.now(UTC).isoformat(), "turn": external_id, **write}) + "\n")

    def _comment(
        self,
        ticket: StoredTicket,
        author: Literal["customer", "agent"],
        body: str,
        *,
        public: bool = True,
        attachments: list[str] | None = None,
    ) -> Comment:
        # Ids grow with the clock, so a fresh state directory never reuses a claim key (<prefix>:<ticket>:<comment id>)
        # the platform already has as finished.
        self.next_comment = max(self.next_comment, time.time_ns() // 1_000_000)
        comment = Comment(
            id=self.next_comment,
            author=author,
            body=body,
            public=public,
            attachments=attachments or [],
            at=datetime.now(UTC),
        )
        self.next_comment += 1
        ticket.comments.append(comment)
        return comment


class DryRunSink:
    """What commit writes through on the bench: the local help desk, and a log of every other write. A toolset's
    commit never writes anywhere else from the bench (docs/bench.md, "Writes: always a dry run")."""

    def __init__(self, store: TicketStore, external_id: str) -> None:
        self.store, self.external_id = store, external_id
        self.writes: list[dict[str, Any]] = []  # what commit wrote, for the activity

    def write(self, write: dict[str, Any]) -> None:
        """A write to another system, logged to writes.jsonl instead of made."""
        self.store.log_write(self.external_id, write)
        self.writes.append(write)

    def comment(self, number: int, body: str, *, public: bool = True) -> None:
        self.store.add_comment(number, "agent", body, public=public)

    def status(self, number: int, status: str) -> None:
        self.store.update(number, status=status)
