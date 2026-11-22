from typing import Any, Final

from src.app.presentation.api.v1.schemas.error_schemas import ErrorResponse


def _described(description: str) -> dict[str, Any]:
    return {"model": ErrorResponse, "description": description}


Responses = dict[int | str, dict[str, Any]]

# Only what every route can genuinely answer. Listing a status a route cannot return
# would make the generated client handle a branch that never happens.
COMMON_ERRORS: Final[Responses] = {
    422: _described("The request failed validation."),
    500: _described("Something went wrong."),
}

REQUIRES_TOKEN: Final[Responses] = {401: _described("Missing, invalid or expired access token.")}
REJECTS_CREDENTIALS: Final[Responses] = {
    401: _described("The credentials or token presented were not accepted.")
}
REQUIRES_REAUTH: Final[Responses] = {
    401: _described("Missing, invalid or expired access token, or a wrong proof of ownership."),
    403: _described(
        "`reauthentication_required`: send `password`, or for an account without a password a "
        "`code`; `email_unverified` where the address must be verified first."
    ),
}
THROTTLED: Final[Responses] = {
    429: _described("Rate limited; retry after the Retry-After header."),
    503: _described("A dependency the throttle needs is unavailable."),
}
PAYMENT_REQUIRED: Final[Responses] = {
    402: _described("The workspace's own model provider has no funds left.")
}
CONFLICTS: Final[Responses] = {409: _described("A field is already taken.")}
MAY_BE_MISSING: Final[Responses] = {404: _described("No such resource.")}
# 403 rather than 404 on the owner-facing API: the caller is a known actor, so hiding
# existence buys nothing and would make "deleted" and "not yours" the same answer. The pull
# endpoint will do the opposite, because there a 403 would confirm the URL names something.
FORBIDDEN: Final[Responses] = {403: _described("This resource belongs to someone else.")}
TOO_LARGE: Final[Responses] = {
    413: _described("The request body exceeds the size limit; no field is named.")
}
