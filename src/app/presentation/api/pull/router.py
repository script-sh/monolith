"""`GET /pull/{id}` - the one endpoint whose client is a shell.

Everything unusual about this router follows from one fact: the body is piped into `bash`. So
it never answers JSON, not even for an error, and it never lets an exception reach the
app-global handlers, which always answer JSON. Every error body is a sequence of `#` comments,
so a pipeline that ignores the status code does nothing at all rather than something
unpredictable.

Emitting an executable error body - a shebang and an `exit 1` - was considered and rejected: an
error path is the last place to start executing content.
"""

from __future__ import annotations

from typing import Final

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Request, Response
from fastapi.responses import PlainTextResponse

from src.app.application.playbooks.use_cases.pull_script import (
    PullScript,
    ScriptNotCompiledError,
    ScriptRevokedError,
)
from src.app.core.config.settings import Settings
from src.app.core.errors.base import NotFoundError, TooManyRequestsError
from src.app.core.logging.logger import get_logger
from src.app.domain.playbooks.errors.playbook_errors import VersionNotFoundError
from src.app.presentation.api.client_ip import resolve_client_ip

logger = get_logger(__name__)

# Registered for every method rather than for GET and HEAD alone. Declaring a method list is
# exactly what makes Starlette raise HTTPException(405) for anything outside it, and that
# exception reaches the global handler, which answers JSON.
_METHODS: Final = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]

_SCRIPT_TYPE: Final = "text/x-shellscript; charset=utf-8"
_COMMENT_TYPE: Final = "text/plain; charset=utf-8"

# `/pull/<id>/` answers a framework 307, and that is left alone. Setting redirect_slashes on
# this router does nothing - the parent router does the matching once these routes are included
# - and the redirect is harmless where it matters: the response has no body, so a pipeline that
# does not follow it executes nothing, and one that does lands on the canonical URL.
router = APIRouter()


def _comment(status_code: int, message: str) -> PlainTextResponse:
    return PlainTextResponse(
        f"# script.sh: {message}\n",
        status_code=status_code,
        media_type=_COMMENT_TYPE,
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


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
    """
    if request.method not in {"GET", "HEAD"}:
        return _comment(405, "only GET is supported here.")

    client_ip = resolve_client_ip(request, settings.platform.trusted_proxy_hops)

    try:
        pulled = await pull_script.execute(raw_id, client_ip=client_ip)
    except VersionNotFoundError, NotFoundError:
        return _comment(404, "no script at this address.")
    except ScriptRevokedError:
        return _comment(410, "this version was revoked and is no longer served.")
    except ScriptNotCompiledError:
        return _comment(
            409, "this version predates the safety checks; republish it to make it available."
        )
    except TooManyRequestsError as throttled:
        return _comment(429, f"too many requests; retry in {throttled.retry_after_seconds}s.")
    except Exception:
        # Nothing may reach the app-global handler from here, including a defect of our own:
        # it would answer JSON into somebody's shell. Logged as the bug it is, answered as a
        # comment.
        logger.exception("Unhandled error while serving a pull")
        return _comment(500, "something went wrong on our side.")

    etag = f'"{pulled.content_hash}"'
    headers = {
        # A pinned link's bytes never change, but its *authorisation* can: `public` would let a
        # shared cache keep serving a playbook that has since been made private. `no-cache`
        # stores but revalidates, so a revocation takes effect on the next request while a
        # repeat fetch still costs only a 304.
        "Cache-Control": "private, no-cache" if pulled.pinned else "no-store",
        "ETag": etag,
        "X-Content-Type-Options": "nosniff",
    }

    if request.headers.get("if-none-match") == etag:
        # Last, never earlier: comparing the ETag before the revocation and visibility checks
        # would hand a cached client a 304 forever for a script it may no longer pull.
        return Response(status_code=304, headers=headers)

    return Response(content=pulled.script, media_type=_SCRIPT_TYPE, headers=headers)
