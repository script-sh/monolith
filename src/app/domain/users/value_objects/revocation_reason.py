from enum import StrEnum


class RevocationReason(StrEnum):
    """Why a refresh token was revoked, so a benign revocation is not read as theft.

    LOGOUT covers every deliberate end of a session - signing out, revoking a device,
    changing a password, deactivating - because they classify identically.
    """

    ROTATED = "rotated"
    LOGOUT = "logout"
    REPLAY = "replay"
