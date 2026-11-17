from __future__ import annotations

from typing import Any

from src.app.application.capabilities import CAPABILITIES

ID_NAMES = ("id",)


def is_id_name(name: str) -> bool:
    return name in ID_NAMES or name.endswith(("_id", "_ids"))


def declares_uuid(schema: dict[str, Any], definitions: dict[str, Any]) -> bool:
    if "$ref" in schema:
        return declares_uuid(definitions[schema["$ref"].rsplit("/", 1)[-1]], definitions)
    if schema.get("format") == "uuid":
        return True
    if schema.get("type") == "array":
        return declares_uuid(schema.get("items", {}), definitions)
    options = schema.get("anyOf") or schema.get("oneOf")
    if options:
        return all(
            option.get("type") == "null" or declares_uuid(option, definitions) for option in options
        )
    return False


def untyped_ids(schema: dict[str, Any], definitions: dict[str, Any], path: str) -> list[str]:
    found: list[str] = []
    if "$ref" in schema:
        return untyped_ids(definitions[schema["$ref"].rsplit("/", 1)[-1]], definitions, path)
    for name, field in schema.get("properties", {}).items():
        if is_id_name(name) and not declares_uuid(field, definitions):
            found.append(f"{path}.{name}")
        found.extend(untyped_ids(field, definitions, f"{path}.{name}"))
    if schema.get("type") == "array":
        found.extend(untyped_ids(schema.get("items", {}), definitions, f"{path}[]"))
    for option in schema.get("anyOf", []):
        found.extend(untyped_ids(option, definitions, path))
    return found


def test_every_id_a_capability_outputs_is_typed_as_one() -> None:
    untyped: list[str] = []
    for name, capability in CAPABILITIES.items():
        schema = capability.output_model.model_json_schema()
        untyped.extend(untyped_ids(schema, schema.get("$defs", {}), name))

    assert untyped == [], f"untyped ids in capability outputs: {untyped}"
