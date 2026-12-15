import re
from typing import Final

PARTITION: Final = re.compile(
    r"^(operator_events|ai_usage|messages|machine_metrics_5m)_\d{4}_\d{2}$|^machine_metrics_\d{8}$"
)
EXPRESSION_INDEXES: Final = frozenset({"uq_jobs_queued_inspect"})
CHECKPOINT: Final = re.compile(r"^checkpoint(s|_blobs|_writes|_migrations)$")


def include_object(
    _object: object, name: str | None, type_: str, _reflected: bool, _compare_to: object
) -> bool:
    if type_ == "index" and name in EXPRESSION_INDEXES:
        return False
    if type_ != "table" or name is None:
        return True
    return not (PARTITION.match(name) or CHECKPOINT.match(name))
