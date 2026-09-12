from src.app.core.errors.base import AppError, ValidationError


class InvalidStepHashError(ValidationError):
    """A type invariant, not an input rule: no endpoint accepts a hash, and a StepHash is
    only ever built from a sha256 hexdigest or from the stored column. Unreachable from
    user input, so it is deliberately absent from the frontend-facing error list."""

    code = "invalid_step_hash"


class AmbiguousPayloadKeysError(ValidationError):
    """Two keys in one mapping that are equal after NFC, which would mean silently dropping
    one of them. Structurally unreachable for every schema shipped today - all payload field
    names are fixed ASCII and env keys are constrained to ASCII - so this guards the
    free-form maps future modules will have."""

    code = "ambiguous_payload_keys"
    field = "steps"

    def __init__(self) -> None:
        super().__init__("Two keys in this payload are indistinguishable after normalisation.")


class ModuleNotRegisteredError(AppError):
    """A module the code knows and the database does not: a deployment defect, never input,
    so it must be loud rather than a 422 blamed on the caller."""

    def __init__(self, module: str) -> None:
        super().__init__(f"Module {module!r} has no row in the modules table.")
