from src.app.core.errors.base import ConflictError, ForbiddenError, NotFoundError, ValidationError


class InvalidWorkspaceNameError(ValidationError):
    code = "invalid_workspace_name"
    field = "name"


class InvalidRoleError(ValidationError):
    code = "invalid_role"
    field = "role"


class WorkspaceNotFoundError(NotFoundError):
    code = "workspace_not_found"

    def __init__(self) -> None:
        super().__init__("No such workspace.")


class MemberNotFoundError(NotFoundError):
    code = "member_not_found"

    def __init__(self) -> None:
        super().__init__("No such member.")


class InvitationNotFoundError(NotFoundError):
    """One answer for unknown, expired, used and revoked: a token is either good or it is not."""

    code = "invitation_not_found"

    def __init__(self) -> None:
        super().__init__("This invitation is not valid.")


class InvitationMismatchError(ForbiddenError):
    code = "invitation_mismatch"

    def __init__(self) -> None:
        super().__init__(
            "This invitation was sent to a different address. Sign in with that address, "
            "verified, to accept it."
        )


class PersonalWorkspaceError(ConflictError):
    code = "personal_workspace"

    def __init__(self) -> None:
        super().__init__("A personal workspace cannot be shared, renamed or deleted.")


class LastOwnerError(ConflictError):
    code = "last_owner"

    def __init__(self, subject: str = "team") -> None:
        super().__init__(f"A {subject} must keep at least one owner.")


class SoleOwnerError(ConflictError):
    code = "sole_owner"

    def __init__(self) -> None:
        super().__init__(
            "You are the only owner of a team with other members. Make someone else "
            "an owner or delete the team first."
        )


class AlreadyMemberError(ConflictError):
    code = "already_member"

    def __init__(self) -> None:
        super().__init__("This address already belongs to a member.")


class WorkspaceLimitError(ConflictError):
    code = "workspace_limit"

    def __init__(self, limit: int) -> None:
        super().__init__(f"You may own at most {limit} teams.")


class InvitationLimitError(ConflictError):
    code = "invitation_limit"

    def __init__(self, limit: str, subject: str = "team") -> None:
        super().__init__(f"This {subject} has reached its limit of {limit}.")


class InvalidMachineTokenNameError(ValidationError):
    code = "invalid_token_name"
    field = "name"


class InvalidTokenScopeError(ValidationError):
    """A chosen playbook that is not in the workspace, or an expiry outside the allowed range."""

    code = "invalid_token_scope"


class MachineTokenLimitError(ConflictError):
    code = "token_limit"

    def __init__(self, limit: int) -> None:
        super().__init__(f"A workspace may have at most {limit} active machine tokens.")


class MachineTokenNotFoundError(NotFoundError):
    code = "token_not_found"

    def __init__(self) -> None:
        super().__init__("No such active token.")


class InvalidPolicyError(ValidationError):
    code = "invalid_policy"


class FourEyesQuorumError(ConflictError):
    """FOUR_EYES_SPEC F1, F2: four-eyes needs two people who may approve."""

    code = "four_eyes_quorum"

    def __init__(self) -> None:
        super().__init__("Four-eyes approval needs at least two admins or owners.")


class OrganizationNotFoundError(NotFoundError):
    code = "organization_not_found"

    def __init__(self) -> None:
        super().__init__("No such organisation.")


class OrganizationDeletedError(ConflictError):
    code = "organization_deleted"

    def __init__(self) -> None:
        super().__init__("Restore the organisation first.")


class OrganizationLimitError(ConflictError):
    code = "organization_limit"

    def __init__(self, limit: int) -> None:
        super().__init__(f"You may own at most {limit} organisations.")


class OrganizationTeamLimitError(ConflictError):
    code = "organization_team_limit"

    def __init__(self, limit: int) -> None:
        super().__init__(f"An organisation may have at most {limit} teams.")


class OrganizationManagedError(ConflictError):
    """A team inside an organisation takes its people from the organisation, not by email."""

    code = "organization_managed"

    def __init__(self) -> None:
        super().__init__("This team belongs to an organisation, which manages how people join it.")


class OrganizationRequiredError(ConflictError):
    code = "organization_required"

    def __init__(self) -> None:
        super().__init__("Only a team inside an organisation can add members this way.")


class NotOrganizationMemberError(ConflictError):
    code = "not_organization_member"

    def __init__(self) -> None:
        super().__init__("Add this person to the organisation first.")


class TeamInOrganizationError(ConflictError):
    code = "team_in_organization"

    def __init__(self) -> None:
        super().__init__("This team already belongs to an organisation.")


class TeamWithoutOwnerError(ConflictError):
    code = "team_without_owner"

    def __init__(self) -> None:
        super().__init__("Grant this team an owner before detaching it.")
