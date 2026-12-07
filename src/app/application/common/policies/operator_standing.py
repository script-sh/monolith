from __future__ import annotations

from typing import TYPE_CHECKING

from src.app.application.common.policies.access_policy import Permission, allows
from src.app.domain.assistant.access_mode import AccessMode
from src.app.domain.operators.errors import OperatorRefusedError
from src.app.domain.operators.operator import OperatorKind, OperatorState, RiskClass

if TYPE_CHECKING:
    from src.app.application.common.ports.assistant_sessions import LiveSession
    from src.app.domain.operators.operator import Operator

ACTIVE_STATE = "active"


def session_cap(session: LiveSession) -> RiskClass:
    if session.access_mode is AccessMode.READ:
        return RiskClass.READ
    return RiskClass.PROPOSE if allows(session.role, Permission.EDIT) else RiskClass.READ


def standing(
    operator: Operator, frozen: bool, session: LiveSession | None
) -> OperatorRefusedError | None:
    if frozen:
        return OperatorRefusedError(
            "workspace_frozen", "Every operator of this workspace is frozen by an admin."
        )
    if operator.state is OperatorState.PAUSED:
        return OperatorRefusedError("operator_paused", "This operator is paused by an admin.")
    if operator.kind is OperatorKind.ASSISTANT and (
        session is None
        or session.workspace_id != operator.workspace_id
        or session.operator_id != operator.id
        or session.state != ACTIVE_STATE
        or session.stop_requested
    ):
        return OperatorRefusedError(
            "session_required",
            "The assistant acts only inside an active chat of this workspace.",
            bound="session",
        )
    return None
