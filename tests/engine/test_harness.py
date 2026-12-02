import asyncio
import dataclasses
import re

import pytest
from pydantic_ai.models.function import FunctionModel

from entrove import ModelUsage, StepRef, ToolCall
from entrove.engine import TurnFailed, run_turn, stop_turn
from entrove.testing import AsyncFakeEntrove

OK = ("reply", {"body": "Here is how to fix it."})
REFUND = ("reply", {"body": "We will refund you."})


def _turn(flow, deps, model, profile):
    return asyncio.run(run_turn(flow, deps, external_id="t:1", profile=profile, model=model))


def test_a_turn_runs_the_fetched_workflow_to_a_validated_final_action(flow, deps, profile, scripted):
    entrove = AsyncFakeEntrove(workflows={"intent-1": flow})
    workflow = asyncio.run(entrove.get_workflow("intent-1", tools=profile.registry.manifest()))
    model, offered = scripted(("lookup", {"ref": "a"}), OK)

    result = _turn(workflow, deps, model, profile)

    # The manifest the caller sends and the model's tool list are both sorted by name.
    assert [t["name"] for t in entrove.workflow_requests[0]["tools"]] == ["hand_off", "lookup", "reply", "send"]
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
    ],
    ids=["validator_retry_passes", "validator_retries_exhausted", "refusal", "step_cap"],
)
def test_the_validator_retries_and_the_fallbacks(flow, deps, profile, scripted, calls, terminal, requests, vetoes):
    model, offered = scripted(*calls)

    result = _turn(flow, deps, model, profile)

    name, args = terminal
    assert result.terminal == profile.registry.final_actions[name](**args)
    assert (result.activity.action, result.activity.status) == (name, profile.registry.statuses[name])
    assert len(offered) == requests
    # Vetoes are the failed checks' codes, without their detail.
    assert (result.activity.metadata or {}).get("vetoes", []) == ["refund"] * vetoes
    assert deps.calls == ["enforce", "commit", "record"]


@pytest.mark.parametrize(
    ("tools", "reason", "notes"),
    [
        (["issue_voucher"], "no_tool_bound", ["unknown_tool:issue_voucher"]),
        (["lookup"], "no_final_action", None),  # tools mapped, but no final action: the loop could never end
    ],
)
def test_a_workflow_with_no_mapped_tool_stops_before_the_loop(flow, deps, profile, scripted, tools, reason, notes):
    unmapped = flow.model_copy(update={"tools": tools})
    model, offered = scripted(OK)

    result = _turn(unmapped, deps, model, profile)

    assert offered == []
    assert result.terminal == profile.registry.final_actions["hand_off"](reason=reason)
    assert result.activity.metadata == ({"workflow_notes": notes} if notes else None)
    assert deps.calls == ["enforce", "commit", "record"]
    # With no workflow at all, as stop_turn: the activity is the fallback's, with no workflow or step.
    stopped = asyncio.run(stop_turn("no_intent", deps, external_id="t:1", profile=profile)).activity
    assert stopped.to_api() == {
        "externalId": "t:1",
        "status": "handed_over",
        "action": "hand_off",
        "tools": [],
        "durationMs": stopped.duration_ms,
    }


@pytest.mark.parametrize(("hook", "record_fails"), [("validator", False), ("commit", False), ("commit", True)])
def test_a_failure_is_recorded_without_its_message_and_raised(flow, deps, profile, scripted, hook, record_fails):
    async def boom(*args):
        raise KeyError("text from the unit of work")
        yield  # an async generator, as a validator is

    async def commit(*args):
        raise KeyError("text from the unit of work")

    recorded = []

    async def record(deps, result):
        recorded.append(result)
        if record_fails:
            raise RuntimeError("store down")

    hooks = {"validator": boom} if hook == "validator" else {"commit": commit}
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
    with pytest.raises(ValueError) as raised:
        scope["run_tool"]()  # type: ignore[operator]
    frames = error_frames(raised.value)

    assert len(frames) <= MAX_FRAMES
    assert "my_agent/tools.py:2:run_tool" in frames  # the agent's own frame survives
    assert frames[-1] == "pydantic_ai/models.py:2:lib40"  # and the raise site
