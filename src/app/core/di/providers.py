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

from src.app.application.common.ports.cache import Cache
from src.app.application.common.ports.password_hasher import PasswordHasher
from src.app.application.common.ports.rate_limiter import RateLimiter
from src.app.application.common.ports.token_denylist import TokenDenylist
from src.app.application.common.ports.token_service import TokenService
from src.app.application.common.ports.unit_of_work import UnitOfWork
from src.app.application.users.services.access_revoker import AccessRevoker
from src.app.application.users.services.auth_throttle import AuthThrottle
from src.app.application.users.services.session_issuer import SessionIssuer
from src.app.application.users.use_cases.authenticate_user import AuthenticateUser
from src.app.application.users.use_cases.get_user import GetUser
from src.app.application.users.use_cases.logout import Logout
from src.app.application.users.use_cases.logout_everywhere import LogoutEverywhere
from src.app.application.users.use_cases.refresh_session import RefreshSession
from src.app.application.users.use_cases.register_user import RegisterUser
from src.app.core.config.settings import Settings
from src.app.domain.users.repositories.refresh_token_repository import RefreshTokenRepository
from src.app.domain.users.repositories.user_repository import UserRepository
from src.app.infrastructure.cache.redis_cache import RedisCache
from src.app.infrastructure.cache.redis_rate_limiter import RedisRateLimiter
from src.app.infrastructure.cache.redis_token_denylist import RedisTokenDenylist
from src.app.infrastructure.persistence.sqlalchemy.repositories.refresh_token_repository import (
    SqlAlchemyRefreshTokenRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.user_repository import (
    SqlAlchemyUserRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.unit_of_work import SqlAlchemyUnitOfWork
from src.app.infrastructure.security.jwt_provider import JwtTokenService
from src.app.infrastructure.security.password_hasher import BcryptPasswordHasher


class AppProvider(Provider):
    """Built once per process; the engine's pool lives and dies with the container."""

    scope = Scope.APP

    settings = from_context(provides=Settings)

    @provide
    async def engine(self, settings: Settings) -> AsyncIterator[AsyncEngine]:
        created = create_async_engine(settings.database.url, pool_pre_ping=True)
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
    async def redis_client(self, settings: Settings) -> AsyncIterator[Redis]:
        """decode_responses so the cache port can deal in str; the pool lives and dies with
        the container, exactly as the database engine does."""
        created: Redis = Redis.from_url(settings.redis.url, decode_responses=True)
        yield created
        await created.aclose()

    @provide
    def cache(self, client: Redis) -> Cache:
        return RedisCache(client)

    @provide
    def rate_limiter(self, client: Redis) -> RateLimiter:
        return RedisRateLimiter(client)

    @provide
    def token_denylist(self, client: Redis) -> TokenDenylist:
        return RedisTokenDenylist(client)

    @provide
    def access_revoker(self, tokens: TokenService, denylist: TokenDenylist) -> AccessRevoker:
        return AccessRevoker(tokens, denylist)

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
    def unit_of_work(self, session: AsyncSession) -> UnitOfWork:
        return SqlAlchemyUnitOfWork(session)

    @provide
    def users(self, session: AsyncSession) -> UserRepository:
        return SqlAlchemyUserRepository(session)

    @provide
    def refresh_tokens(self, session: AsyncSession) -> RefreshTokenRepository:
        return SqlAlchemyRefreshTokenRepository(session)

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
        unit_of_work: UnitOfWork,
    ) -> RegisterUser:
        return RegisterUser(users, hasher, sessions, throttle, unit_of_work)

    @provide
    def authenticate_user(
        self,
        users: UserRepository,
        hasher: PasswordHasher,
        sessions: SessionIssuer,
        throttle: AuthThrottle,
        unit_of_work: UnitOfWork,
    ) -> AuthenticateUser:
        return AuthenticateUser(users, hasher, sessions, throttle, unit_of_work)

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
    def get_user(self, users: UserRepository) -> GetUser:
        return GetUser(users)
