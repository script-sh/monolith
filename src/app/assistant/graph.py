from __future__ import annotations

import json
import uuid
from typing import TYPE_CHECKING, Annotated, Any, Final, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from src.app.assistant import ids
from src.app.assistant.destinations import CARDS, DESTINATIONS, RefusedError, focus_guide
from src.app.assistant.displays import CHART_KINDS
from src.app.assistant.links import clean_text
from src.app.assistant.roster import SUPERVISOR, names, prompt_of, supervisor_prompt
from src.app.assistant.turn import TurnEndedError, shown, stored_input

if TYPE_CHECKING:
    from langgraph.checkpoint.base import BaseCheckpointSaver

    from src.app.assistant.roster import Roster, Specialist
    from src.app.assistant.turn import Turn

CONVERSATION_KEEP: Final = 100
MAX_TASK: Final = 1000
MAX_REPLY: Final = 4000


def card_variants() -> str:
    lines = []
    for kind, variants in CARDS.items():
        shapes = []
        for variant in variants:
            fields = [f"{name} ({value})" for name, value in variant.required.items()]
            fields += [f"{name}? ({value})" for name, value in (variant.optional or {}).items()]
            shapes.append("{" + ", ".join(fields) + "}")
        lines.append(f"{kind}: " + " or ".join(shapes))
    return "; ".join(lines)


SHOW_TOOL: Final = {
    "type": "function",
    "function": {
        "name": "show",
        "description": (
            "Place a card in the chat. Every id must come from a tool result. "
            "params per kind (id = one uuid, ids = a list of uuids, days = 1-90): "
            + card_variants()
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": sorted(CARDS)},
                "params": {"type": "object"},
            },
            "required": ["kind", "params"],
        },
    },
}
NAVIGATE_TOOL: Final = {
    "type": "function",
    "function": {
        "name": "navigate",
        "description": (
            "Move the person's screen to a page. Never write a URL. When the person looks for one"
            " part of a page, pass focus to scroll to it and highlight it; the tab follows from"
            f" focus. Focus keys: {focus_guide()}."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "destination": {"type": "string", "enum": sorted(DESTINATIONS)},
                "params": {"type": "object"},
                "label": {"type": "string", "maxLength": 80},
                "focus": {"type": "string"},
            },
            "required": ["destination", "label"],
        },
    },
}
CHART_TOOL: Final = {
    "type": "function",
    "function": {
        "name": "chart",
        "description": (
            "Draw numbers you read from tool results. Call it only after reading data;"
            " one value per x in every series."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": list(CHART_KINDS)},
                "title": {"type": "string", "maxLength": 80},
                "unit": {"type": "string", "maxLength": 80},
                "x": {"type": "array", "items": {"type": "string", "maxLength": 80}},
                "series": {
                    "type": "array",
                    "maxItems": 6,
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "maxLength": 80},
                            "values": {"type": "array", "items": {"type": "number"}},
                        },
                        "required": ["name", "values"],
                    },
                },
            },
            "required": ["kind", "title", "x", "series"],
        },
    },
}
TABLE_TOOL: Final = {
    "type": "function",
    "function": {
        "name": "table",
        "description": (
            "Show exact figures you read from tool results as a table of at most 12 columns"
            " and 100 rows. Call it only after reading data."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "columns": {"type": "array", "items": {"type": "string", "maxLength": 80}},
                "rows": {
                    "type": "array",
                    "items": {"type": "array", "items": {"type": ["string", "number"]}},
                },
            },
            "required": ["columns", "rows"],
        },
    },
}
LOCAL_DEFINITIONS: Final = {
    "show": SHOW_TOOL,
    "navigate": NAVIGATE_TOOL,
    "chart": CHART_TOOL,
    "table": TABLE_TOOL,
}
REPLY_TOOL: Final = {
    "type": "function",
    "function": {
        "name": "reply",
        "description": (
            "Answer the person. An empty text adds nothing."
            " Optionally add up to 3 short follow-ups."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "maxLength": MAX_REPLY},
                "suggestions": {
                    "type": "array",
                    "maxItems": 3,
                    "items": {"type": "string", "minLength": 3, "maxLength": 80},
                },
            },
        },
    },
}


def route_tool(roster: Roster) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": "route",
            "description": "Hand the request to a specialist.",
            "parameters": {
                "type": "object",
                "properties": {
                    "agent": {"type": "string", "enum": list(names(roster))},
                    "task": {"type": "string", "maxLength": MAX_TASK},
                },
                "required": ["agent", "task"],
            },
        },
    }


def keep_recent(current: list[dict[str, Any]] | None, update: list[dict[str, Any]]) -> list[Any]:
    known = {entry.get("id") for entry in current or []}
    fresh = [entry for entry in update if entry.get("id") not in known]
    return [*(current or []), *fresh][-CONVERSATION_KEEP:]


DISPLAY_TOOLS: Final = {
    "show": "a card",
    "chart": "a chart",
    "table": "a table",
    "navigate": "a page",
}
DONE_REPLY: Final = json.dumps({"ok": True})


def displayed_note(scratch: list[dict[str, Any]]) -> str:
    names: dict[str, str] = {}
    for message in scratch:
        for call in message.get("tool_calls") or ():
            name = str((call.get("function") or {}).get("name", ""))
            if name in DISPLAY_TOOLS:
                names[str(call.get("id"))] = name
    shown = [
        DISPLAY_TOOLS[names[str(message.get("tool_call_id"))]]
        for message in scratch
        if message.get("role") == "tool"
        and str(message.get("tool_call_id")) in names
        and message.get("content") == DONE_REPLY
    ]
    if not shown:
        return ""
    return " [already shown to the person in the chat: " + ", ".join(shown) + "]"


def answer_entry(name: str, content: str) -> dict[str, Any]:
    return {"id": uuid.uuid4().hex, "role": "assistant", "name": name, "content": content}


def union_ids(current: list[str] | None, update: list[str]) -> list[str]:
    return sorted({*(current or []), *update})


class State(TypedDict, total=False):
    conversation: Annotated[list[dict[str, Any]], keep_recent]
    scratch: list[dict[str, Any]]
    route: dict[str, Any] | None
    hops: int
    tool_calls: int
    seen_ids: Annotated[list[str], union_ids]
    called: dict[str, list[str]]
    consumed_seq: int


def render(conversation: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rendered: list[dict[str, Any]] = []
    for message in conversation:
        if message.get("role") == "user":
            rendered.append({"role": "user", "content": message.get("content", "")})
        else:
            rendered.append(
                {
                    "role": "assistant",
                    "content": f"[{message.get('name')}] {message.get('content')}",
                }
            )
    return rendered


def _size(message: dict[str, Any]) -> int:
    return len(json.dumps(message, default=str))


def fit(
    system: dict[str, Any],
    conversation: list[dict[str, Any]],
    scratch: list[dict[str, Any]],
    limit: int,
) -> list[dict[str, Any]]:
    kept_conversation = list(conversation)
    kept_scratch = list(scratch)
    total = _size(system) + sum(map(_size, kept_conversation)) + sum(map(_size, kept_scratch))
    while total > limit and len(kept_conversation) > 1:
        total -= _size(kept_conversation.pop(0))
    while total > limit and kept_scratch:
        total -= _size(kept_scratch.pop(0))
    while kept_scratch and kept_scratch[0].get("role") == "tool":
        kept_scratch.pop(0)
    return [system, *kept_conversation, *kept_scratch]


def pending(scratch: list[dict[str, Any]]) -> dict[str, Any] | None:
    for index in range(len(scratch) - 1, -1, -1):
        message = scratch[index]
        if message.get("role") != "assistant":
            continue
        answered = {m.get("tool_call_id") for m in scratch[index + 1 :] if m.get("role") == "tool"}
        for call in message.get("tool_calls") or []:
            if call.get("id") not in answered:
                return dict(call)
        return None
    return None


def is_extra(scratch: list[dict[str, Any]], call: dict[str, Any]) -> bool:
    for message in reversed(scratch):
        listed = [each.get("id") for each in message.get("tool_calls") or ()]
        if call.get("id") in listed:
            return listed.index(call.get("id")) > 0
    return False


ONE_CALL: Final = {
    "error": {
        "code": "one_call_per_answer",
        "message": "Only the first tool call of an answer runs; call this one again on its own.",
    }
}


def normalized(message: dict[str, Any]) -> dict[str, Any]:
    calls = []
    for position, call in enumerate(message.get("tool_calls") or []):
        function = call.get("function") or {}
        arguments = function.get("arguments")
        calls.append(
            {
                "id": call.get("id") or f"call_{position}",
                "type": "function",
                "function": {
                    "name": function.get("name", ""),
                    "arguments": arguments if isinstance(arguments, str) else json.dumps(arguments),
                },
            }
        )
    result: dict[str, Any] = {"role": "assistant", "content": message.get("content") or ""}
    if calls:
        result["tool_calls"] = calls
    return result


def _arguments(call: dict[str, Any]) -> dict[str, Any] | None:
    raw = (call.get("function") or {}).get("arguments")
    try:
        parsed = json.loads(raw) if isinstance(raw, str) and raw.strip() else {}
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _reply(call: dict[str, Any], content: Any) -> dict[str, Any]:
    return {"role": "tool", "tool_call_id": call["id"], "content": shown(content)}


def _over(state: State, turn: Turn) -> bool:
    return state.get("tool_calls", 0) >= turn.settings.tool_calls_per_turn


NEXT_STEP: Final = {
    "role": "user",
    "content": "The answer above has been shown to the person. Call route or reply now.",
}


def closed(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return messages if messages[-1].get("role") == "user" else [*messages, NEXT_STEP]


def text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            str(block.get("text") or "")
            for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        )
    return ""


def supervisor_node(roster: Roster, turn: Turn) -> Any:
    system = {"role": "system", "content": supervisor_prompt(roster)}
    tools = [route_tool(roster), REPLY_TOOL]
    agents = set(names(roster))

    async def supervisor(state: State) -> dict[str, Any]:
        await turn.check_live()
        base = state.get("tool_calls", 0)
        if _over(state, turn):
            interrupt({"reason": "tool_calls"})
            base = 0
        messages = closed([system, *render(state.get("conversation", []))])
        answer = await turn.model(SUPERVISOR, messages, tools, "required")
        calls = normalized(answer.message).get("tool_calls") or []
        used = base + 1
        function = calls[0]["function"] if calls else {"name": "reply"}
        arguments = (
            _arguments(calls[0]) or {}
            if calls
            else {"text": text_of(answer.message.get("content"))}
        )
        if function["name"] == "reply":
            text = str(arguments.get("text") or "")
            sent = await turn.text_part(SUPERVISOR, text[:MAX_REPLY])
            update: dict[str, Any] = {"route": None, "tool_calls": used}
            if sent:
                update["conversation"] = [
                    {"role": "assistant", "name": SUPERVISOR, "content": sent}
                ]
            await turn.suggestions_part(arguments.get("suggestions"))
            return update
        agent = arguments.get("agent")
        task = arguments.get("task")
        if function["name"] != "route" or agent not in agents or not isinstance(task, str):
            raise TurnEndedError("error", "invalid_route")
        return {"route": {"agent": agent, "task": task[:MAX_TASK]}, "tool_calls": used}

    return supervisor


def specialist_graph(entry: Specialist, turn: Turn) -> Any:
    system = {"role": "system", "content": prompt_of(entry)}
    allowed = turn.listed(entry.capabilities)
    local = [name for name in entry.local_tools if name in LOCAL_DEFINITIONS]
    definitions = [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": turn.specs[name].description,
                "parameters": turn.specs[name].input_schema,
            },
        }
        for name in allowed
    ] + [LOCAL_DEFINITIONS[name] for name in local]

    async def begin(state: State) -> dict[str, Any]:
        await turn.check_live()
        if state.get("hops", 0) >= turn.settings.hops_per_turn:
            interrupt({"reason": "hops"})
            used = 0
        else:
            used = state.get("hops", 0)
        route = state.get("route") or {}
        task = clean_text(str(route.get("task", "")))
        await turn.part(SUPERVISOR, "handoff", {"to": entry.name, "task": task})
        return {"hops": used + 1, "scratch": []}

    async def think(state: State) -> dict[str, Any]:
        route = state.get("route") or {}
        task = {"role": "user", "content": f"Task from the supervisor: {route.get('task', '')}"}
        conversation = [*render(state.get("conversation", [])), task]
        messages = fit(system, conversation, state.get("scratch", []), turn.settings.context_chars)
        answer = await turn.model(entry.name, messages, definitions, "auto")
        message = normalized(answer.message)
        if message.get("tool_calls"):
            return {"scratch": [*state.get("scratch", []), message]}
        sent = await turn.text_part(entry.name, message["content"])
        summary = (sent or "(no answer)") + displayed_note(state.get("scratch", []))
        return {
            "scratch": [],
            "conversation": [answer_entry(entry.name, summary)],
        }

    async def act(state: State) -> dict[str, Any]:
        scratch = state.get("scratch", [])
        call = pending(scratch)
        if call is None:
            return {}
        if is_extra(scratch, call):
            return {"scratch": [*scratch, _reply(call, ONE_CALL)]}
        await turn.check_live()
        if _over(state, turn):
            interrupt({"reason": "tool_calls"})
            used = 0
        else:
            used = state.get("tool_calls", 0)
        name = str((call.get("function") or {}).get("name", ""))
        arguments = _arguments(call)
        seen = state.get("seen_ids", [])
        update: dict[str, Any] = {"tool_calls": used + 1}
        if arguments is None:
            return {**update, "scratch": [*scratch, _reply(call, {"error": "invalid_arguments"})]}
        if name in allowed:
            result = await turn.capability(name, arguments)
            await turn.part(
                entry.name,
                "tool",
                {
                    "capability": name,
                    "input": stored_input(arguments),
                    "outcome": "ok" if result.ok else "refused",
                    **({} if result.ok else {"code": result.code}),
                },
            )
            if result.ok:
                known = state.get("called", {}).get(entry.name, [])
                update["called"] = {
                    **state.get("called", {}),
                    entry.name: [*known, *([] if name in known else [name])],
                }
                schema = turn.specs[name].output_schema or {}
                update["seen_ids"] = sorted(ids.typed_ids(result.output, schema))
                content: Any = result.output
            else:
                content = {
                    "error": {
                        "code": result.code,
                        "message": result.message,
                        **({"errors": result.errors} if result.errors else {}),
                    }
                }
            return {**update, "scratch": [*scratch, _reply(call, content)]}
        if name in local:
            sources = state.get("called", {}).get(entry.name, [])
            reply = await _local(call, name, arguments, seen, sources)
            return {**update, "scratch": [*scratch, reply]}
        return {**update, "scratch": [*scratch, _reply(call, {"error": "unknown_tool"})]}

    async def _local(
        call: dict[str, Any],
        name: str,
        arguments: dict[str, Any],
        seen: list[str],
        sources: list[str],
    ) -> dict[str, Any]:
        try:
            if name == "navigate":
                body = turn.navigation(arguments, seen)
                await turn.part(entry.name, "navigate", body)
            elif name == "chart":
                body = turn.chart(arguments, sources)
                await turn.part(entry.name, "chart", body)
            elif name == "table":
                body = turn.table(arguments, sources)
                await turn.part(entry.name, "table", body)
            else:
                body = turn.card(arguments, seen)
                await turn.part(entry.name, "card", body)
        except RefusedError as refused:
            await turn.part(
                entry.name,
                "tool",
                {
                    "capability": name,
                    "input": stored_input(arguments),
                    "outcome": "refused",
                    "code": refused.code,
                    "local": True,
                },
            )
            code = {"show": "card_dropped", "navigate": "navigation_refused"}.get(
                name, "display_refused"
            )
            return _reply(call, {"error": {"code": code, "reason": refused.code}})
        return _reply(call, {"ok": True})

    def after_think(state: State) -> str:
        return "act" if pending(state.get("scratch", [])) else END

    def after_act(state: State) -> str:
        return "act" if pending(state.get("scratch", [])) else "think"

    graph = StateGraph(State)
    graph.add_node("begin", begin)
    graph.add_node("think", think)
    graph.add_node("act", act)
    graph.add_edge(START, "begin")
    graph.add_edge("begin", "think")
    graph.add_conditional_edges("think", after_think, {"act": "act", END: END})
    graph.add_conditional_edges("act", after_act, {"act": "act", "think": "think"})
    return graph.compile()


def build_graph(roster: Roster, turn: Turn, checkpointer: BaseCheckpointSaver[Any] | None) -> Any:
    graph = StateGraph(State)
    graph.add_node(SUPERVISOR, supervisor_node(roster, turn))
    graph.add_edge(START, SUPERVISOR)
    for entry in roster:
        graph.add_node(entry.name, specialist_graph(entry, turn))
        graph.add_edge(entry.name, SUPERVISOR)

    def pick(state: State) -> str:
        route = state.get("route")
        return END if not route else str(route["agent"])

    targets: dict[Any, Any] = {entry.name: entry.name for entry in roster}
    targets[END] = END
    graph.add_conditional_edges(SUPERVISOR, pick, targets)
    return graph.compile(checkpointer=checkpointer)
