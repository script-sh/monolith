"""`GET /pull/{id}` and `GET /r/{short}` - the endpoints whose client is a shell.

Everything unusual about this router follows from one fact: the body is piped into `bash`. No
response it produces is JSON, not even for an error, and no exception reaches the app-global
handlers, which always answer JSON. Every error body is a sequence of `#` comments, so a
pipeline that ignores the status code does nothing at all rather than something unpredictable.

One residual, named in the spec rather than hidden: a method outside the seven declared below -
`TRACE`, `PROPFIND`, an extension verb - partial-matches in Starlette and raises its own 405,
which the global handler answers as JSON. Reaching it means deliberately sending a
non-standard verb and piping the result to a shell.

Emitting an executable error body - a shebang and an `exit 1` - was considered and rejected: an
error path is the last place to start executing content.
"""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import Any, Final
from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Request, Response
from fastapi.responses import PlainTextResponse
from fastapi.routing import APIRoute

from src.app.application.playbooks.services.version_holds import Hold
from src.app.application.playbooks.use_cases.pull_script import (
    AwaitingApprovalError,
    LinkCounterUnavailableError,
    LinkExpiredError,
    LinkUsedUpError,
    PullScript,
    ScriptHeldError,
    ScriptNotCompiledError,
    ScriptRevokedError,
    VersionRejectedError,
)
from src.app.application.playbooks.use_cases.run_history import RecordRun
from src.app.application.playbooks.use_cases.sign_script import (
    NotSignedError,
    SigningDisabledError,
    SignScript,
)
from src.app.core.config.settings import Settings
from src.app.core.errors.base import NotFoundError, TooManyRequestsError
from src.app.core.logging.logger import get_logger
from src.app.domain.packages.advisories import parse_packages
from src.app.domain.playbooks.entities.playbook_version import MAX_STEPS_PER_VERSION
from src.app.domain.playbooks.errors.playbook_errors import VersionNotFoundError
from src.app.domain.playbooks.value_objects.identifiers import VersionId
from src.app.domain.playbooks.value_objects.run_report import (
    InvalidRunReportError,
    RunReport,
    RunStatus,
    parse_steps,
)
from src.app.domain.playbooks.value_objects.short_id import ShortId
from src.app.presentation.api.client_ip import resolve_client_ip

logger = get_logger(__name__)

# Registered for every method rather than for GET and HEAD alone. Declaring a method list is
# exactly what makes Starlette raise HTTPException(405) for anything outside it, and that
# exception reaches the global handler, which answers JSON.
_METHODS: Final = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]

_SCRIPT_TYPE: Final = "text/x-shellscript; charset=utf-8"
_COMMENT_TYPE: Final = "text/plain; charset=utf-8"


class PullRoute(APIRoute):
    """The guard, installed where a decorator cannot reach.

    A `try/except` inside the handler body runs *inside* dishka's `inject` and after FastAPI
    has solved the parameters, so a container failure or a validation error would still escape
    to the app-global handlers - which answer `JSONResponse`, into a shell. Overriding the
    route handler wraps all of it.
    """

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handle = super().get_route_handler()

        async def guarded(request: Request) -> Response:
            try:
                return await handle(request)
            except Exception:
                logger.exception("Unhandled error while serving a pull")
                return _comment(500, "something went wrong on our side.")

        return guarded


# No redirect_slashes here: setting it does nothing once these routes are included in the
# parent router, and it is not needed - the catch-all at the bottom of this module matches
# `/pull/<id>/` before any redirect would happen and answers the commented 404.
router = APIRouter(route_class=PullRoute)


def _comment(status_code: int, message: str) -> PlainTextResponse:
    return PlainTextResponse(
        f"# script.sh: {message}\n",
        status_code=status_code,
        media_type=_COMMENT_TYPE,
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


_REFUSALS: Final = (
    VersionNotFoundError,
    NotFoundError,
    ScriptRevokedError,
    AwaitingApprovalError,
    VersionRejectedError,
    LinkExpiredError,
    LinkUsedUpError,
    LinkCounterUnavailableError,
    ScriptHeldError,
    ScriptNotCompiledError,
    TooManyRequestsError,
)


def _refusal(refused: Exception) -> PlainTextResponse:
    """Every way `PullScript` refuses, answered once for the script and its signature alike."""
    match refused:
        case ScriptRevokedError():
            return _comment(410, "this version was revoked and is no longer served.")
        case AwaitingApprovalError():
            return _comment(404, "this version is awaiting approval by an admin.")
        case VersionRejectedError():
            return _comment(410, "this version was rejected and is never served.")
        case LinkExpiredError():
            return _comment(410, "this link has expired.")
        case LinkUsedUpError():
            return _comment(410, "this link has been used up.")
        case LinkCounterUnavailableError():
            return _comment(503, "this link's uses could not be counted; try again shortly.")
        case ScriptHeldError(hold=hold):
            return _comment(403, _held_message(hold))
        case ScriptNotCompiledError():
            return _comment(
                409, "this version predates the safety checks; republish it to make it available."
            )
        case TooManyRequestsError(retry_after_seconds=seconds):
            return _comment(429, f"too many requests; retry in {seconds}s.")
        case _:
            return _comment(404, "no script at this address.")


def _served_headers(etag: str, *, pinned: bool) -> dict[str, str]:
    return {
        # A pinned link's bytes never change, but its *authorisation* can: `public` would let a
        # shared cache keep serving a playbook that has since been made private. `no-cache`
        # stores but revalidates, so a revocation takes effect on the next request while a
        # repeat fetch still costs only a 304.
        "Cache-Control": "private, no-cache" if pinned else "no-store",
        "ETag": etag,
        "X-Content-Type-Options": "nosniff",
    }


def _held_message(hold: Hold) -> str:
    """Names the rule, never more: whoever reads it could already pull the script (P7)."""
    if hold.reason == "policy":
        broken = "; ".join(
            f"{violation.rule.kind.value} {violation.rule.value} (step {violation.step_index + 1})"
            for violation in hold.violations[:5]
        )
        return f"this organisation's policy does not allow this version: {broken}."
    verdict = "" if hold.verdict is None else f" rated it {hold.verdict.value}"
    return f"this version is held: its safety review{verdict}. An admin can release it."


def _held_hash(request: Request) -> str | None:
    """The content hash inside the client's `If-None-Match`, for the audit to mark a 304."""
    held = request.headers.get("if-none-match", "")
    return held[1:-1] if len(held) > 2 and held[0] == held[-1] == '"' else None


def _bearer(request: Request) -> str | None:
    """The access token, from the header only - never a query string, which ends up in logs,
    shell history and proxies (ACCESS_TOKENS_SPEC T3)."""
    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    return value.strip() or None if scheme.lower() == "bearer" else None


@router.api_route("/pull/{raw_id}", methods=_METHODS, include_in_schema=False)
@inject
async def pull(
    request: Request,
    raw_id: str,
    pull_script: FromDishka[PullScript],
    settings: FromDishka[Settings],
) -> Response:
    """`raw_id` is a `str`, deliberately. A `UUID` annotation would move the parsing into
    FastAPI's parameter solving, which raises before this function runs and answers JSON - so a
    copy-pasted link that lost one character would pipe `{"error": …}` into a shell.

    It may be a version or playbook uuid, or either one's short id: `PullScript` resolves all
    four and runs the same checks after.
    """
    return await _serve(request, raw_id, pull_script, settings, bearer=_bearer(request))


@router.api_route("/r/{short}", methods=_METHODS, include_in_schema=False)
@inject
async def short_link(
    request: Request,
    short: str,
    pull_script: FromDishka[PullScript],
    settings: FromDishka[Settings],
) -> Response:
    """`curl -fsSL …/r/<short> | sh`: the public short link. Anonymous only - an
    `Authorization` header is ignored, so a private playbook answers the plain 404 here exactly
    as `/pull` answers it without a credential - and a short id only, so this is never a second
    spelling of a uuid link. Everything else is `/pull`'s path, unchanged."""
    if not ShortId.is_well_formed(short):
        return _comment(404, "no script at this address.")
    return await _serve(request, short, pull_script, settings, bearer=None)


async def _serve(
    request: Request,
    raw_id: str,
    pull_script: PullScript,
    settings: Settings,
    *,
    bearer: str | None,
) -> Response:
    if request.method not in {"GET", "HEAD"}:
        return _comment(405, "only GET is supported here.")

    client_ip = resolve_client_ip(request, settings.platform.trusted_proxy_hops)

    try:
        pulled = await pull_script.execute(
            raw_id,
            client_ip=client_ip,
            count=request.method == "GET",
            bearer=bearer,
            user_agent=request.headers.get("user-agent"),
            cached_hash=_held_hash(request),
        )
    except _REFUSALS as refused:
        return _refusal(refused)

    etag = f'"{pulled.content_hash}"'
    headers = _served_headers(etag, pinned=pulled.pinned)

    if request.headers.get("if-none-match") == etag:
        # Last, never earlier: comparing the ETag before the revocation and visibility checks
        # would hand a cached client a 304 forever for a script it may no longer pull.
        return Response(status_code=304, headers=headers)

    return Response(content=pulled.script, media_type=_SCRIPT_TYPE, headers=headers)


def _report_from(raw_id: str, request: Request, client_ip: str | None) -> RunReport | None:
    """Parsed by hand for the same reason as the pull id: a typed parameter that fails to parse
    answers JSON from the global handler. Anything malformed is one commented 400."""
    query = request.query_params
    try:
        os = query.get("os") or None
        return RunReport(
            version_id=VersionId(UUID(raw_id)),
            status=RunStatus(query.get("status", "")),
            step=int(query.get("step", "")),
            total=int(query.get("total", "")),
            exit_code=int(query.get("exit", "")),
            seconds=int(query.get("seconds", "")),
            os=os,
            client_ip=client_ip,
            drifted=parse_steps(query.get("drifted", "")),
            unchecked=parse_steps(query.get("unchecked", "")),
            packages=parse_packages(query.get("packages", ""), MAX_STEPS_PER_VERSION),
        )
    except ValueError, InvalidRunReportError:
        return None


@router.api_route("/pull/{raw_id}/runs", methods=_METHODS, include_in_schema=False)
@inject
async def report_run(
    request: Request,
    raw_id: str,
    record: FromDishka[RecordRun],
    settings: FromDishka[Settings],
) -> Response:
    """A compiled script posts its own outcome here when `SCRIPTSH_REPORT` is set
    (`RUN_HISTORY_SPEC.md`). Its client discards the body, but the rule of this router holds
    anyway: nothing here answers JSON."""
    if request.method != "POST":
        return _comment(405, "only POST is supported here.")
    client_ip = resolve_client_ip(request, settings.platform.trusted_proxy_hops)
    report = _report_from(raw_id, request, client_ip)
    if report is None:
        return _comment(400, "malformed run report.")
    try:
        await record.execute(report, bearer=_bearer(request))
    except NotFoundError:
        return _comment(404, "no script at this address.")
    except TooManyRequestsError as throttled:
        return _comment(429, f"too many reports; retry in {throttled.retry_after_seconds}s.")
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.api_route("/pull/{raw_id}/signature", methods=_METHODS, include_in_schema=False)
@inject
async def signature(
    request: Request,
    raw_id: str,
    sign_script: FromDishka[SignScript],
    settings: FromDishka[Settings],
) -> Response:
    """The script's minisign signature (`SIGNED_SCRIPTS_SPEC.md` S5): the checks of a `HEAD` of
    the link, so it is exactly as private as the script and never spends a use."""
    return await _sign(request, raw_id, sign_script, settings, bearer=_bearer(request))


@router.api_route("/r/{short}/signature", methods=_METHODS, include_in_schema=False)
@inject
async def short_link_signature(
    request: Request,
    short: str,
    sign_script: FromDishka[SignScript],
    settings: FromDishka[Settings],
) -> Response:
    """The signature of `/r/<short>`, anonymous like it."""
    if not ShortId.is_well_formed(short):
        return _comment(404, "no script at this address.")
    return await _sign(request, short, sign_script, settings, bearer=None)


async def _sign(
    request: Request,
    raw_id: str,
    sign_script: SignScript,
    settings: Settings,
    *,
    bearer: str | None,
) -> Response:
    if request.method not in {"GET", "HEAD"}:
        return _comment(405, "only GET is supported here.")
    try:
        signed = await sign_script.execute(
            raw_id,
            client_ip=resolve_client_ip(request, settings.platform.trusted_proxy_hops),
            bearer=bearer,
        )
    except SigningDisabledError:
        return _comment(404, "this server does not sign scripts.")
    except NotSignedError:
        return _comment(404, "not signed.")
    except _REFUSALS as refused:
        return _refusal(refused)

    etag = f'"{signed.content_hash}.minisig"'
    headers = _served_headers(etag, pinned=signed.pinned)
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return Response(content=signed.text, media_type=_COMMENT_TYPE, headers=headers)


@router.api_route("/pull", methods=_METHODS, include_in_schema=False)
@router.api_route("/pull/{rest:path}", methods=_METHODS, include_in_schema=False)
@router.api_route("/r", methods=_METHODS, include_in_schema=False)
@router.api_route("/r/{rest:path}", methods=_METHODS, include_in_schema=False)
async def pull_nowhere() -> Response:
    """Registered after the real route, so it only sees what that one did not match: `/pull`
    with no id, and anything with extra segments. Without it Starlette answers its own 404
    through the global handler, which is JSON - and `curl …/pull | bash` is exactly the
    truncated link a person produces by accident.
    """
    return _comment(404, "no script at this address.")
