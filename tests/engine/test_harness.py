import asyncio
import contextlib
import dataclasses
import re
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic_ai import ModelRequest, ModelResponse, ToolCallPart
from pydantic_ai.exceptions import ContentFilterError
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.models.function import FunctionModel

from entrove import ClaimCancelled, ModelUsage, StepRef, ToolCall
from entrove.engine import TurnFailed, harness, run_turn, stop_turn, traced_model, traced_step, turn_model_calls
from entrove.engine.registry import call_step
from entrove.testing import AsyncFakeEntrove, FakeEntrove

OK = ("reply", {"body": "Here is how to fix it."})
REFUND = ("reply", {"body": "We will refund you."})


def _turn(flow, deps, model, profile):
    return asyncio.run(run_turn(flow, deps, external_id="t:1", profile=profile, model=model))


def test_a_turn_runs_the_fetched_workflow_to_a_final_action_that_passes_its_checks(flow, deps, profile, scripted):
    entrove = AsyncFakeEntrove(workflows={"intent-1": flow})
    workflow = asyncio.run(entrove.get_workflow("intent-1", tools=profile.registry.manifest()))
    # A tool asked for beside the passing final action doesn't run.
    model, offered = scripted(("lookup", {"ref": "a"}), [OK, ("send", {"to": "ok"})])
    deps.now = datetime.now(UTC) - timedelta(seconds=2)  # the ticket's pickup: the turn's start

    async def classify():  # an intake step, before the loop, with its own model call
        await traced_model(scripted(OK)[0]).request(
            [ModelRequest.user_text_prompt("q")], None, ModelRequestParameters()
        )

    asyncio.run(traced_step(deps, classify))
    # Before run_turn, as when intake fails: the intake's model call, nested under it, and the turn not ended.
    (intake_call,) = turn_model_calls(deps)
    assert intake_call.parent_id == deps.trace[0].id

    async def commit(deps, *args):  # the writes, traced as `commit`; its own traced steps nest under it
        deps.calls.append("commit")
        await traced_step(deps, write_reply)

    def write_reply():
        pass

    summary_prompts = []

    def summarise(messages, info):  # notes on both visited steps, an unvisited one, and one too long
        summary_prompts.append(messages[0].parts[-1].content)
        time.sleep(0.05)
        notes = [{"step": "find", "text": "Looked up the order."}, {"step": "review", "text": "Not visited."}]
        notes.append({"step": "act", "text": "Replied with the fix. " * 20})
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"steps": notes})])

    summary_model = FunctionModel(summarise, model_name="summary")
    profile = dataclasses.replace(profile, commit=commit, summary_model=summary_model)
    result = _turn(workflow, deps, model, profile)

    # The manifest holds the tools agent-forge maps, not the final actions; both lists are sorted by name.
    assert [t["name"] for t in entrove.workflow_requests[0]["tools"]] == ["lookup", "send"]
    assert offered[0] == ["lookup", "send", "hand_off", "reply"]
    assert result.terminal == profile.registry.final_actions["reply"](body="Here is how to fix it.")
    activity = result.activity
    assert (activity.external_id, activity.status, activity.action) == ("t:1", "done", "reply")
    assert (activity.workflow, activity.step) == (flow.workflow_ref(), StepRef(key="act"))
    tools = activity.tools or []
    parent = {c.id: c.name for c in tools}
    assert [(type(c), c.name, c.ok, c.step, parent.get(c.parent_id)) for c in tools] == [
        (ToolCall, "classify", True, None, None),
        (ToolCall, "lookup", True, "find", None),
        (ToolCall, "validate", True, "act", None),  # the validation pass, its checks nested under it
        (ToolCall, "no_refund", True, "act", "validate"),
        (ToolCall, "commit", True, None, None),  # last, with no step
        (ToolCall, "write_reply", True, None, "commit"),
        (ToolCall, "summarize_steps", True, None, None),  # wrap-up, after the writes
    ]
    # Step summaries for the visited steps only, in visit order, cut to 300 characters, from what each step did.
    assert [(s.step, len(s.text) <= 300) for s in activity.step_summaries or []] == [("find", True), ("act", True)]
    # duration_ms is the turn up to the summary; the summary is timed on its own, past it.
    assert (activity.duration_ms or 0) <= (tools[-1].offset_ms or 0) and (tools[-1].duration_ms or 0) >= 50
    (seen,) = summary_prompts
    assert seen.index("Step 1: find") < seen.index("lookup returned found") < seen.index("Step 2: act")
    # One clock from deps.now: the intake step, then each model request (with its tokens and the step reached, the
    # entry step before any tool) interleaved with the loop's calls, in start order.
    assert activity.occurred_at == deps.now and (activity.duration_ms or 0) >= 2000
    models = activity.model_calls or []
    assert [(m.step, m.parent_id, m.input_tokens is not None) for m in models] == [
        (None, tools[0].id, True),  # the intake's own call, through traced_model, nested under it
        ("find", None, True),
        ("find", None, True),
        (None, tools[-1].id, True),  # the summary's request, nested under summarize_steps
    ]
    starts = [tools[0].offset_ms, models[1].offset_ms, tools[1].offset_ms, models[2].offset_ms, tools[2].offset_ms]
    starts += [c.offset_ms for c in tools[3:]]
    assert starts == sorted(starts) and (starts[0] or 0) >= 2000
    assert activity.metadata is None and activity.duration_ms is not None
    assert deps.calls == ["enforce", "commit", "record"]
    # Usage by model, the summary's included.
    assert [(type(u), u.model) for u in activity.usage or []] == [
        (ModelUsage, model.model_name),
        (ModelUsage, "summary"),
    ]


@pytest.mark.parametrize(
    ("calls", "terminal", "requests", "vetoes", "passes"),
    [
        ((REFUND, OK), ("reply", {"body": "Here is how to fix it."}), 2, 1, 2),
        # The first proposal and two retries, then the profile's fallback with the last failure's codes.
        ((REFUND,), ("hand_off", {"reason": "refund:promised"}), 3, 3, 3),
        # A tool's Refusal ends the turn with its code once the tool's two retries run out.
        ((("send", {"to": "no"}),), ("hand_off", {"reason": "not_allowed"}), 3, 0, 0),
        ((("lookup", {"ref": "a"}),), ("hand_off", {"reason": "step_cap"}), 5, 0, 0),
        # Two failing final actions in one response are one try, and its vetoes count once (one pass each, but the
        # last response stops at its first).
        (([REFUND, REFUND],), ("hand_off", {"reason": "refund:promised"}), 3, 3, 5),
        # Plain text, or arguments no final action accepts, until the retries run out.
        (("I can help with that.",), ("hand_off", {"reason": "output_retries"}), 3, 0, 0),
        ((("reply", {"nope": 1}),), ("hand_off", {"reason": "output_retries"}), 3, 0, 0),
        # A stop after a veto is reported as its real cause, not as the veto.
        ((REFUND, "I can help."), ("hand_off", {"reason": "output_retries"}), 3, 1, 1),
        ((REFUND, ContentFilterError("filtered")), ("hand_off", {"reason": "content_filter"}), 2, 1, 1),
    ],
    ids=[
        "check_retry_passes",
        "check_retries_exhausted",
        "refusal",
        "step_cap",
        "two_vetoes_in_one_response",
        "plain_text",
        "bad_arguments",
        "text_after_a_veto",
        "content_filter_after_a_veto",
    ],
)
def test_the_final_action_check_retries_and_the_fallbacks(
    flow, deps, profile, scripted, calls, terminal, requests, vetoes, passes
):
    model, offered = scripted(*calls)

    result = _turn(flow, deps, model, profile)

    name, args = terminal
    assert result.terminal == profile.registry.final_actions[name](**args)
    assert (result.activity.action, result.activity.status) == (name, profile.registry.statuses[name])
    assert len(offered) == requests
    # Vetoes are the failed checks' codes, without their detail.
    assert (result.activity.metadata or {}).get("vetoes", []) == ["refund"] * vetoes
    assert deps.calls == ["enforce", "commit", "record"]
    assert len(result.activity.model_calls or []) == requests  # none for a request the step cap refused
    # One `validate` per validation pass, each check nested under its own pass.
    tools = result.activity.tools or []
    validates = {c.id for c in tools if c.name == "validate"}
    assert len(validates) == passes
    assert all(c.parent_id in validates for c in tools if c.name == "no_refund")


@pytest.mark.parametrize("failure", ["raises", "times_out", "no_summary_model", "failed_turn_times_out"])
def test_a_step_summary_never_fails_the_turn(flow, deps, profile, scripted, failure):
    async def summarise(messages, info) -> ModelResponse:
        if failure == "raises":
            raise RuntimeError("model down")
        await asyncio.sleep(30)
        return ModelResponse(parts=[])

    async def commit(*args):
        raise KeyError("text from the unit of work")

    summary_model = None if failure == "no_summary_model" else FunctionModel(summarise)
    profile = dataclasses.replace(profile, summary_model=summary_model, summary_timeout=0.05)
    model = scripted(("lookup", {"ref": "a"}), OK)[0]
    if failure == "failed_turn_times_out":  # a failed turn is still summarised, with its own shorter timeout
        profile = dataclasses.replace(profile, commit=commit, summary_timeout=10, summary_failure_timeout=0.05)
        with pytest.raises(TurnFailed) as failed:
            _turn(flow, deps, model, profile)
        activity = failed.value.result.activity
    else:
        activity = _turn(flow, deps, model, profile).activity

    status, error = ("failed", "KeyError") if failure == "failed_turn_times_out" else ("done", None)
    assert (activity.status, (activity.metadata or {}).get("error_type"), activity.step_summaries) == (
        status,
        error,
        None,
    )
    assert (activity.duration_ms or 0) < 5000  # cut off by the timeout
    summarized = [c.ok for c in activity.tools or [] if c.name == "summarize_steps"]
    assert summarized == ([] if failure == "no_summary_model" else [False])


def test_the_final_actions_are_always_offered_even_when_no_tool_is_mapped(flow, deps, profile, scripted):
    unmapped = flow.model_copy(update={"tools": ["issue_voucher"]})
    model, offered = scripted(OK)

    result = _turn(unmapped, deps, model, profile)

    # The final actions are the turn's gate, so the loop runs and can end on its own.
    assert offered == [["hand_off", "reply"]]
    assert result.terminal == profile.registry.final_actions["reply"](body="Here is how to fix it.")
    assert (result.activity.metadata or {}).get("workflow_notes") == ["unknown_tool:issue_voucher"]
    assert deps.calls == ["enforce", "commit", "record"]
    # A final action no step lists is checked at the step the turn is at, not in Wrap-up.
    unlisted = flow.model_copy(update={"tools": ["lookup", "send"]})
    model, _ = scripted(("lookup", {"ref": "a"}), OK)
    _turn(unlisted, traced := type(deps)(), model, profile)
    assert [(c.name, call_step(c)) for c in traced.trace] == [
        ("lookup", "find"),
        ("validate", "find"),  # the pass takes the same step as its checks
        ("no_refund", "find"),
        ("commit", None),
    ]
    # With no workflow at all, as stop_turn: the activity is the fallback's, with no workflow or step.
    fresh = type(deps)()
    stopped = asyncio.run(stop_turn("no_intent", fresh, external_id="t:1", profile=profile)).activity
    assert stopped.to_api() == {
        "externalId": "t:1",
        "status": "handed_over",
        "action": "hand_off",
        "tools": stopped.to_api()["tools"],
        "occurredAt": stopped.to_api()["occurredAt"],
        "durationMs": stopped.duration_ms,
    }
    assert [t.name for t in stopped.tools or []][-2:] == ["validate", "commit"]  # the fallback validated once


@pytest.mark.parametrize(
    ("hook", "record_fails"),
    [("final_action_checks", False), ("commit", False), ("commit", True), ("traced_model", False)],
)
def test_a_failure_is_recorded_without_its_message_and_raised(flow, deps, profile, scripted, hook, record_fails):
    async def boom(*args):
        raise KeyError("text from the unit of work")
        yield  # an async generator, as final_action_checks is

    async def commit(*args):
        raise KeyError("text from the unit of work")

    def respond(messages, info):
        raise KeyError("text from the unit of work")

    async def ask():
        await traced_model(FunctionModel(respond)).request([], None, ModelRequestParameters())

    async def commit_asking(deps, *args):  # traced_model's own frames are left out, as a library's are
        await traced_step(deps, ask)

    recorded = []

    async def record(deps, result):
        recorded.append(result)
        if record_fails:
            raise RuntimeError("store down")

    hooks = {"final_action_checks": {"final_action_checks": boom}, "commit": {"commit": commit}}.get(
        hook, {"commit": commit_asking}
    )
    profile = dataclasses.replace(profile, record=record, **hooks)

    with pytest.raises(TurnFailed) as failed:
        _turn(flow, deps, scripted(OK)[0], profile)

    result = failed.value.result
    activity, metadata = result.activity, result.activity.metadata or {}
    assert recorded == [result] and str(failed.value) == "KeyError"
    assert (activity.status, activity.step, metadata["error_type"]) == ("failed", StepRef(key="act"), "KeyError")
    frames = metadata["error_frames"]
    assert isinstance(frames, list)  # as file:line:function, innermost last
    assert re.fullmatch(r"test_harness\.py:\d+:(boom|commit|respond)", str(frames[-1]))
    assert not [f for f in frames if "_traced_model" in str(f)]
    # A commit that raises is traced as a failed `commit`.
    commits = [] if hook == "final_action_checks" else [False]
    assert [c.ok for c in activity.tools or [] if c.name == "commit"] == commits
    assert "text from the unit" not in repr(activity)
    assert activity.usage  # the tokens the failed turn spent


# A run stopped from the platform: the heartbeat's cancel stops the turn where it is, or, during commit, once the
# writes return; the sync heartbeat can only flag it, so no writes start after it. Either way the turn is recorded
# with metadata.cancelled (that post acknowledges the stop) and the claim's exit raises ClaimCancelled. So, too, when
# the agent's own renew() before a write finds the stop first. A stop that lands inside record lets it finish, once,
# as it was built. A beat refused because the stop left the run pending (its lease ran out) stops it the same way, and
# the record is written: the run ends done, not re-run after resume.
@pytest.mark.parametrize(
    ("hook", "status", "calls"),
    [
        ("enforce", "failed", []),
        ("commit", "done", ["enforce", "written"]),
        ("commit-refused", "done", ["enforce", "written"]),
        ("sync", "failed", ["written"]),
        ("renew", "failed", ["enforce"]),
        ("record", "done", ["enforce", "commit", "written"]),
    ],
)
def test_a_run_stopped_from_the_platform_is_recorded_as_cancelled(flow, deps, profile, scripted, hook, status, calls):
    entrove: Any = FakeEntrove() if hook == "sync" else AsyncFakeEntrove()
    handle: Any = None

    async def stop_here(deps, *args):
        if hook == "commit-refused":
            entrove.clock = lambda: datetime.now(UTC) + timedelta(seconds=61)  # the lease ran out before the stop
            entrove.stop_agent()
        else:
            entrove.cancel("t:1")
        if hook == "renew":
            await handle.renew()  # before the write, ahead of the next beat
        deadline = time.monotonic() + 5  # a regression fails the test instead of hanging it
        while handle._stop is None and time.monotonic() < deadline:  # the heartbeat finds the stop meanwhile
            await asyncio.sleep(0.001)
        deps.calls.append("written")

    async def record(deps, result):
        if hook == "record":
            await stop_here(deps)
        posted = handle.finish(result.activity)
        if hook != "sync":
            await posted

    where = {"enforce": "enforce", "sync": "enforce", "record": None}.get(hook, "commit")
    hooks = {where: stop_here} if where else {}
    profile = dataclasses.replace(profile, record=record, **hooks)
    model = scripted(OK)[0]

    async def turn():
        nonlocal handle
        async with entrove.claim("t:1", lease_seconds=60, heartbeat=10 if hook == "renew" else 0.001) as handle:
            await run_turn(flow, deps, external_id="t:1", profile=profile, model=model)

    with pytest.raises(ClaimCancelled):
        if hook == "sync":
            with entrove.claim("t:1", lease_seconds=60, heartbeat=0.001) as handle:
                _turn(flow, deps, model, profile)
        else:
            asyncio.run(turn())

    (posted,) = entrove.posted  # the record acknowledges the stop; the claim's exit posts nothing more
    # A record built before the stop landed has no mark: the stored status says it.
    marked = None if hook == "record" else {"cancelled": True}
    assert (posted["status"], posted.get("metadata"), posted["step"]) == (status, marked, {"key": "act"})
    stored = "done" if hook == "commit-refused" else "cancelled"
    assert deps.calls == calls and entrove.activities["t:1"].status == stored


# A record failure is raised as it is; a failure to build the timing is logged, the turn recorded without it.
@pytest.mark.parametrize("fails", ["record", "timing"])
def test_after_commit_a_failure_never_makes_the_turn_failed(flow, deps, profile, scripted, monkeypatch, fails):
    recorded = []

    async def record(deps, result):
        recorded.append((result.activity.status, result.activity.tools is not None))
        if fails == "record":
            raise RuntimeError("store down")

    if fails == "timing":
        monkeypatch.setattr(harness, "ToolCall", None)  # building the activity's tools raises
    with pytest.raises(RuntimeError) if fails == "record" else contextlib.nullcontext():
        _turn(flow, deps, scripted(OK)[0], dataclasses.replace(profile, record=record))

    # The writes were committed: the turn is recorded once, as done, never re-recorded as failed.
    assert recorded == [("done", fails == "record")] and deps.calls == ["enforce", "commit"]


def test_usage_names_a_model_whose_name_the_sdk_would_reject(flow, deps, profile, scripted):
    model, _ = scripted(OK)
    model = FunctionModel(model.function, model_name="function:<lambda>:")

    result = _turn(flow, deps, model, profile)

    assert [u.model for u in result.activity.usage or []] == ["function:_lambda_:"]


def test_error_frames_keep_the_agents_own_frames_over_library_internals():
    from entrove.engine.profile import MAX_FRAMES, error_frames

    # A chain like a tool failing deep inside pydantic_ai: the agent's frames, then many library frames.
    scope: dict[str, object] = {}
    src = "def lib{n}():\n    lib{m}()\n"
    for n in range(40):
        exec(compile(src.format(n=n, m=n + 1), "/venv/site-packages/pydantic_ai/_agent_graph.py", "exec"), scope)
    exec(
        compile("def lib40():\n    raise ValueError('x')\n", "/venv/site-packages/pydantic_ai/models.py", "exec"), scope
    )
    exec(compile("def run_tool():\n    lib0()\n", "/venv/site-packages/my_agent/tools.py", "exec"), scope)
    # The thread `asyncio.to_thread` runs a sync tool in.
    exec(compile("def run():\n    run_tool()\n", "/usr/lib/python3.14/concurrent/futures/thread.py", "exec"), scope)
    with pytest.raises(ValueError) as raised:
        scope["run"]()  # type: ignore[operator]
    frames = error_frames(raised.value)

    assert len(frames) <= MAX_FRAMES
    assert not [f for f in frames if f.startswith("thread.py")]
    assert "my_agent/tools.py:2:run_tool" in frames  # the agent's own frame survives
    assert frames[-1] == "pydantic_ai/models.py:2:lib40"  # and the raise site
