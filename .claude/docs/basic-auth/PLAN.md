# Basic Authentication — Implementation Plan

Branch: `feature/basic-auth`
Scope: the **Identity** bounded context, password-based sessions only.
Covers `FEATURES.md` Phase 0 (authorization-policy seam) and Phase 1
(*Users + registration/login*, *JWT sessions*).

**Out of scope** (deliberately deferred, each with a named landing spot):
email OTP (Phase 3), OAuth + `user_identities` (Phase 4), PAT (Phase 4),
login rate limiting (ships with the Redis stack in Phase 3), email delivery,
playbooks/CAS/compiler.

---

## 0. Starting state (verified, not assumed)

| Thing | Reality |
|---|---|
| `domain/users/**`, `application/users/**`, `application/common/ports/**`, `domain/shared/**`, `infrastructure/security/**`, `core/di/**`, `presentation/api/v1/{routers/users.py,schemas/*,dependencies/*}` | **0-byte stubs** |
| Migrations | **none** — `versions/` holds only `.gitkeep` |
| `redis` | **not** in `pyproject.toml`, **not** in `docker-compose.yml` |
| Settings | DB only — no JWT, no cookies, no security section |
| `database.py` | module-level `engine` + `session_factory` created **at import time** |
| Routing | `/health` only, mounted with **no** `/api/v1` prefix |
| Real code | `settings.py`, `database.py`, `main.py`, `lifespan.py`, `logger.py`, `errors/base.py`, `errors/handlers.py`, `health.py`, `migrations/env.py`, `tests/conftest.py`, `tests/unit/test_health.py` |

So this is a from-scratch build of the whole slice, plus the initial migration.

---

## 1. Decision log

Settled in the grilling session. Where a decision deviates from `docs/DESIGN.md`,
the doc is amended in **C1** so docs and code never disagree.

| # | Decision | Rationale |
|---|---|---|
| 1 | **Endpoints:** `register`, `login`, `refresh`, `logout`, `logout-all`, `GET /users/me`, plus `get_current_user` and the `assert_can_access` seam | Full session lifecycle; server-side revocation is meaningless without `refresh`/`logout` |
| 2 | **Drop `passlib`; use `bcrypt` directly** behind the `PasswordHasher` port | `passlib` 1.7.4 (2020) is unmaintained, breaks against `bcrypt ≥ 4.1` (`__about__`), and the repo targets **Python 3.14** where `crypt` is gone. **DESIGN §1 amendment.** |
| 3 | **Access token in the JSON body** (`Authorization: Bearer`), **refresh token in an `httpOnly` cookie** | Refresh token unreachable from JS; access token is short-lived so storage exposure is bounded |
| 3b | `/auth/refresh` reads the cookie **first**, falls back to the **request body** | `curl`/CLI clients must be able to refresh. Zero security loss: XSS can already *use* an `httpOnly` cookie via `credentials: include`, it just can't *read* it |
| 4 | **Refresh replay ⇒ revoke every refresh token for that user** + 401 + security log | Replay of a rotated token is the theft signal; worst case a legitimate user re-logs in |
| 5 | **Add `users.email_verified_at timestamptz`** now (NULL for password signups) | DESIGN §7 gates OAuth auto-linking on a verified email but §3 has no column for it — without it Phase 4 is either unimplementable or an account-takeover path. **DESIGN §3 + §7 amendment.** |
| 6 | **Login by email only**; `username` is cosmetic | One lookup path, one enumeration surface |
| 7 | **`username` optional**, unique when supplied, `^[a-z0-9_-]{3,50}$`, casefolded. No auto-generation | Matches `DESIGN §3` (nullable); generation is OAuth's problem later |
| 8 | **DI via `dishka`** | First-class REQUEST scope for a per-request `AsyncSession` + UoW, async context-manager providers, real FastAPI integration, clean under `mypy --strict`. `dependency-injector` predates async DI and its containers are effectively `Any` to mypy. **DESIGN §1 amendment.** |
| 9 | **No login throttle in this deliverable** | Redis does not exist in the project yet; the Phase 3 OTP feature builds that stack properly. Recorded as a known gap in C1/C13 |
| 10 | **Fill the scaffolded DDD structure** (VOs, entity, repo ports, mappers, UoW) | Files already exist as stubs; Playbooks will need the same shape |
| 11 | **No domain events** — delete the `UserRegistered` stub | `DESIGN §2`: add an event only when a second context must react. Nothing reacts to registration |
| 12 | **HS256**, access **15 min**, refresh **30 days**, claims `sub`/`jti`/`iat`/`exp`/`token_type` | Single service verifies its own tokens; `token_type` is enforced so an access token can never act as a refresh token |
| 13 | **`JWT_SECRET_KEY: SecretStr`, no default.** No `APP_ENV` | A working default signing key lets anyone forge a token for any `user_id`. A required field fails fast everywhere; an env flag would add a config axis for nothing |
| 14 | **Blind login** (uniform 401 + dummy hash verify on unknown email); **registration returns 409** on duplicate email | Blind registration needs email delivery, which is out of scope |
| 15 | **Keep `UNIQUE(email)`**; every read filters `deleted_at IS NULL` | Zero schema deviation. Email reuse after soft delete needs an admin hard-delete — documented |
| 16 | **Unit tests per commit** + a dedicated commit for testcontainers integration and full-flow e2e | `tests/conftest.py` currently binds `TestClient` to an import-time engine and must be reworked |
| 17 | **Same-site cookie:** `HttpOnly; Secure; SameSite=Strict; Path=/api/v1/auth`; attributes in settings | `SameSite=Strict` alone defeats CSRF on `/refresh` — no CSRF token needed. Settings-driven so a cross-site frontend is a config change + one CSRF commit |
| — | **bcrypt runs in a worker thread** (`asyncio.to_thread`) for both hash and verify | 12 rounds blocks ~250 ms; in-coroutine it stalls every concurrent request on a fully async stack |
| — | **Password: 8–72 bytes** (validated after UTF-8 encode), no NUL byte, no composition rules (NIST SP 800-63B) | bcrypt 5 rejects input past 72 bytes (it does not truncate), and a multi-byte passphrase reaches that sooner than expected |

### Non-obvious correctness points baked into the plan

1. **Rotation must be atomic.** Two concurrent refreshes with the same token
   could both pass a `SELECT … WHERE revoked_at IS NULL` check and both rotate.
   Revocation is therefore a conditional update:
   `UPDATE refresh_tokens SET revoked_at = now() WHERE jti = :jti AND revoked_at IS NULL RETURNING jti`.
   No row returned ⇒ already revoked or missing ⇒ **treat as replay**.
2. **`token_type` is a claim, not the JOSE `typ` header** — named `token_type`
   to avoid colliding with the registered header parameter.
3. **`get_current_user` loads the user from the DB** every request (filtering
   `deleted_at IS NULL`) rather than trusting claims alone, so deletion takes
   effect immediately. One indexed PK lookup per request — accepted cost.
4. **Unique-violation race:** use cases pre-check email/username for a friendly
   409, *and* repositories translate `IntegrityError` into the same domain error
   for the concurrent case.
5. **`password_hash` is nullable** (future OAuth/OTP accounts). Login treats
   "user exists but has no password" as invalid credentials — after a dummy
   verify, so it is timing-indistinguishable.
6. **Constraint naming convention** goes onto `Base.metadata` *before* the first
   migration exists, so Alembic never generates churn-prone auto names.
7. **`migrations/env.py`** must stop unconditionally overwriting
   `sqlalchemy.url`, otherwise integration tests can't point Alembic at the
   testcontainer.

---

## 2. Endpoint contract

All under `/api/v1`. `/health` stays at the root.

```
POST /api/v1/auth/register
  body   {email, password, username?}
  201    {access_token, token_type: "bearer", expires_in: 900}
  cookie refresh_token=<jwt>; HttpOnly; Secure; SameSite=Strict; Path=/api/v1/auth; Max-Age=2592000
  409    email or username already taken
  422    invalid email / password outside 8–72 bytes / bad username

POST /api/v1/auth/login
  body   {email, password}
  200    {access_token, token_type, expires_in}   + refresh cookie
  401    invalid_credentials  (identical for unknown email, wrong password,
                               passwordless account, soft-deleted user)

POST /api/v1/auth/refresh
  cookie refresh_token   (preferred)
  body   {refresh_token}  (fallback for CLI/curl)
  200    {access_token, token_type, expires_in}   + NEW rotated refresh cookie
  401    missing / malformed / expired / wrong token_type / unknown jti
  401    REPLAY of a revoked jti  → all of that user's refresh tokens revoked

POST /api/v1/auth/logout
  cookie or body refresh_token
  204    always (idempotent); refresh cookie cleared

POST /api/v1/auth/logout-all
  header Authorization: Bearer <access>
  204    every refresh token for the user revoked; cookie cleared
  401    missing/invalid access token

GET  /api/v1/users/me
  header Authorization: Bearer <access>
  200    {id, email, username, email_verified_at, created_at}
  401    missing/invalid/expired access token   (+ WWW-Authenticate: Bearer)
```

**Known limitation, documented not hidden:** an access token stays valid until
`exp` even after logout. Revoking it needs either a denylist (Redis — Phase 3)
or a 15-minute wait. `logout`/`logout-all` kill the *refresh* chain, which is
what bounds a session.

---

## 3. Commit sequence

Thirteen commits. **Every commit leaves `make check` green** — no commit
depends on a later one to compile or pass. Commits C6, C7, C12 add tests that
need a running Docker daemon (testcontainers).

Each entry gives the exact commit message to use.

---

### C1 — `docs: amend design for the identity slice`

Docs first, so no later commit contradicts `DESIGN.md`.

- `docs/DESIGN.md` §1 — stack table: `bcrypt` (direct) replaces `passlib[bcrypt]`;
  add `dishka` as the DI container.
- `docs/DESIGN.md` §3 — add `email_verified_at timestamptz` to `users` with a
  comment tying it to the §7 OAuth-linking rule; add a note that `UNIQUE(email)`
  plus `deleted_at` means an email is burned after soft delete (admin hard-delete
  required to reuse).
- `docs/DESIGN.md` §7 *Authentication & authorization* — record: token transport
  (access in body, refresh in `httpOnly` cookie, body fallback for CLI),
  rotation + replay-revokes-all-sessions, blind login / non-blind registration,
  `token_type` claim enforcement, and that login throttling ships with the
  Redis/OTP work.
- `docs/FEATURES.md` — mark the Phase 0 authz-seam item and the Phase 1
  *Users + registration/login* / *JWT sessions* items as in progress; add the
  login-throttle note under Phase 3 email OTP.

```
docs: amend design for the identity slice

Record the decisions taken before implementing password authentication:

- bcrypt is used directly instead of passlib, which is unmaintained and
  incompatible with Python 3.14 and bcrypt 4.1+
- dishka provides request-scoped dependency injection
- users gains email_verified_at, without which the OAuth auto-linking rule
  in section 7 has no column to check and becomes a takeover vector
- access tokens are returned in the response body, refresh tokens in an
  httpOnly cookie with a request-body fallback for CLI clients
- replaying a rotated refresh token revokes every session for that user
- login is enumeration-blind; registration still returns 409 on a duplicate
- login throttling is deferred to the Redis stack built for email OTP

Also note that UNIQUE(email) combined with soft delete makes an address
unusable after deletion until an admin hard-deletes the row.
```

---

### C2 — `chore(deps): replace passlib with bcrypt and add dishka`

- `pyproject.toml`: remove `passlib[bcrypt]`; add `bcrypt>=5.0.0`, `dishka>=1.6.0`.
- `pyproject.toml` mypy overrides: drop `passlib.*` (keep `bashlex.*`). `bcrypt`
  ships `py.typed`; add an override only if mypy actually complains.
- `uv lock` → commit `uv.lock`.

```
chore(deps): replace passlib with bcrypt and add dishka

passlib 1.7.4 is unmaintained, warns against bcrypt 4.1+ and relies on the
crypt module removed in Python 3.13, so use the maintained bcrypt package
directly behind the PasswordHasher port instead. Add dishka for
request-scoped dependency injection and drop the now-unused passlib mypy
override.
```

---

### C3 — `feat(config): add security and cookie settings`

- `src/app/core/config/settings.py`:
  - `SecuritySettings` — `jwt_secret_key: SecretStr` (**no default**),
    `jwt_algorithm: str = "HS256"`, `access_token_ttl_seconds: int = 900`,
    `refresh_token_ttl_seconds: int = 2_592_000`, `bcrypt_rounds: int = 12`.
  - `CookieSettings` — `refresh_cookie_name = "refresh_token"`,
    `secure: bool = True`, `samesite: Literal["strict","lax","none"] = "strict"`,
    `domain: str | None = None`, `path: str = "/api/v1/auth"`.
  - Nest both into `Settings` via `default_factory`, matching the existing
    `DatabaseSettings` pattern and its `alias`-based env names.
- `.env.example`: `JWT_SECRET_KEY=` with a `# generate: openssl rand -hex 32`
  comment, plus the TTL/cookie knobs as commented-out defaults.
- `docker-compose.yml`: pass `JWT_SECRET_KEY: ${JWT_SECRET_KEY:?required}` to the
  `api` service (fail fast rather than boot insecure).
- `.github/workflows/ci.yml`: `env: JWT_SECRET_KEY: ci-secret-not-for-production`
  on the Test step.
- `tests/__init__.py`: `os.environ.setdefault("JWT_SECRET_KEY", …)`. This file is
  imported by pytest **before** `tests/conftest.py` (the `tests` package has an
  `__init__.py`), so the default lands before any app import — and avoids a
  ruff `E402` `noqa` in conftest.
- Tests: `tests/unit/test_settings.py` — loads with the env var set; raises
  `ValidationError` when `JWT_SECRET_KEY` is absent.

```
feat(config): add security and cookie settings

Introduce SecuritySettings (JWT secret, algorithm, access and refresh
lifetimes, bcrypt cost) and CookieSettings (name, secure, samesite, domain,
path) alongside the existing database settings.

JWT_SECRET_KEY has no default on purpose: a working default signing key
would let anyone forge a token for any user id, so the application must
refuse to start without one. The value is supplied through .env for local
work, docker compose, the CI workflow, and a default set in tests/__init__.py
before the application is imported.
```

---

### C4 — `feat(domain): user entity, value objects and repository port`

- `domain/shared/entity.py` — `Entity` base: identity-based `__eq__`/`__hash__`
  over an `id` that may be `None` before persistence.
- `domain/shared/value_object.py` — `ValueObject` base: frozen dataclass,
  structural equality. (`aggregate_root.py` / `domain_event.py` stay empty —
  no events, per decision 11.)
- **Delete** `domain/users/events/user_registered.py` and
  `domain/users/events/__init__.py`.
- `domain/users/value_objects/user_id.py` — `UserId` wrapping `int`, positive.
- `domain/users/value_objects/email.py` — `Email`: strip, lowercase, ≤70 chars
  (matches `varchar(70)`), minimal structural check. Strict RFC validation stays
  at the presentation boundary via Pydantic `EmailStr` — the domain does not
  depend on `email-validator`.
- `domain/users/value_objects/username.py` (new) — `Username`: casefold,
  `^[a-z0-9_-]{3,50}$`.
- `domain/users/value_objects/password.py` (new) — `RawPassword`: 8–72 **bytes**
  after UTF-8 encode, rejects NUL; never logged or `repr`'d (`__repr__` returns
  `RawPassword(***)`). `PasswordHash`: non-empty opaque string.
- `domain/users/entities/user.py` — `User(Entity)`: `email`, `username`,
  `password_hash`, `email_verified_at`, `created_at`, `updated_at`, `deleted_at`.
  Factory `User.register(email, username, password_hash)`; `is_active` property
  (`deleted_at is None`); `verify_email(at)`; `mark_deleted(at)`.
- `domain/users/errors/user_errors.py` — `UserNotFoundError(NotFoundError)`,
  `EmailAlreadyTakenError(ConflictError)`, `UsernameAlreadyTakenError(ConflictError)`,
  `InvalidCredentialsError(UnauthorizedError)`, `WeakPasswordError(ValidationError)`.
  All extend `core/errors/base` so the existing handler maps them to
  409/401/422 with no new wiring.
- `domain/users/repositories/user_repository.py` — abstract `UserRepository`:
  `get_by_id`, `get_by_email`, `email_exists`, `username_exists`, `add`.
  Contract documented: **every read excludes soft-deleted rows**.
- Tests `tests/unit/domain/test_user_value_objects.py`,
  `test_user_entity.py`: email normalization, 70-char limit, username pattern,
  the 72-byte boundary (a 24-char 3-byte-per-char passphrase must be rejected),
  NUL rejection, `RawPassword.__repr__` leaks nothing, factory defaults.

```
feat(domain): user entity, value objects and repository port

Add the Identity domain core: Entity and ValueObject bases, UserId, Email,
Username, RawPassword and PasswordHash value objects, the User entity with a
register factory and soft-delete state, typed user errors deriving from the
shared error hierarchy, and the UserRepository port.

RawPassword enforces 8 to 72 bytes measured after UTF-8 encoding rather than
in characters, because bcrypt 5 rejects anything longer and a multi-byte
passphrase reaches that limit well before 72 characters. Strict RFC email
validation stays at the API boundary so the domain keeps no library
dependency.

Delete the unused UserRegistered event stub: nothing reacts to registration,
and DESIGN section 2 says to add domain events only when a second context
needs them.
```

---

### C5 — `feat(domain): refresh token entity and repository port`

Kept inside `domain/users/` — that directory *is* the Identity slice; a second
context directory for five files would fragment it.

- `domain/users/value_objects/token_jti.py` — `TokenJti` wrapping `uuid.UUID`.
- `domain/users/entities/refresh_token.py` — `RefreshToken`: `jti`, `user_id`,
  `issued_at`, `expires_at`, `revoked_at`; `is_active(now)`, `revoke(at)`.
- `domain/users/repositories/refresh_token_repository.py` — abstract:
  `add`, `get(jti)`, `revoke(jti) -> bool` (**conditional-update semantics**:
  `True` only if this call performed the revocation), `revoke_all_for_user(user_id) -> int`.
- `domain/users/errors/user_errors.py` — add `InvalidRefreshTokenError(UnauthorizedError)`,
  `RefreshTokenReuseError(UnauthorizedError)`.
- Tests: expiry/revocation state transitions, `revoke` idempotency.

```
feat(domain): refresh token entity and repository port

Add the RefreshToken entity (jti, owner, issued/expiry, revocation) with its
TokenJti value object and the RefreshTokenRepository port, plus errors for an
invalid or replayed refresh token.

revoke() returns whether this call was the one that performed the revocation.
That makes it a conditional update rather than a read-then-write, which is
what lets rotation detect a replay atomically instead of racing two
concurrent refreshes through the same token.
```

---

### C6 — `feat(infra): identity tables, models and initial migration`

- `infrastructure/persistence/sqlalchemy/database.py` — attach a
  `MetaData(naming_convention=…)` to `Base` (`pk_`/`fk_`/`uq_`/`ix_`/`ck_`
  patterns) **before** the first migration exists.
- `models/user_model.py` — `UserModel`: `id BIGINT` identity PK, `email varchar(70)`
  unique not-null, `username varchar(50)` unique nullable, `password_hash text`
  nullable, `email_verified_at`, `created_at`/`updated_at` (`server_default now()`),
  `deleted_at`. All timestamps `DateTime(timezone=True)`.
- `models/refresh_token_model.py` — `RefreshTokenModel`: `jti UUID` PK,
  `user_id` FK → `users.id`, `issued_at`, `expires_at`, `revoked_at`,
  index on `(user_id)` and a partial index on `(user_id) WHERE revoked_at IS NULL`
  for the revoke-all path.
- `models/__init__.py` — import both so Alembic autogenerate sees them.
- `mappers/user_mapper.py`, `mappers/refresh_token_mapper.py` — domain ↔ model,
  both directions, no ORM types leaking into the domain.
- `migrations/env.py` — set `sqlalchemy.url` from settings **only if not already
  set**, so tests can point Alembic at a container.
- `migrations/versions/0001_identity.py` — hand-reviewed autogenerate output.
  Verify: `pull` of `citext` is *not* used (email is lowercased in the domain),
  `uuid` needs no extension (generated app-side, not `gen_random_uuid()`).
- `tests/integration/conftest.py` — session-scoped
  `PostgresContainer("postgres:17-alpine")`; a fixture that runs
  `alembic upgrade head` against it; a per-test `AsyncSession` with rollback.
  Marked `@pytest.mark.integration`.
- `tests/integration/test_migrations.py` — `upgrade head` → assert `users` and
  `refresh_tokens` exist with the expected columns, unique constraints and FK →
  `downgrade base` leaves an empty schema.

```
feat(infra): identity tables, models and initial migration

Add the SQLAlchemy models and mappers for users and refresh_tokens and the
first Alembic revision, which until now did not exist at all. The users table
follows DESIGN section 3 with nullable username and password_hash for future
OAuth and OTP accounts, plus the newly agreed email_verified_at column.

Two supporting changes make this verifiable and stable:

- Base.metadata gets an explicit constraint naming convention. Doing this
  before the first migration exists avoids a later rename churn across every
  autogenerated revision.
- migrations/env.py now only derives sqlalchemy.url from settings when the
  URL has not already been set, so integration tests can run migrations
  against a throwaway Postgres container.

Introduce that container harness and assert the revision applies and reverses
cleanly.
```

---

### C7 — `feat(infra): identity repositories and unit of work`

- `application/common/ports/unit_of_work.py` — `UnitOfWork` protocol:
  `commit()`, `rollback()`, async context manager that rolls back on exception.
- `infrastructure/persistence/sqlalchemy/unit_of_work.py` — session-backed impl.
  Use cases call `commit()`; repositories never commit.
- `repositories/user_repository.py` — implements the port; **every** query adds
  `WHERE deleted_at IS NULL`; `get_by_email` compares against the normalized
  (lowercased) value; `add` translates `IntegrityError` on the email/username
  unique constraints into `EmailAlreadyTakenError`/`UsernameAlreadyTakenError`.
- `repositories/refresh_token_repository.py` — `revoke` is the conditional
  `UPDATE … WHERE jti = :jti AND revoked_at IS NULL RETURNING jti`;
  `revoke_all_for_user` returns the affected row count.
- Integration tests: add/get round-trip; duplicate email → `EmailAlreadyTakenError`;
  duplicate username → `UsernameAlreadyTakenError`; soft-deleted user invisible to
  `get_by_id`/`get_by_email` but still blocks the unique email (documents decision 15);
  `revoke` returns `True` once then `False`; `revoke_all_for_user` count; UoW
  rollback on exception.

```
feat(infra): identity repositories and unit of work

Implement UserRepository and RefreshTokenRepository over SQLAlchemy plus the
UnitOfWork port and its session-backed adapter. Use cases own the commit,
repositories never do.

Two behaviours are asserted rather than assumed. Every user read filters
deleted_at IS NULL, so a soft-deleted account cannot authenticate while its
email address stays reserved. Refresh revocation is a single conditional
update that reports whether it was the caller who revoked the row, so two
concurrent refreshes cannot both succeed and a replay is detected without a
read-then-write race.

Unique-constraint violations are translated into the corresponding domain
errors, which covers the case where two registrations for the same address
pass their pre-checks concurrently.
```

---

### C8 — `feat(security): bcrypt hasher and JWT token service`

- `application/common/ports/password_hasher.py` — protocol:
  `async hash(RawPassword) -> PasswordHash`, `async verify(RawPassword, PasswordHash) -> bool`,
  `async verify_dummy() -> None` (constant-work path for blind login).
- `application/common/ports/token_service.py` (new) — protocol plus
  `AccessTokenClaims` / `RefreshTokenClaims` frozen dataclasses:
  `issue_access(UserId) -> IssuedAccessToken(token, expires_in)`,
  `issue_refresh(UserId) -> IssuedRefreshToken(token, jti, issued_at, expires_at)`,
  `decode_access(str) -> AccessTokenClaims`, `decode_refresh(str) -> RefreshTokenClaims`.
- `infrastructure/security/password_hasher.py` — `BcryptPasswordHasher`:
  `asyncio.to_thread` around `bcrypt.hashpw`/`checkpw`; cost from settings;
  `verify` returns `False` (never raises) on a malformed stored hash;
  `verify_dummy` checks against a lazily-built throwaway hash so an unknown
  email costs the same as a known one.
- `infrastructure/security/jwt_provider.py` — `JwtTokenService`: HS256,
  claims `sub`/`jti`/`iat`/`exp`/`token_type`, decode with
  `options={"require": ["sub", "exp", "iat"]}` and **zero leeway**;
  rejects a token whose `token_type` does not match the expected one;
  maps `ExpiredSignatureError`/`InvalidTokenError` onto
  `InvalidCredentialsError`/`InvalidRefreshTokenError`.
- Tests `tests/unit/security/`: hash→verify round-trip; wrong password;
  malformed hash returns `False`; cost factor honoured; access round-trip;
  tampered signature rejected; **access token rejected by `decode_refresh`**
  and vice versa; expiry via a service built with a negative TTL (no time-travel
  library needed); `sub` round-trips to the same `UserId`.

```
feat(security): bcrypt hasher and JWT token service

Add the PasswordHasher and TokenService ports with their adapters: a bcrypt
hasher and an HS256 JWT service issuing short-lived access tokens and
rotating refresh tokens carrying a jti.

Both bcrypt calls run in a worker thread. A 12-round hash blocks for roughly
250 ms, and on a fully async stack an in-coroutine call stalls every
concurrent request, so this is not an optimisation but a correctness
requirement.

Tokens carry an explicit token_type claim that decoding checks, so an access
token can never be presented as a refresh token or the reverse. The claim is
named token_type rather than typ to avoid colliding with the registered JOSE
header parameter.

The hasher also exposes verify_dummy, a constant-work verification used when
a login email does not exist so response timing does not reveal whether an
account is present.
```

---

### C9 — `feat(application): registration and session use cases`

- `application/users/dto/user_dto.py` — `UserDTO`.
- `application/users/dto/session_dto.py` (new) — `SessionDTO(access_token,
  expires_in, refresh_token, refresh_expires_at)`. The presentation layer decides
  that `refresh_token` becomes a cookie; the application layer stays
  transport-agnostic.
- `application/users/mappers/user_mapper.py` — `User` → `UserDTO`.
- `application/users/services/session_issuer.py` (new) — `SessionIssuer`: issues
  the access + refresh pair, persists the `RefreshToken` row, returns `SessionDTO`.
  Shared by register / login / refresh so the issuance rules exist once.
- Use cases (one class each, `execute()`):
  - `register_user.py` — validate → pre-check email/username → hash → persist →
    issue session → `commit`.
  - `authenticate_user.py` (login) — `get_by_email`; **missing user or
    `password_hash is None` ⇒ `verify_dummy()` then `InvalidCredentialsError`**;
    verify; issue session; `commit`.
  - `refresh_session.py` — `decode_refresh` → `revoke(jti)`:
    - revoke returned `False` **and** a row exists ⇒ **replay** ⇒
      `revoke_all_for_user` + `commit` + log a security warning +
      `RefreshTokenReuseError`;
    - no row at all, or expired ⇒ `InvalidRefreshTokenError`;
    - otherwise issue the next pair and `commit`.
  - `logout.py` — decode, revoke that jti, `commit`. Idempotent, never raises
    for an unknown token (the route answers 204 either way).
  - `logout_all.py` — `revoke_all_for_user(current_user_id)`, `commit`.
  - `get_user.py` — by `UserId` → `UserDTO`, for `/users/me`.
- Tests `tests/unit/application/` with in-memory fake repositories and stub
  hasher/token service — **no database**: happy paths; duplicate email → 409 error;
  unknown email calls `verify_dummy` exactly once and raises the *same* error type
  as a wrong password; passwordless account behaves identically; rotation issues a
  new jti and revokes the old; **replay revokes all and raises**; expired refresh
  rejected; logout idempotent.

```
feat(application): registration and session use cases

Add the use cases for registration, login, refresh, logout, logout-all and
fetching the current user, plus the SessionIssuer that mints and persists an
access/refresh pair so issuance rules live in one place, and the user and
session DTOs. The application layer returns the refresh token as data and
does not know it will be delivered as a cookie.

Login is enumeration-blind: an unknown email and an account with no password
both run a dummy verification and then raise exactly the same invalid
credentials error as a wrong password, so neither the response nor its timing
distinguishes the three cases.

Refresh rotates, and treats a replayed token as a compromise. Because
revocation is a conditional update, a token that fails to revoke while its
row still exists must already have been rotated, which means the presented
copy is a duplicate. That revokes every refresh token for the user and logs a
security warning rather than merely rejecting the one request.
```

---

### C10 — `feat(di): wire the container with dishka`

- `core/di/providers.py` — dishka `Provider`s:
  - **APP scope:** `Settings`, `AsyncEngine`, `async_sessionmaker`,
    `PasswordHasher`, `TokenService`.
  - **REQUEST scope:** `AsyncSession` (async context manager), `UnitOfWork`,
    both repositories, all use cases.
- `core/di/container.py` — `make_container(settings) -> AsyncContainer`. Taking
  settings as a parameter is what lets tests build a container against the
  testcontainer database.
- `infrastructure/persistence/sqlalchemy/database.py` — **remove** the
  import-time `engine`, `session_factory` and `get_session`; keep only `Base`.
  Engine lifetime now belongs to the container.
- `presentation/api/lifespan.py` — close the dishka container on shutdown
  instead of disposing a module-level engine.
- `src/app/main.py` — `setup_dishka(container, app)`.
- `presentation/api/v1/dependencies/providers.py` — typed `FromDishka` aliases
  for the use cases, so routers stay free of container details.
- Tests `tests/integration/test_container.py` — enter a REQUEST scope against
  the container DB and resolve **every** use case; asserts the wiring is complete
  rather than discovering a missing provider at runtime.

```
feat(di): wire the container with dishka

Add the dishka providers and container: settings, engine, session factory,
password hasher and token service in application scope; session, unit of
work, repositories and use cases in request scope.

This removes the module-level engine, session factory and get_session helper
from database.py. Creating an engine as an import side effect meant every
import of the persistence layer opened a connection pool against whatever the
environment happened to point at, which is untestable; engine lifetime now
belongs to the container and is closed with it in the lifespan.

make_container takes settings as an argument so tests can build a container
against a throwaway database, and an integration test resolves every use case
in a request scope so incomplete wiring fails in CI rather than at runtime.
```

---

### C11 — `feat(api): auth endpoints, current user and the authorization seam`

- `presentation/api/v1/schemas/user_schemas.py` — `RegisterRequest`
  (`EmailStr`, `password: str` with 8–72 length bounds, optional `username`
  with the pattern), `LoginRequest`, `UserResponse`.
- `presentation/api/v1/schemas/auth_schemas.py` (new) — `AccessTokenResponse`
  (`access_token`, `token_type="bearer"`, `expires_in`), `RefreshRequest`
  (`refresh_token: str | None`).
- `presentation/api/v1/cookies.py` (new) — `set_refresh_cookie(response, token, max_age)`
  and `clear_refresh_cookie(response)`, both driven by `CookieSettings`
  (`httponly=True`, `secure`, `samesite`, `path`, `domain`).
- `presentation/api/v1/dependencies/auth.py` (new) — `get_current_user`:
  `HTTPBearer(auto_error=False)` → `decode_access` → load the user
  (`deleted_at IS NULL`) → `User`. 401 + `WWW-Authenticate: Bearer` otherwise.
  Also `CurrentUser` type alias for routers.
- `presentation/api/v1/routers/auth.py` (new) — the five auth endpoints on an
  `APIRouter(prefix="/auth", tags=["auth"], route_class=DishkaRoute)`.
  `refresh`/`logout` read the cookie first, then the body.
- `presentation/api/v1/routers/users.py` — `GET /users/me`.
- `presentation/api/v1/router.py` — keep `/health` at the root; mount the auth
  and users routers under `prefix="/api/v1"`.
- `presentation/api/errors/handlers.py` — add `WWW-Authenticate: Bearer` to 401
  responses. The existing `AppError` → status mapping already covers every new
  error type, so nothing else changes.
- **Authorization seam (Phase 0):** `application/common/policies/access_policy.py`
  (new) — an `Actor` protocol (`actor_id`), an `OwnedResource` protocol
  (`owner_id`), and `assert_can_access(actor, resource)` raising `ForbiddenError`.
  Nothing owned exists yet, so it is used only by its unit test — that is the
  point: when Playbooks land, the check has one home instead of being inlined
  into handlers.
- Tests: `tests/unit/application/test_access_policy.py` (owner allowed, non-owner
  forbidden); `tests/unit/api/test_auth_schemas.py` (password bounds, username
  pattern, email normalization at the boundary).

```
feat(api): auth endpoints, current user and the authorization seam

Expose register, login, refresh, logout, logout-all and GET /users/me under
/api/v1, with the request and response schemas, the refresh cookie helper and
the get_current_user dependency. Health stays at the root path.

Access tokens are returned in the response body for the Authorization header,
while the refresh token is set as an httpOnly, Secure, SameSite=Strict cookie
scoped to the auth path, which keeps it out of reach of JavaScript and makes
SameSite alone sufficient against CSRF. Refresh and logout accept the token
from the request body when no cookie is present, so curl and the future CLI
client can maintain a session; browsers never need that path.

get_current_user loads the user on every request instead of trusting the
claims alone, so a deleted account stops authenticating immediately rather
than at token expiry.

Also add assert_can_access, the single authorization policy function that
FEATURES.md calls for in phase 0. Nothing owned exists yet, so only its test
exercises it; the point is that playbook visibility, IP policy, tokens and
tenancy later plug into one function instead of ownership checks scattered
across handlers.
```

---

### C12 — `test: end-to-end authentication flow`

- `tests/conftest.py` — rework: build an app whose dishka container points at
  the testcontainer database; `httpx.AsyncClient` with `ASGITransport`; a
  `registered_user` factory fixture. This removes the current
  `TestClient(app)`-against-an-import-time-engine arrangement.
- `tests/e2e/test_auth_flow.py`:
  1. register → 201, access token present, refresh cookie set with
     `HttpOnly`/`Secure`/`SameSite=Strict`/`Path=/api/v1/auth`;
  2. `/users/me` with the access token → 200 and the right identity;
  3. refresh via cookie → new access token **and a different refresh token**;
  4. **replay the old refresh cookie → 401, and the freshly issued one is now
     dead too** (the whole-user revocation);
  5. refresh via request body with no cookie → 200 (the CLI path);
  6. logout → 204, cookie cleared, that refresh no longer works;
  7. logout-all across two parallel logins → both refresh tokens dead;
  8. duplicate registration → 409; duplicate username → 409;
  9. wrong password, unknown email and a soft-deleted user → **byte-identical
     401 bodies**;
  10. `/users/me` with no token / a garbage token / an expired token / a
      **refresh token used as an access token** → 401 with `WWW-Authenticate`;
  11. an 8-byte and a 72-byte password succeed; 7 bytes and 73 bytes → 422.

```
test: end-to-end authentication flow

Cover the whole password session lifecycle against a real Postgres container:
registration, authenticated access, rotation, logout, logout-all, and the
failure modes that matter.

Rework tests/conftest.py to build the application around a container-backed
dishka container instead of binding TestClient to an engine created at import
time, which was only ever able to reach a developer's local database.

The interesting assertions are the negative ones: replaying a rotated refresh
token kills the freshly issued one as well, a refresh token presented as an
access token is rejected, unknown email and wrong password and a soft-deleted
account all return byte-identical 401 responses, and the password length
bounds hold at exactly 8 and 72 bytes.
```

---

### C13 — `docs: document the authentication API and its known gaps`

- `README.md` — an Authentication section: endpoint table, how to generate
  `JWT_SECRET_KEY`, the cookie-vs-body transport rule, how to run the
  integration tests (Docker required).
- `.claude/docs/basic-auth/PLAN.md` — mark the plan delivered.
- Known gaps, stated explicitly rather than left to be rediscovered:
  1. **No login rate limiting** — arrives with the Redis stack built for email
     OTP (Phase 3). bcrypt cost is currently the only brute-force friction.
  2. **Access tokens are not revocable before `exp`** — logout kills the refresh
     chain; killing a live access token needs a denylist (Redis).
  3. **Password signups never verify the email** — `email_verified_at` stays
     NULL, so OAuth auto-linking (Phase 4) must not treat them as verified.
  4. **A soft-deleted account's email is unusable** until an admin hard-deletes.
  5. **Cross-site frontends need CSRF work** — flipping `samesite` to `none`
     requires a double-submit token on `/refresh` and `/logout`.

```
docs: document the authentication API and its known gaps

Describe the auth endpoints, secret generation, the access-token-in-body and
refresh-token-in-cookie split, and how to run the container-backed tests.

Record five limitations so they are decisions rather than surprises: there is
no login rate limiting until the Redis stack lands with email OTP, access
tokens cannot be revoked before they expire, password signups leave
email_verified_at null and must not count as verified for OAuth linking, a
soft-deleted address stays reserved, and serving a cross-site frontend would
require adding CSRF protection when the cookie's SameSite attribute is
relaxed.
```

---

## 4. Definition of done

- `make check` green on every one of the 13 commits.
- `make migrate` applies cleanly to an empty PostgreSQL 17 database, and
  `alembic downgrade base` reverses it.
- The full flow works against the Compose stack:
  register → `/users/me` → refresh → logout, with the refresh cookie carrying
  `HttpOnly; Secure; SameSite=Strict; Path=/api/v1/auth`.
- Replaying a rotated refresh token returns 401 **and** invalidates the user's
  other refresh tokens.
- Unknown email, wrong password and a soft-deleted account produce identical
  401 responses.
- No `password_hash`, raw password, token or `JWT_SECRET_KEY` value appears in
  any log line or error body.
- `docs/DESIGN.md` and `docs/FEATURES.md` agree with the code that shipped.

## 5. What this deliberately leaves for later

| Deferred | Lands in |
|---|---|
| Login throttling, access-token denylist | Phase 3, with Redis |
| Email OTP, email verification, `EmailSender` adapter | Phase 3 |
| OAuth + `user_identities` table | Phase 4 |
| Personal access tokens | Phase 4 |
| MFA / TOTP | Phase 4 |
| Password reset flow | needs email — Phase 3 at the earliest |
| Multi-tenancy | Phase 6; `assert_can_access` is the seam it plugs into |
