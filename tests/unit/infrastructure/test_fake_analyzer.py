from __future__ import annotations

from typing import Any

import pytest

from src.app.application.common.ports.version_analyzer import AnalysisRequest
from src.app.infrastructure.generation.fake_analyzer import FakeVersionAnalyzer


def shell(script: str) -> dict[str, Any]:
    return {"module": "raw_shell", "script": script}


@pytest.mark.parametrize(
    ("step", "expected"),
    [
        (
            {
                "module": "line_in_file",
                "path": "/etc/ssh/sshd_config",
                "line": "PermitRootLogin yes",
            },
            ("high", "privilege"),
        ),
        ({"module": "user", "name": "ci", "groups": ["docker"]}, ("medium", "privilege")),
    ],
)
async def test_each_rule_fires_on_what_it_names(
    step: dict[str, Any], expected: tuple[str, str]
) -> None:
    answer = await FakeVersionAnalyzer().analyze(
        AnalysisRequest(targets=("ubuntu",), context={}, steps=(step,))
    )

    assert (0, *expected) in [(f.step_index, f.severity, f.category) for f in answer.findings]


async def test_the_verdict_is_the_worst_finding() -> None:
    answer = await FakeVersionAnalyzer().analyze(
        AnalysisRequest(
            targets=("ubuntu",),
            context={},
            steps=({"module": "package", "name": "x", "state": "absent"}, shell("rm -rf /")),
        )
    )

    assert (answer.verdict, answer.risk_score) == ("critical", 95)


async def test_notes_are_not_counted_as_concerns() -> None:
    answer = await FakeVersionAnalyzer().analyze(
        AnalysisRequest(
            targets=("ubuntu",),
            context={},
            steps=({"module": "service", "name": "nginx", "state": "started", "enabled": True},),
        )
    )

    assert answer.verdict == "info"
    assert answer.summary.startswith("Nothing in 1 step(s) matched a known risk. 1 note(s)")
