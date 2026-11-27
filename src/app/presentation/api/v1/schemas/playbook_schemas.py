"""The wire shapes.

`visibility` is writable only through `PlaybookAccessRequest`, never through the rename body:
the two are separate writes underneath, so a concurrent rename cannot restore a visibility it
read before the change.

Playbook-level target and context are named `default_*` in responses because that is what
they are - the starting point for the NEXT version, not a property of the playbook. Each
version freezes its own copy, so editing them changes nothing about a link already issued.
"""

from datetime import datetime
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from src.app.domain.playbooks.entities.playbook_version import MAX_STEPS_PER_VERSION
from src.app.domain.playbooks.value_objects.os_target import OsTarget
from src.app.domain.playbooks.value_objects.playbook_title import MAX_TITLE_LENGTH
from src.app.domain.playbooks.value_objects.tag import MAX_TAG_LENGTH
from src.app.domain.steps.payloads.context import StepContext
from src.app.domain.steps.payloads.modules import StepPayload

MAX_PAGE_SIZE = 100
MAX_SEARCH_LENGTH = 100


class StepRequest(BaseModel):
    # The payload is exactly the documented step shape, so the generator that will produce
    # these in Phase 2 emits payloads and the caller adds the envelope. The envelope exists
    # because per-step context has nowhere else to live - it must not enter the payload,
    # which is what gets hashed.
    payload: StepPayload
    context: StepContext | None = None


_TargetName = Annotated[str, Field(min_length=1, max_length=30)]


class _TargetsRequest(BaseModel):
    """UNIVERSAL_SPEC U12: `targets`, or `os_target` as the shorthand for one; never both."""

    targets: Annotated[list[_TargetName], Field(min_length=1, max_length=10)] | None = None
    os_target: Annotated[
        str | None, Field(max_length=30, json_schema_extra={"deprecated": True})
    ] = None

    @model_validator(mode="after")
    def _one_spelling(self) -> Self:
        if self.targets is not None and self.os_target is not None:
            raise ValueError("Send targets or os_target, not both.")
        return self

    def chosen_targets(self) -> list[str] | None:
        if self.targets is not None:
            return self.targets
        return None if self.os_target is None else [self.os_target]

    def targets_or_every(self) -> list[str]:
        return self.chosen_targets() or [target.value for target in OsTarget]


class NewPlaybookRequest(_TargetsRequest):
    title: Annotated[str, Field(min_length=1, max_length=MAX_TITLE_LENGTH)]
    context: StepContext | None = None
    # Checked here for a clean field path, and again in the domain so that a caller which is
    # not an HTTP request - Phase 2 generation - cannot bypass the same limit.
    steps: Annotated[list[StepRequest], Field(min_length=1, max_length=MAX_STEPS_PER_VERSION)]
    # Omitted means the caller's personal workspace.
    workspace_id: UUID | None = None


class NewVersionRequest(_TargetsRequest):
    """`null` on targets or context means inherit the playbook's current default; a value
    is used for this version and becomes the new default. An explicitly empty context is not
    null, so it clears rather than inherits."""

    context: StepContext | None = None
    steps: Annotated[list[StepRequest], Field(min_length=1, max_length=MAX_STEPS_PER_VERSION)]


class RestoreRequest(BaseModel):
    version_id: UUID


class RenamePlaybookRequest(BaseModel):
    title: Annotated[str, Field(min_length=1, max_length=MAX_TITLE_LENGTH)]


class PlaybookAccessRequest(BaseModel):
    """Both optional, and omitting one leaves it alone rather than resetting it: these are two
    independent access decisions and a client that only wants to change one must not have to
    restate the other."""

    visibility: Literal["public", "private"] | None = None
    latest_link_enabled: bool | None = None


class DeletePlaybookRequest(BaseModel):
    """Deleting revokes every version, so the pull URLs die permanently and there is no undo.
    Typing the title back is the cheapest proof that was intended rather than a misclick."""

    confirm_title: Annotated[str, Field(min_length=1, max_length=MAX_TITLE_LENGTH)]


class PlaybookTagsRequest(BaseModel):
    """The whole set, replacing what is there; `[]` clears it. Normalised and limited in the
    domain, which counts distinct tags - so the bound here only caps the work, not the rule."""

    tags: Annotated[list[Annotated[str, Field(max_length=64)]], Field(max_length=100)]


class PullsResponse(BaseModel):
    """GETs that /pull answered with the script or with 304 - a 304 is a run from a cached
    copy. HEAD requests and refusals are not counted, and no address is kept."""

    count: int
    last_pulled_at: datetime | None


class StepResponse(BaseModel):
    index: int
    # A step's own identity, which is not a lookup capability: no endpoint resolves a hash
    # back to a step. It gives the client a stable list key and a way to see that two steps
    # are literally the same stored action.
    hash_id: str
    # As stored, not as sent: defaults materialised and strings NFC-normalised, because that
    # is what was hashed. Do not diff a response against the request expecting equality.
    payload: dict[str, Any]
    context: dict[str, Any]


class VersionResponse(BaseModel):
    id: UUID
    # `/r/<short_id>` serves this version: the pinned link's short form.
    short_id: str
    playbook_id: UUID
    version_number: int
    targets: list[str]
    # UNIVERSAL_SPEC U13: the one target, or null for more than one.
    os_target: Annotated[str | None, Field(json_schema_extra={"deprecated": True})]
    context: dict[str, Any]
    revoked_at: datetime | None
    # ROLLBACK_SPEC B5: the version this one restores, if it is a rollback.
    restored_from_version_id: UUID | None
    created_at: datetime
    pullable: bool
    pulls: PullsResponse
    # Variables the target must provide or the run stops under `set -u`. Exact for ${NAME}
    # placeholders in env values; a best effort for what a raw_shell script reads.
    required_variables: list[str]
    steps: list[StepResponse]


class VersionSummaryResponse(BaseModel):
    id: UUID
    # `/r/<short_id>` serves this version: the pinned link's short form.
    short_id: str
    version_number: int
    targets: list[str]
    # UNIVERSAL_SPEC U13: the one target, or null for more than one.
    os_target: Annotated[str | None, Field(json_schema_extra={"deprecated": True})]
    step_count: int
    revoked_at: datetime | None
    # ROLLBACK_SPEC B5: the version this one restores, if it is a rollback.
    restored_from_version_id: UUID | None
    created_at: datetime
    # Whether /pull serves it. False for a version minted before the gate existed; the owner
    # republishes to make it servable, and this is how they learn that rather than from a
    # stranger's curl answering 409.
    pullable: bool
    pulls: PullsResponse


class PlaybookSummaryResponse(BaseModel):
    id: UUID
    # `/r/<short_id>` follows the latest link, so it answers only while that is on.
    short_id: str
    workspace_id: UUID
    title: str
    default_targets: list[str]
    default_os_target: Annotated[str | None, Field(json_schema_extra={"deprecated": True})]
    visibility: str
    # Whether /pull/<playbook_id> resolves. Off until the owner asks, because a playbook id is
    # time-ordered and a pinned link is the one meant to be shared.
    latest_link_enabled: bool
    tags: list[str]
    # Summed over every version, revoked ones included.
    pulls: PullsResponse
    current_version: VersionSummaryResponse
    created_at: datetime
    updated_at: datetime


class PlaybookResponse(BaseModel):
    id: UUID
    # `/r/<short_id>` follows the latest link, so it answers only while that is on.
    short_id: str
    workspace_id: UUID
    title: str
    default_targets: list[str]
    default_os_target: Annotated[str | None, Field(json_schema_extra={"deprecated": True})]
    visibility: str
    latest_link_enabled: bool
    tags: list[str]
    pulls: PullsResponse
    default_context: dict[str, Any]
    current_version: VersionResponse
    created_at: datetime
    updated_at: datetime
    # FORK_SPEC K5: where this playbook was forked from. History only - it grants nothing, and
    # the caller may well be unable to read that version.
    forked_from_version_id: UUID | None = None


class ForkPlaybookRequest(BaseModel):
    version_id: UUID
    # None forks into the caller's personal workspace.
    workspace_id: UUID | None = None
    title: str | None = Field(default=None, max_length=200)


class MovePlaybookRequest(BaseModel):
    workspace_id: UUID


class PlaybookPageResponse(BaseModel):
    items: list[PlaybookSummaryResponse]
    total: int
    limit: int
    offset: int


class VersionPageResponse(BaseModel):
    items: list[VersionSummaryResponse]
    total: int
    limit: int
    offset: int


class IpRuleRequest(BaseModel):
    """`cidr` is a bare string here and parsed in the domain, which is what can say *why* a value
    is refused - including naming both readings of a network written with host bits set."""

    mode: Literal["allow", "deny"]
    cidr: str = Field(min_length=1, max_length=64)


class IpRuleResponse(BaseModel):
    id: int
    mode: Literal["allow", "deny"]
    cidr: str
    created_at: datetime


class IpRuleListResponse(BaseModel):
    items: list[IpRuleResponse]


class ScriptResponse(BaseModel):
    """The bytes /pull serves for this version, exactly. `content_hash` is its ETag there."""

    script: str
    content_hash: str
    byte_size: int
    compiler_version: int
    gate_version: str
    created_at: datetime


class TagCountResponse(BaseModel):
    tag: Annotated[str, Field(max_length=MAX_TAG_LENGTH)]
    count: int


class TagListResponse(BaseModel):
    items: list[TagCountResponse]


class ValidateRequest(_TargetsRequest):
    """The create shape without a title: a dry run checks steps, and a title checks nothing."""

    context: StepContext | None = None
    steps: Annotated[list[StepRequest], Field(min_length=1, max_length=MAX_STEPS_PER_VERSION)]


class FindingResponse(BaseModel):
    field: str
    code: str
    message: str


class ValidateResponse(BaseModel):
    """`ok: false` is an answer, not an error: the findings are what a publish would refuse with.
    `script` is the text the gate checked; its header carries the nil id and version 0."""

    ok: bool
    findings: list[FindingResponse]
    script: str | None
    required_variables: list[str]


MAX_DESCRIPTION_LENGTH = 2000


MAX_CHAT_TURNS = 12


class ChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: Annotated[str, Field(min_length=1, max_length=MAX_DESCRIPTION_LENGTH)]


class GenerateRequest(_TargetsRequest):
    """`steps` is the current draft to revise; omitted or empty means start from nothing.
    `history` is the chat so far, oldest first, kept by the client (`REFINE_CHAT_SPEC.md`)."""

    description: Annotated[str, Field(min_length=1, max_length=MAX_DESCRIPTION_LENGTH)]
    steps: Annotated[list[StepRequest], Field(max_length=MAX_STEPS_PER_VERSION)] = []
    history: Annotated[list[ChatTurn], Field(max_length=MAX_CHAT_TURNS)] = []
    workspace_id: UUID | None = None


class GeneratedStepResponse(BaseModel):
    # The create shape, so the client can send the draft back unchanged. Context is never
    # generated, so it is always null.
    payload: dict[str, Any]
    context: dict[str, Any] | None


class GenerateResponse(BaseModel):
    """A draft, never a version: nothing is stored. `ok: false` means the best attempt still has
    findings, which are the same a publish would refuse with."""

    ok: bool
    title: str
    steps: list[GeneratedStepResponse]
    notes: list[str]
    findings: list[FindingResponse]
    required_variables: list[str]
    attempts: int
    remaining: int | None


class GenerationStatusResponse(BaseModel):
    available: bool
    daily_limit: int | None
    used: int | None
    source: Literal["workspace", "platform", "none"]
    model: str | None


class RunResponse(BaseModel):
    """What a script reported about its own run - a claim, shown as reported. `step` is the step
    it stopped at, or the last one when it finished."""

    id: int
    version_id: UUID
    version_number: int
    status: str
    step: int
    total: int
    exit_code: int
    seconds: int
    os: str | None
    client_ip: str | None
    reported_at: datetime
    # DRIFT_SPEC D5: for a check (`clean` or `drift`), the steps that would change and the ones
    # that could not be checked without running them. Empty for an ordinary run.
    drifted: list[int] = []
    unchecked: list[int] = []


class RunListResponse(BaseModel):
    items: list[RunResponse]


class StepExplanationResponse(BaseModel):
    index: int
    text: str


class ExplanationResponse(BaseModel):
    """Written by a model and advisory: the steps stay the truth. `steps` holds at most one entry
    per step, ordered by index; a step may have none. `remaining` is null when the answer came
    from the cache and cost nothing."""

    summary: str
    steps: list[StepExplanationResponse]
    cautions: list[str]
    cached: bool
    remaining: int | None


class TargetResponse(BaseModel):
    """`ok: false` means this version cannot be expressed as this target; `findings` say which
    step and why, and `content` is null - no partial document is ever offered."""

    target: str
    ok: bool
    content: str | None
    filename: str
    media_type: str
    findings: list[FindingResponse]


class AnalysisFindingResponse(BaseModel):
    step_index: int | None
    severity: str
    category: str
    message: str


class AnalysisResponse(BaseModel):
    """Advisory - nothing about publishing or pulling depends on it. `status` is `none` when this
    version was never analysed and `unavailable` when no analyzer is configured; the result fields
    are filled only when it is `completed`. The verdict is never below the worst finding."""

    status: str
    verdict: str | None
    risk_score: int | None
    summary: str | None
    findings: list[AnalysisFindingResponse]
    analyzer: str | None
