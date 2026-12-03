import asyncio
import contextlib
import dataclasses
import re

import pytest
from pydantic_ai.exceptions import ContentFilterError
from pydantic_ai.models.function import FunctionModel

from entrove import ModelUsage, StepRef, ToolCall
from entrove.engine import TurnFailed, harness, run_turn, stop_turn
from entrove.engine.registry import call_step
from entrove.testing import AsyncFakeEntrove

OK = ("reply", {"body": "Here is how to fix it."})
REFUND = ("reply", {"body": "We will refund you."})


def _turn(flow, deps, model, profile):
    return asyncio.run(run_turn(flow, deps, external_id="t:1", profile=profile, model=model))


def test_a_turn_runs_the_fetched_workflow_to_a_final_action_that_passes_its_checks(flow, deps, profile, scripted):
    entrove = AsyncFakeEntrove(workflows={"intent-1": flow})
    workflow = asyncio.run(entrove.get_workflow("intent-1", tools=profile.registry.manifest()))
    # A tool asked for beside the passing final action doesn't run.
    model, offered = scripted(("lookup", {"ref": "a"}), [OK, ("send", {"to": "ok"})])

    result = _turn(workflow, deps, model, profile)

    # The manifest holds the tools agent-forge maps, not the final actions; both lists are sorted by name.
    assert [t["name"] for t in entrove.workflow_requests[0]["tools"]] == ["lookup", "send"]
    assert offered[0] == ["lookup", "send", "hand_off", "reply"]
    assert result.terminal == profile.registry.final_actions["reply"](body="Here is how to fix it.")
    activity = result.activity
    assert (activity.external_id, activity.status, activity.action) == ("t:1", "done", "reply")
    assert (activity.workflow, activity.step) == (flow.workflow_ref(), StepRef(key="act"))
    assert [(type(c), c.name, c.ok) for c in activity.tools or []] == [
        (ToolCall, "lookup", True),
        (ToolCall, "no_refund", True),
    ]
    assert activity.metadata is None and activity.duration_ms is not None
    assert deps.calls == ["enforce", "commit", "record"]
    assert [(type(u), u.model) for u in activity.usage or []] == [(ModelUsage, model.model_name)]  # usage by model


@pytest.mark.parametrize(
    ("calls", "terminal", "requests", "vetoes"),
    [
        ((REFUND, OK), ("reply", {"body": "Here is how to fix it."}), 2, 1),
        # The first proposal and two retries, then the profile's fallback with the last failure's codes.
        ((REFUND,), ("hand_off", {"reason": "refund:promised"}), 3, 3),
        # A tool's Refusal ends the turn with its code once the tool's two retries run out.
        ((("send", {"to": "no"}),), ("hand_off", {"reason": "not_allowed"}), 3, 0),
        ((("lookup", {"ref": "a"}),), ("hand_off", {"reason": "step_cap"}), 5, 0),
        # Two failing final actions in one response are one try, and its vetoes count once.
        (([REFUND, REFUND],), ("hand_off", {"reason": "refund:promised"}), 3, 3),
        # Plain text, or arguments no final action accepts, until the retries run out.
        (("I can help with that.",), ("hand_off", {"reason": "output_retries"}), 3, 0),
        ((("reply", {"nope": 1}),), ("hand_off", {"reason": "output_retries"}), 3, 0),
        # A stop after a veto is reported as its real cause, not as the veto.
        ((REFUND, "I can help."), ("hand_off", {"reason": "output_retries"}), 3, 1),
        ((REFUND, ContentFilterError("filtered")), ("hand_off", {"reason": "content_filter"}), 2, 1),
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
    flow, deps, profile, scripted, calls, terminal, requests, vetoes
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
    assert [(c.name, call_step(c)) for c in traced.trace] == [("lookup", "find"), ("no_refund", "find")]
    # With no workflow at all, as stop_turn: the activity is the fallback's, with no workflow or step.
    fresh = type(deps)()
    stopped = asyncio.run(stop_turn("no_intent", fresh, external_id="t:1", profile=profile)).activity
    assert stopped.to_api() == {
        "externalId": "t:1",
        "status": "handed_over",
        "action": "hand_off",
        "tools": [],
        "durationMs": stopped.duration_ms,
    }


@pytest.mark.parametrize(
    ("hook", "record_fails"), [("final_action_checks", False), ("commit", False), ("commit", True)]
)
def test_a_failure_is_recorded_without_its_message_and_raised(flow, deps, profile, scripted, hook, record_fails):
    async def boom(*args):
        raise KeyError("text from the unit of work")
        yield  # an async generator, as final_action_checks is

    async def commit(*args):
        raise KeyError("text from the unit of work")

    recorded = []

    async def record(deps, result):
        recorded.append(result)
        if record_fails:
            raise RuntimeError("store down")

    hooks = {"final_action_checks": boom} if hook == "final_action_checks" else {"commit": commit}
    profile = dataclasses.replace(profile, record=record, **hooks)

    with pytest.raises(TurnFailed) as failed:
        _turn(flow, deps, scripted(OK)[0], profile)

    result = failed.value.result
    activity, metadata = result.activity, result.activity.metadata or {}
    assert recorded == [result] and str(failed.value) == "KeyError"
    assert (activity.status, activity.step, metadata["error_type"]) == ("failed", StepRef(key="act"), "KeyError")
    frames = metadata["error_frames"]
    assert isinstance(frames, list)  # as file:line:function, innermost last
    assert re.fullmatch(r"test_harness\.py:\d+:(boom|commit)", str(frames[-1]))
    assert "text from the unit" not in repr(activity)
    assert activity.usage  # the tokens the failed turn spent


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
