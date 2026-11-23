"""`GET /install.sh` - the agent's installer (ONBOARDING_PLAN O0b).

Its client is `sh`, as `/pull`'s is `bash`, so it shares that router's guard: no answer is ever
JSON, every refusal is a `#` comment a shell reads as nothing.
"""

from typing import Final

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Request, Response
from fastapi.responses import PlainTextResponse

from src.app.application.common.ports.script_signer import ScriptSigner
from src.app.core.config.settings import Settings
from src.app.domain.fleet.install_script import CliRelease, install_script
from src.app.presentation.api.pull.router import PullRoute

_METHODS: Final = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
_SCRIPT_TYPE: Final = "text/x-shellscript; charset=utf-8"
_COMMENT_TYPE: Final = "text/plain; charset=utf-8"
_HEADERS: Final = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}

router = APIRouter(route_class=PullRoute)


def _comment(status_code: int, message: str) -> PlainTextResponse:
    return PlainTextResponse(
        f"# script.sh: {message}\n",
        status_code=status_code,
        media_type=_COMMENT_TYPE,
        headers=_HEADERS,
    )


@router.api_route("/install.sh", methods=_METHODS, include_in_schema=False)
@inject
async def install(
    request: Request, settings: FromDishka[Settings], signer: FromDishka[ScriptSigner]
) -> Response:
    """No credentials: the script holds no secret - the token arrives as its argument. The server
    it names is `PUBLIC_API_ORIGIN`, never the request's `Host` or forwarded scheme, which a
    client or a cache in front of us could vary."""
    if request.method not in {"GET", "HEAD"}:
        return _comment(405, "only GET is supported here.")
    cli = settings.cli_release
    key = signer.public_key()
    if (
        cli.version is None
        or cli.sha256_linux_amd64 is None
        or cli.sha256_linux_arm64 is None
        or cli.public_api_origin is None
        or key is None
    ):
        return _comment(404, "not configured.")
    script = install_script(
        CliRelease(
            version=cli.version,
            sha256_amd64=cli.sha256_linux_amd64,
            sha256_arm64=cli.sha256_linux_arm64,
            releases_url=cli.releases_url,
        ),
        server=cli.public_api_origin,
        key_id=key.key_id,
    )
    return Response(content=script, media_type=_SCRIPT_TYPE, headers=_HEADERS)
