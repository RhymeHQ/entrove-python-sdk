"""The smallest toolset for the Entrove bench: a library help desk (docs/bench.md).

Two tools (find a book, renew a loan), one final action (reply), one system with a `fixtures` backend, and a
3-ticket dataset. Its one agent has no Entrove agent key, so it runs offline on recorded intents and workflows
(recordings.json, written by hand in `get_workflow`'s format), with real models.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, ClassVar, Protocol

from pydantic import BaseModel, Field
from pydantic_ai import ModelRetry, RunContext

from entrove import types as sdk
from entrove.bench import AgentSpec, Dataset, Toolset, Turn
from entrove.engine import ExecutionPlan, ToolRegistry, TurnResult
from entrove.types import ActivityStatus

HERE = Path(__file__).parent


# ---- Data: one system, and the fixtures backend that serves it from a dataset ----


class Book(BaseModel):
    title: str
    author: str
    copies_free: int


class Loan(BaseModel):
    id: str
    member_email: str
    title: str
    due: date
    renewals: int  # renewals so far; 2 at most


class LibrarySystem(Protocol):
    def books(self, query: str) -> list[Book]: ...
    def loan(self, loan_id: str) -> Loan | None: ...


@dataclass
class LibraryFixtures:
    """`LibrarySystem` over a dataset's records/books.json and records/loans.json."""

    book_list: list[Book]
    loans: list[Loan]

    @classmethod
    def from_dataset(cls, dataset: Dataset) -> LibraryFixtures:
        return cls([Book(**b) for b in dataset.records("books")], [Loan(**x) for x in dataset.records("loans")])

    def books(self, query: str) -> list[Book]:
        return [b for b in self.book_list if query.lower() in b.title.lower()]

    def loan(self, loan_id: str) -> Loan | None:
        return next((x for x in self.loans if x.id.lower() == loan_id.lower()), None)


# ---- Deps, tools and the final action ----


@dataclass
class Deps:
    data: LibrarySystem
    member_email: str
    proposals: list[dict[str, Any]] = field(default_factory=list)
    plan: Any = None  # set by the engine
    trace: list = field(default_factory=list)  # set by the bench


REGISTRY: ToolRegistry[Deps] = ToolRegistry()


@REGISTRY.tool()
async def catalog_find_book(ctx: RunContext[Deps], title: str) -> list[Book] | str:
    """Find a book in the library catalogue.

    Returns: matching books with author and free copies; or a message when none match.
    Side effects: none (read-only).
    Constraints: none.

    Args:
        title: The title, or part of it.
    """
    return ctx.deps.data.books(title) or f"No book matches {title!r}."


@REGISTRY.tool()
async def loans_renew(ctx: RunContext[Deps], loan_id: str) -> str:
    """Renew a member's loan by two weeks.

    Returns: confirmation that the renewal is proposed.
    Side effects: proposes the renewal, made after the turn ends.
    Constraints: only the member's own loan; at most 2 renewals.

    Args:
        loan_id: The loan, e.g. L-1.
    """
    loan = ctx.deps.data.loan(loan_id)
    if loan is None or loan.member_email.lower() != ctx.deps.member_email.lower():
        raise ModelRetry(f"No loan {loan_id} for this member.")
    if loan.renewals >= 2:
        raise ModelRetry(f"{loan_id} has been renewed twice already: it cannot be renewed again.")
    ctx.deps.proposals.append({"system": "Loans", "action": "renew", "loan_id": loan.id})
    return f"Renewal of {loan.id} ({loan.title}) proposed."


class Reply(BaseModel):
    """Reply to the member."""

    message: str = Field(description="The reply, in plain text.")


REGISTRY.register_terminal("reply_to_customer", Reply, status=ActivityStatus.DONE)


# ---- The toolset ----


class Hello(Toolset):
    name = "hello"
    title = "Hello library"
    description = "A tiny example toolset: a library desk with 2 tools and 1 final action"
    agents: ClassVar[dict[str, AgentSpec]] = {
        "librarian": AgentSpec(None, "hello", "Answers library members (offline, recorded workflows)")
    }
    registry = REGISTRY
    systems: ClassVar[dict[str, type]] = {"library": LibrarySystem}
    backends: ClassVar[dict[str, Any]] = {"fixtures": LibraryFixtures.from_dataset}
    datasets_dir = HERE / "datasets"
    supports_dry_run = True

    def make_deps(self, turn: Turn) -> Deps:
        return Deps(data=turn.data, member_email=turn.ticket.requester_email)

    def fallback_action(self, code: str) -> Reply:
        return Reply(message=f"Sorry, I could not finish this ({code}). A librarian will reply.")

    async def commit(self, deps: Deps, plan: ExecutionPlan, result: TurnResult, turn: Turn) -> None:
        # Every write goes through turn.sink: on the bench it is a dry run, logged and never made.
        for p in deps.proposals:
            turn.sink.write(p)
        turn.sink.comment(turn.ticket.number, _message(result))
        turn.sink.status(turn.ticket.number, "solved")

    def complete_activity(self, deps: Deps, result: TurnResult, turn: Turn, activity: sdk.Activity) -> sdk.Activity:
        done = ", ".join(p["action"] for p in deps.proposals)
        summary = "Replied to the member" + (f"; {done}" if done else "")
        return activity.model_copy(update={"summary": summary, "output": _message(result)})

    def recordings(self, agent: str) -> tuple[list[sdk.Intent], dict[str, sdk.WorkflowPrompt]]:
        rec = json.loads((HERE / "recordings.json").read_text())
        return (
            [sdk.Intent.model_validate(i) for i in rec["intents"]],
            {k: sdk.WorkflowPrompt.model_validate(w) for k, w in rec["workflows"].items()},
        )


def _message(result: TurnResult) -> str:
    return result.terminal.message if isinstance(result.terminal, Reply) else ""


TOOLSET = Hello()
