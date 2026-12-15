"""Dependencies are constructed explicitly rather than by class introspection.

dishka reads constructor annotations at runtime, whereas the application and
infrastructure classes keep theirs in ``TYPE_CHECKING`` blocks as ruff requires. Wiring
them here keeps that knowledge in the DI layer instead of constraining how every other
module may import its own types.
"""

from collections.abc import AsyncIterator

from dishka import Provider, Scope, from_context, provide
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from src.app.application.ai.resolve import ResolveModel
from src.app.application.catalog.use_cases import (
    BrowseCatalog,
    ManageListing,
    ReadCatalogEntry,
)
from src.app.application.common.ports.advisory_lock import AdvisoryLock
from src.app.application.common.ports.ai_allowance import AiAllowance
from src.app.application.common.ports.ai_ledger import AiLedger
from src.app.application.common.ports.ai_models import AiAdapters
from src.app.application.common.ports.blob_store import BlobStore, BlobSweep
from src.app.application.common.ports.cache import Cache
from src.app.application.common.ports.catalog_reader import CatalogReader
from src.app.application.common.ports.email_sender import EmailSender
from src.app.application.common.ports.event_bus import EventBus
from src.app.application.common.ports.identity_provider import (
    IdentityProvider,
    IdentityProviders,
)
from src.app.application.common.ports.live_samples import LiveSamples
from src.app.application.common.ports.login_code import LoginCodes
from src.app.application.common.ports.mfa_challenges import MfaChallenges
from src.app.application.common.ports.oauth_flows import OAuthFlows
from src.app.application.common.ports.one_time_token import OneTimeTokens
from src.app.application.common.ports.password_hasher import PasswordHasher
from src.app.application.common.ports.pull_allowance import PullAllowance
from src.app.application.common.ports.pull_audit import PullAudit
from src.app.application.common.ports.pull_counter import PullCounter
from src.app.application.common.ports.rate_limiter import RateLimiter
from src.app.application.common.ports.script_checker import ScriptChecker
from src.app.application.common.ports.script_signer import NoSigner, ScriptSigner
from src.app.application.common.ports.secret_box import NoSecretBox, SecretBox
from src.app.application.common.ports.task_queue import TaskQueue, TaskStore
from src.app.application.common.ports.token_denylist import TokenDenylist
from src.app.application.common.ports.token_service import TokenService
from src.app.application.common.ports.token_usage import TokenUsage
from src.app.application.common.ports.unit_of_work import UnitOfWork
from src.app.application.common.ports.vulnerability_database import VulnerabilityDatabase
from src.app.application.common.ports.web_search import WebSearch
from src.app.application.common.ports.webhook_sender import WebhookSender
from src.app.application.common.signals import CommitSignals
from src.app.application.fleet.alerts import EvaluateAlerts, ManageAlerts
from src.app.application.fleet.changes import ChangesHandler, FleetChanges, MachineChanges
from src.app.application.fleet.enrol_throttle import EnrolThrottle
from src.app.application.fleet.health import (
    FleetHealth,
    HealthHandler,
    HealthReader,
    MachineHealth,
)
from src.app.application.fleet.inventory import (
    FleetConsistency,
    FleetSearch,
    InventoryStoredHandler,
    MachineInventory,
    RequestScan,
    StoreInventory,
)
from src.app.application.fleet.metrics import MaintainMetrics, MetricsView, RollupMetrics
from src.app.application.fleet.recommendations import (
    DismissRecommendation,
    MachineRecommendations,
    RecommendationDrafts,
    RecommendationSummary,
    RecommendHandler,
)
from src.app.application.fleet.use_cases import EnrolMachine, Fleet, Heartbeat
from src.app.application.jobs.deliver_notifications import DeliverNotifications
from src.app.application.jobs.prune_activity import PruneActivity
from src.app.application.jobs.prune_pulls import PrunePullEvents
from src.app.application.jobs.prune_tokens import PruneRefreshTokens
from src.app.application.jobs.purge_accounts import PurgeAccounts
from src.app.application.jobs.scan_packages import ScanPackages
from src.app.application.jobs.sign_existing import SignExisting
from src.app.application.playbooks.services.approval_requests import (
    ApprovalRequests,
    RequestApproval,
)
from src.app.application.playbooks.services.gate import PublishGate
from src.app.application.playbooks.services.generation_quota import GenerationQuota
from src.app.application.playbooks.services.insights import PlaybookInsights
from src.app.application.playbooks.services.publish_throttle import PublishThrottle
from src.app.application.playbooks.services.pull_identity import PullIdentity
from src.app.application.playbooks.services.pull_throttle import (
    CatalogThrottle,
    HeartbeatThrottle,
    InventoryThrottle,
    PullThrottle,
)
from src.app.application.playbooks.services.validate_throttle import ValidateThrottle
from src.app.application.playbooks.services.version_holds import VersionHolds
from src.app.application.playbooks.services.version_signing import VersionSigning
from src.app.application.playbooks.task_handlers import AnalyzeVersionHandler
from src.app.application.playbooks.use_cases.analyze_version import (
    AnalyzePending,
    AnalyzeVersion,
    GetAnalysis,
    RetryAnalysis,
)
from src.app.application.playbooks.use_cases.approvals import (
    DecideApproval,
    GetApproval,
    ListPendingApprovals,
)
from src.app.application.playbooks.use_cases.compile_target import CompileTarget
from src.app.application.playbooks.use_cases.create_playbook import CreatePlaybook
from src.app.application.playbooks.use_cases.edit_playbook import (
    DeletePlaybook,
    RenamePlaybook,
    SetPlaybookAccess,
    SetPlaybookTags,
)
from src.app.application.playbooks.use_cases.explain_version import ExplainVersion
from src.app.application.playbooks.use_cases.fork_playbook import ForkPlaybook
from src.app.application.playbooks.use_cases.generate_steps import (
    GenerateSteps,
    GetGenerationStatus,
)
from src.app.application.playbooks.use_cases.get_overview import GetOverview
from src.app.application.playbooks.use_cases.ip_rules import AddIpRule, ListIpRules, RemoveIpRule
from src.app.application.playbooks.use_cases.link_policy import (
    GetHold,
    GetLimits,
    ReleaseVersion,
    SetLimits,
    WithdrawRelease,
)
from src.app.application.playbooks.use_cases.machines import (
    ListMachines,
    ListVulnerabilities,
    MachineTimeline,
)
from src.app.application.playbooks.use_cases.mint_version import MintVersion
from src.app.application.playbooks.use_cases.playbook_stats import GetPlaybookStats
from src.app.application.playbooks.use_cases.pull_script import PullScript
from src.app.application.playbooks.use_cases.read_playbooks import (
    GetPlaybook,
    GetVersion,
    GetVersionScript,
    ListPlaybooks,
    ListTags,
    ListVersions,
)
from src.app.application.playbooks.use_cases.resolve_short_id import ResolveShortId
from src.app.application.playbooks.use_cases.restore_version import RestoreVersion
from src.app.application.playbooks.use_cases.run_history import ListRuns, RecordRun
from src.app.application.playbooks.use_cases.sign_script import SignScript
from src.app.application.playbooks.use_cases.validate_steps import ValidateSteps
from src.app.application.users.services.access_revoker import AccessRevoker
from src.app.application.users.services.account_mailer import AccountMailer
from src.app.application.users.services.auth_throttle import AuthThrottle
from src.app.application.users.services.first_verification import FirstVerification
from src.app.application.users.services.handle_generator import HandleGenerator
from src.app.application.users.services.login_code_mailer import LoginCodeMailer
from src.app.application.users.services.reauthentication import Reauthentication
from src.app.application.users.services.second_factor import SecondFactor
from src.app.application.users.services.session_issuer import SessionIssuer
from src.app.application.users.services.username_policy import UsernamePolicy
from src.app.application.users.use_cases.account_lifecycle import (
    ConfirmReactivation,
    DeactivateAccount,
)
from src.app.application.users.use_cases.api_tokens import (
    CreateApiToken,
    ListApiTokens,
    RevokeApiToken,
)
from src.app.application.users.use_cases.authenticate_user import AuthenticateUser
from src.app.application.users.use_cases.change_password import ChangePassword
from src.app.application.users.use_cases.check_email import CheckEmail
from src.app.application.users.use_cases.claim_username import ClaimUsername
from src.app.application.users.use_cases.get_public_profile import GetPublicProfile
from src.app.application.users.use_cases.get_session import GetSession
from src.app.application.users.use_cases.get_user import GetUser
from src.app.application.users.use_cases.handoff import ExchangeHandoff, IssueHandoff
from src.app.application.users.use_cases.login_with_code import LoginWithCode, RequestLoginCode
from src.app.application.users.use_cases.logout import Logout
from src.app.application.users.use_cases.logout_everywhere import LogoutEverywhere
from src.app.application.users.use_cases.manage_sessions import ListSessions, RevokeSession
from src.app.application.users.use_cases.mfa import ManageMfa, VerifyMfaSignIn
from src.app.application.users.use_cases.oauth import (
    LinkProvider,
    ListIdentities,
    OAuthGate,
    SignInWithProvider,
    StartProviderLink,
    UnlinkIdentity,
)
from src.app.application.users.use_cases.refresh_session import RefreshSession
from src.app.application.users.use_cases.register_user import RegisterUser
from src.app.application.users.use_cases.reset_password import (
    RequestPasswordReset,
    ResetPassword,
)
from src.app.application.users.use_cases.set_onboarding_intent import SetOnboardingIntent
from src.app.application.users.use_cases.verify_email import (
    ConfirmEmailVerification,
    RequestEmailVerification,
)
from src.app.application.workspaces.notifications import Notifier, NotifyingActivityLog
from src.app.core.config.settings import Settings
from src.app.domain.catalog.listing import ListingRepository
from src.app.domain.change_requests.request import ChangeRequestRepository
from src.app.domain.fleet.alerts import AlertStore
from src.app.domain.fleet.changes import ChangeStore
from src.app.domain.fleet.health import HealthStore
from src.app.domain.fleet.inventory import InventoryStore
from src.app.domain.fleet.machine import (
    HEARTBEAT_EVERY_SECONDS,
    MachinePlaybooks,
    MachineRepository,
)
from src.app.domain.fleet.metrics import MetricsStore
from src.app.domain.fleet.recommendations import ManagedPackages, RecommendationStore
from src.app.domain.machine_jobs.job import JobRepository
from src.app.domain.packages.advisories import PackageScanRepository
from src.app.domain.playbooks.repositories.analysis_repository import AnalysisRepository
from src.app.domain.playbooks.repositories.approval_repository import ApprovalRepository
from src.app.domain.playbooks.repositories.compiled_script_repository import (
    CompiledScriptRepository,
)
from src.app.domain.playbooks.repositories.ip_rule_repository import IpRuleRepository
from src.app.domain.playbooks.repositories.machine_activity_repository import (
    MachineActivityRepository,
)
from src.app.domain.playbooks.repositories.overview_repository import OverviewRepository
from src.app.domain.playbooks.repositories.playbook_repository import PlaybookRepository
from src.app.domain.playbooks.repositories.playbook_stats_repository import (
    PlaybookStatsRepository,
)
from src.app.domain.playbooks.repositories.pull_stats_repository import PullStatsRepository
from src.app.domain.playbooks.repositories.run_repository import RunRepository
from src.app.domain.playbooks.repositories.signature_repository import (
    VersionSignatureRepository,
)
from src.app.domain.playbooks.repositories.tag_repository import TagRepository
from src.app.domain.playbooks.repositories.version_policy_repository import VersionPolicyRepository
from src.app.domain.playbooks.repositories.version_repository import VersionRepository
from src.app.domain.steps.repositories.step_repository import StepRepository
from src.app.domain.users.identities.identity import IdentityRepository
from src.app.domain.users.mfa.repository import MfaRepository
from src.app.domain.users.repositories.api_token_repository import ApiTokenRepository
from src.app.domain.users.repositories.refresh_token_repository import RefreshTokenRepository
from src.app.domain.users.repositories.user_repository import UserRepository
from src.app.domain.workspaces.activity import ActivityLog
from src.app.domain.workspaces.machine_tokens import MachineTokenRepository
from src.app.domain.workspaces.notifications import NotificationRepository
from src.app.domain.workspaces.organizations import (
    OrganizationActivityLog,
    OrganizationRepository,
)
from src.app.domain.workspaces.policy import WorkspacePolicyRepository
from src.app.domain.workspaces.repositories import WorkspaceRepository
from src.app.infrastructure.ai.model_clients import ModelClients
from src.app.infrastructure.ai.transcriber import FakeTranscriber, OpenAiTranscriber
from src.app.infrastructure.blobs.blob_lru import BlobLru
from src.app.infrastructure.blobs.cached_blob_store import CachedBlobStore
from src.app.infrastructure.blobs.postgres_blob_store import PostgresBlobStore
from src.app.infrastructure.blobs.postgres_blob_sweep import PostgresBlobSweep
from src.app.infrastructure.cache.redis_cache import RedisCache
from src.app.infrastructure.cache.redis_live_samples import RedisLiveSamples
from src.app.infrastructure.cache.redis_login_codes import RedisLoginCodes
from src.app.infrastructure.cache.redis_mfa_challenges import RedisMfaChallenges
from src.app.infrastructure.cache.redis_oauth_flows import RedisOAuthFlows
from src.app.infrastructure.cache.redis_one_time_token import RedisOneTimeTokens
from src.app.infrastructure.cache.redis_rate_limiter import RedisRateLimiter
from src.app.infrastructure.cache.redis_token_denylist import RedisTokenDenylist
from src.app.infrastructure.email.console_email_sender import ConsoleEmailSender
from src.app.infrastructure.email.smtp_email_sender import SmtpEmailSender
from src.app.infrastructure.external.oauth_providers import (
    GitHubIdentityProvider,
    GoogleIdentityProvider,
)
from src.app.infrastructure.external.osv import OsvClient
from src.app.infrastructure.external.tavily import DisabledWebSearch, TavilySearch
from src.app.infrastructure.external.webhook_sender import HttpxWebhookSender
from src.app.infrastructure.messaging.redis_event_bus import RedisEventBus
from src.app.infrastructure.persistence.sqlalchemy.advisory_lock import PostgresAdvisoryLock
from src.app.infrastructure.persistence.sqlalchemy.repositories.analysis_repository import (
    SqlAlchemyAnalysisRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.api_token_repository import (
    SqlAlchemyApiTokenRepository,
    SqlAlchemyTokenUsage,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.approval_repository import (
    SqlAlchemyApprovalRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.catalog_reader import (
    SqlAlchemyCatalogReader,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.compiled_script_repository import (
    SqlAlchemyCompiledScriptRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.identity_repository import (
    SqlAlchemyIdentityRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.ip_rule_repository import (
    SqlAlchemyIpRuleRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.listing_repository import (
    SqlAlchemyListingRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.machine_activity_repository import (
    SqlAlchemyMachineActivityRepository,
    SqlAlchemyPullAudit,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.machine_playbooks import (
    SqlAlchemyMachinePlaybooks,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.mfa_repository import (
    SqlAlchemyMfaRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.notification_repository import (
    SqlAlchemyNotificationRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.overview_repository import (
    SqlAlchemyOverviewRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.package_scan_repository import (
    SqlAlchemyPackageScanRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.playbook_repository import (
    SqlAlchemyPlaybookRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.playbook_stats_repository import (
    SqlAlchemyPlaybookStatsRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.policy_repository import (
    SqlAlchemyActivityLog,
    SqlAlchemyPullAllowance,
    SqlAlchemyVersionPolicyRepository,
    SqlAlchemyWorkspacePolicyRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.pull_stats_repository import (
    SqlAlchemyPullCounter,
    SqlAlchemyPullStatsRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.refresh_token_repository import (
    SqlAlchemyRefreshTokenRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.run_repository import (
    SqlAlchemyRunRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.signature_repository import (
    SqlAlchemyVersionSignatureRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.step_repository import (
    SqlAlchemyStepRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.tag_repository import (
    SqlAlchemyTagRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.user_repository import (
    SqlAlchemyUserRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.version_repository import (
    SqlAlchemyVersionRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.unit_of_work import SqlAlchemyUnitOfWork
from src.app.infrastructure.queue.sqlalchemy_task_queue import SqlAlchemyTaskQueue
from src.app.infrastructure.queue.task_store import SqlAlchemyTaskStore
from src.app.infrastructure.security.aes_secret_box import AesSecretBox
from src.app.infrastructure.security.jwt_provider import JwtTokenService
from src.app.infrastructure.security.minisign import MinisignSigner
from src.app.infrastructure.security.password_hasher import BcryptPasswordHasher
from src.app.infrastructure.validation.shellcheck_adapter import ShellcheckAdapter
from src.app.presentation.api.v1.dependencies.dictation import DictationSlots


class AppProvider(Provider):
    """Built once per process; the engine's pool lives and dies with the container."""

    scope = Scope.APP

    settings = from_context(provides=Settings)

    @provide
    async def engine(self, settings: Settings) -> AsyncIterator[AsyncEngine]:
        created = create_async_engine(
            settings.database.url,
            pool_pre_ping=True,
            hide_parameters=True,
            pool_timeout=settings.database.pool_timeout_seconds,
            connect_args={
                "prepare_threshold": None,
                "connect_timeout": settings.database.connect_timeout_seconds,
            },
        )
        yield created
        await created.dispose()

    @provide
    def session_factory(self, engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
        return async_sessionmaker(engine, expire_on_commit=False)

    @provide
    def password_hasher(self, settings: Settings) -> PasswordHasher:
        return BcryptPasswordHasher(rounds=settings.security.bcrypt_rounds)

    @provide
    def token_service(self, settings: Settings) -> TokenService:
        return JwtTokenService(settings.security)

    @provide
    def token_usage(self, session_factory: async_sessionmaker[AsyncSession]) -> TokenUsage:
        return SqlAlchemyTokenUsage(session_factory)

    @provide
    def pull_counter(self, session_factory: async_sessionmaker[AsyncSession]) -> PullCounter:
        return SqlAlchemyPullCounter(session_factory)

    @provide
    def pull_audit(self, session_factory: async_sessionmaker[AsyncSession]) -> PullAudit:
        return SqlAlchemyPullAudit(session_factory)

    @provide
    def pull_allowance(self, session_factory: async_sessionmaker[AsyncSession]) -> PullAllowance:
        return SqlAlchemyPullAllowance(session_factory)

    @provide
    def script_checker(self) -> ScriptChecker:
        """APP scope: the adapter holds no state beyond the binary's name, and every call
        spawns its own process."""
        return ShellcheckAdapter()

    @provide
    async def redis_client(self, settings: Settings) -> AsyncIterator[Redis]:
        """decode_responses so the cache port can deal in str; the pool lives and dies with
        the container, exactly as the database engine does."""
        # Without these a Redis that accepts the connection and never answers would hold every
        # request on the denylist check and every pull on its throttle: the fail-open paths only
        # trigger on an error, and a hang never raises one. A pub/sub `listen()` blocks without a
        # read timeout, so the signal listener is unaffected.
        created: Redis = Redis.from_url(
            settings.redis.url,
            decode_responses=True,
            socket_timeout=settings.redis.socket_timeout_seconds,
            socket_connect_timeout=settings.redis.connect_timeout_seconds,
            health_check_interval=settings.redis.health_check_interval_seconds,
        )
        yield created
        await created.aclose()

    @provide
    async def event_bus(self, client: Redis) -> AsyncIterator[EventBus]:
        bus = RedisEventBus(client)
        yield bus
        await bus.close()

    @provide
    def task_store(self, session_factory: async_sessionmaker[AsyncSession]) -> TaskStore:
        return SqlAlchemyTaskStore(session_factory)

    @provide
    def blob_lru(self, settings: Settings) -> BlobLru:
        return BlobLru(settings.platform.pull_cache_bytes)

    @provide
    def blob_sweep(self, session_factory: async_sessionmaker[AsyncSession]) -> BlobSweep:
        return PostgresBlobSweep(session_factory)

    @provide
    def cache(self, client: Redis) -> Cache:
        return RedisCache(client)

    @provide
    def live_samples(self, client: Redis) -> LiveSamples:
        return RedisLiveSamples(client)

    @provide
    def rate_limiter(self, client: Redis) -> RateLimiter:
        return RedisRateLimiter(client)

    @provide
    def token_denylist(self, client: Redis) -> TokenDenylist:
        return RedisTokenDenylist(client)

    @provide
    def access_revoker(
        self, tokens: TokenService, denylist: TokenDenylist, settings: Settings
    ) -> AccessRevoker:
        return AccessRevoker(tokens, denylist, settings.security.access_token_ttl_seconds)

    @provide
    def one_time_tokens(self, client: Redis) -> OneTimeTokens:
        return RedisOneTimeTokens(client)

    @provide
    def mfa_challenges(self, client: Redis) -> MfaChallenges:
        return RedisMfaChallenges(client)

    @provide
    def oauth_flows(self, client: Redis) -> OAuthFlows:
        return RedisOAuthFlows(client)

    @provide
    def identity_providers(self, settings: Settings) -> IdentityProviders:
        oauth = settings.oauth
        oauth.require_whole_apps()
        providers: list[IdentityProvider] = []
        if oauth.github_client_id and oauth.github_client_secret:
            providers.append(
                GitHubIdentityProvider(
                    oauth.github_client_id, oauth.github_client_secret.get_secret_value()
                )
            )
        if oauth.google_client_id and oauth.google_client_secret:
            providers.append(
                GoogleIdentityProvider(
                    oauth.google_client_id, oauth.google_client_secret.get_secret_value()
                )
            )
        return IdentityProviders(providers)

    @provide
    def secret_box(self, settings: Settings) -> SecretBox:
        key = settings.mfa.key
        return NoSecretBox() if key is None else AesSecretBox.from_hex(key.get_secret_value())

    @provide
    def login_codes(self, client: Redis, settings: Settings) -> LoginCodes:
        """Keyed with the active signing key, so there is one secret to manage. Rotating it
        invalidates codes in flight, which live at most ten minutes."""
        security = settings.security
        return RedisLoginCodes(client, security.require_keyring()[security.active_kid].encode())

    @provide
    def email_sender(self, settings: Settings) -> EmailSender:
        """The console backend keeps a local run from needing an SMTP server; swapping in a
        transactional provider later is one more branch here."""
        if settings.email.backend == "smtp":
            settings.email.require_smtp_credentials()
            return SmtpEmailSender(settings.email)
        return ConsoleEmailSender()

    @provide
    def account_mailer(
        self,
        tokens: OneTimeTokens,
        sender: EmailSender,
        cache: Cache,
        settings: Settings,
    ) -> AccountMailer:
        return AccountMailer(tokens, sender, cache, settings.email, settings.token_ttls)

    @provide
    def login_code_mailer(
        self, codes: LoginCodes, sender: EmailSender, cache: Cache, settings: Settings
    ) -> LoginCodeMailer:
        return LoginCodeMailer(codes, sender, cache, settings.login_codes)

    @provide
    def auth_throttle(self, limiter: RateLimiter, cache: Cache, settings: Settings) -> AuthThrottle:
        return AuthThrottle(
            limiter,
            cache,
            settings.throttle,
            require_client_ip=settings.platform.trusted_proxy_hops > 0,
        )


class RequestProvider(Provider):
    """One session, and therefore one transaction, per request."""

    scope = Scope.REQUEST

    @provide
    async def session(
        self, session_factory: async_sessionmaker[AsyncSession]
    ) -> AsyncIterator[AsyncSession]:
        async with session_factory() as opened:
            yield opened

    @provide
    def pull_throttle(self, limiter: RateLimiter, settings: Settings) -> PullThrottle:
        return PullThrottle(
            limiter,
            limit=settings.throttle.pull_per_ip,
            window_seconds=settings.throttle.pull_window_seconds,
        )

    @provide
    def validate_throttle(self, limiter: RateLimiter, settings: Settings) -> ValidateThrottle:
        return ValidateThrottle(
            limiter,
            limit=settings.throttle.validate_per_user,
            window_seconds=settings.throttle.validate_window_seconds,
        )

    @provide
    def publish_throttle(self, limiter: RateLimiter, settings: Settings) -> PublishThrottle:
        return PublishThrottle(
            limiter,
            limit=settings.throttle.publish_per_user,
            window_seconds=settings.throttle.publish_window_seconds,
        )

    @provide
    def validate_steps(self, gate: PublishGate, throttle: ValidateThrottle) -> ValidateSteps:
        return ValidateSteps(gate, throttle)

    @provide
    def generation_quota(self, limiter: RateLimiter, settings: Settings) -> GenerationQuota:
        return GenerationQuota(limiter, limit=settings.generation.daily_limit)

    @provide
    def generate_steps(
        self,
        resolve: ResolveModel,
        adapters: AiAdapters,
        quota: GenerationQuota,
        validate: ValidateSteps,
        unit_of_work: UnitOfWork,
    ) -> GenerateSteps:
        return GenerateSteps(resolve, adapters, quota, validate, unit_of_work)

    @provide
    def compile_target(
        self,
        version: GetVersion,
        compiled: CompiledScriptRepository,
        validate: ValidateSteps,
        throttle: ValidateThrottle,
    ) -> CompileTarget:
        return CompileTarget(version, compiled, validate, throttle)

    @provide
    def explain_version(
        self,
        version: GetVersion,
        resolve: ResolveModel,
        adapters: AiAdapters,
        quota: GenerationQuota,
        cache: Cache,
        unit_of_work: UnitOfWork,
    ) -> ExplainVersion:
        return ExplainVersion(version, resolve, adapters, quota, cache, unit_of_work)

    @provide
    def generation_status(
        self, resolve: ResolveModel, quota: GenerationQuota
    ) -> GetGenerationStatus:
        return GetGenerationStatus(resolve, quota)

    @provide
    def pull_script(
        self,
        versions: VersionRepository,
        compiled: CompiledScriptRepository,
        rules: IpRuleRepository,
        throttle: PullThrottle,
        counter: PullCounter,
        identity: PullIdentity,
        workspaces: WorkspaceRepository,
        token_usage: TokenUsage,
        audit: PullAudit,
        policies: WorkspacePolicyRepository,
        version_policy: VersionPolicyRepository,
        holds: VersionHolds,
        allowance: PullAllowance,
        approvals: ApprovalRepository,
    ) -> PullScript:
        return PullScript(
            versions,
            compiled,
            rules,
            throttle,
            counter,
            identity,
            workspaces,
            token_usage,
            audit,
            policies,
            version_policy,
            holds,
            allowance,
            approvals,
        )

    @provide
    def approvals(self, session: AsyncSession) -> ApprovalRepository:
        return SqlAlchemyApprovalRepository(session)

    @provide
    def get_approval(
        self,
        versions: VersionRepository,
        approvals: ApprovalRepository,
        signatures: VersionSignatureRepository,
    ) -> GetApproval:
        return GetApproval(versions, approvals, signatures)

    @provide
    def decide_approval(
        self,
        versions: VersionRepository,
        approvals: ApprovalRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
        requests: ChangeRequestRepository,
        tasks: TaskQueue,
        playbooks: PlaybookRepository,
        signatures: VersionSignatureRepository,
        signing: VersionSigning,
    ) -> DecideApproval:
        return DecideApproval(
            versions,
            approvals,
            unit_of_work,
            activity,
            requests,
            tasks,
            playbooks,
            signatures,
            signing,
        )

    @provide
    def list_pending_approvals(self, approvals: ApprovalRepository) -> ListPendingApprovals:
        return ListPendingApprovals(approvals)

    @provide
    def workspace_policies(self, session: AsyncSession) -> WorkspacePolicyRepository:
        return SqlAlchemyWorkspacePolicyRepository(session)

    @provide
    def version_policy(self, session: AsyncSession) -> VersionPolicyRepository:
        return SqlAlchemyVersionPolicyRepository(session)

    @provide
    def activity_log(self, session: AsyncSession, notifier: Notifier) -> ActivityLog:
        return NotifyingActivityLog(SqlAlchemyActivityLog(session), notifier)

    @provide
    def version_holds(
        self,
        policies: WorkspacePolicyRepository,
        version_policy: VersionPolicyRepository,
        analyses: AnalysisRepository,
    ) -> VersionHolds:
        return VersionHolds(policies, version_policy, analyses)

    @provide
    def get_limits(
        self, versions: VersionRepository, version_policy: VersionPolicyRepository
    ) -> GetLimits:
        return GetLimits(versions, version_policy)

    @provide
    def set_limits(
        self,
        versions: VersionRepository,
        version_policy: VersionPolicyRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
    ) -> SetLimits:
        return SetLimits(versions, version_policy, unit_of_work, activity)

    @provide
    def get_hold(self, versions: VersionRepository, holds: VersionHolds) -> GetHold:
        return GetHold(versions, holds)

    @provide
    def release_version(
        self,
        versions: VersionRepository,
        version_policy: VersionPolicyRepository,
        holds: VersionHolds,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
    ) -> ReleaseVersion:
        return ReleaseVersion(versions, version_policy, holds, unit_of_work, activity)

    @provide
    def withdraw_release(
        self,
        versions: VersionRepository,
        version_policy: VersionPolicyRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
    ) -> WithdrawRelease:
        return WithdrawRelease(versions, version_policy, unit_of_work, activity)

    @provide
    def api_tokens(self, session: AsyncSession) -> ApiTokenRepository:
        return SqlAlchemyApiTokenRepository(session)

    @provide
    def create_api_token(
        self,
        tokens: ApiTokenRepository,
        reauthentication: Reauthentication,
        unit_of_work: UnitOfWork,
    ) -> CreateApiToken:
        return CreateApiToken(tokens, reauthentication, unit_of_work)

    @provide
    def list_api_tokens(self, tokens: ApiTokenRepository) -> ListApiTokens:
        return ListApiTokens(tokens)

    @provide
    def revoke_api_token(
        self, tokens: ApiTokenRepository, unit_of_work: UnitOfWork
    ) -> RevokeApiToken:
        return RevokeApiToken(tokens, unit_of_work)

    @provide
    def ip_rules(self, session: AsyncSession) -> IpRuleRepository:
        return SqlAlchemyIpRuleRepository(session)

    @provide
    def analyses(self, session: AsyncSession) -> AnalysisRepository:
        return SqlAlchemyAnalysisRepository(session)

    @provide
    def analyze_version(
        self,
        versions: VersionRepository,
        steps: StepRepository,
        analyses: AnalysisRepository,
        resolve: ResolveModel,
        adapters: AiAdapters,
        limiter: RateLimiter,
        unit_of_work: UnitOfWork,
        notifier: Notifier,
        settings: Settings,
    ) -> AnalyzeVersion:
        return AnalyzeVersion(
            versions,
            steps,
            analyses,
            resolve,
            adapters,
            limiter,
            unit_of_work,
            notifier,
            daily_limit=settings.generation.analysis_daily_limit,
        )

    @provide
    def get_analysis(
        self, versions: VersionRepository, analyses: AnalysisRepository, resolve: ResolveModel
    ) -> GetAnalysis:
        return GetAnalysis(versions, analyses, resolve)

    @provide
    def retry_analysis(
        self,
        versions: VersionRepository,
        analyses: AnalysisRepository,
        resolve: ResolveModel,
        unit_of_work: UnitOfWork,
        tasks: TaskQueue,
    ) -> RetryAnalysis:
        return RetryAnalysis(versions, analyses, resolve, unit_of_work, tasks)

    @provide
    def analyze_version_handler(self, analyze: AnalyzeVersion) -> AnalyzeVersionHandler:
        return AnalyzeVersionHandler(analyze)

    @provide
    def analyze_pending(
        self, analyses: AnalysisRepository, analyze: AnalyzeVersion
    ) -> AnalyzePending:
        return AnalyzePending(analyses, analyze)

    @provide
    def runs(self, session: AsyncSession) -> RunRepository:
        return SqlAlchemyRunRepository(session)

    @provide
    def record_run(
        self,
        versions: VersionRepository,
        rules: IpRuleRepository,
        identity: PullIdentity,
        runs: RunRepository,
        limiter: RateLimiter,
        unit_of_work: UnitOfWork,
        policies: WorkspacePolicyRepository,
        notifier: Notifier,
    ) -> RecordRun:
        return RecordRun(versions, rules, identity, runs, limiter, unit_of_work, policies, notifier)

    @provide
    def list_runs(self, playbooks: PlaybookRepository, runs: RunRepository) -> ListRuns:
        return ListRuns(playbooks, runs)

    @provide
    def machine_activity(self, session: AsyncSession) -> MachineActivityRepository:
        return SqlAlchemyMachineActivityRepository(session)

    @provide
    def package_scans(self, session: AsyncSession) -> PackageScanRepository:
        return SqlAlchemyPackageScanRepository(session)

    @provide(scope=Scope.APP)
    def dictation_slots(self, settings: Settings) -> DictationSlots:
        return DictationSlots(settings.assistant.dictation_concurrency)

    @provide(scope=Scope.APP)
    def openai_transcriber(
        self, clients: ModelClients, ledger: AiLedger, allowance: AiAllowance, settings: Settings
    ) -> OpenAiTranscriber:
        return OpenAiTranscriber(
            clients,
            ledger,
            allowance,
            timeout_seconds=settings.assistant.dictation_provider_timeout_seconds,
        )

    @provide(scope=Scope.APP)
    def fake_transcriber(self) -> FakeTranscriber:
        return FakeTranscriber()

    @provide(scope=Scope.APP)
    def web_search(self, settings: Settings) -> WebSearch:
        key = settings.platform.web_search_api_key
        if key is None or not key.get_secret_value().strip():
            return DisabledWebSearch()
        return TavilySearch(settings.platform.web_search_url, key.get_secret_value().strip())

    @provide(scope=Scope.APP)
    def vulnerability_database(self, settings: Settings) -> VulnerabilityDatabase:
        return OsvClient(settings.platform.vulnerability_database_url)

    @provide
    def scan_packages(
        self,
        scans: PackageScanRepository,
        database: VulnerabilityDatabase,
        unit_of_work: UnitOfWork,
    ) -> ScanPackages:
        return ScanPackages(scans, database, unit_of_work)

    @provide
    def identities(self, session: AsyncSession) -> IdentityRepository:
        return SqlAlchemyIdentityRepository(session)

    @provide
    def handles(self, usernames: UsernamePolicy) -> HandleGenerator:
        return HandleGenerator(usernames)

    @provide
    def oauth_gate(
        self,
        providers: IdentityProviders,
        flows: OAuthFlows,
        throttle: AuthThrottle,
        settings: Settings,
    ) -> OAuthGate:
        return OAuthGate(providers, flows, throttle, settings.email.public_base_url)

    @provide
    def sign_in_with_provider(
        self,
        gate: OAuthGate,
        users: UserRepository,
        identities: IdentityRepository,
        handles: HandleGenerator,
        workspaces: WorkspaceRepository,
        second_factor: SecondFactor,
        mailer: AccountMailer,
        unit_of_work: UnitOfWork,
    ) -> SignInWithProvider:
        return SignInWithProvider(
            gate, users, identities, handles, workspaces, second_factor, mailer, unit_of_work
        )

    @provide
    def start_provider_link(
        self, gate: OAuthGate, reauthentication: Reauthentication, unit_of_work: UnitOfWork
    ) -> StartProviderLink:
        return StartProviderLink(gate, reauthentication, unit_of_work)

    @provide
    def link_provider(
        self,
        gate: OAuthGate,
        users: UserRepository,
        identities: IdentityRepository,
        unit_of_work: UnitOfWork,
    ) -> LinkProvider:
        return LinkProvider(gate, users, identities, unit_of_work)

    @provide
    def list_identities(self, identities: IdentityRepository) -> ListIdentities:
        return ListIdentities(identities)

    @provide
    def unlink_identity(
        self,
        identities: IdentityRepository,
        reauthentication: Reauthentication,
        unit_of_work: UnitOfWork,
    ) -> UnlinkIdentity:
        return UnlinkIdentity(identities, reauthentication, unit_of_work)

    @provide
    def claim_username(
        self, users: UserRepository, usernames: UsernamePolicy, unit_of_work: UnitOfWork
    ) -> ClaimUsername:
        return ClaimUsername(users, usernames, unit_of_work)

    @provide
    def set_onboarding_intent(
        self, users: UserRepository, unit_of_work: UnitOfWork
    ) -> SetOnboardingIntent:
        return SetOnboardingIntent(users, unit_of_work)

    @provide
    def list_vulnerabilities(
        self, playbooks: PlaybookRepository, scans: PackageScanRepository
    ) -> ListVulnerabilities:
        return ListVulnerabilities(playbooks, scans)

    @provide
    def list_machines(
        self, playbooks: PlaybookRepository, activity: MachineActivityRepository
    ) -> ListMachines:
        return ListMachines(playbooks, activity)

    @provide
    def playbook_stats_repository(self, session: AsyncSession) -> PlaybookStatsRepository:
        return SqlAlchemyPlaybookStatsRepository(session)

    @provide
    def get_playbook_stats(
        self, playbooks: PlaybookRepository, stats: PlaybookStatsRepository
    ) -> GetPlaybookStats:
        return GetPlaybookStats(playbooks, stats)

    @provide
    def machine_timeline(
        self, playbooks: PlaybookRepository, activity: MachineActivityRepository
    ) -> MachineTimeline:
        return MachineTimeline(playbooks, activity)

    @provide
    def list_ip_rules(self, playbooks: PlaybookRepository, rules: IpRuleRepository) -> ListIpRules:
        return ListIpRules(playbooks, rules)

    @provide
    def add_ip_rule(
        self, playbooks: PlaybookRepository, rules: IpRuleRepository, unit_of_work: UnitOfWork
    ) -> AddIpRule:
        return AddIpRule(playbooks, rules, unit_of_work)

    @provide
    def remove_ip_rule(
        self, playbooks: PlaybookRepository, rules: IpRuleRepository, unit_of_work: UnitOfWork
    ) -> RemoveIpRule:
        return RemoveIpRule(playbooks, rules, unit_of_work)

    @provide
    def compiled_scripts(self, session: AsyncSession, blobs: BlobStore) -> CompiledScriptRepository:
        return SqlAlchemyCompiledScriptRepository(session, blobs)

    @provide
    def version_signatures(self, session: AsyncSession) -> VersionSignatureRepository:
        return SqlAlchemyVersionSignatureRepository(session)

    @provide
    def version_signing(
        self,
        signer: ScriptSigner,
        versions: VersionRepository,
        compiled: CompiledScriptRepository,
        signatures: VersionSignatureRepository,
    ) -> VersionSigning:
        return VersionSigning(signer, versions, compiled, signatures)

    @provide
    def publish_gate(self, checker: ScriptChecker) -> PublishGate:
        return PublishGate(checker)

    @provide
    def advisory_lock(self, session: AsyncSession) -> AdvisoryLock:
        return PostgresAdvisoryLock(session)

    @provide
    def purge_accounts(
        self,
        users: UserRepository,
        playbooks: PlaybookRepository,
        workspaces: WorkspaceRepository,
        organizations: OrganizationRepository,
        lock: AdvisoryLock,
        settings: Settings,
        unit_of_work: UnitOfWork,
    ) -> PurgeAccounts:
        return PurgeAccounts(
            users,
            playbooks,
            workspaces,
            organizations,
            lock,
            unit_of_work,
            settings.token_ttls.grace_period_days,
            settings.token_ttls.ghost_username,
        )

    @provide
    def prune_tokens(
        self,
        refresh_tokens: RefreshTokenRepository,
        lock: AdvisoryLock,
        unit_of_work: UnitOfWork,
    ) -> PruneRefreshTokens:
        return PruneRefreshTokens(refresh_tokens, lock, unit_of_work)

    @provide
    def prune_activity(
        self,
        activity: ActivityLog,
        organization_activity: OrganizationActivityLog,
        notifications: NotificationRepository,
        lock: AdvisoryLock,
        unit_of_work: UnitOfWork,
    ) -> PruneActivity:
        return PruneActivity(activity, organization_activity, notifications, lock, unit_of_work)

    @provide
    def notifications(self, session: AsyncSession) -> NotificationRepository:
        return SqlAlchemyNotificationRepository(session)

    @provide
    def notifier(self, notifications: NotificationRepository, signals: CommitSignals) -> Notifier:
        return Notifier(notifications, signals)

    @provide
    def commit_signals(self, unit_of_work: UnitOfWork, bus: EventBus) -> CommitSignals:
        return CommitSignals(unit_of_work, bus)

    @provide
    def task_queue(self, session: AsyncSession, signals: CommitSignals) -> TaskQueue:
        return SqlAlchemyTaskQueue(session, signals)

    @provide
    def blob_store(self, session: AsyncSession, lru: BlobLru) -> BlobStore:
        return CachedBlobStore(PostgresBlobStore(session), lru)

    @provide
    def sign_existing(
        self,
        signatures: VersionSignatureRepository,
        signing: VersionSigning,
        approvals: ApprovalRepository,
        release: ApprovalRequests,
        unit_of_work: UnitOfWork,
    ) -> SignExisting:
        return SignExisting(signatures, signing, approvals, release, unit_of_work)

    @provide
    def approval_requests(
        self, approvals: ApprovalRepository, notifier: Notifier, signing: VersionSigning
    ) -> ApprovalRequests:
        return RequestApproval(approvals, notifier, signing)

    @provide(scope=Scope.APP)
    def script_signer(self, settings: Settings) -> ScriptSigner:
        key = settings.signing.key
        return NoSigner() if key is None else MinisignSigner.from_hex(key.get_secret_value())

    @provide
    def sign_script(
        self,
        pull_script: PullScript,
        signer: ScriptSigner,
        signatures: VersionSignatureRepository,
    ) -> SignScript:
        return SignScript(pull_script, signer, signatures)

    @provide(scope=Scope.APP)
    def webhook_sender(self, settings: Settings) -> WebhookSender:
        return HttpxWebhookSender(allow_private=settings.platform.webhook_allow_private)

    @provide
    def deliver_notifications(
        self,
        notifications: NotificationRepository,
        webhooks: WebhookSender,
        email: EmailSender,
        unit_of_work: UnitOfWork,
    ) -> DeliverNotifications:
        return DeliverNotifications(notifications, webhooks, email, unit_of_work)

    @provide
    def prune_pulls(
        self,
        activity: MachineActivityRepository,
        lock: AdvisoryLock,
        unit_of_work: UnitOfWork,
    ) -> PrunePullEvents:
        return PrunePullEvents(activity, lock, unit_of_work)

    @provide
    def unit_of_work(self, session: AsyncSession) -> UnitOfWork:
        return SqlAlchemyUnitOfWork(session)

    @provide
    def users(self, session: AsyncSession) -> UserRepository:
        return SqlAlchemyUserRepository(session)

    @provide
    def refresh_tokens(self, session: AsyncSession) -> RefreshTokenRepository:
        return SqlAlchemyRefreshTokenRepository(session)

    @provide
    def playbooks(self, session: AsyncSession) -> PlaybookRepository:
        return SqlAlchemyPlaybookRepository(session)

    @provide
    def versions(self, session: AsyncSession) -> VersionRepository:
        return SqlAlchemyVersionRepository(session)

    @provide
    def steps(self, session: AsyncSession) -> StepRepository:
        return SqlAlchemyStepRepository(session)

    @provide
    def sessions(
        self, tokens: TokenService, refresh_tokens: RefreshTokenRepository
    ) -> SessionIssuer:
        return SessionIssuer(tokens, refresh_tokens)

    @provide
    def register_user(
        self,
        users: UserRepository,
        hasher: PasswordHasher,
        sessions: SessionIssuer,
        throttle: AuthThrottle,
        mailer: AccountMailer,
        usernames: UsernamePolicy,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
    ) -> RegisterUser:
        return RegisterUser(
            users, hasher, sessions, throttle, mailer, usernames, workspaces, unit_of_work
        )

    @provide
    def authenticate_user(
        self,
        users: UserRepository,
        hasher: PasswordHasher,
        second_factor: SecondFactor,
        throttle: AuthThrottle,
        mailer: AccountMailer,
        unit_of_work: UnitOfWork,
    ) -> AuthenticateUser:
        return AuthenticateUser(users, hasher, second_factor, throttle, mailer, unit_of_work)

    @provide
    def mfa_repository(self, session: AsyncSession) -> MfaRepository:
        return SqlAlchemyMfaRepository(session)

    @provide
    def second_factor(
        self,
        mfa: MfaRepository,
        box: SecretBox,
        challenges: MfaChallenges,
        sessions: SessionIssuer,
    ) -> SecondFactor:
        return SecondFactor(mfa, box, challenges, sessions)

    @provide
    def reauthentication(
        self,
        users: UserRepository,
        hasher: PasswordHasher,
        mfa: MfaRepository,
        second_factor: SecondFactor,
        codes: LoginCodes,
        throttle: AuthThrottle,
        settings: Settings,
    ) -> Reauthentication:
        return Reauthentication(
            users, hasher, mfa, second_factor, codes, throttle, settings.login_codes
        )

    @provide
    def first_verification(
        self,
        identities: IdentityRepository,
        api_tokens: ApiTokenRepository,
        mfa: MfaRepository,
        refresh_tokens: RefreshTokenRepository,
        access_revoker: AccessRevoker,
    ) -> FirstVerification:
        return FirstVerification(identities, api_tokens, mfa, refresh_tokens, access_revoker)

    @provide
    def manage_mfa(
        self,
        users: UserRepository,
        mfa: MfaRepository,
        second_factor: SecondFactor,
        reauthentication: Reauthentication,
        throttle: AuthThrottle,
        unit_of_work: UnitOfWork,
    ) -> ManageMfa:
        return ManageMfa(users, mfa, second_factor, reauthentication, throttle, unit_of_work)

    @provide
    def verify_mfa_sign_in(
        self,
        users: UserRepository,
        mfa: MfaRepository,
        challenges: MfaChallenges,
        second_factor: SecondFactor,
        sessions: SessionIssuer,
        throttle: AuthThrottle,
        unit_of_work: UnitOfWork,
    ) -> VerifyMfaSignIn:
        return VerifyMfaSignIn(
            users, mfa, challenges, second_factor, sessions, throttle, unit_of_work
        )

    @provide
    def request_login_code(
        self, users: UserRepository, mailer: LoginCodeMailer, throttle: AuthThrottle
    ) -> RequestLoginCode:
        return RequestLoginCode(users, mailer, throttle)

    @provide
    def login_with_code(
        self,
        users: UserRepository,
        codes: LoginCodes,
        second_factor: SecondFactor,
        throttle: AuthThrottle,
        settings: Settings,
        first_verification: FirstVerification,
        unit_of_work: UnitOfWork,
    ) -> LoginWithCode:
        return LoginWithCode(
            users,
            codes,
            second_factor,
            throttle,
            settings.login_codes,
            first_verification,
            unit_of_work,
        )

    @provide
    def refresh_session(
        self,
        tokens: TokenService,
        refresh_tokens: RefreshTokenRepository,
        sessions: SessionIssuer,
        throttle: AuthThrottle,
        unit_of_work: UnitOfWork,
    ) -> RefreshSession:
        return RefreshSession(tokens, refresh_tokens, sessions, throttle, unit_of_work)

    @provide
    def issue_handoff(
        self,
        tokens: TokenService,
        refresh_tokens: RefreshTokenRepository,
        organizations: OrganizationRepository,
        one_time_tokens: OneTimeTokens,
        throttle: AuthThrottle,
        settings: Settings,
    ) -> IssueHandoff:
        return IssueHandoff(
            tokens,
            refresh_tokens,
            organizations,
            one_time_tokens,
            throttle,
            settings.platform.console_base_url,
        )

    @provide
    def exchange_handoff(
        self,
        tokens: TokenService,
        users: UserRepository,
        refresh_tokens: RefreshTokenRepository,
        sessions: SessionIssuer,
        one_time_tokens: OneTimeTokens,
        throttle: AuthThrottle,
        unit_of_work: UnitOfWork,
    ) -> ExchangeHandoff:
        return ExchangeHandoff(
            tokens, users, refresh_tokens, sessions, one_time_tokens, throttle, unit_of_work
        )

    @provide
    def logout(
        self,
        tokens: TokenService,
        refresh_tokens: RefreshTokenRepository,
        access_revoker: AccessRevoker,
        unit_of_work: UnitOfWork,
    ) -> Logout:
        return Logout(tokens, refresh_tokens, access_revoker, unit_of_work)

    @provide
    def logout_everywhere(
        self,
        refresh_tokens: RefreshTokenRepository,
        access_revoker: AccessRevoker,
        unit_of_work: UnitOfWork,
    ) -> LogoutEverywhere:
        return LogoutEverywhere(refresh_tokens, access_revoker, unit_of_work)

    @provide
    def usernames(self, users: UserRepository) -> UsernamePolicy:
        return UsernamePolicy(users)

    @provide
    def list_sessions(self, refresh_tokens: RefreshTokenRepository) -> ListSessions:
        return ListSessions(refresh_tokens)

    @provide
    def revoke_session(
        self, refresh_tokens: RefreshTokenRepository, unit_of_work: UnitOfWork
    ) -> RevokeSession:
        return RevokeSession(refresh_tokens, unit_of_work)

    @provide
    def check_email(self, users: UserRepository, throttle: AuthThrottle) -> CheckEmail:
        return CheckEmail(users, throttle)

    @provide
    def get_user(self, users: UserRepository) -> GetUser:
        return GetUser(users)

    @provide
    def get_session(
        self,
        tokens: TokenService,
        refresh_tokens: RefreshTokenRepository,
        users: UserRepository,
        denylist: TokenDenylist,
    ) -> GetSession:
        return GetSession(tokens, refresh_tokens, users, denylist)

    @provide
    def get_public_profile(self, users: UserRepository) -> GetPublicProfile:
        return GetPublicProfile(users)

    @provide
    def deactivate_account(
        self,
        users: UserRepository,
        refresh_tokens: RefreshTokenRepository,
        hasher: PasswordHasher,
        access_revoker: AccessRevoker,
        workspaces: WorkspaceRepository,
        organizations: OrganizationRepository,
        unit_of_work: UnitOfWork,
    ) -> DeactivateAccount:
        return DeactivateAccount(
            users, refresh_tokens, hasher, access_revoker, workspaces, organizations, unit_of_work
        )

    @provide
    def confirm_reactivation(
        self, users: UserRepository, tokens: OneTimeTokens, unit_of_work: UnitOfWork
    ) -> ConfirmReactivation:
        return ConfirmReactivation(users, tokens, unit_of_work)

    @provide
    def request_email_verification(
        self, users: UserRepository, mailer: AccountMailer, throttle: AuthThrottle
    ) -> RequestEmailVerification:
        return RequestEmailVerification(users, mailer, throttle)

    @provide
    def confirm_email_verification(
        self,
        users: UserRepository,
        tokens: OneTimeTokens,
        first_verification: FirstVerification,
        unit_of_work: UnitOfWork,
    ) -> ConfirmEmailVerification:
        return ConfirmEmailVerification(users, tokens, first_verification, unit_of_work)

    @provide
    def request_password_reset(
        self, users: UserRepository, mailer: AccountMailer, throttle: AuthThrottle
    ) -> RequestPasswordReset:
        return RequestPasswordReset(users, mailer, throttle)

    @provide
    def reset_password(
        self,
        users: UserRepository,
        refresh_tokens: RefreshTokenRepository,
        tokens: OneTimeTokens,
        hasher: PasswordHasher,
        access_revoker: AccessRevoker,
        first_verification: FirstVerification,
        api_tokens: ApiTokenRepository,
        unit_of_work: UnitOfWork,
    ) -> ResetPassword:
        return ResetPassword(
            users,
            refresh_tokens,
            tokens,
            hasher,
            access_revoker,
            first_verification,
            api_tokens,
            unit_of_work,
        )

    @provide
    def change_password(
        self,
        users: UserRepository,
        refresh_tokens: RefreshTokenRepository,
        hasher: PasswordHasher,
        access_revoker: AccessRevoker,
        unit_of_work: UnitOfWork,
    ) -> ChangePassword:
        return ChangePassword(users, refresh_tokens, hasher, access_revoker, unit_of_work)

    @provide
    def create_playbook(
        self,
        playbooks: PlaybookRepository,
        steps: StepRepository,
        compiled: CompiledScriptRepository,
        gate: PublishGate,
        unit_of_work: UnitOfWork,
        policies: WorkspacePolicyRepository,
        approvals: ApprovalRequests,
        tasks: TaskQueue,
    ) -> CreatePlaybook:
        return CreatePlaybook(
            playbooks, steps, compiled, gate, unit_of_work, policies, approvals, tasks
        )

    @provide
    def fork_playbook(
        self,
        versions: VersionRepository,
        steps: StepRepository,
        pull: PullScript,
        create: CreatePlaybook,
    ) -> ForkPlaybook:
        return ForkPlaybook(versions, steps, pull, create)

    @provide
    def mint_version(
        self,
        playbooks: PlaybookRepository,
        versions: VersionRepository,
        steps: StepRepository,
        compiled: CompiledScriptRepository,
        gate: PublishGate,
        unit_of_work: UnitOfWork,
        policies: WorkspacePolicyRepository,
        approvals: ApprovalRequests,
        tasks: TaskQueue,
    ) -> MintVersion:
        return MintVersion(
            playbooks, versions, steps, compiled, gate, unit_of_work, policies, approvals, tasks
        )

    @provide
    def restore_version(
        self,
        playbooks: PlaybookRepository,
        versions: VersionRepository,
        steps: StepRepository,
        mint: MintVersion,
    ) -> RestoreVersion:
        return RestoreVersion(playbooks, versions, steps, mint)

    @provide
    def tags(self, session: AsyncSession) -> TagRepository:
        return SqlAlchemyTagRepository(session)

    @provide
    def pull_stats(self, session: AsyncSession) -> PullStatsRepository:
        return SqlAlchemyPullStatsRepository(session)

    @provide
    def insights(self, tags: TagRepository, pulls: PullStatsRepository) -> PlaybookInsights:
        return PlaybookInsights(tags, pulls)

    @provide
    def list_playbooks(
        self, playbooks: PlaybookRepository, insights: PlaybookInsights
    ) -> ListPlaybooks:
        return ListPlaybooks(playbooks, insights)

    @provide
    def get_playbook(
        self,
        playbooks: PlaybookRepository,
        versions: VersionRepository,
        steps: StepRepository,
        compiled: CompiledScriptRepository,
        insights: PlaybookInsights,
    ) -> GetPlaybook:
        return GetPlaybook(playbooks, versions, steps, compiled, insights)

    @provide
    def rename_playbook(
        self,
        playbooks: PlaybookRepository,
        versions: VersionRepository,
        compiled: CompiledScriptRepository,
        insights: PlaybookInsights,
        unit_of_work: UnitOfWork,
    ) -> RenamePlaybook:
        return RenamePlaybook(playbooks, versions, compiled, insights, unit_of_work)

    @provide
    def delete_playbook(
        self,
        playbooks: PlaybookRepository,
        requests: ChangeRequestRepository,
        unit_of_work: UnitOfWork,
    ) -> DeletePlaybook:
        return DeletePlaybook(playbooks, requests, unit_of_work)

    @provide
    def set_playbook_access(
        self,
        playbooks: PlaybookRepository,
        versions: VersionRepository,
        compiled: CompiledScriptRepository,
        insights: PlaybookInsights,
        listings: ListingRepository,
        unit_of_work: UnitOfWork,
    ) -> SetPlaybookAccess:
        return SetPlaybookAccess(playbooks, versions, compiled, insights, listings, unit_of_work)

    @provide
    def listings(self, session: AsyncSession) -> ListingRepository:
        return SqlAlchemyListingRepository(session)

    @provide
    def catalog_reader(self, session: AsyncSession) -> CatalogReader:
        return SqlAlchemyCatalogReader(session)

    @provide
    def enrol_throttle(self, limiter: RateLimiter) -> EnrolThrottle:
        return EnrolThrottle(limiter)

    @provide
    def heartbeat_throttle(self, limiter: RateLimiter) -> HeartbeatThrottle:
        return HeartbeatThrottle(limiter, limit=1, window_seconds=HEARTBEAT_EVERY_SECONDS)

    @provide
    def enrol_machine(
        self,
        machines: MachineRepository,
        tokens: MachineTokenRepository,
        blobs: BlobStore,
        unit_of_work: UnitOfWork,
        throttle: EnrolThrottle,
    ) -> EnrolMachine:
        return EnrolMachine(machines, tokens, blobs, unit_of_work, throttle)

    @provide
    def heartbeat(
        self,
        machines: MachineRepository,
        tokens: MachineTokenRepository,
        throttle: HeartbeatThrottle,
        blobs: BlobStore,
        unit_of_work: UnitOfWork,
        metrics: MetricsStore,
        samples: LiveSamples,
    ) -> Heartbeat:
        return Heartbeat(machines, tokens, throttle, blobs, unit_of_work, metrics, samples)

    @provide
    def machine_metrics(self, machines: MachineRepository, store: MetricsStore) -> MetricsView:
        return MetricsView(machines, store)

    @provide
    def inventory_throttle(self, limiter: RateLimiter) -> InventoryThrottle:
        return InventoryThrottle(limiter, limit=1, window_seconds=300)

    @provide
    def store_inventory(
        self,
        machines: MachineRepository,
        tokens: MachineTokenRepository,
        throttle: InventoryThrottle,
        store: InventoryStore,
        blobs: BlobStore,
        queue: TaskQueue,
        unit_of_work: UnitOfWork,
    ) -> StoreInventory:
        return StoreInventory(machines, tokens, throttle, store, blobs, queue, unit_of_work)

    @provide
    def machine_inventory(
        self, machines: MachineRepository, store: InventoryStore, blobs: BlobStore
    ) -> MachineInventory:
        return MachineInventory(machines, store, blobs)

    @provide
    def request_scan(self, machines: MachineRepository, unit_of_work: UnitOfWork) -> RequestScan:
        return RequestScan(machines, unit_of_work)

    @provide
    def fleet_consistency(self, store: InventoryStore) -> FleetConsistency:
        return FleetConsistency(store)

    @provide
    def fleet_search(self, store: InventoryStore) -> FleetSearch:
        return FleetSearch(store)

    @provide
    def inventory_stored_handler(
        self, store: InventoryStore, blobs: BlobStore, queue: TaskQueue, unit_of_work: UnitOfWork
    ) -> InventoryStoredHandler:
        return InventoryStoredHandler(store, blobs, queue, unit_of_work)

    @provide
    def recommend_handler(
        self,
        machines: MachineRepository,
        inventories: InventoryStore,
        blobs: BlobStore,
        managed: ManagedPackages,
        store: RecommendationStore,
        queue: TaskQueue,
        unit_of_work: UnitOfWork,
    ) -> RecommendHandler:
        return RecommendHandler(machines, inventories, blobs, managed, store, queue, unit_of_work)

    @provide
    def changes_handler(
        self,
        inventories: InventoryStore,
        blobs: BlobStore,
        store: ChangeStore,
        unit_of_work: UnitOfWork,
    ) -> ChangesHandler:
        return ChangesHandler(inventories, blobs, store, unit_of_work)

    @provide
    def machine_changes(self, machines: MachineRepository, store: ChangeStore) -> MachineChanges:
        return MachineChanges(machines, store)

    @provide
    def fleet_changes(self, store: ChangeStore) -> FleetChanges:
        return FleetChanges(store)

    @provide
    def health_reader(
        self,
        machines: MachineRepository,
        inventories: InventoryStore,
        recommendations: RecommendationStore,
        metrics: MetricsStore,
        store: HealthStore,
    ) -> HealthReader:
        return HealthReader(machines, inventories, recommendations, metrics, store)

    @provide
    def health_handler(
        self,
        machines: MachineRepository,
        reader: HealthReader,
        store: HealthStore,
        unit_of_work: UnitOfWork,
    ) -> HealthHandler:
        return HealthHandler(machines, reader, store, unit_of_work)

    @provide
    def machine_health(
        self, machines: MachineRepository, reader: HealthReader, store: HealthStore
    ) -> MachineHealth:
        return MachineHealth(machines, reader, store)

    @provide
    def fleet_health(
        self, machines: MachineRepository, reader: HealthReader, store: HealthStore
    ) -> FleetHealth:
        return FleetHealth(machines, reader, store)

    @provide
    def machine_recommendations(
        self, machines: MachineRepository, store: RecommendationStore
    ) -> MachineRecommendations:
        return MachineRecommendations(machines, store)

    @provide
    def dismiss_recommendation(
        self, machines: MachineRepository, store: RecommendationStore, unit_of_work: UnitOfWork
    ) -> DismissRecommendation:
        return DismissRecommendation(machines, store, unit_of_work)

    @provide
    def recommendation_summary(self, store: RecommendationStore) -> RecommendationSummary:
        return RecommendationSummary(store)

    @provide
    def recommendation_drafts(
        self, machines: MachineRepository, store: RecommendationStore, validate: ValidateSteps
    ) -> RecommendationDrafts:
        return RecommendationDrafts(machines, store, validate)

    @provide
    def manage_alerts(
        self,
        store: AlertStore,
        activity: ActivityLog,
        unit_of_work: UnitOfWork,
        settings: Settings,
    ) -> ManageAlerts:
        return ManageAlerts(store, activity, unit_of_work, enabled=settings.insight.alerts)

    @provide
    def evaluate_alerts(
        self,
        store: AlertStore,
        notifier: Notifier,
        unit_of_work: UnitOfWork,
        settings: Settings,
    ) -> EvaluateAlerts:
        return EvaluateAlerts(store, notifier, unit_of_work, enabled=settings.insight.alerts)

    @provide
    def rollup_metrics(self, store: MetricsStore, unit_of_work: UnitOfWork) -> RollupMetrics:
        return RollupMetrics(store, unit_of_work)

    @provide
    def maintain_metrics(
        self, store: MetricsStore, unit_of_work: UnitOfWork, settings: Settings
    ) -> MaintainMetrics:
        return MaintainMetrics(store, unit_of_work, settings.insight.rollup_days)

    @provide
    def fleet(
        self,
        machines: MachineRepository,
        jobs: JobRepository,
        playbooks: MachinePlaybooks,
        unit_of_work: UnitOfWork,
    ) -> Fleet:
        return Fleet(machines, jobs, playbooks, unit_of_work)

    @provide
    def machine_playbooks(self, session: AsyncSession) -> MachinePlaybooks:
        return SqlAlchemyMachinePlaybooks(session)

    @provide
    def catalog_throttle(self, limiter: RateLimiter, settings: Settings) -> CatalogThrottle:
        return CatalogThrottle(
            limiter,
            limit=settings.throttle.catalog_per_ip,
            window_seconds=settings.throttle.catalog_window_seconds,
        )

    @provide
    def manage_listing(
        self,
        playbooks: PlaybookRepository,
        listings: ListingRepository,
        unit_of_work: UnitOfWork,
    ) -> ManageListing:
        return ManageListing(playbooks, listings, unit_of_work)

    @provide
    def browse_catalog(self, reader: CatalogReader, throttle: CatalogThrottle) -> BrowseCatalog:
        return BrowseCatalog(reader, throttle)

    @provide
    def read_catalog_entry(
        self,
        reader: CatalogReader,
        versions: VersionRepository,
        steps: StepRepository,
        analyses: AnalysisRepository,
        throttle: CatalogThrottle,
    ) -> ReadCatalogEntry:
        return ReadCatalogEntry(reader, versions, steps, analyses, throttle)

    @provide
    def set_playbook_tags(
        self,
        playbooks: PlaybookRepository,
        versions: VersionRepository,
        compiled: CompiledScriptRepository,
        tags: TagRepository,
        insights: PlaybookInsights,
        unit_of_work: UnitOfWork,
    ) -> SetPlaybookTags:
        return SetPlaybookTags(playbooks, versions, compiled, tags, insights, unit_of_work)

    @provide
    def overview(self, session: AsyncSession) -> OverviewRepository:
        return SqlAlchemyOverviewRepository(session)

    @provide
    def get_overview(self, overview: OverviewRepository) -> GetOverview:
        return GetOverview(overview)

    @provide
    def list_tags(self, tags: TagRepository) -> ListTags:
        return ListTags(tags)

    @provide
    def list_versions(
        self, playbooks: PlaybookRepository, versions: VersionRepository, insights: PlaybookInsights
    ) -> ListVersions:
        return ListVersions(playbooks, versions, insights)

    @provide
    def get_version(
        self,
        versions: VersionRepository,
        steps: StepRepository,
        compiled: CompiledScriptRepository,
        insights: PlaybookInsights,
    ) -> GetVersion:
        return GetVersion(versions, steps, compiled, insights)

    @provide
    def resolve_short_id(self, versions: VersionRepository) -> ResolveShortId:
        return ResolveShortId(versions)

    @provide
    def get_version_script(
        self, versions: VersionRepository, compiled: CompiledScriptRepository
    ) -> GetVersionScript:
        return GetVersionScript(versions, compiled)
