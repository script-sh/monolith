from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Response
from pydantic import BaseModel

from src.app.application.common.ports.script_signer import ScriptSigner
from src.app.presentation.api.v1.responses import COMMON_ERRORS

router = APIRouter(prefix="/signing-key", tags=["playbooks"], responses=COMMON_ERRORS)


class SigningKeyResponse(BaseModel):
    enabled: bool
    # As minisign prints it, and the base64 line `minisign -P` takes.
    key_id: str | None
    public_key: str | None


@router.get("", summary="The public key every served script is signed with")
@inject
async def signing_key(response: Response, signer: FromDishka[ScriptSigner]) -> SigningKeyResponse:
    """No credentials: a public key is public (`SIGNED_SCRIPTS_SPEC.md` S7)."""
    response.headers["Cache-Control"] = "public, max-age=300"
    key = signer.public_key()
    if key is None:
        return SigningKeyResponse(enabled=False, key_id=None, public_key=None)
    return SigningKeyResponse(enabled=True, key_id=key.key_id, public_key=key.public_key)
