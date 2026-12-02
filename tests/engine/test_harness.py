import asyncio
import dataclasses

import pytest
from pydantic_ai.models.function import FunctionModel

from entrove import ModelUsage
from entrove.engine import TurnFailed, run_turn
from entrove.testing import AsyncFakeEntrove

OK = ("reply", {"body": "Here is how to fix it."})
REFUND = ("reply", {"body": "We will refund you."})


def _turn(flow, deps, model, profile):
    return asyncio.run(run_turn(flow, deps, profile=profile, model=model))


def test_a_turn_runs_the_fetched_workflow_to_a_validated_final_action(flow, deps, profile, scripted):
    entrove = AsyncFakeEntrove(workflows={"intent-1": flow})
    workflow = asyncio.run(entrove.get_workflow("intent-1", tools=profile.registry.manifest()))
    model, offered = scripted(("lookup", {"ref": "a"}), OK)

    result = _turn(workflow, deps, model, profile)

    # The manifest the caller sends and the model's tool list are both sorted by name.
    assert [t["name"] for t in entrove.workflow_requests[0]["tools"]] == ["hand_off", "lookup", "reply", "send"]
    assert offered[0] == ["lookup", "send", "hand_off", "reply"]
    assert result.terminal == profile.registry.final_actions["reply"](body="Here is how to fix it.")
    assert (result.workflow, result.final_action, result.step, result.vetoes) == (flow, "reply", "act", [])
    assert [(r.name, r.actor, r.step, r.ok) for r in result.trace] == [
        ("lookup", "model", "find", True),
        ("no_refund", "harness", "act", True),
    ]
    assert deps.calls == ["enforce", "commit", "record"]
    assert [(type(u), u.model) for u in result.usage] == [(ModelUsage, model.model_name)]  # usage by model


@pytest.mark.parametrize(
    ("calls", "terminal", "requests", "vetoes"),
    [
        ((REFUND, OK), ("reply", {"body": "Here is how to fix it."}), 2, 1),
        # The first proposal and two retries, then the profile's fallback with the last failure's codes.
        ((REFUND,), ("hand_off", {"reason": "refund"}), 3, 3),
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
    assert len(offered) == requests
    assert result.vetoes == ["refund"] * vetoes
    assert deps.calls == ["enforce", "commit", "record"]


def test_a_workflow_with_no_mapped_tool_stops_before_the_loop(flow, deps, profile, scripted):
    unmapped = flow.model_copy(update={"tools": ["issue_voucher"]})
    model, offered = scripted(OK)

    result = _turn(unmapped, deps, model, profile)

    assert offered == []
    assert result.terminal == profile.registry.final_actions["hand_off"](reason="no_tool_bound")
    assert result.workflow_notes == ["unknown_tool:issue_voucher"]
    assert deps.calls == ["enforce", "commit", "record"]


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

    result, error = failed.value.result, failed.value.result.error
    assert recorded == [result] and str(failed.value) == "KeyError" and error is not None
    assert (error.error_type, error.failed_step) == ("KeyError", "act")
    assert error.frames[0].file == "entrove/engine/harness.py"
    assert "text from the unit" not in repr(error) + repr(result.trace)


def test_usage_names_a_model_whose_name_the_sdk_would_reject(flow, deps, profile, scripted):
    model, _ = scripted(OK)
    model = FunctionModel(model.function, model_name="function:<lambda>:")

    result = _turn(flow, deps, model, profile)

    assert [u.model for u in result.usage] == ["function:_lambda_:"]
