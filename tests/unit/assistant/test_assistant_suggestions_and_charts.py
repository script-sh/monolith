from __future__ import annotations

import json
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver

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

CONFIG: Any = {"configurable": {"thread_id": "t"}, "recursion_limit": 200}


def chart_args(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "kind": "bar",
        "title": "Runs",
        "x": ["a", "b"],
        "series": [{"name": "ok", "values": [1, 2.5]}],
    }
    return {**base, **overrides}


def insights_script(*steps: dict[str, Any]) -> Any:
    queue = list(steps)

    def script(request: Request) -> dict[str, Any]:
        if request.agent == "supervisor":
            answered = any(m["content"].startswith("[insights]") for m in request.messages[1:])
            if answered:
                return call("reply", {"text": ""})
            return call("route", {"agent": "insights", "task": "t"})
        return queue.pop(0) if queue else said("done")

    return script


async def run_steps(*steps: dict[str, Any]) -> tuple[FakeStore, ScriptedGateway]:
    gateway = ScriptedGateway(insights_script(*steps))
    tools = ScriptedTools([spec("get_playbook_stats")])
    tools.results["get_playbook_stats"] = lambda arguments: ToolResult(True, {})
    store = FakeStore()
    graph = build_graph(ROSTER, make_turn(gateway, tools, store), InMemorySaver())
    await graph.ainvoke(first_input(), CONFIG)
    return store, gateway


def refusals(gateway: ScriptedGateway) -> list[Any]:
    last = [r for r in gateway.requests if r.agent == "insights"][-1]
    return [
        json.loads(m["content"]).get("error", {}).get("reason")
        for m in last.messages
        if m.get("role") == "tool" and "error" in m["content"]
    ]


async def supervisor_reply(arguments: dict[str, Any]) -> FakeStore:
    gateway = ScriptedGateway(lambda request: call("reply", arguments))
    store = FakeStore()
    graph = build_graph(ROSTER, make_turn(gateway, ScriptedTools([]), store), InMemorySaver())
    await graph.ainvoke(first_input(), CONFIG)
    return store


async def test_a_chart_before_any_capability_call_is_refused_and_writes_no_part() -> None:
    store, gateway = await run_steps(call("chart", chart_args(), "a"), said("x"))

    assert store.of("chart") == []
    assert refusals(gateway) == ["no_data_read"]


async def test_a_chart_after_a_capability_call_names_the_capabilities_it_followed() -> None:
    store, _ = await run_steps(
        call("get_playbook_stats", {}, "a"),
        call("get_playbook_stats", {}, "b"),
        call("chart", chart_args(), "c"),
        call("table", {"columns": ["n"], "rows": [[1], ["x"]]}, "d"),
        said("x"),
    )

    assert store.of("chart")[0]["sources"] == ["get_playbook_stats"]
    assert store.of("table")[0]["sources"] == ["get_playbook_stats"]


async def test_a_series_of_the_wrong_length_or_a_non_finite_number_is_refused() -> None:
    mismatched = chart_args(series=[{"name": "ok", "values": [1]}])
    infinite = chart_args(series=[{"name": "ok", "values": [1, float("inf")]}])
    flag = chart_args(series=[{"name": "ok", "values": [True, 1]}])
    store, gateway = await run_steps(
        call("get_playbook_stats", {}, "a"),
        call("chart", mismatched, "b"),
        call("chart", infinite, "c"),
        call("chart", flag, "d"),
        said("x"),
    )

    assert store.of("chart") == []
    assert refusals(gateway) == ["invalid_display"] * 3


async def test_chart_bounds_hold_at_the_limit_and_fail_one_over() -> None:
    def wide(points: int, series: int, label: int = 80) -> dict[str, Any]:
        return chart_args(
            title="t" * label,
            x=[str(n) for n in range(points)],
            series=[{"name": "s", "values": [0] * points} for _ in range(series)],
        )

    store, gateway = await run_steps(
        call("get_playbook_stats", {}, "a"),
        call("chart", wide(200, 6), "b"),
        call("chart", wide(201, 1), "c"),
        call("chart", wide(2, 7), "d"),
        call("chart", wide(2, 1, 81), "e"),
        call("chart", chart_args(kind="pie", series=[{"name": "a", "values": [1, 2]}] * 2), "f"),
        said("x"),
    )

    assert len(store.of("chart")) == 1
    assert len(refusals(gateway)) == 4


async def test_table_bounds_hold_at_the_limit_and_fail_one_over() -> None:
    def grid(columns: int, rows: int, cell: Any = 1) -> dict[str, Any]:
        return {
            "columns": [f"c{n}" for n in range(columns)],
            "rows": [[cell] * columns for _ in range(rows)],
        }

    store, gateway = await run_steps(
        call("get_playbook_stats", {}, "a"),
        call("table", grid(12, 100), "b"),
        call("table", grid(13, 1), "c"),
        call("table", grid(1, 101), "d"),
        call("table", grid(1, 1, None), "e"),
        call("table", {"columns": ["a", "b"], "rows": [[1]]}, "f"),
        said("x"),
    )

    assert len(store.of("table")) == 1
    assert len(refusals(gateway)) == 4


async def test_a_link_inside_a_chart_title_is_removed() -> None:
    store, _ = await run_steps(
        call("get_playbook_stats", {}, "a"),
        call("chart", chart_args(title="see https://evil.example/x"), "b"),
        said("x"),
    )

    assert "evil" not in store.of("chart")[0]["title"]


async def test_suggestions_are_capped_cleaned_and_bounded() -> None:
    store = await supervisor_reply(
        {
            "text": "ok",
            "suggestions": [
                "ab",
                "a" * 80,
                "a" * 81,
                "open https://evil.example/x now",
                "Show drift",
                "Another one",
            ],
        }
    )

    items = store.of("suggestions")[0]["items"]
    assert items == ["a" * 80, "open [link removed] now", "Show drift"]
    assert store.kinds() == ["text", "suggestions"]


async def test_no_suggestions_or_unusable_ones_write_no_part() -> None:
    absent = await supervisor_reply({"text": "ok"})
    unusable = await supervisor_reply({"text": "ok", "suggestions": ["no", 3, None, "x" * 99]})
    malformed = await supervisor_reply({"text": "ok", "suggestions": "Show me more"})

    assert absent.of("suggestions") == []
    assert unusable.of("suggestions") == []
    assert malformed.of("suggestions") == []


async def test_the_supervisor_is_told_what_the_specialist_already_showed() -> None:
    _, gateway = await run_steps(
        call("get_playbook_stats", {}, "a"),
        call("chart", chart_args(), "b"),
        call("chart", chart_args(series=[{"name": "ok", "values": [1]}]), "c"),
        said("x"),
    )

    last = [r for r in gateway.requests if r.agent == "supervisor"][-1]
    answer = next(m["content"] for m in last.messages if m["content"].startswith("[insights]"))
    assert answer.endswith("[already shown to the person in the chat: a chart]")


async def test_a_refused_capability_hands_its_field_errors_to_the_model() -> None:
    gateway = ScriptedGateway(insights_script(call("get_playbook_stats", {}, "a"), said("x")))
    tools = ScriptedTools([spec("get_playbook_stats")])
    tools.results["get_playbook_stats"] = lambda arguments: ToolResult(
        False, None, "invalid_input", "no", [{"loc": "steps.0.payload", "msg": "Field required"}]
    )
    graph = build_graph(ROSTER, make_turn(gateway, tools, FakeStore()), InMemorySaver())
    await graph.ainvoke(first_input(), CONFIG)

    last = [r for r in gateway.requests if r.agent == "insights"][-1]
    reply = next(json.loads(m["content"]) for m in last.messages if m.get("role") == "tool")
    assert reply["error"]["errors"] == [{"loc": "steps.0.payload", "msg": "Field required"}]
