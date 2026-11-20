from __future__ import annotations

import json
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver

from src.app.application.capabilities.proposals import Opened
from src.app.application.capabilities.reads import GetPlaybookOutput
from src.app.assistant.graph import build_graph
from src.app.assistant.roster import ROSTER
from src.app.assistant.runner import person_message
from src.app.assistant.tools import ToolResult
from tests.assistant_process_doubles import (
    FakeStore,
    Request,
    ScriptedGateway,
    ScriptedTools,
    call,
    make_turn,
    reply,
    route,
    said,
    spec,
)

PLAYBOOK = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
REQUEST = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
CONFIG: Any = {"configurable": {"thread_id": "t"}, "recursion_limit": 200}
EXISTING = [
    {"index": n, "payload": {"module": "package", "name": f"pkg{n}"}, "context": {}}
    for n in range(1, 6)
]
NEW_STEP = {
    "payload": {
        "module": "package",
        "name": "postgresql",
        "state": "present",
        "names": {"apt": "postgresql", "apk": "postgresql"},
    },
    "context": {},
}
NEW_STEPS = [
    *[{"payload": s["payload"], "context": s["context"]} for s in EXISTING[:3]],
    NEW_STEP,
    *[{"payload": s["payload"], "context": s["context"]} for s in EXISTING[3:]],
]


def tools_for_edit() -> ScriptedTools:
    tools = ScriptedTools(
        [
            spec("get_playbook", GetPlaybookOutput.model_json_schema()),
            spec("validate_steps"),
            spec("open_change_request", Opened.model_json_schema()),
            spec("publish_version"),
        ]
    )
    tools.results["get_playbook"] = lambda arguments: ToolResult(
        True,
        {
            "id": PLAYBOOK,
            "title": "web",
            "current_version": {},
            "steps": EXISTING,
        },
    )
    tools.results["validate_steps"] = lambda arguments: ToolResult(
        True, {"ok": True, "findings": [], "script": None, "required_variables": []}
    )
    tools.results["open_change_request"] = lambda arguments: ToolResult(
        True, {"change_request_id": REQUEST, "state": "pending"}
    )
    return tools


def script(request: Request) -> dict[str, Any]:
    if request.agent == "supervisor":
        answered = any(m["content"].startswith("[playbooks]") for m in request.messages[1:])
        return reply() if answered else route("playbooks", f"insert after 3rd in {PLAYBOOK}")
    used = [m for m in request.messages if m.get("role") == "tool"]
    steps = [
        call("get_playbook", {"playbook_id": PLAYBOOK}, "a"),
        call("validate_steps", {"steps": NEW_STEPS}, "b"),
        call(
            "open_change_request",
            {"playbook_id": PLAYBOOK, "steps": NEW_STEPS, "rationale": "Add PostgreSQL"},
            "c",
        ),
        call("show", {"kind": "change_request", "params": {"change_request_id": REQUEST}}, "d"),
    ]
    return steps[len(used)] if len(used) < len(steps) else said("Proposed; awaiting approval.")


async def test_an_edit_from_page_context_ends_in_a_change_request_card_and_never_publishes() -> (
    None
):
    gateway = ScriptedGateway(script)
    tools = tools_for_edit()
    store = FakeStore()
    graph = build_graph(ROSTER, make_turn(gateway, tools, store), InMemorySaver())
    message = person_message(
        1,
        {
            "text": "add a step between the 3rd and 4th that installs the latest stable Postgres",
            "context": {"destination": "playbook", "params": {"playbook_id": PLAYBOOK}},
        },
    )

    await graph.ainvoke(
        {
            "conversation": [message],
            "scratch": [],
            "route": None,
            "hops": 0,
            "tool_calls": 0,
            "consumed_seq": 1,
        },
        CONFIG,
    )

    specialist = [r for r in gateway.requests if r.agent == "playbooks"]
    assert PLAYBOOK in specialist[0].messages[1]["content"]
    assert sorted(specialist[0].tool_names) == [
        "get_playbook",
        "open_change_request",
        "show",
        "validate_steps",
    ]
    assert [name for name, _ in tools.calls] == [
        "get_playbook",
        "validate_steps",
        "open_change_request",
    ]
    opened = tools.calls[2][1]
    assert opened["steps"][3]["payload"]["name"] == "postgresql"
    assert len(opened["steps"]) == 6
    assert store.of("card") == [
        {"schema": 1, "card": "change_request", "params": {"change_request_id": REQUEST}}
    ]
    assert json.dumps(store.of("text")).count("published") == 0
