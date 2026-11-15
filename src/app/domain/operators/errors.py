from __future__ import annotations

from src.app.core.errors.base import ConflictError, FieldError, NotFoundError, ValidationError


class OperatorNotFoundError(NotFoundError):
    code = "operator_not_found"

    def __init__(self) -> None:
        super().__init__("No such operator.")


class OperatorKeyNotFoundError(NotFoundError):
    code = "operator_key_not_found"

    def __init__(self) -> None:
        super().__init__("No such key on this operator.")


class OperatorLimitError(ConflictError):
    code = "operator_limit"

    def __init__(self, limit: int) -> None:
        super().__init__(f"A workspace holds at most {limit} operators; revoke one first.")


class KeyLimitError(ConflictError):
    code = "key_limit"

    def __init__(self, limit: int) -> None:
        super().__init__(f"An operator holds at most {limit} live keys; revoke one first.")


class OperatorNameTakenError(ConflictError):
    code = "operator_name_taken"

    def __init__(self) -> None:
        super().__init__("Another operator of this workspace already has that name.")


class OperatorRevokedError(ConflictError):
    code = "operator_revoked"

    def __init__(self) -> None:
        super().__init__("That operator was revoked; create a new one.")


class OperatorNotPausedError(ConflictError):
    code = "operator_not_paused"

    def __init__(self) -> None:
        super().__init__("That operator is not paused.")


class OperatorKindError(ConflictError):
    code = "operator_kind"

    def __init__(self) -> None:
        super().__init__("The assistant has no keys of its own; turn it off or on instead.")


class InvalidOperatorError(ValidationError):
    code = "invalid_operator"

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self._blamed = field

    @property
    def fields(self) -> list[FieldError]:
        return [FieldError(field=self._blamed, code=self.code, message=self.message)]


class OperatorRefusedError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        bound: str | None = None,
        reason: str | None = None,
        retry_after: int | None = None,
        errors: list[dict[str, object]] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.bound = bound
        self.reason = reason
        self.retry_after = retry_after
        self.errors = errors
