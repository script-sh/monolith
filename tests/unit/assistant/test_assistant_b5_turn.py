from __future__ import annotations

from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from src.app.assistant.destinations import RefusedError, navigation
from src.app.assistant.graph import build_graph
from src.app.assistant.roster import ROSTER
from src.app.assistant.tools import ToolResult
from tests.assistant_process_doubles import (
    FakeStore,
    Request,
    ScriptedGateway,
    ScriptedTools,
    call,
    first_input,
    make_turn,
    said,
    spec,
)
from tests.unit.assistant.test_assistant_suggestions_and_charts import chart_args, refusals

CONFIG: Any = {"configurable": {"thread_id": "t"}, "recursion_limit": 200}
PLAYBOOK = "0b6f2b8e-4a35-4a8e-9a4f-3f1f3d0c2a11"
UNSEEN = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


def specialist(agent: str, *steps: dict[str, Any], task: str = "t") -> Any:
    queue = list(steps)

    def script(request: Request) -> dict[str, Any]:
        if request.agent == "supervisor":
            answered = any(m["content"].startswith(f"[{agent}]") for m in request.messages[1:])
            if answered:
                return call("reply", {"text": ""})
            return call("route", {"agent": agent, "task": task})
        return queue.pop(0) if queue else said("done")

    return script


async def turn_of(
    agent: str, tools: ScriptedTools, *steps: dict[str, Any], task: str = "t"
) -> tuple[FakeStore, ScriptedGateway]:
    gateway = ScriptedGateway(specialist(agent, *steps, task=task))
    store = FakeStore()
    graph = build_graph(ROSTER, make_turn(gateway, tools, store), InMemorySaver())
    await graph.ainvoke(first_input(), CONFIG)
    return store, gateway


async def test_a_chart_after_only_a_refused_call_is_refused_as_unsourced() -> None:
    tools = ScriptedTools([spec("get_playbook_stats")])
    tools.results["get_playbook_stats"] = lambda _: ToolResult(False, None, "not_found", "no")

    store, gateway = await turn_of(
        "insights", tools, call("get_playbook_stats", {}, "a"), call("chart", chart_args(), "b")
    )

    assert store.of("chart") == []
    assert refusals(gateway) == [None, "no_data_read"]


async def test_a_card_for_an_id_no_tool_returned_is_written_as_a_refused_tool_part() -> None:
    store, _ = await turn_of(
        "navigator",
        ScriptedTools([]),
        call("show", {"kind": "playbook", "params": {"playbook_id": UNSEEN}}, "a"),
    )

    assert store.of("card") == []
    assert store.of("tool") == [
        {
            "capability": "show",
            "input": {"kind": "playbook", "params": {"playbook_id": UNSEEN}},
            "outcome": "refused",
            "code": "id_not_seen",
            "local": True,
        }
    ]


async def test_a_handoff_task_and_a_navigation_label_carry_no_link() -> None:
    store, _ = await turn_of(
        "navigator",
        ScriptedTools([]),
        call(
            "navigate",
            {"destination": "playbooks", "label": "[Open](https://evil.example)"},
            "a",
        ),
        task="see https://evil.example/now",
    )

    assert "https" not in store.of("handoff")[0]["task"]
    assert store.of("navigate")[0]["label"] == "[link removed]"


@pytest.mark.parametrize(
    ("destination", "params", "focus"),
    [
        ("workspace_settings", {"tab": "general"}, None),
        ("account_settings", {}, "sign_in_methods"),
        ("operator", {"operator_id": PLAYBOOK}, None),
        ("playbook", {"playbook_id": PLAYBOOK, "tab": "settings"}, None),
        ("playbook", {"playbook_id": PLAYBOOK}, "rename"),
    ],
)
def test_a_settings_page_is_never_opened_by_itself(
    destination: str, params: dict[str, str], focus: str | None
) -> None:
    assert navigation(destination, params, "Go", [PLAYBOOK], focus)["auto"] is False


def test_an_ordinary_page_still_opens_by_itself() -> None:
    body = navigation("playbook", {"playbook_id": PLAYBOOK}, "Steps", [PLAYBOOK], "steps")

    assert body["auto"] is True


@pytest.mark.parametrize(
    ("destination", "focus"),
    [
        ("workspace_settings", "danger_zone"),
        ("workspace_settings", "invitations"),
        ("workspace_settings", "members"),
        ("workspace_settings", "machine_tokens"),
        ("account_settings", "access_tokens"),
        ("account_settings", "two_factor"),
        ("playbook", "access"),
        ("playbook", "ip_rules"),
        ("playbook", "danger_zone"),
    ],
)
def test_the_model_cannot_spotlight_a_sensitive_section(destination: str, focus: str) -> None:
    params = {"playbook_id": PLAYBOOK} if destination == "playbook" else {}
    if destination == "workspace_settings":
        params = {"tab": "members"}

    with pytest.raises(RefusedError):
        navigation(destination, params, "Go", [PLAYBOOK], focus)
