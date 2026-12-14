"""Importing every model here is what lets Alembic autogenerate see the full metadata."""

from src.app.infrastructure.persistence.sqlalchemy.models.ai_model import (
    AiAssignmentModel,
    AiProviderModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.alert_model import (
    AlertRuleModel,
    AlertStateModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.analysis_model import (
    VersionAnalysisModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.api_token_model import ApiTokenModel
from src.app.infrastructure.persistence.sqlalchemy.models.assistant_model import (
    AssistantMessageModel,
    AssistantOperatorKeyModel,
    AssistantSessionModel,
    AssistantWakeupModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.blob_model import BlobModel
from src.app.infrastructure.persistence.sqlalchemy.models.catalog_model import CatalogListingModel
from src.app.infrastructure.persistence.sqlalchemy.models.change_request_model import (
    ChangeRequestModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.compiled_script_model import (
    CompiledScriptModel,
    VersionSignatureModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.fleet_model import MachineModel
from src.app.infrastructure.persistence.sqlalchemy.models.identity_model import UserIdentityModel
from src.app.infrastructure.persistence.sqlalchemy.models.insight_models import (
    PlaybookTagModel,
    VersionPullStatsModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.ip_rule_model import IpRuleModel
from src.app.infrastructure.persistence.sqlalchemy.models.job_model import JobModel
from src.app.infrastructure.persistence.sqlalchemy.models.machine_inventory_model import (
    MachineInventoryItemModel,
    MachineInventoryModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.machine_metrics_model import (
    MachineMetrics5mModel,
    MachineMetricsModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.machine_model import (
    MachineTokenModel,
    MachineTokenPlaybookModel,
    PullEventModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.mfa_model import (
    MfaRecoveryCodeModel,
    UserMfaModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.notification_model import (
    NotificationChannelModel,
    NotificationDeliveryModel,
    NotificationModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.operator_model import (
    OperatorEventModel,
    OperatorKeyModel,
    OperatorModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.organization_model import (
    OrganizationEventModel,
    OrganizationInvitationModel,
    OrganizationMemberModel,
    OrganizationModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.package_model import (
    OsvAdvisoryModel,
    PackageScanModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.playbook_model import (
    PlaybookModel,
    PlaybookVersionModel,
    PlaybookVersionStepModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.policy_model import (
    VersionApprovalModel,
    VersionLimitsModel,
    VersionReleaseModel,
    WorkspaceEventModel,
    WorkspaceIpRuleModel,
    WorkspacePolicyModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.refresh_token_model import (
    RefreshTokenModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.retired_username_model import (
    RetiredUsernameModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.run_model import VersionRunModel
from src.app.infrastructure.persistence.sqlalchemy.models.step_model import ModuleModel, StepModel
from src.app.infrastructure.persistence.sqlalchemy.models.task_model import TaskModel
from src.app.infrastructure.persistence.sqlalchemy.models.user_model import UserModel
from src.app.infrastructure.persistence.sqlalchemy.models.workspace_model import (
    WorkspaceInvitationModel,
    WorkspaceMemberModel,
    WorkspaceModel,
)

__all__ = [
    "AiAssignmentModel",
    "AiProviderModel",
    "AlertRuleModel",
    "AlertStateModel",
    "ApiTokenModel",
    "AssistantMessageModel",
    "AssistantOperatorKeyModel",
    "AssistantSessionModel",
    "AssistantWakeupModel",
    "BlobModel",
    "CatalogListingModel",
    "ChangeRequestModel",
    "CompiledScriptModel",
    "IpRuleModel",
    "JobModel",
    "MachineInventoryItemModel",
    "MachineInventoryModel",
    "MachineMetrics5mModel",
    "MachineMetricsModel",
    "MachineModel",
    "MachineTokenModel",
    "MachineTokenPlaybookModel",
    "MfaRecoveryCodeModel",
    "ModuleModel",
    "NotificationChannelModel",
    "NotificationDeliveryModel",
    "NotificationModel",
    "OperatorEventModel",
    "OperatorKeyModel",
    "OperatorModel",
    "OrganizationEventModel",
    "OrganizationInvitationModel",
    "OrganizationMemberModel",
    "OrganizationModel",
    "OsvAdvisoryModel",
    "PackageScanModel",
    "PlaybookModel",
    "PlaybookTagModel",
    "PlaybookVersionModel",
    "PlaybookVersionStepModel",
    "PullEventModel",
    "RefreshTokenModel",
    "RetiredUsernameModel",
    "StepModel",
    "TaskModel",
    "UserIdentityModel",
    "UserMfaModel",
    "UserModel",
    "VersionAnalysisModel",
    "VersionApprovalModel",
    "VersionLimitsModel",
    "VersionPullStatsModel",
    "VersionReleaseModel",
    "VersionRunModel",
    "VersionSignatureModel",
    "WorkspaceEventModel",
    "WorkspaceInvitationModel",
    "WorkspaceIpRuleModel",
    "WorkspaceMemberModel",
    "WorkspaceModel",
    "WorkspacePolicyModel",
]
