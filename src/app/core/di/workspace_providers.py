"""Workspaces, members and invitations (`WORKSPACES_SPEC.md`), wired explicitly for the same
reason as `providers.py`."""

from dishka import Provider, Scope, provide
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.application.common.ports.email_sender import EmailSender
from src.app.application.common.ports.rate_limiter import RateLimiter
from src.app.application.common.ports.task_queue import TaskQueue
from src.app.application.common.ports.unit_of_work import UnitOfWork
from src.app.application.playbooks.services.approval_requests import ApprovalRequests
from src.app.application.playbooks.services.insights import PlaybookInsights
from src.app.application.playbooks.services.pull_identity import PullIdentity
from src.app.application.playbooks.use_cases.edit_playbook import MovePlaybook
from src.app.application.workspaces.machine_tokens import (
    CreateMachineToken,
    CreateOnboardingToken,
    ListMachineTokens,
    RevokeMachineToken,
)
from src.app.application.workspaces.mailer import InvitationMailer
from src.app.application.workspaces.notifications import (
    CreateChannel,
    ListChannels,
    ListDeliveries,
    RemoveChannel,
    TestChannel,
)
from src.app.application.workspaces.org_invitations import (
    AcceptOrganizationInvitation,
    InspectOrganizationInvitation,
    InviteToOrganization,
    ListOrganizationInvitations,
    RevokeOrganizationInvitation,
)
from src.app.application.workspaces.organizations import (
    AddTeamMember,
    ArchiveOrganizationTeam,
    AssignTeamMember,
    ChangeOrganizationRole,
    CreateOrganization,
    CreateOrganizationTeam,
    DeleteOrganization,
    DetachTeam,
    GetOrganization,
    ListOrganizationMembers,
    ListOrganizations,
    ListOrganizationTeams,
    MoveTeamIn,
    RemoveOrganizationMember,
    RenameOrganization,
    RestoreOrganization,
    RestoreOrganizationTeam,
)
from src.app.application.workspaces.policies import (
    AddWorkspaceIpRule,
    GetPolicy,
    ListActivity,
    ListWorkspaceIpRules,
    RemoveWorkspaceIpRule,
    UpdatePolicy,
)
from src.app.application.workspaces.use_cases import (
    AcceptInvitation,
    ChangeRole,
    CreateTeam,
    DeleteWorkspace,
    GetWorkspace,
    InspectInvitation,
    InviteMember,
    ListInvitations,
    ListMembers,
    ListWorkspaces,
    LoadPrincipal,
    RemoveMember,
    RenameWorkspace,
    RestoreWorkspace,
    RevokeInvitation,
)
from src.app.core.config.settings import Settings
from src.app.domain.ai.providers import ProviderRepository
from src.app.domain.catalog.listing import ListingRepository
from src.app.domain.change_requests.request import ChangeRequestRepository
from src.app.domain.fleet.alerts import AlertStore
from src.app.domain.fleet.changes import ChangeStore
from src.app.domain.fleet.health import HealthStore
from src.app.domain.fleet.inventory import InventoryStore
from src.app.domain.fleet.machine import MachineRepository
from src.app.domain.fleet.metrics import MetricsStore
from src.app.domain.fleet.recommendations import ManagedPackages, RecommendationStore
from src.app.domain.machine_jobs.job import JobRepository
from src.app.domain.playbooks.repositories.approval_repository import ApprovalRepository
from src.app.domain.playbooks.repositories.compiled_script_repository import (
    CompiledScriptRepository,
)
from src.app.domain.playbooks.repositories.playbook_repository import PlaybookRepository
from src.app.domain.playbooks.repositories.version_policy_repository import VersionPolicyRepository
from src.app.domain.playbooks.repositories.version_repository import VersionRepository
from src.app.domain.users.repositories.api_token_repository import ApiTokenRepository
from src.app.domain.users.repositories.user_repository import UserRepository
from src.app.domain.workspaces.activity import ActivityLog
from src.app.domain.workspaces.machine_tokens import MachineTokenRepository
from src.app.domain.workspaces.notifications import NotificationRepository
from src.app.domain.workspaces.organizations import (
    OrganizationActivityLog,
    OrganizationRepository,
    OrgInvitationRepository,
)
from src.app.domain.workspaces.policy import WorkspacePolicyRepository
from src.app.domain.workspaces.repositories import InvitationRepository, WorkspaceRepository
from src.app.infrastructure.persistence.sqlalchemy.repositories.alert_store import (
    SqlAlchemyAlertStore,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.change_store import (
    SqlAlchemyChangeStore,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.health_store import (
    SqlAlchemyHealthStore,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.inventory_store import (
    SqlAlchemyInventoryStore,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.machine_metrics_store import (
    SqlAlchemyMetricsStore,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.machine_repository import (
    SqlAlchemyMachineRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.machine_token_repository import (
    SqlAlchemyMachineTokenRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.organization_repository import (
    SqlAlchemyOrganizationActivityLog,
    SqlAlchemyOrganizationRepository,
    SqlAlchemyOrgInvitationRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.recommendation_store import (
    SqlAlchemyManagedPackages,
    SqlAlchemyRecommendationStore,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.workspace_repository import (
    SqlAlchemyInvitationRepository,
    SqlAlchemyWorkspaceRepository,
)


class WorkspaceProvider(Provider):
    scope = Scope.REQUEST

    @provide
    def workspaces(self, session: AsyncSession) -> WorkspaceRepository:
        return SqlAlchemyWorkspaceRepository(session)

    @provide
    def organizations(self, session: AsyncSession) -> OrganizationRepository:
        return SqlAlchemyOrganizationRepository(session)

    @provide
    def organization_activity(self, session: AsyncSession) -> OrganizationActivityLog:
        return SqlAlchemyOrganizationActivityLog(session)

    @provide
    def organization_invitations(self, session: AsyncSession) -> OrgInvitationRepository:
        return SqlAlchemyOrgInvitationRepository(session)

    @provide
    def invitations(self, session: AsyncSession) -> InvitationRepository:
        return SqlAlchemyInvitationRepository(session)

    @provide
    def invitation_mailer(self, sender: EmailSender, settings: Settings) -> InvitationMailer:
        return InvitationMailer(sender, settings.email)

    @provide
    def machine_tokens(self, session: AsyncSession) -> MachineTokenRepository:
        return SqlAlchemyMachineTokenRepository(session)

    @provide
    def machines(self, session: AsyncSession) -> MachineRepository:
        return SqlAlchemyMachineRepository(session)

    @provide
    def inventory_store(self, session: AsyncSession) -> InventoryStore:
        return SqlAlchemyInventoryStore(session)

    @provide
    def recommendation_store(self, session: AsyncSession) -> RecommendationStore:
        return SqlAlchemyRecommendationStore(session)

    @provide
    def change_store(self, session: AsyncSession) -> ChangeStore:
        return SqlAlchemyChangeStore(session)

    @provide
    def health_store(self, session: AsyncSession) -> HealthStore:
        return SqlAlchemyHealthStore(session)

    @provide
    def managed_packages(self, session: AsyncSession) -> ManagedPackages:
        return SqlAlchemyManagedPackages(session)

    @provide
    def alert_store(self, session: AsyncSession) -> AlertStore:
        return SqlAlchemyAlertStore(session)

    @provide
    def metrics_store(self, session: AsyncSession) -> MetricsStore:
        return SqlAlchemyMetricsStore(session)

    @provide
    def pull_identity(
        self,
        tokens: ApiTokenRepository,
        machine_tokens: MachineTokenRepository,
        workspaces: WorkspaceRepository,
        machines: MachineRepository,
    ) -> PullIdentity:
        return PullIdentity(tokens, machine_tokens, workspaces, machines)

    @provide
    def create_machine_token(
        self,
        tokens: MachineTokenRepository,
        playbooks: PlaybookRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
    ) -> CreateMachineToken:
        return CreateMachineToken(tokens, playbooks, unit_of_work, activity)

    @provide
    def create_onboarding_token(
        self, tokens: MachineTokenRepository, unit_of_work: UnitOfWork, activity: ActivityLog
    ) -> CreateOnboardingToken:
        return CreateOnboardingToken(tokens, unit_of_work, activity)

    @provide
    def list_machine_tokens(self, tokens: MachineTokenRepository) -> ListMachineTokens:
        return ListMachineTokens(tokens)

    @provide
    def revoke_machine_token(
        self,
        tokens: MachineTokenRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
        jobs: JobRepository,
    ) -> RevokeMachineToken:
        return RevokeMachineToken(tokens, unit_of_work, activity, jobs)

    @provide
    def load_principal(self, workspaces: WorkspaceRepository) -> LoadPrincipal:
        return LoadPrincipal(workspaces)

    @provide
    def list_workspaces(self, workspaces: WorkspaceRepository) -> ListWorkspaces:
        return ListWorkspaces(workspaces)

    @provide
    def get_workspace(
        self, workspaces: WorkspaceRepository, organizations: OrganizationRepository
    ) -> GetWorkspace:
        return GetWorkspace(workspaces, organizations)

    @provide
    def create_team(self, workspaces: WorkspaceRepository, unit_of_work: UnitOfWork) -> CreateTeam:
        return CreateTeam(workspaces, unit_of_work)

    @provide
    def rename_workspace(
        self,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
        organizations: OrganizationRepository,
    ) -> RenameWorkspace:
        return RenameWorkspace(workspaces, unit_of_work, activity, organizations)

    @provide
    def delete_workspace(
        self,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
        organizations: OrganizationRepository,
        organization_activity: OrganizationActivityLog,
    ) -> DeleteWorkspace:
        return DeleteWorkspace(
            workspaces, unit_of_work, activity, organizations, organization_activity
        )

    @provide
    def restore_workspace(
        self,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
        organizations: OrganizationRepository,
        organization_activity: OrganizationActivityLog,
    ) -> RestoreWorkspace:
        return RestoreWorkspace(
            workspaces, unit_of_work, activity, organizations, organization_activity
        )

    @provide
    def add_team_member(
        self,
        organizations: OrganizationRepository,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
    ) -> AddTeamMember:
        return AddTeamMember(organizations, workspaces, unit_of_work, activity)

    @provide
    def create_organization(
        self,
        organizations: OrganizationRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
    ) -> CreateOrganization:
        return CreateOrganization(organizations, unit_of_work, activity)

    @provide
    def list_organizations(self, organizations: OrganizationRepository) -> ListOrganizations:
        return ListOrganizations(organizations)

    @provide
    def get_organization(self, organizations: OrganizationRepository) -> GetOrganization:
        return GetOrganization(organizations)

    @provide
    def rename_organization(
        self,
        organizations: OrganizationRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
    ) -> RenameOrganization:
        return RenameOrganization(organizations, unit_of_work, activity)

    @provide
    def delete_organization(
        self,
        organizations: OrganizationRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
        team_activity: ActivityLog,
    ) -> DeleteOrganization:
        return DeleteOrganization(organizations, unit_of_work, activity, team_activity)

    @provide
    def restore_organization(
        self,
        organizations: OrganizationRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
        team_activity: ActivityLog,
    ) -> RestoreOrganization:
        return RestoreOrganization(organizations, unit_of_work, activity, team_activity)

    @provide
    def list_organization_teams(
        self, organizations: OrganizationRepository
    ) -> ListOrganizationTeams:
        return ListOrganizationTeams(organizations)

    @provide
    def create_organization_team(
        self,
        organizations: OrganizationRepository,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
        team_activity: ActivityLog,
    ) -> CreateOrganizationTeam:
        return CreateOrganizationTeam(
            organizations, workspaces, unit_of_work, activity, team_activity
        )

    @provide
    def archive_organization_team(
        self,
        organizations: OrganizationRepository,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
        team_activity: ActivityLog,
    ) -> ArchiveOrganizationTeam:
        return ArchiveOrganizationTeam(
            organizations, workspaces, unit_of_work, activity, team_activity
        )

    @provide
    def move_team_in(
        self,
        organizations: OrganizationRepository,
        workspaces: WorkspaceRepository,
        invitations: InvitationRepository,
        providers: ProviderRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
        team_activity: ActivityLog,
    ) -> MoveTeamIn:
        return MoveTeamIn(
            organizations,
            workspaces,
            invitations,
            providers,
            unit_of_work,
            activity,
            team_activity,
        )

    @provide
    def detach_team(
        self,
        organizations: OrganizationRepository,
        workspaces: WorkspaceRepository,
        providers: ProviderRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
        team_activity: ActivityLog,
    ) -> DetachTeam:
        return DetachTeam(
            organizations, workspaces, providers, unit_of_work, activity, team_activity
        )

    @provide
    def restore_organization_team(
        self,
        organizations: OrganizationRepository,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
        team_activity: ActivityLog,
    ) -> RestoreOrganizationTeam:
        return RestoreOrganizationTeam(
            organizations, workspaces, unit_of_work, activity, team_activity
        )

    @provide
    def assign_team_member(
        self,
        organizations: OrganizationRepository,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
        team_activity: ActivityLog,
    ) -> AssignTeamMember:
        return AssignTeamMember(organizations, workspaces, unit_of_work, activity, team_activity)

    @provide
    def list_organization_members(
        self, organizations: OrganizationRepository
    ) -> ListOrganizationMembers:
        return ListOrganizationMembers(organizations)

    @provide
    def change_organization_role(
        self,
        organizations: OrganizationRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
    ) -> ChangeOrganizationRole:
        return ChangeOrganizationRole(organizations, unit_of_work, activity)

    @provide
    def remove_organization_member(
        self,
        organizations: OrganizationRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
        team_activity: ActivityLog,
    ) -> RemoveOrganizationMember:
        return RemoveOrganizationMember(organizations, unit_of_work, activity, team_activity)

    @provide
    def list_members(self, workspaces: WorkspaceRepository) -> ListMembers:
        return ListMembers(workspaces)

    @provide
    def change_role(
        self,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
        policies: WorkspacePolicyRepository,
    ) -> ChangeRole:
        return ChangeRole(workspaces, unit_of_work, activity, policies)

    @provide
    def remove_member(
        self,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
        policies: WorkspacePolicyRepository,
    ) -> RemoveMember:
        return RemoveMember(workspaces, unit_of_work, activity, policies)

    @provide
    def list_invitations(self, invitations: InvitationRepository) -> ListInvitations:
        return ListInvitations(invitations)

    @provide
    def invite_member(
        self,
        workspaces: WorkspaceRepository,
        invitations: InvitationRepository,
        users: UserRepository,
        limiter: RateLimiter,
        mailer: InvitationMailer,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
    ) -> InviteMember:
        return InviteMember(workspaces, invitations, users, limiter, mailer, unit_of_work, activity)

    @provide
    def revoke_invitation(
        self, invitations: InvitationRepository, unit_of_work: UnitOfWork, activity: ActivityLog
    ) -> RevokeInvitation:
        return RevokeInvitation(invitations, unit_of_work, activity)

    @provide
    def inspect_invitation(self, invitations: InvitationRepository) -> InspectInvitation:
        return InspectInvitation(invitations)

    @provide
    def accept_invitation(
        self,
        workspaces: WorkspaceRepository,
        invitations: InvitationRepository,
        users: UserRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
    ) -> AcceptInvitation:
        return AcceptInvitation(workspaces, invitations, users, unit_of_work, activity)

    @provide
    def list_organization_invitations(
        self, invitations: OrgInvitationRepository
    ) -> ListOrganizationInvitations:
        return ListOrganizationInvitations(invitations)

    @provide
    def invite_to_organization(
        self,
        organizations: OrganizationRepository,
        workspaces: WorkspaceRepository,
        invitations: OrgInvitationRepository,
        users: UserRepository,
        limiter: RateLimiter,
        mailer: InvitationMailer,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
    ) -> InviteToOrganization:
        return InviteToOrganization(
            organizations,
            workspaces,
            invitations,
            users,
            limiter,
            mailer,
            unit_of_work,
            activity,
        )

    @provide
    def revoke_organization_invitation(
        self,
        organizations: OrganizationRepository,
        invitations: OrgInvitationRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
    ) -> RevokeOrganizationInvitation:
        return RevokeOrganizationInvitation(organizations, invitations, unit_of_work, activity)

    @provide
    def inspect_organization_invitation(
        self, invitations: OrgInvitationRepository
    ) -> InspectOrganizationInvitation:
        return InspectOrganizationInvitation(invitations)

    @provide
    def accept_organization_invitation(
        self,
        organizations: OrganizationRepository,
        workspaces: WorkspaceRepository,
        invitations: OrgInvitationRepository,
        users: UserRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
        team_activity: ActivityLog,
    ) -> AcceptOrganizationInvitation:
        return AcceptOrganizationInvitation(
            organizations,
            workspaces,
            invitations,
            users,
            unit_of_work,
            activity,
            team_activity,
        )

    @provide
    def move_playbook(
        self,
        playbooks: PlaybookRepository,
        versions: VersionRepository,
        compiled: CompiledScriptRepository,
        insights: PlaybookInsights,
        machine_tokens: MachineTokenRepository,
        unit_of_work: UnitOfWork,
        policies: WorkspacePolicyRepository,
        version_policy: VersionPolicyRepository,
        activity: ActivityLog,
        requests: ChangeRequestRepository,
        approvals: ApprovalRepository,
        approval_requests: ApprovalRequests,
        listings: ListingRepository,
    ) -> MovePlaybook:
        return MovePlaybook(
            playbooks,
            versions,
            compiled,
            insights,
            machine_tokens,
            unit_of_work,
            policies,
            version_policy,
            activity,
            requests,
            approvals,
            approval_requests,
            listings,
        )

    @provide
    def get_policy(self, policies: WorkspacePolicyRepository) -> GetPolicy:
        return GetPolicy(policies)

    @provide
    def update_policy(
        self,
        policies: WorkspacePolicyRepository,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
        requests: ChangeRequestRepository,
        tasks: TaskQueue,
        approvals: ApprovalRequests,
    ) -> UpdatePolicy:
        return UpdatePolicy(
            policies, workspaces, unit_of_work, activity, requests, tasks, approvals
        )

    @provide
    def list_workspace_ip_rules(self, policies: WorkspacePolicyRepository) -> ListWorkspaceIpRules:
        return ListWorkspaceIpRules(policies)

    @provide
    def add_workspace_ip_rule(
        self, policies: WorkspacePolicyRepository, unit_of_work: UnitOfWork, activity: ActivityLog
    ) -> AddWorkspaceIpRule:
        return AddWorkspaceIpRule(policies, unit_of_work, activity)

    @provide
    def remove_workspace_ip_rule(
        self, policies: WorkspacePolicyRepository, unit_of_work: UnitOfWork, activity: ActivityLog
    ) -> RemoveWorkspaceIpRule:
        return RemoveWorkspaceIpRule(policies, unit_of_work, activity)

    @provide
    def list_activity(self, activity: ActivityLog) -> ListActivity:
        return ListActivity(activity)

    @provide
    def list_channels(self, notifications: NotificationRepository) -> ListChannels:
        return ListChannels(notifications)

    @provide
    def create_channel(
        self,
        notifications: NotificationRepository,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
        settings: Settings,
    ) -> CreateChannel:
        return CreateChannel(
            notifications,
            workspaces,
            unit_of_work,
            activity,
            allow_private=settings.platform.webhook_allow_private,
        )

    @provide
    def remove_channel(
        self,
        notifications: NotificationRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
    ) -> RemoveChannel:
        return RemoveChannel(notifications, unit_of_work, activity)

    @provide
    def test_channel(
        self, notifications: NotificationRepository, unit_of_work: UnitOfWork
    ) -> TestChannel:
        return TestChannel(notifications, unit_of_work)

    @provide
    def list_deliveries(self, notifications: NotificationRepository) -> ListDeliveries:
        return ListDeliveries(notifications)
