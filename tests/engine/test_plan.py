import asyncio

import pytest

from entrove.engine import ExecutionPlan, interpret, traced_step
from entrove.engine.registry import call_step


def test_the_plan_is_the_mapped_subset_with_steps_from_the_graph(flow, profile):
    plan = interpret(flow, profile.registry)

    assert plan.workflow is flow
    assert plan.tools == {"lookup", "send"}
    assert plan.terminal == ("hand_off", "reply")  # every final action, mapped or not
    assert interpret(flow.model_copy(update={"tools": ["lookup"]}), profile.registry).terminal == plan.terminal
    assert plan.steps == (("find", {"lookup"}), ("act", {"send", "reply"}), ("review", {"hand_off"}))
    assert (plan.notes, plan.stop_reason) == ((), None)


@pytest.mark.parametrize(
    ("calls", "steps"),
    [
        # A tool two steps list serves the earlier one until the turn reaches the later.
        (["both", "only_act", "both"], ["find", "act", "act"]),
        # After a loop back to the earlier step, the turn is there again: the next shared call stays there.
        (["only_find", "only_act", "only_find", "both"], ["find", "act", "find", "find"]),
        # Repeated calls stay in the step the turn is at.
        (["only_act", "both", "both"], ["act", "act", "act"]),
    ],
    ids=["reaching_the_later_step", "loop_back", "repeated_calls"],
)
def test_a_call_serves_the_step_the_turn_is_at(flow, deps, calls, steps):
    deps.plan = ExecutionPlan(
        flow, steps=(("find", frozenset({"both", "only_find"})), ("act", frozenset({"both", "only_act"})))
    )
    for name in calls:
        step = lambda: None  # noqa: E731
        step.__name__ = name
        asyncio.run(traced_step(deps, step))

    assert [call_step(c) for c in deps.trace] == steps


def test_unknown_tools_and_tool_missing_steps_are_noted_and_dropped(flow, profile):
    steps = list(flow.graph.steps)
    steps[1] = steps[1].model_copy(update={"tools": [], "handover": "tool_missing"})
    graph = flow.graph.model_copy(update={"steps": steps})
    workflow = flow.model_copy(update={"graph": graph, "tools": [*flow.tools, "issue_voucher"]})

    plan = interpret(workflow, profile.registry)

    assert (plan.notes, plan.stop_reason) == (("unknown_tool:issue_voucher", "tool_missing:act"), None)
    assert "issue_voucher" not in {*plan.tools, *plan.terminal, *(t for _, tools in plan.steps for t in tools)}
