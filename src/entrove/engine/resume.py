"""Resuming a run: what a turn does with the request's latest earlier activity, and what the model is told about it.

The earlier turn's end step, whether it was completed and agent-forge's `resumable` decide, not its status (except that
a `pending` turn is in flight and a `cancelled` one is never resumed). The text added to the model's instructions is the
SDK's own and holds only ids and codes from the earlier activity and its run's trace (step keys, tool and action names,
statuses, stop reasons, call outcomes), never stored text.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass
from typing import Literal

from ..types import (
    ActivityMode,
    ActivityModeName,
    ActivityStatus,
    LatestActivity,
    RunTrace,
    RunTurn,
    StepCallRef,
    StepRef,
    WorkflowPrompt,
    WorkflowStep,
)
from .plan import reachable

MAX_DONE_CALLS = 50  # the most earlier calls the model is told about by name
MAX_TRACE_TURNS = 10  # the most turns of the run's trace the model is told about, the newest
MAX_TRACE_CALLS = 20  # the most (step, tool) outcomes it is told about per turn


@dataclass(frozen=True)
class Resume:
    """Where a turn starts, given the request's latest earlier activity: `decide_resume` makes one for `run_turn`.

    `after`: start at the step after the earlier turn's completed end step. `reenter`: carry on in its end step, which
    it didn't complete, without redoing its calls. `fresh`: start from the top, with `earlier`, when set, as context.
    `reason` is a snake_case code saying why.
    """

    start: Literal["after", "reenter", "fresh"]
    reason: str
    earlier: LatestActivity | None = None

    @property
    def resumes(self) -> bool:
        """Whether the turn continues the earlier turn's run."""
        return self.start != "fresh" and self.earlier is not None

    @property
    def step(self) -> str | None:
        """The earlier turn's end step, which the turn starts after or re-enters."""
        return self.earlier.step.key if self.resumes and self.earlier and self.earlier.step else None

    @property
    def run_id(self) -> str | None:
        """The run the turn continues: the earlier turn's run id, or its external id if it has none."""
        return (self.earlier.run_id or self.earlier.external_id) if self.resumes and self.earlier else None

    @property
    def resumed_from(self) -> str | None:
        """The external id of the turn this one continues."""
        return self.earlier.external_id if self.resumes and self.earlier else None


def decide_resume(
    latest: LatestActivity | None,
    workflow: WorkflowPrompt | None,
    *,
    mode: ActivityMode | ActivityModeName | None = None,
) -> Resume:
    """Decide how a turn continues from `latest` (from `latest_activity`), given `workflow` fetched at its pinned version.

    Fetch the workflow with `get_workflow(*latest.pinned_workflow)` once intake has checked the new input is still
    about the same thing; pass None otherwise. A fresh decision means the turn runs the newest published version, so
    fetch it again without `version`. Pass the new turn's `mode`: a turn never continues a run of the other mode.
    """
    if latest is None:
        return Resume("fresh", "no_earlier_turn")
    if mode is not None and latest.mode is not None and latest.mode != mode:
        return Resume("fresh", "other_mode")  # a shadow turn's run is never a live one's, nor its context
    if latest.status == ActivityStatus.PENDING:
        return Resume("fresh", "in_flight")  # another turn is still running: nothing settled to continue
    if latest.status == ActivityStatus.CANCELLED:
        return Resume("fresh", "cancelled", latest)  # stopped from the platform: never resumed, whatever `resumable`
    step, pinned = latest.step, latest.workflow
    if step is None:
        return Resume("fresh", "no_step", latest)
    if workflow is None or pinned is None:
        return Resume("fresh", "no_workflow", latest)
    other_intent = latest.intent is not None and latest.intent.id != workflow.intent.id
    if other_intent or pinned.key != workflow.workflow.key:
        return Resume("fresh", "other_workflow", latest)
    if pinned.version != workflow.workflow.version:
        return Resume("fresh", "version_mismatch", latest)
    node = workflow.graph.step(step.key)
    if node is None:
        return Resume("fresh", "unknown_step", latest)
    if not latest.resumable:
        return Resume("fresh", "not_resumable", latest)
    if step.completed is True:
        if _next_steps(workflow, node):
            return Resume("after", "completed", latest)
        return Resume("fresh", "flow_finished", latest)
    if step.completed is False:
        return Resume("reenter", "incomplete", latest)
    return Resume("fresh", "not_resumable", latest)  # recorded before the engine set `completed`


def _next_steps(workflow: WorkflowPrompt, node: WorkflowStep) -> list[str]:
    """The steps `node`'s outgoing paths lead to that the workflow has, in graph order."""
    targets = {e.to for e in node.next}
    return [s.key for s in workflow.graph.steps if s.key in targets]


@dataclass(frozen=True)
class StartPoint:
    """Where a turn of the loop starts: see `ExecutionPlan.start`, `at`, `carried` and `context`."""

    start: tuple[str, ...] = ()
    at: str | None = None
    carried: StepRef | None = None
    context: str = ""


def start_point(resume: Resume | None, workflow: WorkflowPrompt, tools: Collection[str] = ()) -> StartPoint:
    """Where a turn of `workflow` starts under `resume`, and what the model is told; raises `ValueError` for a resume
    whose workflow isn't the one its run is pinned to, or that starts after a step with nowhere to go.

    Of the earlier turn's calls, only those to `tools` (the model's) are named, once each."""
    earlier = resume.earlier if resume else None
    if resume is None or earlier is None:
        return StartPoint()
    if not resume.resumes:
        intro = "The earlier run on this request, for context only"
        return StartPoint(context=_joined(_trace(earlier.run, tools, intro), _fresh_context(earlier)))
    pinned, node = earlier.workflow, workflow.graph.step(resume.step or "")
    if pinned is None or (pinned.key, pinned.version) != (workflow.workflow.key, workflow.workflow.version):
        raise ValueError("a resumed turn runs the workflow version its run is pinned to")
    if node is None:
        raise ValueError("the resumed step is not in the workflow")
    done = f"This turn continues a run. Its last turn {'completed' if resume.start == 'after' else 'stopped partway through'}"
    done += f" step {_code(node.key)}{_stop(earlier)}."
    trace = _trace(earlier.run, tools, "This run's turns so far")
    if resume.start == "reenter":
        text = f"{done} Carry on in that step with the new input."
        # A call that succeeded once in this stay at the step is done, even if a later attempt failed; one that only
        # failed may be retried. A stay the run left or completed doesn't count.
        ran = [c for c in _calls_in(earlier, workflow, node.key) if c.name in tools]
        done_calls = list(dict.fromkeys(c.name for c in ran if c.ok is not False))
        failed = [n for n in dict.fromkeys(c.name for c in ran if c.ok is False) if n not in done_calls]
        if done_calls:
            text += f" These calls already succeeded in it; don't make them again: {_names(done_calls)}."
        if failed:
            text += f" These failed in it and may be retried if the step still needs them: {_names(failed)}."
        return StartPoint((node.key,), node.key, context=_joined(trace, text))
    targets = _next_steps(workflow, node)
    if not targets:
        raise ValueError("a resumed turn can't start after a step with no outgoing path")
    if len(targets) == 1 and len(node.next) == 1 and node.next[0].condition is None:
        text = f"{done} Carry on at step {_code(targets[0])} with the new input; don't redo the steps before it."
        return StartPoint((targets[0],), targets[0], context=_joined(trace, text + _done_note(trace)))
    choices = ", ".join(_code(t) for t in targets)
    text = f"{done} Carry on at the step its paths lead to, choosing as the workflow says: {choices}. Don't redo it."
    text = _joined(trace, text + _done_note(trace))
    # Until the turn settles on a path, it is still after the earlier, completed step: if it settles none, that step
    # is recorded again as it was, so the next turn chooses again.
    reason = earlier.step.stop_reason if earlier.step else None
    carried = StepRef(key=node.key, completed=True, **({"stop_reason": reason} if reason else {}))
    return StartPoint(tuple(targets), None, carried, text)


def _calls_in(earlier: LatestActivity, workflow: WorkflowPrompt, key: str) -> list[StepCallRef]:
    """The calls made in step `key` in the run's current stay there.

    Walking back from the latest turn: each turn's calls in the step after its last call at a step reachable from it
    (where the run went on to; a call to an earlier step's tool doesn't move a resumed turn), stopping at a turn that
    has such a call, or before one that ended elsewhere or completed the step. Without a full run (none, one cut by a
    cap, or one not ending at the latest turn): the latest turn's `step_calls`."""
    run = earlier.run
    if run is None or run.truncated or not run.turns or run.turns[-1].external_id != earlier.external_id:
        return list(earlier.step_calls)
    onward = reachable(workflow.graph, [key]) - {key}
    calls: list[StepCallRef] = []
    for n, turn in enumerate(reversed(run.turns)):
        if turn.step is None or turn.step.key != key or (n and turn.step.completed):
            break
        left = max((i for i, c in enumerate(turn.calls) if c.step in onward), default=-1)
        calls = [c for c in turn.calls[left + 1 :] if c.step == key] + calls
        if left >= 0:
            break
    return calls


def _trace(run: RunTrace | None, tools: Collection[str], intro: str) -> str:
    """The run's turns, oldest first, each with its end and its calls to `tools` by step; ids and codes only.

    Only the model's own tools are named: the engine's spans (`validate`, `commit`) and other stepped calls are left
    out. Empty without a run."""
    if run is None or not run.turns:
        return ""
    shown = run.turns[-MAX_TRACE_TURNS:]
    lines = [f"{intro}, oldest first, the last one the latest, with their calls to your tools by step:"]
    if run.truncated or len(shown) < len(run.turns):
        lines.append("- (older turns or calls are left out)")
    lines += [f"- {_turn(t, tools)}" for t in shown]
    return "\n".join(lines)


def _turn(turn: RunTurn, tools: Collection[str]) -> str:
    text = f"A turn with status {_code(turn.status)}"
    if turn.action:
        text += f", action {_code(turn.action)}"
    if turn.step is not None:
        completed = turn.step.completed
        state = "" if completed is None else ", completed" if completed else ", not completed"
        reason = f" (stop reason {_code(turn.step.stop_reason)})" if turn.step.stop_reason else ""
        text += f", ended at step {_code(turn.step.key)}{state}{reason}"
    # Per step and tool: succeeded if any call did, as `reenter` counts a call done.
    outcomes: dict[tuple[str, str], bool] = {}
    for c in turn.calls:
        if c.step and c.name in tools:
            outcomes[c.step, c.name] = outcomes.get((c.step, c.name), False) or c.ok is not False
    if not outcomes:
        return f"{text}. No calls to your tools."
    by_step: dict[str, list[str]] = {}
    for (step, name), ok in list(outcomes.items())[:MAX_TRACE_CALLS]:
        by_step.setdefault(step, []).append(f"{_code(name)} {'succeeded' if ok else 'failed'}")
    calls = "; ".join(f"in {_code(step)}: {', '.join(names)}" for step, names in by_step.items())
    more = f" and {len(outcomes) - MAX_TRACE_CALLS} more" if len(outcomes) > MAX_TRACE_CALLS else ""
    return f"{text}. Calls: {calls}{more}."


def _done_note(trace: str) -> str:
    return (
        " Calls that succeeded earlier in the run are done: make one again only if this step needs it anew."
        if trace
        else ""
    )


def _joined(*parts: str) -> str:
    return "\n".join(p for p in parts if p)


def _fresh_context(earlier: LatestActivity) -> str:
    """One sentence on the earlier turn for a run that starts from the top: ids and codes only."""
    parts = [f"An earlier turn on this request ended with status {_code(earlier.status)}"]
    if earlier.step is not None:
        where = f" of workflow {_code(earlier.workflow.key)}" if earlier.workflow else ""
        completed = earlier.step.completed
        state = "" if completed is None else ", completed" if completed else ", not completed"
        parts.append(f" at step {_code(earlier.step.key)}{where}{state}{_stop(earlier)}")
    if earlier.action:
        parts.append(f", action {_code(earlier.action)}")
    return "".join(parts) + ". This turn starts the workflow from the beginning."


def _stop(earlier: LatestActivity) -> str:
    reason = earlier.step.stop_reason if earlier.step else None
    return f" (stop reason {_code(reason)})" if reason else ""


def _names(names: list[str]) -> str:
    more = f" and {len(names) - MAX_DONE_CALLS} more" if len(names) > MAX_DONE_CALLS else ""
    return ", ".join(_code(n) for n in names[:MAX_DONE_CALLS]) + more


def _code(value: str) -> str:
    """An id or code from the earlier activity, quoted as code, keeping only the characters ids and keys use."""
    return "`" + re.sub(r"[^A-Za-z0-9._:/-]", "", value)[:200] + "`"
