from entrove.engine import interpret


def test_the_plan_is_the_mapped_subset_with_steps_from_the_graph(flow, profile):
    plan = interpret(flow, profile.registry)

    assert plan.workflow is flow
    assert plan.tools == {"lookup", "send"}
    assert plan.terminal == ("hand_off", "reply")  # every final action, mapped or not
    assert interpret(flow.model_copy(update={"tools": ["lookup"]}), profile.registry).terminal == plan.terminal
    assert plan.step_for_tool == {"lookup": "find", "send": "act", "reply": "act", "hand_off": "review"}
    assert (plan.notes, plan.stop_reason) == ((), None)
    # A tool listed by two steps belongs to the first.
    steps = [flow.graph.steps[0], flow.graph.steps[1].model_copy(update={"tools": ["lookup", "reply"]})]
    twice = flow.model_copy(update={"graph": flow.graph.model_copy(update={"steps": steps})})
    assert interpret(twice, profile.registry).step_for_tool["lookup"] == "find"


def test_unknown_tools_and_tool_missing_steps_are_noted_and_dropped(flow, profile):
    steps = list(flow.graph.steps)
    steps[1] = steps[1].model_copy(update={"tools": [], "handover": "tool_missing"})
    graph = flow.graph.model_copy(update={"steps": steps})
    workflow = flow.model_copy(update={"graph": graph, "tools": [*flow.tools, "issue_voucher"]})

    plan = interpret(workflow, profile.registry)

    assert (plan.notes, plan.stop_reason) == (("unknown_tool:issue_voucher", "tool_missing:act"), None)
    assert "issue_voucher" not in {*plan.tools, *plan.terminal, *plan.step_for_tool}
