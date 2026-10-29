from typing import Annotated
from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Query, status

from src.app.application.playbooks.dto.commands import (
    NewPlaybookCommand,
    NewStepCommand,
    NewVersionCommand,
)
from src.app.application.playbooks.dto.playbook_dto import (
    PlaybookDetailDTO,
    PlaybookSummaryDTO,
    VersionDTO,
)
from src.app.application.playbooks.use_cases.create_playbook import CreatePlaybook
from src.app.application.playbooks.use_cases.edit_playbook import (
    DeletePlaybook,
    RenamePlaybook,
    SetPlaybookAccess,
)
from src.app.application.playbooks.use_cases.ip_rules import (
    AddIpRule,
    IpRuleDTO,
    ListIpRules,
    RemoveIpRule,
)
from src.app.application.playbooks.use_cases.mint_version import MintVersion
from src.app.application.playbooks.use_cases.read_playbooks import (
    GetPlaybook,
    ListPlaybooks,
    ListVersions,
)
from src.app.domain.playbooks.value_objects.identifiers import PlaybookId
from src.app.domain.playbooks.value_objects.ip_rule import IpRuleMode
from src.app.domain.playbooks.value_objects.os_target import Visibility
from src.app.domain.users.value_objects.user_id import UserId
from src.app.presentation.api.v1.dependencies.auth import CurrentUser
from src.app.presentation.api.v1.responses import (
    COMMON_ERRORS,
    CONFLICTS,
    FORBIDDEN,
    MAY_BE_MISSING,
    REQUIRES_TOKEN,
    TOO_LARGE,
)
from src.app.presentation.api.v1.schemas.playbook_schemas import (
    MAX_PAGE_SIZE,
    DeletePlaybookRequest,
    IpRuleListResponse,
    IpRuleRequest,
    IpRuleResponse,
    NewPlaybookRequest,
    NewVersionRequest,
    PlaybookAccessRequest,
    PlaybookPageResponse,
    PlaybookResponse,
    PlaybookSummaryResponse,
    RenamePlaybookRequest,
    StepRequest,
    StepResponse,
    VersionPageResponse,
    VersionResponse,
    VersionSummaryResponse,
)

router = APIRouter(
    prefix="/playbooks", tags=["playbooks"], route_class=DishkaRoute, responses=COMMON_ERRORS
)

OWNED = REQUIRES_TOKEN | FORBIDDEN | MAY_BE_MISSING

Limit = Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)]
Offset = Annotated[int, Query(ge=0)]


def to_commands(steps: list[StepRequest]) -> list[NewStepCommand]:
    return [NewStepCommand(payload=step.payload, context=step.context) for step in steps]


def version_response(version: VersionDTO) -> VersionResponse:
    return VersionResponse(
        id=version.id,
        playbook_id=version.playbook_id,
        version_number=version.version_number,
        os_target=version.os_target,
        context=dict(version.context),
        revoked_at=version.revoked_at,
        created_at=version.created_at,
        pullable=version.pullable,
        steps=[
            StepResponse(
                index=step.index,
                hash_id=step.hash_id,
                payload=dict(step.payload),
                context=dict(step.context),
            )
            for step in version.steps
        ],
    )


def summary_response(summary: PlaybookSummaryDTO) -> PlaybookSummaryResponse:
    return PlaybookSummaryResponse(
        id=summary.id,
        title=summary.title,
        default_os_target=summary.default_os_target,
        visibility=summary.visibility,
        latest_link_enabled=summary.latest_link_enabled,
        current_version=VersionSummaryResponse(
            id=summary.current_version.id,
            version_number=summary.current_version.version_number,
            os_target=summary.current_version.os_target,
            step_count=summary.current_version.step_count,
            revoked_at=summary.current_version.revoked_at,
            created_at=summary.current_version.created_at,
            pullable=summary.current_version.pullable,
        ),
        created_at=summary.created_at,
        updated_at=summary.updated_at,
    )


def detail_response(detail: PlaybookDetailDTO) -> PlaybookResponse:
    return PlaybookResponse(
        id=detail.summary.id,
        title=detail.summary.title,
        default_os_target=detail.summary.default_os_target,
        visibility=detail.summary.visibility,
        latest_link_enabled=detail.summary.latest_link_enabled,
        default_context=dict(detail.default_context),
        current_version=version_response(detail.current_version),
        created_at=detail.summary.created_at,
        updated_at=detail.summary.updated_at,
    )


@router.post(
    "",
    responses=REQUIRES_TOKEN | TOO_LARGE,
    status_code=status.HTTP_201_CREATED,
    summary="Create a playbook and its first version",
)
async def create_playbook(
    current_user: CurrentUser,
    payload: NewPlaybookRequest,
    create: FromDishka[CreatePlaybook],
) -> PlaybookResponse:
    """One transaction: a playbook with no versions never exists."""
    detail = await create.execute(
        UserId(current_user.id),
        NewPlaybookCommand(
            title=payload.title,
            os_target=payload.os_target,
            context=payload.context,
            steps=to_commands(payload.steps),
        ),
    )
    return detail_response(detail)


@router.get("", responses=REQUIRES_TOKEN, summary="The caller's playbooks")
async def list_playbooks(
    current_user: CurrentUser,
    playbooks: FromDishka[ListPlaybooks],
    limit: Limit = 20,
    offset: Offset = 0,
) -> PlaybookPageResponse:
    """Without steps: a page of them would carry up to 256 payloads per row."""
    page = await playbooks.execute(UserId(current_user.id), limit, offset)
    return PlaybookPageResponse(
        items=[summary_response(item) for item in page.items],
        total=page.total,
        limit=page.limit,
        offset=page.offset,
    )


@router.get("/{playbook_id}", responses=OWNED, summary="A playbook with its current version")
async def read_playbook(
    playbook_id: UUID,
    current_user: CurrentUser,
    playbook: FromDishka[GetPlaybook],
) -> PlaybookResponse:
    """With the steps, so opening an editor is one request rather than two."""
    return detail_response(await playbook.execute(UserId(current_user.id), PlaybookId(playbook_id)))


@router.patch("/{playbook_id}", responses=OWNED, summary="Rename a playbook")
async def rename_playbook(
    playbook_id: UUID,
    current_user: CurrentUser,
    payload: RenamePlaybookRequest,
    rename: FromDishka[RenamePlaybook],
) -> PlaybookSummaryResponse:
    """Title only. The target OS and context are defaults for the next version and are set by
    supplying them to that version, not by editing the playbook."""
    return summary_response(
        await rename.execute(UserId(current_user.id), PlaybookId(playbook_id), payload.title)
    )


@router.patch("/{playbook_id}/access", responses=OWNED, summary="Change who may pull a playbook")
async def set_playbook_access(
    playbook_id: UUID,
    current_user: CurrentUser,
    payload: PlaybookAccessRequest,
    set_access: FromDishka[SetPlaybookAccess],
) -> PlaybookSummaryResponse:
    """Its own route rather than part of the rename PATCH, because the write underneath is its
    own: a targeted UPDATE of the supplied access columns, so a concurrent rename cannot write
    back the visibility it read before the change."""
    return summary_response(
        await set_access.execute(
            UserId(current_user.id),
            PlaybookId(playbook_id),
            visibility=Visibility(payload.visibility) if payload.visibility else None,
            latest_link_enabled=payload.latest_link_enabled,
        )
    )


def _rule(rule: IpRuleDTO) -> IpRuleResponse:
    return IpRuleResponse(
        id=rule.id,
        mode="allow" if rule.mode == IpRuleMode.ALLOW.value else "deny",
        cidr=rule.cidr,
        created_at=rule.created_at,
    )


@router.get("/{playbook_id}/ip-rules", responses=OWNED, summary="List a playbook's IP rules")
async def list_ip_rules(
    playbook_id: UUID, current_user: CurrentUser, list_rules: FromDishka[ListIpRules]
) -> IpRuleListResponse:
    """Oldest first. Deny applies in both visibilities and wins over allow; allow only opens a
    private playbook, so on a public one it is stored but has no effect."""
    rules = await list_rules.execute(UserId(current_user.id), PlaybookId(playbook_id))
    return IpRuleListResponse(items=[_rule(rule) for rule in rules])


@router.post(
    "/{playbook_id}/ip-rules",
    responses=OWNED | CONFLICTS,
    status_code=status.HTTP_201_CREATED,
    summary="Allow or deny a network",
)
async def add_ip_rule(
    playbook_id: UUID,
    current_user: CurrentUser,
    payload: IpRuleRequest,
    add_rule: FromDishka[AddIpRule],
) -> IpRuleResponse:
    """`cidr` with host bits set is refused rather than widened: `10.0.0.1/8` is far likelier a
    typo for `/32` than a request for sixteen million addresses. Takes effect on the next pull."""
    return _rule(
        await add_rule.execute(
            UserId(current_user.id),
            PlaybookId(playbook_id),
            mode=IpRuleMode(payload.mode),
            cidr=payload.cidr,
        )
    )


@router.delete(
    "/{playbook_id}/ip-rules/{rule_id}",
    responses=OWNED,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove an IP rule",
)
async def remove_ip_rule(
    playbook_id: UUID,
    rule_id: int,
    current_user: CurrentUser,
    remove_rule: FromDishka[RemoveIpRule],
) -> None:
    await remove_rule.execute(UserId(current_user.id), PlaybookId(playbook_id), rule_id)


@router.post(
    "/{playbook_id}/delete",
    responses=OWNED,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a playbook and revoke every version",
)
async def delete_playbook(
    playbook_id: UUID,
    current_user: CurrentUser,
    payload: DeletePlaybookRequest,
    delete: FromDishka[DeletePlaybook],
) -> None:
    """POST rather than DELETE, and it takes the title back: every pull URL for this playbook
    stops working permanently, and there is no undo."""
    await delete.execute(UserId(current_user.id), PlaybookId(playbook_id), payload.confirm_title)


@router.get("/{playbook_id}/versions", responses=OWNED, summary="A playbook's history")
async def list_versions(
    playbook_id: UUID,
    current_user: CurrentUser,
    versions: FromDishka[ListVersions],
    limit: Limit = 20,
    offset: Offset = 0,
) -> VersionPageResponse:
    page = await versions.execute(UserId(current_user.id), PlaybookId(playbook_id), limit, offset)
    return VersionPageResponse(
        items=[
            VersionSummaryResponse(
                id=item.id,
                version_number=item.version_number,
                os_target=item.os_target,
                step_count=item.step_count,
                revoked_at=item.revoked_at,
                created_at=item.created_at,
                pullable=item.pullable,
            )
            for item in page.items
        ],
        total=page.total,
        limit=page.limit,
        offset=page.offset,
    )


@router.post(
    "/{playbook_id}/versions",
    responses=OWNED | CONFLICTS | TOO_LARGE,
    status_code=status.HTTP_201_CREATED,
    summary="Mint a new version",
)
async def mint_version(
    playbook_id: UUID,
    current_user: CurrentUser,
    payload: NewVersionRequest,
    mint: FromDishka[MintVersion],
) -> VersionResponse:
    """Send the whole step array, never a delta. An array identical to the current version
    answers 409 and mints nothing."""
    return version_response(
        await mint.execute(
            UserId(current_user.id),
            PlaybookId(playbook_id),
            NewVersionCommand(
                os_target=payload.os_target,
                context=payload.context,
                steps=to_commands(payload.steps),
            ),
        )
    )
