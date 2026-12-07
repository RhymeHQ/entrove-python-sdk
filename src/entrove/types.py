"""Request and response models for the Entrove Agent API v1."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, Any, Literal, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    ValidationError,
    ValidatorFunctionWrapHandler,
    field_validator,
    model_serializer,
    model_validator,
)
from pydantic.alias_generators import to_camel
from pydantic_core import to_json

if TYPE_CHECKING:
    from ._base_client import ActivityInput

MAX_BATCH = 100
MAX_TOOLS = 128
MAX_INTENT_RESULTS = 100
MAX_SUMMARY_LENGTH = 2000
MAX_TOOL_DESCRIPTION_LENGTH = 2000
MAX_TOOL_PARAMETERS_BYTES = 16 * 1024
MAX_LEASE_SECONDS = 86_400
MAX_TOOL_CALLS = 500
MAX_MODEL_CALLS = 500
MAX_STEP_SUMMARIES = 100
MAX_STEP_SUMMARY_LENGTH = 300
# The server stores integers as Postgres `integer`.
INT32_MAX = 2**31 - 1

MetadataScalar = str | int | float | bool | None
MetadataValue = MetadataScalar | list[MetadataScalar]
ToolName = Annotated[str, Field(pattern=r"^[A-Za-z0-9_][A-Za-z0-9._:/-]{0,99}$")]
ActionName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
ClaimToken = Annotated[str, Field(pattern=r"^[A-Za-z0-9._:-]{1,100}$")]
# Why a turn stopped at its step, e.g. `awaiting_reply`; agent-forge decides which reasons can resume.
StopReason = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")]


def check_external_id(external_id: str) -> str:
    """Reject an id made only of dots (`.`, `..`): as a path segment it would name another route."""
    if external_id and not external_id.strip("."):
        raise ValueError("external_id must not be made only of dots")
    return external_id


def check_postable_status(status: Any) -> Any:
    """Refuse `cancelled`: only Entrove sets it, and the API rejects a post of it."""
    if status == "cancelled":
        raise ValueError(
            "cancelled is set only by Entrove, when its agent is stopped from the platform; it can't be posted"
        )
    return status


ModelName = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/@-]{0,99}$")]
Count = Annotated[int, Field(ge=0, le=INT32_MAX)]
CallId = Annotated[str, Field(min_length=1, max_length=200)]


class _Request(BaseModel):
    """A request body. Fields left unset keep their stored value; fields set to None clear it."""

    model_config = ConfigDict(
        alias_generator=to_camel,
        validate_by_name=True,
        validate_by_alias=True,
        serialize_by_alias=True,
        extra="forbid",
    )

    def to_api(self) -> dict[str, Any]:
        """The JSON body for this model, omitting fields that were never set."""
        return self.model_dump(mode="json", exclude_unset=True)


class _Response(BaseModel):
    # Responses tolerate new fields so a server addition never breaks an installed SDK.
    model_config = ConfigDict(
        alias_generator=to_camel,
        validate_by_name=True,
        validate_by_alias=True,
        serialize_by_alias=True,
        extra="allow",
    )


class ActivityStatus(StrEnum):
    """`cancelled` is set only by Entrove, on the runs in flight when the agent is stopped from the platform: an agent
    never posts it."""

    DONE = "done"
    PENDING = "pending"
    HANDED_OVER = "handed_over"
    FAILED = "failed"
    NO_ACTION = "no_action"
    CANCELLED = "cancelled"


class ActivityMode(StrEnum):
    """`shadow` is a dry run: the agent records what it would have done, and Entrove keeps it out of Live Activity."""

    LIVE = "live"
    SHADOW = "shadow"


def _not_null(*fields: str) -> Any:
    """A validator for fields the API treats as optional but not nullable: leave them unset rather than `None`.

    Defaults aren't validated, so this only fires when `None` is passed explicitly.
    """

    def check(value: Any) -> Any:
        if value is None:
            raise ValueError("cannot be null; leave it unset instead")
        return value

    return field_validator(*fields, mode="before")(check)


ActivityStatusName = Literal["done", "pending", "handed_over", "failed", "no_action"]
ActivityModeName = Literal["live", "shadow"]


class ActivityRequest(_Request):
    """The ticket an activity is about."""

    source: str = Field(max_length=40, pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$")
    id: str = Field(min_length=1, max_length=128)
    url: str | None = Field(default=None, max_length=2048)

    _reject_null = _not_null("url")


class WorkflowRef(_Request):
    """A workflow by `key` (optionally with `version`) or by workflow version `id`."""

    key: str | None = Field(default=None, min_length=1, max_length=200)
    version: int | None = Field(default=None, ge=1, le=INT32_MAX)
    id: str | None = None

    _reject_null = _not_null("key", "version", "id")

    @model_validator(mode="after")
    def _one_of(self) -> Self:
        if (self.key is None) == (self.id is None):
            raise ValueError("set exactly one of key or id")
        if self.version is not None and self.key is None:
            raise ValueError("version needs key")
        return self


class StepRef(_Request):
    """A workflow step by `key` or `id`.

    `completed` says whether the engine finished the step (e.g. its question was sent), and `stop_reason` why the turn
    stopped there. The server keeps the step first posted, and the latest `completed` and `stop_reason`.
    """

    key: str | None = Field(default=None, min_length=1, max_length=200)
    id: str | None = None
    completed: bool | None = None
    stop_reason: StopReason | None = None

    _reject_null = _not_null("key", "id", "completed", "stop_reason")

    @model_validator(mode="after")
    def _one_of(self) -> Self:
        if (self.key is None) == (self.id is None):
            raise ValueError("set exactly one of key or id")
        return self


class Reference(_Request):
    system: str = Field(min_length=1, max_length=40)
    ref: str = Field(min_length=1, max_length=200)
    url: str | None = Field(default=None, max_length=2048)


class ModelUsage(_Request):
    model: ModelName
    input_tokens: int = Field(ge=0, le=INT32_MAX)
    output_tokens: int = Field(ge=0, le=INT32_MAX)
    cached_input_tokens: int | None = Field(default=None, ge=0, le=INT32_MAX)

    _reject_null = _not_null("cached_input_tokens")

    @model_validator(mode="after")
    def _cached_within_input(self) -> Self:
        if self.cached_input_tokens is not None and self.cached_input_tokens > self.input_tokens:
            raise ValueError("cached_input_tokens cannot exceed input_tokens")
        return self


class ToolCall(_Request):
    """One tool call. `offset_ms` is from the activity's `occurred_at` (the turn's start) to the call's start."""

    name: ToolName
    ok: bool | None = None
    duration_ms: Count | None = None
    offset_ms: Count | None = None
    step: CallId | None = None  # the workflow step key the call ran in
    id: CallId | None = None  # unique across the activity's `tools` and `model_calls`
    parent_id: CallId | None = None  # the `id` of the call this one ran inside

    _reject_null = _not_null("ok", "duration_ms", "offset_ms", "step", "id", "parent_id")


class ModelCall(_Request):
    """One model request, timed like a `ToolCall`, with its own token counts. `usage` keeps the per-model totals."""

    model: ModelName
    offset_ms: Count
    duration_ms: Count
    step: CallId | None = None
    id: CallId | None = None
    parent_id: CallId | None = None
    input_tokens: Count | None = None
    output_tokens: Count | None = None
    cached_input_tokens: Count | None = None

    _reject_null = _not_null("step", "id", "parent_id", "input_tokens", "output_tokens", "cached_input_tokens")

    @model_validator(mode="after")
    def _cached_within_input(self) -> Self:
        if self.cached_input_tokens is not None and self.cached_input_tokens > (self.input_tokens or 0):
            raise ValueError("cached_input_tokens cannot exceed input_tokens")
        return self


class StepSummary(_Request):
    """What the agent did at one workflow step, in one or two plain sentences: model-written, so redact it."""

    step: CallId
    text: str = Field(min_length=1, max_length=MAX_STEP_SUMMARY_LENGTH)


class Activity(_Request):
    """One Live Activity row.

    Leave a field unset to keep its stored value. Only the text fields, `duration_ms`, `usage` and `tools` can be
    cleared with `None`; the others can't be null.
    """

    external_id: str = Field(pattern=r"^[A-Za-z0-9._:-]{1,200}$")
    status: ActivityStatus | ActivityStatusName
    mode: ActivityMode | ActivityModeName | None = None
    action: ActionName | None = None
    occurred_at: AwareDatetime | None = None
    request: ActivityRequest | None = None
    workflow: WorkflowRef | None = None
    step: StepRef | None = None
    intent: str | None = Field(default=None, min_length=1, max_length=100)
    requester: str | None = None
    ask: str | None = None
    summary: str | None = None
    outcome: str | None = None
    escalation_reason: str | None = None
    output: str | None = None
    # The requester's message(s) this turn answered, PII-redacted by the agent before sending; the Evaluator shows it.
    input_text: str | None = None
    duration_ms: int | None = Field(default=None, ge=0, le=INT32_MAX)
    references: list[Reference] | None = Field(default=None, max_length=20)
    usage: list[ModelUsage] | None = Field(default=None, max_length=20)
    tools: list[ToolCall] | None = Field(default=None, max_length=MAX_TOOL_CALLS)
    model_calls: list[ModelCall] | None = Field(default=None, max_length=MAX_MODEL_CALLS)
    step_summaries: list[StepSummary] | None = Field(default=None, max_length=MAX_STEP_SUMMARIES)
    metadata: dict[str, MetadataValue] | None = None
    # The lease's claim token, for a turn claimed with `claim_activity`: while a claim's lease is live, the server
    # writes a post only under its token and answers `not_held` otherwise. `Claim.finish()` sends its own.
    claim_token: ClaimToken | None = None
    # The run this turn belongs to: the external id of the run's first turn. Set once, like `resumed_from`, the
    # external id of the turn this one resumes.
    run_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9._:-]{1,200}$")
    resumed_from: str | None = Field(default=None, pattern=r"^[A-Za-z0-9._:-]{1,200}$")

    _postable_status = field_validator("status")(check_postable_status)
    _reject_null = _not_null(
        "mode",
        "action",
        "occurred_at",
        "request",
        "workflow",
        "step",
        "intent",
        "references",
        "metadata",
        "claim_token",
        "model_calls",
        "step_summaries",
        "metadata",
        "run_id",
        "resumed_from",
    )
    _external_id = field_validator("external_id", "run_id", "resumed_from")(check_external_id)

    @model_validator(mode="after")
    def _call_ids(self) -> Self:
        calls = [*(self.tools or []), *(self.model_calls or [])]
        ids = [c.id for c in calls if c.id is not None]
        if len(ids) != len(set(ids)):
            raise ValueError("call ids must be unique across tools and model_calls")
        if any(c.parent_id is not None and c.parent_id not in ids for c in calls):
            raise ValueError("parent_id must be the id of a call in tools or model_calls")
        return self


class ToolDefinition(_Request):
    """A tool the agent offers to `get_workflow`; `parameters` is its JSON Schema object.

    Entrove maps tools onto steps by their name and description, so a description helps. Left unset, `description`
    and `parameters` are not sent, and the server takes them as `""` and `{}`. `final` marks a final action (how the
    agent ends a turn, always offered), which Entrove places on the steps that ask, reply or hand over; it is sent only
    when true, so a tool list without final actions is sent exactly as before.
    """

    name: ToolName
    description: str = Field(default="", max_length=MAX_TOOL_DESCRIPTION_LENGTH)
    parameters: dict[str, Any] = Field(default_factory=dict)
    final: bool = False

    @model_serializer(mode="wrap")
    def _final_only_when_true(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data = handler(self)
        if not self.final:
            data.pop("final", None)
        return data

    @field_validator("parameters")
    @classmethod
    def _parameters_size(cls, value: dict[str, Any]) -> dict[str, Any]:
        if len(to_json(value)) > MAX_TOOL_PARAMETERS_BYTES:
            raise ValueError(f"must be at most {MAX_TOOL_PARAMETERS_BYTES} bytes as JSON")
        return value


class ItemWarning(_Response):
    code: str
    field: str | None = None
    message: str | None = None


class ItemError(_Response):
    code: str
    field: str | None = None
    message: str | None = None
    sqlstate: str | None = None


class ResolvedLinks(_Response):
    workflow_id: str | None = None
    step_id: str | None = None
    intent_id: str | None = None


class ActivityResult(_Response):
    """One posted item's result: `created`, `updated`, `stale` (a `pending` or `failed` after a final status, left
    unchanged), `rejected` (see `error`), or `not_held` (a live claim's lease holds the activity and the item didn't
    carry its `claim_token`, so it was not written).
    """

    index: int
    external_id: str | None = None
    result: str
    activity_id: str | None = None
    resolved: ResolvedLinks | None = None
    warnings: list[ItemWarning] = Field(default_factory=list)
    error: ItemError | None = None
    retryable: bool | None = None

    @property
    def ok(self) -> bool:
        """True unless the item was `rejected` or `not_held` (`stale` counts as ok: nothing needed writing)."""
        return self.result not in ("rejected", "not_held")


class BatchCounts(_Response):
    received: int
    created: int
    updated: int
    stale: int
    rejected: int


class ActivityBatchResult(_Response):
    request_id: str
    counts: BatchCounts
    results: list[ActivityResult]

    @property
    def rejected(self) -> list[ActivityResult]:
        return [r for r in self.results if not r.ok]


class StoredActivity(_Response):
    """An activity as Entrove stores it, from `get_activity`.

    `updated_at` is when a post last wrote to it; a post that came back `stale` doesn't change it. `mode` is None on an
    activity stored before modes existed.
    """

    request_id: str
    id: str
    external_id: str
    status: ActivityStatus
    mode: ActivityMode | None = None
    occurred_at: datetime
    updated_at: datetime


class ClaimRequest(_Request):
    """The body for `POST /activities/{externalId}/claim`; `mode` and `occurred_at` apply only to a new activity.

    `request` is the ticket the claim is for, so the claim can be traced to it.
    """

    lease_seconds: int = Field(ge=1, le=MAX_LEASE_SECONDS)
    mode: ActivityMode | ActivityModeName | None = None
    occurred_at: AwareDatetime | None = None
    claim_token: ClaimToken
    request: ActivityRequest | None = None

    _reject_null = _not_null("mode", "occurred_at", "request")


class ActivityClaim(_Response):
    """What `claim_activity` did. Run the turn only on `claimed`.

    `claimed`: the activity was new, `failed`, `pending` with no live lease (posted as `pending`, released, or its
    holder's lease ran out), or `pending` under the same claim token; it is now `pending` and yours, under a lease of
    this claim's `lease_seconds` from now. `held`: another claim token's lease has not run out (whatever this call's
    `lease_seconds`). `finished`: it is done, handed over or no_action.
    `activity` is the activity after the claim.
    """

    request_id: str
    result: Literal["claimed", "held", "finished"]
    activity: StoredActivity


class ReleaseRequest(_Request):
    """The body for `POST /activities/{externalId}/release`."""

    claim_token: ClaimToken


class ClaimRelease(_Response):
    """What `release_claim` did.

    `released`: the claim token held the lease, which has now ended; the activity stays `pending` and can be claimed at
    once. `not_held`: another claim token holds the lease, there is no live claim, or the activity is `failed`.
    `finished`: it is done, handed over or no_action.
    """

    request_id: str | None = None
    result: Literal["released", "not_held", "finished"]


@dataclass(frozen=True)
class DroppedActivity:
    """An activity `post_all` gave up on: the API refused it on its own (400 or 413), or it isn't JSON-serialisable."""

    activity: ActivityInput
    error: Exception


@dataclass(frozen=True)
class PostAllResult:
    """What `post_all` did: one `ActivityBatchResult` per request, in order, and the activities it dropped.

    Each batch's `index` values count from 0 within that batch. Items the API rejected individually are in each batch's
    `rejected`, as with `post_activities`.
    """

    batch_results: list[ActivityBatchResult] = field(default_factory=list)
    dropped: list[DroppedActivity] = field(default_factory=list)


class MeAgent(_Response):
    id: str
    name: str


class MeKey(_Response):
    prefix: str
    name: str
    scopes: list[str]


class MeLimits(_Response):
    max_items: int
    max_body_bytes: int
    requests_per_minute: int
    items_per_minute: int
    daily_items: int


class MeUsage(_Response):
    day: date
    items: int


class Me(_Response):
    """The calling key's agent, org, scopes, limits and today's usage."""

    agent: MeAgent
    org_id: str
    key: MeKey
    limits: MeLimits
    usage: MeUsage
    server_time: datetime


class IntentWorkflow(_Response):
    """The published workflow serving an intent: what `get_workflow` serves now, unless you pin a `version`."""

    key: str
    version: int


class WorkflowVersion(_Response):
    """The workflow version `get_workflow` served.

    `status` is `"published"`, or `"superseded"` when an earlier version was pinned with `version=`.
    """

    key: str
    version: int
    version_id: str
    status: str
    name: str | None = None


class Intent(_Response):
    """An intent to classify a request into. `workflow` is None when no published workflow serves it: hand over."""

    id: str
    name: str
    description: str = ""
    workflow: IntentWorkflow | None = None
    score: float | None = None


class IntentSearchResult(_Response):
    """The intents to choose from: all of the agent's when `strategy` is `"all"`, else the best matches."""

    request_id: str
    strategy: str
    total_intents: int
    intents: list[Intent]


class IntentRef(_Response):
    id: str
    name: str


class AgentRule(_Response):
    """One of the agent's rules, for every step.

    `type` is `rule`, `exception`, `step`, `style` or `guardrail`; `applies_when` is `"always"` or the audience or
    channel the rule is limited to.
    """

    text: str
    type: str
    applies_when: str | None = None


class StepRule(_Response):
    """A rule for one step. `strength` is `must`, `should` or `may`; `condition` limits when it applies."""

    text: str
    strength: str
    condition: str | None = None


class WorkflowSystem(_Response):
    name: str
    access: str


class WorkflowEdge(_Response):
    """Where to go after a step. `kind` is `conditional` (with a `condition`), `otherwise`, `parallel` or `always`."""

    to: str
    kind: str
    condition: str | None = None


class WorkflowStep(_Response):
    """One step of the graph; `next` is empty on a step that finishes.

    `handover` is set where the agent must stop and escalate: `"human_step"` (a review step, `mode == "review"`, that
    needs a person; `handover_roles` says who) or `"tool_missing"` (no offered tool fits, `missing_action` says what it
    can't do). `executor` is who does the step today and is informational: it never causes a hand-over.
    """

    key: str
    position: int
    description: str | None = None
    executor: str | None = None
    mode: str | None = None
    stage: str | None = None
    systems: list[WorkflowSystem]
    rules: list[StepRule]
    tools: list[str]
    handover: str | None = None
    handover_roles: list[str] = Field(default_factory=list)
    missing_action: str | None = None
    next: list[WorkflowEdge]


class WorkflowSlot(_Response):
    key: str
    type: str
    values: list[str] | None = None
    description: str = ""


class WorkflowGraph(_Response):
    """The same workflow as the prompt, rendered from the same data. `steps` are in graph order from `entry_step`."""

    entry_step: str | None
    rules: list[AgentRule]
    slots: list[WorkflowSlot] = Field(default_factory=list)
    steps: list[WorkflowStep]

    def step(self, key: str) -> WorkflowStep | None:
        """The step with this `key`, if any."""
        return next((s for s in self.steps if s.key == key), None)

    @property
    def handovers(self) -> list[WorkflowStep]:
        """The steps where the agent must stop and escalate (`handover` is set)."""
        return [s for s in self.steps if s.handover is not None]


class WorkflowPrompt(_Response):
    """An intent's published workflow, as a Markdown `prompt` and a `graph`, and the `tools` the agent may use."""

    request_id: str
    intent: IntentRef
    workflow: WorkflowVersion
    prompt: str
    prompt_format: str
    prompt_version: str
    mapping_version: str
    tools: list[str]
    graph: WorkflowGraph
    warnings: list[ItemWarning]

    def workflow_ref(self) -> WorkflowRef:
        """The `WorkflowRef` for this turn's `Activity`, linking it to the exact version that ran."""
        return WorkflowRef(key=self.workflow.key, version=self.workflow.version)


class RequestKey(_Request):
    """A request by its source and id alone, as `latest_activity` sends it (never its URL)."""

    source: str = Field(max_length=40, pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$")
    id: str = Field(min_length=1, max_length=128)


class LatestActivityRequest(_Request):
    """The body for `POST /activities/latest`."""

    request: RequestKey
    mode: ActivityMode | ActivityModeName | None = None
    exclude_external_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9._:-]{1,200}$")

    _reject_null = _not_null("mode", "exclude_external_id")


class LatestIntent(_Response):
    id: str


class LatestStep(_Response):
    """Where the earlier turn ended: its step, whether the engine completed it, and why the turn stopped there."""

    key: str
    completed: bool | None = None
    stop_reason: str | None = None


class StepCallRef(_Response):
    """One of the earlier turn's tool calls in its end step: its name and whether it succeeded."""

    name: str
    ok: bool | None = None
    step: str | None = None


class RunTurn(_Response):
    """One turn of a run, from `LatestActivity.run`: where it ended and its calls at known steps, never text.

    `calls` are the turn's tool calls whose `step` is a step key of the turn's workflow version, in the order posted
    (none for a turn without a workflow).
    """

    external_id: str
    status: ActivityStatus
    action: str | None = None
    occurred_at: datetime
    step: LatestStep | None = None
    resumed_from: str | None = None
    calls: list[StepCallRef] = Field(default_factory=list)


class RunTrace(_Response):
    """The trace of the latest turn's run: its turns, oldest first, that turn last.

    The same request, mode and run (its turns with that `run_id`, and the run's first turn), without `no_action` turns
    or `exclude_external_id`. Capped at the newest 20 turns and each turn's first 50 calls; `truncated` says a cap cut
    something.
    """

    turns: list[RunTurn] = Field(default_factory=list)
    truncated: bool = False


class LatestActivity(_Response):
    """The agent's newest activity on a request, from `latest_activity`: what a new turn needs to resume its run.

    `resumable` is agent-forge's verdict on `step.stop_reason`; the SDK trusts it. `step_calls` are the turn's tool
    calls in its end step, for "already done in this step". `run` is its run's trace, for the next turn's context;
    None when the turn has no `run_id`, or from a server that doesn't send it.
    """

    request_id: str | None = None
    external_id: str
    status: ActivityStatus
    mode: ActivityMode | None = None
    occurred_at: datetime
    action: str | None = None
    intent: LatestIntent | None = None
    workflow: IntentWorkflow | None = None
    step: LatestStep | None = None
    run_id: str | None = None
    resumed_from: str | None = None
    resumable: bool = False
    step_calls: list[StepCallRef] = Field(default_factory=list)
    run: RunTrace | None = None

    @field_validator("run", mode="wrap")
    @classmethod
    def _lenient_run(cls, value: Any, handler: ValidatorFunctionWrapHandler) -> RunTrace | None:
        """A run that doesn't parse (say, a turn with a status this SDK doesn't know) is dropped, not the read."""
        try:
            return handler(value)
        except ValidationError:
            return None

    @property
    def pinned_workflow(self) -> tuple[str, int] | None:
        """The intent id and version to pass to `get_workflow(intent_id, version=)` to resume this turn's run."""
        if self.intent is None or self.workflow is None:
            return None
        return self.intent.id, self.workflow.version
