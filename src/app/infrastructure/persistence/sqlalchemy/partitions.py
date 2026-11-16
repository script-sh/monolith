import re
from typing import Final

PARTITION: Final = re.compile(r"^(operator_events|ai_usage|messages)_\d{4}_\d{2}$")


def include_object(
    _object: object, name: str | None, type_: str, _reflected: bool, _compare_to: object
) -> bool:
    return not (type_ == "table" and name is not None and PARTITION.match(name))
