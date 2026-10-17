"""The CAS batch must be inserted in ascending hash order.

Two transactions inserting overlapping sets in different orders take PostgreSQL's
speculative-insertion locks in different orders and can deadlock. A total order on the key
removes the cycle - but the window is microseconds wide, so a concurrency test cannot be
relied on to reproduce it: removing the sort leaves such a test green. This asserts the
ordering itself, which is the property that actually prevents the deadlock.
"""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import Select

from src.app.domain.steps.errors.step_errors import ModuleNotRegisteredError
from src.app.domain.steps.payloads.modules import PackagePayload, RawShellPayload
from src.app.domain.steps.services.step_factory import CanonicalStep, canonical_step
from src.app.infrastructure.persistence.sqlalchemy.repositories.step_repository import (
    SqlAlchemyStepRepository,
)


class _Result:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    def all(self) -> list[tuple[Any, ...]]:
        return self._rows


class _RecordingSession:
    """Records what the repository asked the database to do, without a database."""

    def __init__(self, modules: dict[str, int]) -> None:
        self._modules = modules
        self.statements: list[Any] = []

    async def execute(self, statement: Any) -> _Result:
        self.statements.append(statement)
        if isinstance(statement, Select):
            return _Result([(id_, name) for name, id_ in self._modules.items()])
        return _Result([])


def _inserted_hashes(session: _RecordingSession) -> list[str]:
    # The default dialect is enough: row order survives into the bound parameter names,
    # which is the only thing being asserted.
    compiled = session.statements[-1].compile()
    ordered = sorted(
        (key for key in compiled.params if key.startswith("hash_id_m")),
        key=lambda key: int(key.removeprefix("hash_id_m")),
    )
    return [compiled.params[key] for key in ordered]


def _steps() -> list[CanonicalStep]:
    return [
        canonical_step(PackagePayload(module="package", name=name))
        for name in ("zlib", "nginx", "curl", "apache2")
    ]


async def test_the_batch_is_inserted_in_ascending_hash_order() -> None:
    steps = _steps()
    session = _RecordingSession({"package": 1})

    await SqlAlchemyStepRepository(session).store_all(steps)  # type: ignore[arg-type]

    inserted = _inserted_hashes(session)
    assert inserted == sorted(inserted)
    assert set(inserted) == {step.hash_id.value for step in steps}


async def test_a_repeated_step_is_sent_once() -> None:
    """One version may legitimately run the same step twice, so the batch can contain
    duplicates - but sending a hash twice in one statement is a self-conflict."""
    repeated = canonical_step(PackagePayload(module="package", name="curl"))
    session = _RecordingSession({"package": 1})

    await SqlAlchemyStepRepository(session).store_all([repeated, repeated])  # type: ignore[arg-type]

    assert _inserted_hashes(session) == [repeated.hash_id.value]


async def test_a_module_missing_from_the_table_is_loud() -> None:
    """The enum and the seed disagreeing is a deployment defect, not caller input. Resolving
    module ids inline would instead insert zero rows and surface later as a foreign-key
    violation naming the wrong thing."""
    session = _RecordingSession({"package": 1})

    with pytest.raises(ModuleNotRegisteredError):
        await SqlAlchemyStepRepository(session).store_all(  # type: ignore[arg-type]
            [canonical_step(RawShellPayload(module="raw_shell", script="echo hi\n"))]
        )
