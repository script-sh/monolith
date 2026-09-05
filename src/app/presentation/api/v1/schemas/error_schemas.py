from pydantic import BaseModel


class FieldErrorResponse(BaseModel):
    field: str
    code: str
    message: str


class ErrorBody(BaseModel):
    code: str
    message: str
    fields: list[FieldErrorResponse] | None = None


class ErrorResponse(BaseModel):
    """Declared so the generated client has a type for failures, not only successes."""

    error: ErrorBody
