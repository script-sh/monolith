from typing import Annotated
from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Query, Request, status

from src.app.application.catalog.use_cases import ManageListing
from src.app.application.playbooks.dto.commands import (
    NewPlaybookCommand,
    NewStepCommand,
    NewVersionCommand,
)
from src.app.application.playbooks.dto.playbook_dto import (
    PlaybookDetailDTO,
    PlaybookSummaryDTO,
    PullsDTO,
    VersionDTO,
    VersionSummaryDTO,
)
from src.app.application.playbooks.services.publish_throttle import PublishThrottle
from src.app.application.playbooks.use_cases.create_playbook import CreatePlaybook
from src.app.application.playbooks.use_cases.edit_playbook import (
    DeletePlaybook,
    MovePlaybook,
    RenamePlaybook,
    SetPlaybookAccess,
    SetPlaybookTags,
)
from src.app.application.playbooks.use_cases.fork_playbook import ForkCommand, ForkPlaybook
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
from src.app.application.playbooks.use_cases.restore_version import RestoreVersion
from src.app.application.playbooks.use_cases.run_history import MAX_LISTED_RUNS, ListRuns
from src.app.application.playbooks.use_cases.validate_steps import ValidateSteps
from src.app.core.config.settings import Settings
from src.app.domain.playbooks.repositories.playbook_repository import PlaybookFilter
from src.app.domain.playbooks.value_objects.identifiers import PlaybookId, VersionId
from src.app.domain.playbooks.value_objects.ip_rule import IpRuleMode
from src.app.domain.playbooks.value_objects.os_target import Visibility
from src.app.domain.playbooks.value_objects.tag import MAX_TAG_LENGTH
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.presentation.api.client_ip import resolve_client_ip
from src.app.presentation.api.v1.dependencies.auth import CurrentPrincipal
from src.app.presentation.api.v1.dependencies.scope import WorkspaceFilter, workspace_scope
from src.app.presentation.api.v1.responses import (
    COMMON_ERRORS,
    CONFLICTS,
    FORBIDDEN,
    MAY_BE_MISSING,
    REQUIRES_TOKEN,
    THROTTLED,
    TOO_LARGE,
)
from src.app.presentation.api.v1.schemas.catalog_schemas import ListingResponse
from src.app.presentation.api.v1.schemas.playbook_schemas import (
    MAX_PAGE_SIZE,
    MAX_SEARCH_LENGTH,
    DeletePlaybookRequest,
    FindingResponse,
    ForkPlaybookRequest,
    IpRuleListResponse,
    IpRuleRequest,
    IpRuleResponse,
    MovePlaybookRequest,
    NewPlaybookRequest,
    NewVersionRequest,
    PlaybookAccessRequest,
    PlaybookPageResponse,
    PlaybookResponse,
    PlaybookSummaryResponse,
    PlaybookTagsRequest,
    PullsResponse,
    RenamePlaybookRequest,
    RestoreRequest,
    RunListResponse,
    RunResponse,
    StepRequest,
    StepResponse,
    ValidateRequest,
    ValidateResponse,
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
Search = Annotated[str | None, Query(min_length=1, max_length=MAX_SEARCH_LENGTH)]
TagFilter = Annotated[str | None, Query(min_length=1, max_length=MAX_TAG_LENGTH)]


def to_commands(steps: list[StepRequest]) -> list[NewStepCommand]:
    return [NewStepCommand(payload=step.payload, context=step.context) for step in steps]


def _single(targets: tuple[str, ...]) -> str | None:
    return targets[0] if len(targets) == 1 else None


def version_response(version: VersionDTO) -> VersionResponse:
    return VersionResponse(
        id=version.id,
        short_id=version.short_id,
        playbook_id=version.playbook_id,
        version_number=version.version_number,
        targets=list(version.targets),
        os_target=_single(version.targets),
        context=dict(version.context),
        revoked_at=version.revoked_at,
        restored_from_version_id=version.restored_from_version_id,
        created_at=version.created_at,
        pullable=version.pullable,
        pulls=pulls_response(version.pulls),
        required_variables=list(version.required_variables),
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


def pulls_response(pulls: PullsDTO) -> PullsResponse:
    return PullsResponse(count=pulls.count, last_pulled_at=pulls.last_pulled_at)


def version_summary_response(version: VersionSummaryDTO) -> VersionSummaryResponse:
    return VersionSummaryResponse(
        id=version.id,
        short_id=version.short_id,
        version_number=version.version_number,
        targets=list(version.targets),
        os_target=_single(version.targets),
        step_count=version.step_count,
        revoked_at=version.revoked_at,
        restored_from_version_id=version.restored_from_version_id,
        created_at=version.created_at,
        pullable=version.pullable,
        pulls=pulls_response(version.pulls),
    )


def summary_response(summary: PlaybookSummaryDTO) -> PlaybookSummaryResponse:
    return PlaybookSummaryResponse(
        id=summary.id,
        short_id=summary.short_id,
        workspace_id=summary.workspace_id,
        title=summary.title,
        default_targets=list(summary.default_targets),
        default_os_target=_single(summary.default_targets),
        visibility=summary.visibility,
        latest_link_enabled=summary.latest_link_enabled,
        tags=list(summary.tags),
        pulls=pulls_response(summary.pulls),
        current_version=version_summary_response(summary.current_version),
        created_at=summary.created_at,
        updated_at=summary.updated_at,
    )


def detail_response(detail: PlaybookDetailDTO) -> PlaybookResponse:
    return PlaybookResponse(
        id=detail.summary.id,
        short_id=detail.summary.short_id,
        workspace_id=detail.summary.workspace_id,
        title=detail.summary.title,
        default_targets=list(detail.summary.default_targets),
        default_os_target=_single(detail.summary.default_targets),
        visibility=detail.summary.visibility,
        latest_link_enabled=detail.summary.latest_link_enabled,
        tags=list(detail.summary.tags),
        pulls=pulls_response(detail.summary.pulls),
        default_context=dict(detail.default_context),
        current_version=version_response(detail.current_version),
        created_at=detail.summary.created_at,
        updated_at=detail.summary.updated_at,
        forked_from_version_id=detail.forked_from_version_id,
    )


@router.post(
    "",
    responses=REQUIRES_TOKEN | TOO_LARGE,
    status_code=status.HTTP_201_CREATED,
    summary="Create a playbook and its first version",
)
async def create_playbook(
    actor: CurrentPrincipal,
    payload: NewPlaybookRequest,
    create: FromDishka[CreatePlaybook],
    throttle: FromDishka[PublishThrottle],
) -> PlaybookResponse:
    """One transaction: a playbook with no versions never exists. It starts private; making it
    public is `PATCH /playbooks/{id}/access`. The new version's advisory analysis is scheduled
    after the response (`ANALYSIS_SPEC.md`)."""
    await throttle.check(actor.user_id)
    detail = await create.execute(
        actor,
        NewPlaybookCommand(
            title=payload.title,
            targets=payload.targets_or_every(),
            context=payload.context,
            steps=to_commands(payload.steps),
            workspace_id=workspace_scope(payload.workspace_id),
        ),
    )
    return detail_response(detail)


@router.post(
    "/fork",
    responses=REQUIRES_TOKEN | MAY_BE_MISSING,
    status_code=status.HTTP_201_CREATED,
    summary="Create a playbook from a version you can read",
)
async def fork_playbook(
    request: Request,
    actor: CurrentPrincipal,
    payload: ForkPlaybookRequest,
    fork: FromDishka[ForkPlaybook],
    throttle: FromDishka[PublishThrottle],
    settings: FromDishka[Settings],
) -> PlaybookResponse:
    """`FORK_SPEC.md`. A version the caller cannot read is `404 version_not_found`, the answer
    for one that does not exist; the target workspace's policy and four-eyes apply as on any
    create, and the fork starts private, as every new playbook does."""
    await throttle.check(actor.user_id)
    detail = await fork.execute(
        actor,
        ForkCommand(
            version_id=VersionId(payload.version_id),
            workspace_id=workspace_scope(payload.workspace_id),
            title=payload.title,
            client_ip=resolve_client_ip(request, settings.platform.trusted_proxy_hops),
        ),
    )
    return detail_response(detail)


@router.post(
    "/validate",
    responses=REQUIRES_TOKEN | TOO_LARGE | THROTTLED,
    summary="Check steps without publishing anything",
)
async def validate_steps(
    actor: CurrentPrincipal,
    payload: ValidateRequest,
    validate: FromDishka[ValidateSteps],
) -> ValidateResponse:
    """Runs the whole publish gate and stores nothing. A shape error is the usual 422; a gate
    refusal is a 200 with `ok: false` and the same findings a publish would answer with. Throttled
    per account, because every call runs shellcheck."""
    result = await validate.execute(
        actor.user_id,
        targets=payload.targets_or_every(),
        context=payload.context,
        steps=to_commands(payload.steps),
    )
    return ValidateResponse(
        ok=result.ok,
        findings=[
            FindingResponse(field=finding.field, code=finding.code, message=finding.message)
            for finding in result.findings
        ],
        script=result.script,
        required_variables=list(result.required_variables),
    )


@router.get("", responses=REQUIRES_TOKEN | FORBIDDEN, summary="The playbooks of one workspace")
async def list_playbooks(
    actor: CurrentPrincipal,
    playbooks: FromDishka[ListPlaybooks],
    limit: Limit = 20,
    offset: Offset = 0,
    q: Search = None,
    tag: TagFilter = None,
    workspace: WorkspaceFilter = None,
) -> PlaybookPageResponse:
    """Without steps: a page of them would carry up to 256 payloads per row.

    `q` matches a case-insensitive substring of the title, literally - `%` and `_` are not
    wildcards. `tag` matches one tag exactly. Both together must both hold, and `total` counts
    what matched.
    """
    page = await playbooks.execute(
        actor,
        limit,
        offset,
        PlaybookFilter(title_contains=q, tag=tag),
        workspace_scope(workspace),
    )
    return PlaybookPageResponse(
        items=[summary_response(item) for item in page.items],
        total=page.total,
        limit=page.limit,
        offset=page.offset,
    )


@router.get("/{playbook_id}", responses=OWNED, summary="A playbook with its current version")
async def read_playbook(
    playbook_id: UUID,
    actor: CurrentPrincipal,
    playbook: FromDishka[GetPlaybook],
) -> PlaybookResponse:
    """With the steps, so opening an editor is one request rather than two."""
    return detail_response(await playbook.execute(actor, PlaybookId(playbook_id)))


@router.patch("/{playbook_id}", responses=OWNED, summary="Rename a playbook")
async def rename_playbook(
    playbook_id: UUID,
    actor: CurrentPrincipal,
    payload: RenamePlaybookRequest,
    rename: FromDishka[RenamePlaybook],
) -> PlaybookSummaryResponse:
    """Title only. The target OS and context are defaults for the next version and are set by
    supplying them to that version, not by editing the playbook."""
    return summary_response(await rename.execute(actor, PlaybookId(playbook_id), payload.title))


@router.patch("/{playbook_id}/access", responses=OWNED, summary="Change who may pull a playbook")
async def set_playbook_access(
    playbook_id: UUID,
    actor: CurrentPrincipal,
    payload: PlaybookAccessRequest,
    set_access: FromDishka[SetPlaybookAccess],
) -> PlaybookSummaryResponse:
    """Its own route rather than part of the rename PATCH, because the write underneath is its
    own: a targeted UPDATE of the supplied access columns, so a concurrent rename cannot write
    back the visibility it read before the change."""
    return summary_response(
        await set_access.execute(
            actor,
            PlaybookId(playbook_id),
            visibility=Visibility(payload.visibility) if payload.visibility else None,
            latest_link_enabled=payload.latest_link_enabled,
        )
    )


@router.get("/{playbook_id}/listing", responses=OWNED, summary="Whether it is in the catalog")
async def read_listing(
    playbook_id: UUID, actor: CurrentPrincipal, listing: FromDishka[ManageListing]
) -> ListingResponse:
    return ListingResponse.of(await listing.read(actor, PlaybookId(playbook_id)))


@router.put("/{playbook_id}/listing", responses=OWNED, summary="List it in the public catalog")
async def list_playbook(
    playbook_id: UUID, actor: CurrentPrincipal, listing: FromDishka[ManageListing]
) -> ListingResponse:
    """`CATALOG_SPEC.md` L1, L2: admin and up, public only (`422 listing_requires_public`).
    Making the playbook private unlists it."""
    return ListingResponse.of(await listing.list(actor, PlaybookId(playbook_id)))


@router.delete(
    "/{playbook_id}/listing",
    responses=OWNED,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Take it out of the public catalog",
)
async def unlist_playbook(
    playbook_id: UUID, actor: CurrentPrincipal, listing: FromDishka[ManageListing]
) -> None:
    await listing.unlist(actor, PlaybookId(playbook_id))


def _rule(rule: IpRuleDTO) -> IpRuleResponse:
    return IpRuleResponse(
        id=rule.id,
        mode="allow" if rule.mode == IpRuleMode.ALLOW.value else "deny",
        cidr=rule.cidr,
        created_at=rule.created_at,
    )


@router.get("/{playbook_id}/runs", responses=OWNED, summary="What its runs reported back")
async def list_runs(
    playbook_id: UUID,
    actor: CurrentPrincipal,
    runs: FromDishka[ListRuns],
    limit: Annotated[int, Query(ge=1, le=MAX_LISTED_RUNS)] = 20,
) -> RunListResponse:
    """Newest first, across every version. Each is what a script claimed about itself when run
    with `SCRIPTSH_REPORT` set (`RUN_HISTORY_SPEC.md`): anyone who can pull a version can post
    one, so it is a report, not proof."""
    found = await runs.execute(actor, PlaybookId(playbook_id), limit=limit)
    return RunListResponse(
        items=[
            RunResponse(
                id=run.id,
                version_id=run.version_id.value,
                version_number=run.version_number,
                status=run.status.value,
                step=run.step,
                total=run.total,
                exit_code=run.exit_code,
                seconds=run.seconds,
                os=run.os,
                client_ip=run.client_ip,
                reported_at=run.reported_at,
                drifted=list(run.drifted),
                unchecked=list(run.unchecked),
            )
            for run in found
        ]
    )


@router.get("/{playbook_id}/ip-rules", responses=OWNED, summary="List a playbook's IP rules")
async def list_ip_rules(
    playbook_id: UUID, actor: CurrentPrincipal, list_rules: FromDishka[ListIpRules]
) -> IpRuleListResponse:
    """Oldest first. Deny applies in both visibilities and wins over allow; allow only opens a
    private playbook, so on a public one it is stored but has no effect."""
    rules = await list_rules.execute(actor, PlaybookId(playbook_id))
    return IpRuleListResponse(items=[_rule(rule) for rule in rules])


@router.post(
    "/{playbook_id}/ip-rules",
    responses=OWNED | CONFLICTS,
    status_code=status.HTTP_201_CREATED,
    summary="Allow or deny a network",
)
async def add_ip_rule(
    playbook_id: UUID,
    actor: CurrentPrincipal,
    payload: IpRuleRequest,
    add_rule: FromDishka[AddIpRule],
) -> IpRuleResponse:
    """`cidr` with host bits set is refused rather than widened: `10.0.0.1/8` is far likelier a
    typo for `/32` than a request for sixteen million addresses. Takes effect on the next pull."""
    return _rule(
        await add_rule.execute(
            actor,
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
    actor: CurrentPrincipal,
    remove_rule: FromDishka[RemoveIpRule],
) -> None:
    await remove_rule.execute(actor, PlaybookId(playbook_id), rule_id)


@router.put("/{playbook_id}/tags", responses=OWNED, summary="Replace a playbook's tags")
async def set_playbook_tags(
    playbook_id: UUID,
    actor: CurrentPrincipal,
    payload: PlaybookTagsRequest,
    set_tags: FromDishka[SetPlaybookTags],
) -> PlaybookSummaryResponse:
    """The whole set; `[]` clears it. Each tag is trimmed and lowercased, duplicates collapse,
    and at most ten remain. Tagging does not change `updated_at`, so it never reorders the list."""
    return summary_response(await set_tags.execute(actor, PlaybookId(playbook_id), payload.tags))


@router.post(
    "/{playbook_id}/delete",
    responses=OWNED,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a playbook and revoke every version",
)
async def delete_playbook(
    playbook_id: UUID,
    actor: CurrentPrincipal,
    payload: DeletePlaybookRequest,
    delete: FromDishka[DeletePlaybook],
) -> None:
    """POST rather than DELETE, and it takes the title back: every pull URL for this playbook
    stops working permanently, and there is no undo."""
    await delete.execute(actor, PlaybookId(playbook_id), payload.confirm_title)


@router.post("/{playbook_id}/move", responses=OWNED, summary="Move a playbook to another workspace")
async def move_playbook(
    playbook_id: UUID,
    actor: CurrentPrincipal,
    payload: MovePlaybookRequest,
    move: FromDishka[MovePlaybook],
) -> PlaybookSummaryResponse:
    """Needs manage where it is and edit where it goes. Every version id - every pull link -
    stays the same, and its IP rules, tags, pulls and runs move with it."""
    return summary_response(
        await move.execute(actor, PlaybookId(playbook_id), WorkspaceId(payload.workspace_id))
    )


@router.get("/{playbook_id}/versions", responses=OWNED, summary="A playbook's history")
async def list_versions(
    playbook_id: UUID,
    actor: CurrentPrincipal,
    versions: FromDishka[ListVersions],
    limit: Limit = 20,
    offset: Offset = 0,
) -> VersionPageResponse:
    page = await versions.execute(actor, PlaybookId(playbook_id), limit, offset)
    return VersionPageResponse(
        items=[version_summary_response(item) for item in page.items],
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
    actor: CurrentPrincipal,
    payload: NewVersionRequest,
    mint: FromDishka[MintVersion],
    throttle: FromDishka[PublishThrottle],
) -> VersionResponse:
    """Send the whole step array, never a delta. An array identical to the current version
    answers 409 and mints nothing. The new version is analysed after the response."""
    await throttle.check(actor.user_id)
    minted = await mint.execute(
        actor,
        PlaybookId(playbook_id),
        NewVersionCommand(
            targets=payload.chosen_targets(),
            context=payload.context,
            steps=to_commands(payload.steps),
        ),
    )
    return version_response(minted)


@router.post(
    "/{playbook_id}/restore",
    responses=OWNED | CONFLICTS,
    status_code=status.HTTP_201_CREATED,
    summary="Restore an earlier version as a new one",
)
async def restore_version(
    playbook_id: UUID,
    actor: CurrentPrincipal,
    payload: RestoreRequest,
    restore: FromDishka[RestoreVersion],
    throttle: FromDishka[PublishThrottle],
) -> VersionResponse:
    """`ROLLBACK_SPEC.md`: mints the next version with the steps, contexts and targets of
    `version_id`, through the same gate, policy and approval as any edit. 404 for a version of
    another playbook, 409 `version_revoked` or `version_unchanged`."""
    await throttle.check(actor.user_id)
    restored = await restore.execute(actor, PlaybookId(playbook_id), VersionId(payload.version_id))
    return version_response(restored)
