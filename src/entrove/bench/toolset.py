"""The plug-in interface: what a toolset gives the bench, and how the bench finds installed toolsets.

A toolset subclasses `Toolset` and is registered as an entry point in the group `entrove.toolsets`. The bench owns
the claim, the trace, redaction and posting, the ticket store and the write sink; the toolset owns its tools, final
actions, checks, deps, commit and data. See docs/bench.md.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from importlib.metadata import entry_points
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from pydantic import BaseModel
from pydantic_ai.models import Model
from pydantic_ai.usage import UsageLimits

from entrove import types as sdk
from entrove.engine import Check, ExecutionPlan, ToolRegistry, TurnResult

from .env import Unsupported

if TYPE_CHECKING:
    from .datasets import Dataset
    from .pipeline import IntakeContext, Turn

GROUP = "entrove.toolsets"


@dataclass(frozen=True)
class AgentSpec:
    """A platform agent the toolset serves."""

    key_env: str | None  # the env var holding its Entrove agent key; None runs offline on `Toolset.recordings`
    dataset: str  # the dataset it runs on by default
    description: str = ""


@dataclass(frozen=True)
class ModelSpec:
    """The models a toolset runs on. `<NAME>_LOOP_MODEL` and `<NAME>_INTAKE_MODEL` override the ids."""

    provider: str = "openrouter"
    loop: str = "anthropic/claude-sonnet-5"
    intake: str = "anthropic/claude-haiku-5.5"
    region: str | None = None  # a region every model call must stay in, e.g. "eu"; None: any


@dataclass(frozen=True)
class Models:
    loop: Model  # the tool loop
    intake: Model  # summary and classifier


# What intake decides, after the claim.
@dataclass(frozen=True)
class Chosen:
    intent: sdk.Intent  # run this intent's workflow


@dataclass(frozen=True)
class Stop:
    code: str  # end the turn through the engine's stop_turn, which records it (the toolset's fallback_action)


@dataclass(frozen=True)
class Done:
    activity: sdk.Activity  # nothing to run: post this activity as is


IntakeResult = Chosen | Stop | Done


class Toolset:
    """Override what you need; the rest has working defaults. Required: name, agents, registry, make_deps,
    commit, fallback_action, and systems/backends for its data."""

    name: str
    title: str = ""
    description: str = ""
    agents: ClassVar[dict[str, AgentSpec]]
    registry: ToolRegistry
    models: ModelSpec = ModelSpec()
    # Its data: one Protocol per system, and the backends that can serve them, each built from a dataset.
    systems: ClassVar[dict[str, type]] = {}
    backends: ClassVar[dict[str, Callable[[Dataset], Any]]] = {}
    datasets_dir: Path | None = None
    ticket_source: str = "helpdesk"  # the activity's request source
    claim_prefix: str = "hd"  # claim keys are <prefix>:<ticket>:<comment id>
    # The bench only ever runs commit as a dry run, through `turn.sink`; a toolset says it honours that.
    supports_dry_run: bool = False
    usage_limits: UsageLimits = UsageLimits(request_limit=25, tool_calls_limit=40)

    # ---- The engine profile ----

    def manifest(self, agent: str) -> list[sdk.ToolDefinition]:
        """The tools offered get_workflow for this agent."""
        return self.registry.manifest()

    async def final_action_checks(self, ctx: Any, plan: ExecutionPlan, output: BaseModel) -> AsyncIterator[Check]:
        return
        yield

    async def enforce(self, deps: Any, plan: ExecutionPlan, result: TurnResult) -> None:
        return None

    def fallback_action(self, code: str) -> BaseModel:
        raise NotImplementedError(f"toolset {self.name} has no fallback_action")

    def prompt(self, deps: Any, turn: Turn) -> list[str]:
        """The user message: the ticket's facts only, the instructions are the workflow's."""
        t = turn.ticket
        lines = [
            f"Ticket #{t.number} from {t.requester_name} <{t.requester_email}>. Today is {turn.today:%A %d %B %Y}.",
            f"Subject: {t.subject}",
            "",
            "Conversation so far, oldest first:",
        ]
        for c in t.comments:
            if c.public:
                lines.append(f"[{c.author}] {c.body}")
                lines += [f"  (attachment) {a}" for a in c.attachments]
        return ["\n".join(lines)]

    def adapt_workflow(self, deps: Any, workflow: sdk.WorkflowPrompt) -> sdk.WorkflowPrompt:
        """Change the served workflow before the turn runs (e.g. open steps the platform can't express yet)."""
        return workflow

    # ---- The turn ----

    def make_deps(self, turn: Turn) -> Any:
        """The toolset's own per-turn deps; the engine needs only `plan` and `trace` on it."""
        raise NotImplementedError

    async def precheck(self, deps: Any, turn: Turn) -> str | None:
        """Before the claim: a label skips the turn and nothing is posted."""
        return None

    async def intake(self, ctx: IntakeContext) -> IntakeResult:
        """After the claim: which intent runs. The default summarizes, searches the agent's intents and classifies."""
        from .pipeline import default_intake

        return await default_intake(ctx)

    async def commit(self, deps: Any, plan: ExecutionPlan, result: TurnResult, turn: Turn) -> None:
        """Carry out the turn's proposals, only through `turn.sink` (a dry run)."""
        raise NotImplementedError

    def complete_activity(self, deps: Any, result: TurnResult, turn: Turn, activity: sdk.Activity) -> sdk.Activity:
        """Fill the toolset's fields on the activity; the bench has set mode, request, intent, ask and input_text."""
        return activity

    # ---- What the bench shows ----

    def final_action(self, terminal: Any) -> str | None:
        return next((n for n, m in self.registry.final_actions.items() if isinstance(terminal, m)), None)

    def present(self, final_action: str | None, terminal: dict[str, Any] | None) -> list[dict[str, str]]:
        """How a final action shows in the chat: [{"kind": "message"|"card", "tag"|"style": …, "text": …}]."""
        if not terminal:
            return []
        if terminal.get("message"):
            return [
                {
                    "kind": "message",
                    "tag": (final_action or "").replace("_", " ").capitalize(),
                    "text": terminal["message"],
                }
            ]
        return [{"kind": "card", "style": "", "text": f"{final_action}: {terminal}"}]

    def customers(self, dataset: Dataset, agent: str) -> list[dict[str, str]]:
        """The customers the UI lists for this agent: each requester once, with a line on what they have."""
        out: dict[str, dict[str, str]] = {}
        for t in dataset.tickets:
            out.setdefault(t.requester_email.lower(), {"email": t.requester_email, "name": t.requester_name, "has": ""})
        return sorted(out.values(), key=lambda c: c["name"])

    def recordings(self, agent: str) -> tuple[list[sdk.Intent], dict[str, sdk.WorkflowPrompt]] | None:
        """Recorded intents and workflows for an offline agent (`key_env=None`)."""
        return None

    def build_models(self, spec: ModelSpec) -> Models | None:
        """Build the models itself (e.g. on a provider the bench can't build, behind its own residency guard)."""
        return None

    def env_prefix(self) -> str:
        return re.sub(r"[^A-Z0-9]+", "_", self.name.upper())


def toolsets() -> dict[str, Toolset]:
    """Every installed toolset, by name."""
    found: dict[str, Toolset] = {}
    for ep in entry_points(group=GROUP):
        toolset = ep.load()
        if toolset.name in found:
            raise Unsupported(f"two installed toolsets are named {toolset.name!r}: uninstall one")
        found[toolset.name] = toolset
    return dict(sorted(found.items()))


def get_toolset(name: str) -> Toolset:
    found = toolsets()
    if name not in found:
        raise Unsupported(f"no toolset {name!r}; installed: {', '.join(found) or 'none'} (see docs/bench.md)")
    return found[name]
