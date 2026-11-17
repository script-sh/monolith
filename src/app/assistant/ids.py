from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from collections.abc import Mapping

MAX_DEPTH: Final = 16


def normalized(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return None


def typed_ids(value: Any, schema: Mapping[str, Any]) -> set[str]:
    return _walk(value, schema, schema.get("$defs") or {}, 0)


def _walk(value: Any, schema: Any, defs: Mapping[str, Any], depth: int) -> set[str]:
    if depth > MAX_DEPTH or not isinstance(schema, dict):
        return set()
    reference = schema.get("$ref")
    if isinstance(reference, str):
        return _walk(value, defs.get(reference.rsplit("/", 1)[-1]), defs, depth + 1)
    found: set[str] = set()
    for combinator in ("anyOf", "oneOf", "allOf"):
        for branch in schema.get(combinator) or ():
            found |= _walk(value, branch, defs, depth + 1)
    if isinstance(value, str):
        if schema.get("format") == "uuid" and (parsed := normalized(value)) is not None:
            found.add(parsed)
    elif isinstance(value, list):
        for item in value:
            found |= _walk(item, schema.get("items"), defs, depth + 1)
    elif isinstance(value, dict):
        properties = schema.get("properties") or {}
        extra = schema.get("additionalProperties")
        for name, item in value.items():
            if name in properties:
                found |= _walk(item, properties[name], defs, depth + 1)
            elif isinstance(extra, dict):
                found |= _walk(item, extra, defs, depth + 1)
    return found
