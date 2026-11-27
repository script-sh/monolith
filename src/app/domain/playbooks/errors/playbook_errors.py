from src.app.core.errors.base import ConflictError, NotFoundError, ValidationError


class PlaybookNotFoundError(NotFoundError):
    code = "playbook_not_found"

    def __init__(self) -> None:
        super().__init__("No such playbook.")


class VersionNotFoundError(NotFoundError):
    code = "version_not_found"

    def __init__(self) -> None:
        super().__init__("No such version.")


class VersionUnchangedError(ConflictError):
    """Refusing beats minting an empty history entry from a double-clicked save, and beats
    returning the existing version, which would leave the client unable to tell a save from
    nothing-to-save."""

    code = "version_unchanged"

    def __init__(self) -> None:
        super().__init__("This version is identical to the current one.")


class EmptyVersionError(ValidationError):
    code = "empty_version"
    field = "steps"

    def __init__(self) -> None:
        super().__init__("A version must contain at least one step.")


class TooManyStepsError(ValidationError):
    code = "too_many_steps"
    field = "steps"

    def __init__(self, limit: int) -> None:
        super().__init__(f"A version may contain at most {limit} steps.")


class StepPayloadTooLargeError(ValidationError):
    code = "step_payload_too_large"
    field = "steps"

    def __init__(self, limit: int) -> None:
        super().__init__(f"A step payload may not exceed {limit} bytes once canonicalised.")


class InvalidOsTargetError(ValidationError):
    code = "invalid_os_target"
    field = "os_target"


class InvalidPlaybookTitleError(ValidationError):
    code = "invalid_playbook_title"
    field = "title"


class ConfirmationMismatchError(ValidationError):
    """Deleting revokes every version of the playbook, so the pull URLs die permanently and
    there is no undo. Typing the title back is the cheapest proof that was intended."""

    code = "confirmation_mismatch"
    field = "confirm_title"

    def __init__(self) -> None:
        super().__init__("The confirmation does not match the playbook title.")


class InvalidCidrError(ValidationError):
    code = "invalid_cidr"
    field = "cidr"


class IpRuleExistsError(ConflictError):
    code = "ip_rule_exists"

    def __init__(self) -> None:
        super().__init__("This playbook already has that rule.")


class IpRuleLimitError(ConflictError):
    code = "ip_rule_limit"

    def __init__(self, limit: int) -> None:
        super().__init__(f"A playbook may have at most {limit} IP rules.")


class IpRuleNotFoundError(NotFoundError):
    code = "ip_rule_not_found"

    def __init__(self) -> None:
        super().__init__("No such rule on this playbook.")


class VersionNotCompiledError(ConflictError):
    """A version minted before the gate existed has no stored script, so there is nothing to
    show - the same reason `/pull` answers 409 for it."""

    code = "version_not_compiled"

    def __init__(self) -> None:
        super().__init__("This version predates the safety checks; republish it to compile it.")


class VersionRevokedError(ConflictError):
    """ROLLBACK_SPEC B3: revoking is a kill switch, and one click must not undo it."""

    code = "version_revoked"

    def __init__(self) -> None:
        super().__init__("That version was revoked; copy its steps into a new edit instead.")


class InvalidTagError(ValidationError):
    code = "invalid_tag"
    field = "tags"


class TooManyTagsError(ValidationError):
    code = "too_many_tags"
    field = "tags"

    def __init__(self, limit: int) -> None:
        super().__init__(f"A playbook may have at most {limit} tags.")


class ShortIdNotFoundError(NotFoundError):
    code = "short_id_not_found"

    def __init__(self) -> None:
        super().__init__("No playbook or version you can read has this short id.")
