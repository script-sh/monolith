from __future__ import annotations

from datetime import timedelta
from typing import ClassVar

import pytest

from src.app.application.common.ports.task_queue import Task
from src.app.application.common.tasks import (
    DuplicateTaskKindError,
    Registration,
    TaskPolicy,
    TaskRegistry,
)


class Ping(Task):
    kind: ClassVar[str] = "test.ping"


class PingAgain(Task):
    kind: ClassVar[str] = "test.ping"


class Handler:
    async def handle(self, task: Task) -> None:
        return None


def test_the_last_attempt_has_no_wait_and_the_one_before_it_the_last_wait() -> None:
    leasing = TaskPolicy().leasing

    assert leasing.wait_after(1) == timedelta(seconds=10)
    assert leasing.wait_after(4) == timedelta(minutes=30)
    assert leasing.wait_after(5) is None


def test_more_attempts_than_waits_repeat_the_longest_wait() -> None:
    leasing = TaskPolicy(max_attempts=4, waits=(timedelta(seconds=1),)).leasing

    assert [leasing.wait_after(n) for n in (1, 3, 4)] == [
        timedelta(seconds=1),
        timedelta(seconds=1),
        None,
    ]


def test_two_handlers_for_one_kind_refuse_to_build() -> None:
    with pytest.raises(DuplicateTaskKindError):
        TaskRegistry([Registration(Ping, Handler), Registration(PingAgain, Handler)])


def test_a_payload_from_a_newer_release_with_an_extra_field_still_parses() -> None:
    assert Ping.model_validate({"added_later": 1}) == Ping()
