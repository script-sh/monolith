from __future__ import annotations

from src.app.application.capabilities import CAPABILITIES
from src.app.application.capabilities.gate import is_read_only
from src.app.domain.operators.operator import RiskClass


def test_only_validate_steps_is_read_only_above_the_read_class_and_keeps_its_ceiling() -> None:
    above_read = {
        name
        for name, cls in CAPABILITIES.items()
        if is_read_only(cls) and cls.risk is not RiskClass.READ
    }

    assert above_read == {"validate_steps"}
    assert CAPABILITIES["validate_steps"].risk is RiskClass.PROPOSE
    assert not is_read_only(CAPABILITIES["generate_steps"])
