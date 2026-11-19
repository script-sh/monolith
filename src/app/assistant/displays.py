from __future__ import annotations

import math
from typing import Any, Final

from src.app.assistant.destinations import RefusedError
from src.app.assistant.links import clean_text

MAX_SUGGESTIONS: Final = 3
MIN_SUGGESTION: Final = 3
MAX_SUGGESTION: Final = 80
MAX_LABEL: Final = 80
MAX_SERIES: Final = 6
MAX_POINTS: Final = 200
MAX_COLUMNS: Final = 12
MAX_ROWS: Final = 100
MAX_CELL: Final = 200
CHART_KINDS: Final = ("bar", "line", "area", "pie")


def suggestions(raw: object) -> list[str]:
    if not isinstance(raw, list):
        return []
    items: list[str] = []
    for entry in raw:
        if not isinstance(entry, str):
            continue
        cleaned = " ".join(clean_text(entry).split())
        if MIN_SUGGESTION <= len(cleaned) <= MAX_SUGGESTION and cleaned not in items:
            items.append(cleaned)
    return items[:MAX_SUGGESTIONS]


def _label(name: str, value: object, limit: int = MAX_LABEL) -> str:
    if not isinstance(value, str):
        raise RefusedError("invalid_display", f"{name} must be a string")
    cleaned = clean_text(value).strip()
    if not cleaned or len(cleaned) > limit:
        raise RefusedError("invalid_display", f"{name} must be 1 to {limit} characters")
    return cleaned


def _number(name: str, value: object) -> int | float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise RefusedError("invalid_display", f"{name} must be a finite number")
    return value


def _list(name: str, value: object, limit: int) -> list[Any]:
    if not isinstance(value, list) or not value or len(value) > limit:
        raise RefusedError("invalid_display", f"{name} must be a list of 1 to {limit}")
    return value


def _sourced(sources: list[str]) -> list[str]:
    if not sources:
        raise RefusedError("no_data_read", "call a tool and read data before drawing it")
    return list(sources)


def chart(arguments: dict[str, Any], sources: list[str]) -> dict[str, Any]:
    kind = arguments.get("kind")
    if kind not in CHART_KINDS:
        raise RefusedError("invalid_display", f"kind is one of {list(CHART_KINDS)}")
    known = _sourced(sources)
    title = _label("title", arguments.get("title"))
    unit = arguments.get("unit")
    labels = [_label("x", item) for item in _list("x", arguments.get("x"), MAX_POINTS)]
    drawn: list[dict[str, Any]] = []
    for entry in _list("series", arguments.get("series"), MAX_SERIES):
        if not isinstance(entry, dict):
            raise RefusedError("invalid_display", "a series must be an object")
        values = entry.get("values")
        if not isinstance(values, list) or len(values) != len(labels):
            raise RefusedError("invalid_display", "every series needs one value per x")
        drawn.append(
            {
                "name": _label("series name", entry.get("name")),
                "values": [_number("values", item) for item in values],
            }
        )
    if kind == "pie" and len(drawn) != 1:
        raise RefusedError("invalid_display", "a pie takes exactly one series")
    body: dict[str, Any] = {"kind": kind, "title": title, "x": labels, "series": drawn}
    if unit is not None:
        body["unit"] = _label("unit", unit)
    return {**body, "sources": known}


def table(arguments: dict[str, Any], sources: list[str]) -> dict[str, Any]:
    known = _sourced(sources)
    columns = [
        _label("column", item) for item in _list("columns", arguments.get("columns"), MAX_COLUMNS)
    ]
    rows: list[list[str | int | float]] = []
    for row in _list("rows", arguments.get("rows"), MAX_ROWS):
        if not isinstance(row, list) or len(row) != len(columns):
            raise RefusedError("invalid_display", "every row needs one cell per column")
        rows.append(
            [
                _label("cell", cell, MAX_CELL) if isinstance(cell, str) else _number("cell", cell)
                for cell in row
            ]
        )
    return {"columns": columns, "rows": rows, "sources": known}
