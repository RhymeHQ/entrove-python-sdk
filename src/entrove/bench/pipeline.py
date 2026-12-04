"""One ticket turn, end to end, for any toolset; the batch runner and both chats call `run_ticket`.

precheck → claim → intake (the toolset's, or summarize → search_intents → classify) → get_workflow(intent,
tools=toolset.manifest(agent)) → adapt_workflow → run_turn (the engine: tool loop, final-action checks, commit,
record) → the activity is redacted and posted by `claim.finish`. The bench owns the claim, the trace and posting; the
toolset never sees the claim. Intake, commit and record are plain functions, never tools: no workflow can map them.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal

from pydantic_ai import Agent
from pydantic_ai.models import Model

from entrove import AsyncEntroveClient, ConflictError, NotFoundError
from entrove import types as sdk
from entrove.engine import (
    AgentProfile,
    ExecutionPlan,
    TurnFailed,
    TurnResult,
    run_turn,
    stop_turn,
    traced_model,
    traced_step,
)
from entrove.redaction import redact_activity, redact_text

from .datasets import Dataset
from .tickets import DryRunSink, StoredTicket, TicketStore
from .toolset import Chosen, Done, IntakeResult, Stop, Toolset

LEASE_SECONDS = 600
# Agent-side task statements for the default intake: the loop's own instructions come only from the workflow prompt.
SUMMARY_TASK = (
    "Summarize what the customer wants in one or two plain English sentences, for searching a list of request types. "
    "Leave out names, email addresses, order numbers, codes, addresses and any other identifier."
)
CLASSIFY_TASK = "Pick the request type that matches the customer's request, or none if no type matches."


class FinishRejected(Exception):
    """The platform rejected the turn's final activity post."""


def _no_event(kind: str, **data: Any) -> None:
    return None


OnEvent = Callable[..., None]  # (kind, **data): a turn's events, as they happen


class LiveTrace(list[sdk.ToolCall]):
    """The engine's `deps.trace`, which also reports each call as it completes (the engine replaces its entry)."""

    def __init__(self, on_call: Callable[[sdk.ToolCall], None]) -> None:
        super().__init__()
        self._on_call = on_call

    def __setitem__(self, index: Any, call: Any) -> None:
        super().__setitem__(index, call)
        if isinstance(call, sdk.ToolCall) and call.duration_ms is not None:
            self._on_call(call)

    def append(self, call: sdk.ToolCall) -> None:
        super().append(call)
        if isinstance(call, sdk.ToolCall) and call.duration_ms is not None:
            self._on_call(call)


@dataclass
class Runtime:
    """What one agent's turns share: its toolset, Entrove client, models, data and the local help desk."""

    toolset: Toolset
    agent: str
    client: AsyncEntroveClient
    model: Model  # the tool loop
    intake_model: Model  # summary and classifier
    data: Any  # the toolset's systems (datasets.Systems)
    dataset: Dataset
    store: TicketStore
    agent_id: str | None = None  # the Entrove agent (/me), for links to its activity page
    instance: str = "offline"  # the Entrove base URL, or "offline"
    data_label: str = ""  # e.g. "fixtures · hello"
    mode: Literal["live", "shadow"] = "live"

    @property
    def today(self) -> date:
        return self.dataset.today


@dataclass
class Turn:
    """The bench's side of one turn, which the toolset reads (ticket, data, sink) but the engine never sees."""

    toolset: Toolset
    agent: str
    ticket: StoredTicket
    data: Any
    today: date
    external_id: str
    sink: DryRunSink
    mode: str = "live"
    writes: Literal["dry_run"] = "dry_run"  # the bench never makes real writes
    on_event: OnEvent = _no_event
    summary: str | None = None  # the redacted intake summary
    intent_id: str | None = None
    workflow_key: str | None = None
    activity_id: str | None = None
    timings: dict[str, int] = field(default_factory=dict)  # claim and finish wall time, ms


class _Claim:
    """The turn's claim, held by the bench only: never on `Turn` or the deps, so every post goes through `_post`,
    which redacts first."""

    handle: Any = None


@dataclass
class IntakeContext:
    """What intake gets: the turn, the toolset's deps (for traced_step), the platform client and the intake model."""

    turn: Turn
    deps: Any
    client: AsyncEntroveClient
    model: Model


@dataclass
class TurnOutcome:
    number: int
    external_id: str
    claim: str  # claimed, held or finished; or the precheck's label
    intent: str | None = None
    workflow: str | None = None
    version: int | None = None
    final_action: str | None = None
    terminal: Any = None
    status: str | None = None
    step: str | None = None
    steps: list[str] | None = None
    tools: list[sdk.ToolCall] | None = None
    activity_id: str | None = None
    duration_ms: int | None = None
    timings: dict[str, int] | None = None
    error: str | None = None


# ---- Default intake: plain functions, traced on the turn clock ----


async def summarize_request(model: Model, ticket: StoredTicket) -> str:
    text = "\n".join(c.body for c in ticket.comments if c.author == "customer")
    result = await Agent(model, instructions=SUMMARY_TASK).run(text)
    return redact_text(result.output.strip()).text


async def search_intents(client: AsyncEntroveClient, summary: str) -> sdk.IntentSearchResult:
    return await client.search_intents(summary, limit=20)


async def classify_intent(model: Model, summary: str, candidates: list[sdk.Intent]) -> str:
    ids = tuple(i.id for i in candidates) + ("none",)
    listing = "\n".join(f"- {i.id}: {i.name}. {i.description}" for i in candidates)
    agent = Agent(model, output_type=Literal[ids], instructions=CLASSIFY_TASK)  # type: ignore[valid-type]
    return (await agent.run(f"Request: {summary}\n\nTypes:\n{listing}")).output


async def default_intake(ctx: IntakeContext) -> IntakeResult:
    turn, deps = ctx.turn, ctx.deps
    turn.summary = await traced_step(deps, summarize_request, ctx.model, turn.ticket)
    found = await traced_step(deps, search_intents, ctx.client, turn.summary)
    # Only intents with a published workflow can run; offered a draft, the classifier often picks it over a published
    # sibling that fits as well. A request that only a draft fits ends as "none".
    runnable = [i for i in found.intents if i.workflow is not None]
    choice = await traced_step(deps, classify_intent, ctx.model, turn.summary, runnable) if runnable else "none"
    turn.on_event("intent", summary=turn.summary, intent=choice, candidates=len(runnable))
    if choice == "none":
        return Stop("no_intent")
    return Chosen(next(i for i in runnable if i.id == choice))


async def get_workflow(
    client: AsyncEntroveClient, tools: list[sdk.ToolDefinition], intent: sdk.Intent
) -> sdk.WorkflowPrompt:
    version = intent.workflow.version if intent.workflow else None
    return await client.get_workflow(intent.id, tools=tools, version=version)


# ---- Recording: the toolset completes the activity, the bench redacts and posts it ----


async def _post(claim: _Claim, turn: Turn, activity: sdk.Activity) -> None:
    # Refused only when an id field holds PII: then nothing is posted and the claim marks the turn failed. The
    # unredacted activity is never posted.
    activity = redact_activity(activity)
    started = time.perf_counter()
    posted = await claim.handle.finish(activity)
    turn.timings["finish"] = ms = round((time.perf_counter() - started) * 1000)
    if not posted.ok:
        raise FinishRejected(posted.error and posted.error.code)
    turn.activity_id = posted.activity_id
    turn.on_event("posted", activity_id=posted.activity_id, result=posted.result, ms=ms)


def build_profile(toolset: Toolset, agent: str, turn: Turn, claim: _Claim) -> AgentProfile:
    async def commit(deps: Any, plan: ExecutionPlan, result: TurnResult) -> None:
        await toolset.commit(deps, plan, result, turn)

    async def record(deps: Any, result: TurnResult) -> None:
        t = turn.ticket
        fields = {
            "mode": turn.mode,
            "request": sdk.ActivityRequest(source=toolset.ticket_source, id=str(t.number), url=t.url),
            "intent": turn.intent_id,
            "ask": t.latest_customer_comment().body,
            "input_text": turn.summary,
        }
        # Unset rather than None: the API reads an explicit null as "clear it", and redaction refuses one.
        activity = result.activity.model_copy(update={k: v for k, v in fields.items() if v is not None})
        await _post(claim, turn, toolset.complete_activity(deps, result, turn, activity))

    return AgentProfile(
        name=f"{toolset.name}-{agent}",
        registry=toolset.registry,
        prompt=lambda deps: list(toolset.prompt(deps, turn)),
        final_action_checks=toolset.final_action_checks,
        enforce=toolset.enforce,
        commit=commit,
        record=record,
        fallback_action=toolset.fallback_action,
        usage_limits=toolset.usage_limits,
    )


# ---- The turn ----


async def run_ticket(rt: Runtime, number: int, on_event: OnEvent = _no_event) -> TurnOutcome:
    toolset = rt.toolset
    ticket = rt.store.tickets[number]
    comments = [c for c in ticket.comments if c.author == "customer"]
    # A ticket with no customer message has nothing to answer: it fails as one line, before any claim.
    external_id = f"{toolset.claim_prefix}:{number}:{comments[-1].id if comments else 'none'}"
    outcome = TurnOutcome(number=number, external_id=external_id, claim="")
    calls: list[sdk.ToolCall] = []

    def on_call(call: sdk.ToolCall) -> None:
        calls.append(call)
        on_event("call", call=call)

    turn = Turn(
        toolset=toolset,
        agent=rt.agent,
        ticket=ticket,
        data=rt.data,
        today=rt.today,
        external_id=external_id,
        sink=DryRunSink(rt.store, external_id),
        mode=rt.mode,
        on_event=on_event,
    )
    held = _Claim()
    profile = build_profile(toolset, rt.agent, turn, held)
    try:
        ticket.latest_customer_comment()
        # Redacted here too: the claim sends the request, and so does the claim's own `failed` post on exit. A
        # refusal (PII in an id field) fails the turn here, before anything is sent.
        request = sdk.ActivityRequest(source=toolset.ticket_source, id=str(number), url=ticket.url)
        request = redact_activity(sdk.Activity(external_id=external_id, status="pending", request=request)).request
        deps = toolset.make_deps(turn)
        deps.trace = LiveTrace(on_call)
        if skipped := await toolset.precheck(deps, turn):  # before the claim: nothing is posted
            outcome.claim = skipped
            on_event("claim", external_id=external_id, result=skipped, ms=0)
            return outcome
        started = time.perf_counter()
        async with rt.client.claim(external_id, lease_seconds=LEASE_SECONDS, mode=rt.mode, request=request) as claim:
            outcome.claim = claim.result
            outcome.timings = turn.timings
            turn.timings["claim"] = round((time.perf_counter() - started) * 1000)
            on_event("claim", external_id=external_id, result=claim.result, ms=turn.timings["claim"])
            if not claim.ok:
                return outcome
            held.handle = claim
            try:
                result = await _turn(rt, turn, held, deps, profile, outcome, on_event)
            except TurnFailed as e:
                result = e.result
                outcome.error = str((result.activity.metadata or {}).get("error_type") or "TurnFailed")
    # Anything raised outside the engine's own handling (make_deps, precheck, intake, get_workflow, record; a
    # FallbackExceptionGroup is not an AgentRunError): once claimed, the claim has posted the activity as failed;
    # before the claim nothing was posted. Either way report it and keep going.
    except Exception as e:  # noqa: BLE001
        outcome.error, outcome.status = type(e).__name__, "failed"
        outcome.tools = calls
        on_event("failed", outcome=outcome, error=e)
        return outcome
    outcome.tools, outcome.activity_id = calls, turn.activity_id
    if result is None:  # intake's Done: posted as it was
        outcome.status = "posted"
        on_event("final", outcome=outcome)
        return outcome
    terminal = result.terminal
    outcome.final_action = toolset.final_action(terminal)
    outcome.terminal, outcome.status = terminal, str(result.activity.status)
    outcome.step = result.activity.step.key if result.activity.step else None
    outcome.steps = list(dict.fromkeys(c.step for c in calls if c.step))
    outcome.duration_ms = result.activity.duration_ms
    on_event("final", outcome=outcome)
    return outcome


async def _turn(
    rt: Runtime, turn: Turn, claim: _Claim, deps: Any, profile: AgentProfile, outcome: TurnOutcome, on_event: OnEvent
) -> TurnResult | None:
    toolset = rt.toolset
    decided = await toolset.intake(
        IntakeContext(turn=turn, deps=deps, client=rt.client, model=traced_model(rt.intake_model))
    )
    if isinstance(decided, Done):
        await _post(claim, turn, decided.activity)
        return None
    if isinstance(decided, Stop):
        return await stop_turn(decided.code, deps, external_id=turn.external_id, profile=profile)
    intent = decided.intent
    turn.intent_id = outcome.intent = intent.id
    try:
        workflow = await traced_step(deps, get_workflow, rt.client, toolset.manifest(rt.agent), intent)
    except (ConflictError, NotFoundError) as e:
        on_event("workflow", error=getattr(e, "code", None) or type(e).__name__)
        return await stop_turn(
            f"no_published_workflow:{getattr(e, 'code', '')}", deps, external_id=turn.external_id, profile=profile
        )
    workflow = toolset.adapt_workflow(deps, workflow)
    turn.workflow_key = workflow.workflow.key
    outcome.workflow, outcome.version = workflow.workflow.key, workflow.workflow.version
    on_event("workflow", key=workflow.workflow.key, version=workflow.workflow.version, tools=workflow.tools)
    return await run_turn(workflow, deps, external_id=turn.external_id, profile=profile, model=rt.model)
