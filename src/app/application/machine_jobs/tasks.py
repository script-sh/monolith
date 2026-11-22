from __future__ import annotations

import uuid
from typing import ClassVar

from src.app.application.common.ports.task_queue import Task


class SignChecksTask(Task):
    """An operator's drift check rows, inserted unsigned by `mcp`: the worker re-checks them from
    the database and signs or cancels each (`OPERATORS_SPEC.md`, SIGNING_V2 V3)."""

    kind: ClassVar[str] = "machine_jobs.sign_checks"

    job_ids: list[uuid.UUID]
    key_id: uuid.UUID
    session_id: uuid.UUID | None = None
