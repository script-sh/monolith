# script.sh — Design Document

The **how**. Audience: current and future contributors. For the **what/why**,
see [`PROJECT_DESCRIPTION.md`](./PROJECT_DESCRIPTION.md).

Status: MVP design. Decisions here were made explicitly; where a decision was
deferred it is marked **[post-MVP]**.

> The auth/security hardening pass has its own implementation contract in
> [`AUTH_HARDENING.md`](./AUTH_HARDENING.md) — decision register, schema deltas,
> endpoint list, Redis keyspace, and build order. This document records the
> resulting design; that one records the reasoning and the work.

---

## 1. Technology stack (as in the repo)

| Concern | Choice |
|---|---|
| Language | Python **3.14** (`requires-python >=3.14`) |
| Web | FastAPI |
| Data models / settings | Pydantic v2, pydantic-settings |
| ORM / migrations | SQLAlchemy 2.0, Alembic |
| DB driver | psycopg 3 |
| Database | PostgreSQL **17** (heavy `jsonb` use) |
| Package manager | uv |
| DI container | `dishka` (APP + REQUEST scopes) |
| Auth | PyJWT (access + refresh), `bcrypt`, email OTP (Redis), OAuth `authlib`/`httpx-oauth` **[fast-follow]** |
| Email | `EmailSender` port; Gmail SMTP **[MVP stopgap]** → SES/Resend/Postmark for production |
| AI | OpenAI SDK (`gpt-4o-mini`, Structured Outputs) |
| Shell tooling | `bashlex` (parse), `shellcheck` (lint, system binary), BATS **[test]** |
| Cache / quota | Redis (infra port present) |
| QA | pytest, pytest-asyncio, testcontainers, respx, mypy (strict), ruff |
| DevOps | Docker + Compose, Traefik (SSL/reverse proxy), GitHub Actions |

> Note: the concept doc says Python 3.11+/PG16+; the repo pins 3.14/PG17 — the
> repo wins.

> Note on hashing: `passlib[bcrypt]` was dropped in favour of the maintained
> `bcrypt` package used directly behind the `PasswordHasher` port. passlib 1.7.4
> (2020) is unmaintained, warns/breaks against `bcrypt ≥ 4.1`, and leans on the
> `crypt` module removed in Python 3.13 — untenable on a 3.14 target. bcrypt
> itself remains the hashing choice. Both `hash` and `verify` run in a worker
> thread: 12 rounds blocks ~250 ms, which would otherwise stall the event loop
> for every concurrent request.

> Note on DI: `dishka` provides the container. Its REQUEST scope is what gives
> each request one `AsyncSession` + `UnitOfWork`; APP scope holds the engine,
> hasher and token service. Engine lifetime belongs to the container, **not** to
> a module-level import side effect.

## 2. Architecture — modular monolith, DDD / hexagonal

Dependencies point **inward**: `presentation → application → domain`;
`infrastructure` implements `application` **ports** and is wired at the edge.
`domain` depends on nothing framework-specific.

```
src/app/
  core/            # cross-cutting: config, DI container, errors, logging, types
  domain/          # entities, value objects, aggregate roots, domain events, repo interfaces
    shared/        # Entity, AggregateRoot, ValueObject, DomainEvent base types
    users/         # the one slice scaffolded today
  application/     # use cases + ports (interfaces the domain/app needs)
    common/ports/  # cache, email_sender, unit_of_work, password_hasher, event_publisher
  infrastructure/  # adapters: sqlalchemy persistence, security, cache, email, messaging, external
  presentation/    # FastAPI: routers, schemas, dependencies, error handlers, lifespan
```

**Bounded contexts (target modules).** Today only `users` exists; the MVP adds:

| Context | Responsibility |
|---|---|
| **Identity** | users, registration/login, JWT issue/refresh/revoke |
| **Playbooks** | playbook CRUD, versioning, context management |
| **Generation** | prompt → typed JSON steps (OpenAI Structured Outputs) |
| **CAS / Steps** | normalize → hash → dedup store of atomic steps |
| **Validation** | deterministic blocking gate + advisory AI analysis |
| **Compilation** | typed steps → per-OS idempotent, isolated Bash |
| **Delivery** | public, revocable `/pull/<version_id>` endpoint |

**On the DDD weight:** keep the ceremony where it earns its place (Playbooks and
Steps have real invariants — immutability, ordering, hashing). Do **not**
gold-plate trivial CRUD. Domain events are optional for MVP; introduce one only
when a second context genuinely needs to react (a good first candidate:
`VersionPublished` → kick off AI analysis).

## 3. Data model (finalized)

Conventions: all timestamps `timestamptz`; soft-delete via `deleted_at`;
`created_at`/`updated_at` on mutable tables.

```sql
-- Identity ------------------------------------------------------------------
CREATE TABLE users (
    id            bigserial PRIMARY KEY,
    email         varchar(70)  NOT NULL UNIQUE,
    username      varchar(50)  UNIQUE,            -- nullable in DDL, but every creation path populates it
    password_hash text,                           -- nullable: OAuth/OTP-only accounts have no password
    email_verified_at timestamptz,                -- NULL until ownership is proven; gates OAuth auto-linking (§7)
    username_claimed_at timestamptz,              -- NULL = still system-generated, claimable once (§7)
    created_at    timestamptz  NOT NULL DEFAULT now(),
    updated_at    timestamptz  NOT NULL DEFAULT now(),
    deleted_at    timestamptz                     -- deactivation stamp; purged after the grace period (§7)
);

-- Handle reservations that outlive the row. `deleted_at + grace` hard-deletes the
-- user, so nothing else can hold a retired handle — and handles are never reused.
CREATE TABLE retired_usernames (
    username   varchar(50) PRIMARY KEY,
    retired_at timestamptz NOT NULL DEFAULT now()
);

-- Federated login identities (a user may link several providers) -------------
CREATE TABLE user_identities (
    id               bigserial PRIMARY KEY,
    user_id          bigint NOT NULL REFERENCES users(id),
    provider         varchar(20) NOT NULL,        -- google | github  (password & email_otp key off users.email)
    provider_user_id varchar(255) NOT NULL,       -- provider 'sub' / GitHub id — STABLE, never the email
    login            varchar(255),                -- the handle at the provider, for display only
    created_at       timestamptz NOT NULL DEFAULT now(),
    UNIQUE (provider, provider_user_id),
    UNIQUE (user_id, provider)                    -- one account per provider (OAUTH_SPEC O10)
);

CREATE TABLE refresh_tokens (            -- server-side revocation for refresh
    jti        uuid PRIMARY KEY,
    -- CASCADE is required, not cosmetic: the purge job hard-deletes users, and the
    -- default NO ACTION would fail on a FK violation for any user holding tokens.
    user_id    bigint NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    issued_at  timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz,
    user_agent   text,                   -- session metadata: powers "list & revoke my devices"
    created_ip   inet,
    last_used_at timestamptz
);

-- Step modules --------------------------------------------------------------
CREATE TABLE modules (
    id   serial PRIMARY KEY,
    name varchar(20) NOT NULL UNIQUE      -- package | directory | command | raw_shell
);

-- CAS: content-addressed, GLOBAL, IMMUTABLE ---------------------------------
CREATE TABLE steps (
    hash_id    varchar(64) PRIMARY KEY,   -- sha256(normalized payload), hex
    payload    jsonb       NOT NULL,      -- PURE action only; no cwd/env/secrets
    module_id  int         NOT NULL REFERENCES modules(id),
    created_at timestamptz NOT NULL DEFAULT now()
);

-- Playbooks: logical, editable container ------------------------------------
-- Both uuids are APPLICATION-generated, so there is no server-side default: PG17 has no
-- v7 generator without an extension, and the deferred FK below needs the version id
-- before the version row exists. `playbooks.id` is v7 (internal, scanned by owner, wants
-- index locality); `playbook_versions.id` is v4 (a public bearer URL, so it must not leak
-- creation time or sit next to its neighbours).
CREATE TABLE playbooks (
    id                 uuid PRIMARY KEY,           -- uuid7, application-generated
    -- NO ACTION on delete, deliberately the opposite of refresh_tokens: a CASCADE would
    -- silently delete the content the ghost rule (§7) exists to preserve, so a forgotten
    -- case in the purge job must be a loud FK violation instead.
    user_id            bigint NOT NULL REFERENCES users(id),
    title              text   NOT NULL,
    os_target          varchar(30) NOT NULL,       -- default for the NEXT mint, not a property
    visibility         varchar(10) NOT NULL DEFAULT 'public', -- public | private (LIVE, not frozen)
    latest_link_enabled boolean NOT NULL DEFAULT false,  -- opt-in moving /pull link
    context            jsonb  NOT NULL DEFAULT '{}',-- default for the NEXT mint, not a property
    current_version_id uuid   NOT NULL,             -- deferrable FK added after versions table
    created_at         timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now(),
    deleted_at         timestamptz,
    -- NOT NULL excludes NULL and nothing else, which is not a partition. The purge job
    -- splits every one of a departing user's playbooks on this column, and a single stray
    -- value would match neither branch, leave a row referencing the user, and wedge the
    -- sweep permanently on the NO ACTION foreign key above. The column has no API surface
    -- and exactly two values, so unlike os_target there is no future value to accommodate.
    CONSTRAINT ck_playbooks_visibility CHECK (visibility IN ('public', 'private'))
);

-- Immutable snapshot; THIS id is the pull target ----------------------------
CREATE TABLE playbook_versions (
    id             uuid PRIMARY KEY,                -- uuid4, application-generated
    playbook_id    uuid NOT NULL REFERENCES playbooks(id) ON DELETE CASCADE,
    version_number int  NOT NULL,
    os_target      varchar(30) NOT NULL,            -- frozen at mint time
    context        jsonb NOT NULL DEFAULT '{}',     -- frozen playbook-level context
    revoked_at     timestamptz,                     -- kill switch; also set by playbook delete
    created_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (playbook_id, version_number),
    CONSTRAINT ck_playbook_versions_version_number_positive CHECK (version_number >= 1)
);

-- DEFERRABLE because the reference is circular: playbooks.current_version_id is NOT NULL
-- and points at a row whose playbook_id points back. Checking at COMMIT rather than at
-- INSERT is what lets both rows be written in one transaction, and is what keeps a
-- `uuid | None` that can never occur out of every mapper, DTO and response schema.
ALTER TABLE playbooks
    ADD CONSTRAINT fk_current_version
    FOREIGN KEY (current_version_id) REFERENCES playbook_versions(id)
    DEFERRABLE INITIALLY DEFERRED;

-- Ordered assembly, per version --------------------------------------------
CREATE TABLE playbook_version_steps (
    version_id uuid        NOT NULL REFERENCES playbook_versions(id) ON DELETE CASCADE,
    -- NO ACTION guards the CAS: steps are global and immutable, so deleting a version
    -- must never take a shared step row with it.
    step_id    varchar(64) NOT NULL REFERENCES steps(hash_id),
    step_index int         NOT NULL,
    context    jsonb       NOT NULL DEFAULT '{}',   -- per-step context override
    PRIMARY KEY (version_id, step_index)            -- NOT (version_id, step_id)!
);

-- The bytes /pull serves ---------------------------------------------------
-- Written when the gate passes and never updated: the absence of an UPDATE path is what
-- makes "a pinned URL serves the same script forever" a property rather than a promise. A
-- version with no row here is one the gate never passed, so it is never served - which is
-- how versions minted before the gate existed stay unexecutable without a backfill.
CREATE TABLE compiled_scripts (
    version_id       uuid PRIMARY KEY REFERENCES playbook_versions(id) ON DELETE CASCADE,
    byte_size        int         NOT NULL,
    content_hash     varchar(64) NOT NULL REFERENCES blobs(hash) ON DELETE RESTRICT,
                                                     -- sha256 of the script; also the ETag
    compiler_version int         NOT NULL,
    gate_version     varchar(200) NOT NULL,         -- shellcheck + severity + suppressions + allowlist
    created_at       timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_compiled_scripts_byte_size_non_negative CHECK (byte_size >= 0)
);
-- The script's bytes are the blob named by content_hash (BLOB_STORE_SPEC.md).
CREATE TABLE blobs (
    hash        varchar(64) PRIMARY KEY,           -- sha256 of data
    size        int         NOT NULL CHECK (size = octet_length(data)),
    data        bytea       NOT NULL,              -- COMPRESSION lz4
    created_at  timestamptz NOT NULL DEFAULT now(),
    touched_at  timestamptz NOT NULL DEFAULT now()  -- moved by every put; the sweep's grace
);
-- NOT deferrable, unlike fk_current_version above: this reference is not circular, so the
-- compiled row is simply inserted after the version row it points at.

-- Advisory AI analysis (first-class feature, non-blocking) ------------------
-- Built: `ANALYSIS_SPEC.md`. Keyed by version_id (one per version), with content_key, attempts,
-- summary and updated_at; the sketch below is the original intent.
CREATE TABLE version_analyses (
    id         serial PRIMARY KEY,
    version_id uuid NOT NULL REFERENCES playbook_versions(id),
    status     varchar(20) NOT NULL,     -- completed | pending | failed
    verdict    varchar(20),              -- info | low | medium | high | critical
    risk_score numeric,
    findings   jsonb,
    model      varchar(50),
    created_at timestamptz NOT NULL DEFAULT now()
);

-- Access policy: LIVE (mutable), on the playbook — NOT frozen into a version.
-- Revoking an IP / flipping visibility takes effect on all existing pull URLs.
-- Built (IP_RULES_SPEC.md). CASCADE is load-bearing: the purge job hard-deletes private
-- playbooks with a plain DELETE, and without it one rule would fail the purge for its owner.
-- The native `cidr` type refuses host bits set, the same refusal the domain makes.
CREATE TABLE playbook_ip_rules (
    id          bigserial PRIMARY KEY,
    playbook_id uuid NOT NULL REFERENCES playbooks(id) ON DELETE CASCADE,
    mode        varchar(5) NOT NULL CHECK (mode IN ('allow', 'deny')),
    cidr        cidr       NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (playbook_id, mode, cidr)         -- leading column also serves the per-pull lookup
);

-- Personal access tokens (ACCESS_TOKENS_SPEC.md). Only the sha256 is stored: 32 random bytes
-- cannot be recovered from it, unlike a six-digit code. Cascades with the user.
CREATE TABLE api_tokens (
    id           bigserial PRIMARY KEY,
    user_id      bigint      NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name         varchar(60) NOT NULL,
    prefix       varchar(12) NOT NULL,                 -- for display only
    token_hash   varchar(64) NOT NULL UNIQUE CHECK (length(token_hash) = 64),
    created_at   timestamptz NOT NULL DEFAULT now(),
    last_used_at timestamptz,
    revoked_at   timestamptz
);

-- Owner-facing metadata (INSIGHTS_SPEC.md). Neither is frozen into a version or hashed, and
-- neither is read to make an access decision. Both cascade for the same purge reason as above.
CREATE TABLE playbook_tags (
    playbook_id uuid        NOT NULL REFERENCES playbooks(id) ON DELETE CASCADE,
    tag         varchar(32) NOT NULL CHECK (tag ~ '^[a-z0-9][a-z0-9-]{0,31}$'),
    PRIMARY KEY (playbook_id, tag)
);

-- One row per version ever pulled, upserted in place (pull_count + 1 in one statement, so
-- concurrent pulls cannot lose an increment). Counts only: no IP, no user agent - an audit
-- log is a separate decision with its own retention. Written in its own transaction and
-- fails open: a stats error never changes what /pull answers.
CREATE TABLE version_pull_stats (
    version_id     uuid PRIMARY KEY REFERENCES playbook_versions(id) ON DELETE CASCADE,
    pull_count     bigint      NOT NULL CHECK (pull_count > 0),
    last_pulled_at timestamptz NOT NULL
);

CREATE INDEX ix_refresh_tokens_expires_at ON refresh_tokens(expires_at);       -- prune sweep
CREATE INDEX ix_users_deleted_at      ON users(deleted_at) WHERE deleted_at IS NOT NULL; -- purge sweep
-- Not partial: the purge job must find a departing user's playbooks whether or not they
-- were soft-deleted, so a `WHERE deleted_at IS NULL` index would not serve it. The second
-- column serves the owner listing, which is ordered newest-first.
CREATE INDEX ix_playbooks_user        ON playbooks(user_id, created_at DESC);
-- ix_versions_playbook and ix_version_steps_version are dropped as redundant: the leading
-- column of each table's unique constraint / primary key already covers those lookups.
CREATE INDEX ix_steps_module          ON steps(module_id);
CREATE INDEX ix_identities_user       ON user_identities(user_id);
```

Teams and organisations (`ORGANIZATIONS_SPEC.md` r5, migration `b3e9a5c1d7f4`; the workspace tables
themselves are in `WORKSPACES_SPEC.md`):

```sql
ALTER TABLE users ADD COLUMN onboarding_intent varchar(10)
    CHECK (onboarding_intent IN ('solo', 'team', 'company'));

-- kind 'organization' became 'team'; a team may sit in an organisation (NO ACTION, like personal_owner_id).
ALTER TABLE workspaces
    ADD CHECK (kind IN ('personal', 'team')),
    ADD COLUMN organization_id uuid REFERENCES organizations(id),
    ADD CHECK (organization_id IS NULL OR kind = 'team');

CREATE TABLE organizations (id uuid PRIMARY KEY, name varchar(64) NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(), deleted_at timestamptz);
CREATE TABLE organization_members (organization_id uuid REFERENCES organizations ON DELETE CASCADE,
    user_id bigint REFERENCES users ON DELETE CASCADE, role varchar(10) NOT NULL
    CHECK (role IN ('owner', 'admin', 'member')), created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (organization_id, user_id));
-- organization_invitations mirrors workspace_invitations, plus team_id (ON DELETE SET NULL) and team_role,
-- CHECK (team_id IS NULL OR team_role IS NOT NULL) so a purged team does not block its purge.
-- organization_events mirrors workspace_events: insert-only, pruned after a year by
-- prune_organization_events() (SECURITY DEFINER).

-- ai_providers belongs to a workspace or to an organisation (one wallet), never both:
ALTER TABLE ai_providers
    ADD COLUMN organization_id uuid REFERENCES organizations ON DELETE CASCADE,
    ALTER COLUMN workspace_id DROP NOT NULL,
    ADD CHECK (num_nonnulls(workspace_id, organization_id) = 1);
-- ai_assignments.provider_id and ai_chat_models.provider_id reference ai_providers(id) alone
-- (ON DELETE NO ACTION); what a workspace may reference is the scope join of ORGANIZATIONS_SPEC §8.2.
ALTER TABLE ai_usage ADD COLUMN organization_id uuid, ALTER COLUMN workspace_id DROP NOT NULL,
    ADD CHECK (num_nonnulls(workspace_id, organization_id) >= 1);
```

### Why these shapes (decisions, not defaults)

- **`users.email_verified_at`** — §7 permits OAuth auto-linking *only* on a
  provider-asserted verified email, but there was no column to record
  verification, leaving that rule unimplementable (or, worse, implemented by
  assuming every stored email is verified — an account-takeover path: register
  with someone else's address, wait for them to log in via GitHub, get linked
  into your account). Password registration proves nothing and leaves it
  **NULL**; email OTP and any verification flow stamp it. It is a timestamp, not
  a boolean, because *when* ownership was proven is audit-relevant.
- **`UNIQUE(email)` + `deleted_at`** — a deactivated account keeps its address
  reserved for the length of the grace period. This is accepted deliberately: the
  alternative (a partial unique index `WHERE deleted_at IS NULL`) frees the
  address immediately but lets one email accumulate unbounded dead rows. The
  address is released when the purge job hard-deletes the row (§7), so no admin
  intervention is needed.
- **The soft-delete invariant is about sessions, not queries.** The guarantee is
  **"no soft-deleted user may obtain a session"** — *not* "no query may ever see a
  soft-deleted row". Stated the stricter way it would forbid the reactivation flow
  (§7), which needs exactly one side-effect-only read that can see deactivated
  rows in order to mail their owner. Every read feeding an **authorization or
  credential decision** filters `deleted_at IS NULL`; the reactivation lookup is
  explicitly not one of those and must never influence the response.
- **`step_id varchar(64)`** references `steps.hash_id` — matching types. (The
  original diagram had an `int` FK onto a `varchar(64)` PK; that was a bug.)
- **PK `(version_id, step_index)`**, not `(version_id, step_id)` — CAS collapses
  identical payloads to one hash, so a version may legitimately run the same
  step twice; `step_index` carries ordering and uniqueness.
- **`context` lives on the assembly, never in `steps.payload`.** Baking cwd/env
  into a payload would fragment dedup (`npm install` in `/a` ≠ in `/b`). Context
  is layered: `playbooks.context` (defaults) merged under
  `playbook_version_steps.context` (per-step override). **Context is never part
  of `hash_id`.**
- **Immutable versions.** The pull URL is `playbook_versions.id`, frozen. Editing
  mints a new version + rows and bumps `playbooks.current_version_id`. A version
  is minted on explicit **save/publish**, not per keystroke.
- **`revoked_at`** on the version is the abuse kill switch. Deleting a playbook also
  stamps it on every one of that playbook's versions (§7), so "delete" is a revocation
  the owner performs deliberately, not a row that quietly stops being listed.
- **No drafts.** Every save mints a version; unsaved editor state lives in the client.
  The alternative — a mutable draft copy of the steps alongside the immutable ones — is
  two storage formats for one thing and a standing source of divergence.
- **Limits.** 256 steps per version and 64 KiB per step payload, the latter measured on
  the **canonical bytes**, not on the submitted text. No cap on versions per playbook
  (a version is history, and truncating history at an arbitrary number is worse than
  storing it) and no cap on playbooks per user (the lever that costs money is the
  generation quota, §7). Note that the 1 MiB request-body ceiling is the limit that
  actually binds: 256 × 64 KiB is 16 MiB, so the middleware refuses an oversized save
  with a 413 **before** any per-step validation runs and without naming a step.

## 4. Step schema (typed JSON) & the `context` block

Each generated step is one of the module payloads below (validated with
Structured Outputs on generation *and* Pydantic on ingest). `payload` is the
**pure action** — no cwd, env, or secrets.

```jsonc
// package
{ "module": "package", "name": "nginx", "state": "present" }        // state: present|absent
// directory
{ "module": "directory", "path": "/etc/app", "state": "present",
  "mode": "0755", "owner": "root" }
// command  (allowlisted binaries only: find, ss, systemctl, …)
{ "module": "command", "argv": ["systemctl", "restart", "nginx"] }
// raw_shell  (must pass shellcheck; runs in an isolating subshell)
{ "module": "raw_shell", "script": "for f in /var/log/*.log; do gzip \"$f\"; done" }
// --- the module library (MODULES_SPEC.md) ---
// file  (content is literal: ${NAME} is NOT expanded; written atomically, mode/owner re-applied)
{ "module": "file", "path": "/etc/app.conf", "content": "port=8080\n", "mode": "0644", "owner": "app" }
// line_in_file  (exact whole-line match; never fuses with a last line lacking a newline)
{ "module": "line_in_file", "path": "/etc/ssh/sshd_config", "line": "PermitRootLogin no" }
// service  (systemd on Ubuntu/Debian, OpenRC on Alpine; state and/or enabled)
{ "module": "service", "name": "nginx", "state": "started", "enabled": true }
// user  (groups are a set, stored sorted; added to, never removed from)
{ "module": "user", "name": "deploy", "shell": "/bin/bash", "groups": ["docker", "sudo"] }
// download  (https only, sha256 required and verified before the file lands)
{ "module": "download", "url": "https://example.com/app.tgz", "path": "/opt/app.tgz",
  "sha256": "…64 hex…" }
// sysctl  (persisted to /etc/sysctl.d, applied when the live value differs)
{ "module": "sysctl", "key": "net.ipv4.ip_forward", "value": "1" }
// group
{ "module": "group", "name": "deploy", "system": false }
// assert  (stops the run with a named reason; put it first)
{ "module": "assert", "arch": ["x86_64"], "commands": ["curl"], "min_free_mb": 1024 }
// cron  (/etc/cron.d on Ubuntu/Debian, /etc/crontabs on Alpine; % escaped, @reboot refused)
{ "module": "cron", "name": "backup", "schedule": "@daily", "command": "/usr/local/bin/backup" }
// template  (like file, but ${NAME} expands on the target; nothing else does)
{ "module": "template", "path": "/etc/app/.env", "content": "DB_PASSWORD=${DB_PASSWORD}\n" }
```

All payload schemas are `extra="forbid"`: an unknown key is a 422, never silently
dropped and never silently hashed. Defaults are **materialised** into the stored
payload — omitting `state` on a `directory` step stores and hashes `"state":"present"`,
so two spellings of the same action share one hash. The consequence is deliberate and
worth stating: hash identity is bound to the schema's defaults, so changing a default
is a different action and yields a different hash.

**`context`** (playbook-level and/or per-step) — the replacement for the `cd` /
`export` builtins, which cannot persist across isolated subshells. It is a typed model,
not free-form JSON, because its `env` keys are emitted into an `export` in the compiled
prologue — cheaper to validate once on the way in than to escape on every way out:

```jsonc
{ "cwd": "/opt/app",
  "env": { "NODE_ENV": "production", "API_BASE": "${API_BASE}" },  // ${...} = target-resolved
  "run_as": "deploy",
  "umask": "022" }
```

| Field | Rules |
|---|---|
| `cwd` | absolute path, same rules as `directory.path` |
| `env` | ≤ 64 entries; keys `^[A-Za-z_][A-Za-z0-9_]*$` (POSIX variable names), ≤ 128 chars; values ≤ 4096, no NUL or surrogates. An empty mapping normalises to `None`, so "no env" has exactly one spelling |
| `run_as` | `^[a-z_][a-z0-9_-]{0,31}\$?$` |
| `umask` | `^[0-7]{3,4}$` |

Every field defaults to `None` and the model is `extra="forbid"`. **Context is never
hashed**, and that is enforced structurally rather than by discipline: the canonicaliser
takes a step payload, and no payload variant has a context field, so there is no
parameter through which context could enter.

**Secrets** appear only as `${NAME}` placeholders. They are emitted *literally*
into the script and resolved **on the target at runtime** (from the target's env
or a secrets file) — the platform never substitutes real values (§7).

> **Steps are an IR — the platform's center of gravity.** These typed,
> content-addressed steps are the intermediate representation of desired state.
> The AI is *one* way to author them (hand-authoring / import is possible later),
> and Bash is *one* compile target. Because the IR is validated and pinned once,
> additional targets — Dockerfile, cloud-init, Ansible, systemd **[post-MVP]** —
> compile *deterministically* and are provably **equivalent** (same IR → same
> desired state), inheriting the same safety gate. The moat is the compiler + IR
> + trust stack, **not** the generation (which is a commodity). Keep the compiler
> deterministic accordingly.

## 5. The pipeline

### 5.1 Generate → publish (write path)

```
prompt + os_target
  │  Generation: OpenAI Structured Outputs → array of typed steps
  ▼
for each step:
  validate against the module model      ← extra="forbid"; unknown key = 422
  re-serialise THE MODEL, not the input  ← defaults materialised, None dropped
  NFC-normalise strings; recursive key sort; separators (',',':'); ensure_ascii=False
  hash_id = sha256(utf-8 bytes)
  deduplicate the batch by hash, then insert in SORTED hash order
  UPSERT into steps (ON CONFLICT DO NOTHING)     ← CAS dedup, module resolved
  ▼
mint playbook_version:
  version_number = max(prev)+1
  freeze os_target + playbook context
  insert playbook_version_steps rows (ordered, with per-step context)
  set playbooks.current_version_id
  ▼
Validation (§6):
  deterministic gate  → BLOCKING  (must pass to publish)
  AI analysis         → ADVISORY  (stored in version_analyses; async; never blocks)
```

Normalization must be **canonical and stable** (sorted keys, fixed separators,
UTF-8, no insignificant whitespace) — the hash is the identity, so the
normalizer is a load-bearing, well-tested unit.

It is **semantic, not textual**: what gets hashed is the validated model re-serialised,
not the bytes the client sent. Two spellings of the same action therefore collapse to one
hash, which is the whole point of the CAS — hashing the raw input would fragment dedup on
pure cosmetics (a key order, an omitted default) and would make a version diff show a
change where nothing changed. Two consequences are accepted rather than discovered later:

- **Hash identity is bound to the schema's defaults.** Change a default and the same
  submitted text hashes differently — correct, because a different default is a different
  action, but it makes defaults effectively frozen once rows exist.
- **A stored string may differ from what was typed.** NFC normalisation happens at hash
  time, so the canonical spelling is what is stored and returned, and NFC is not
  length-preserving — a few characters decompose from one to two. Length bounds are
  therefore checked on the string as submitted, while the binding limit is the byte size
  of the canonical form.

Sorted-hash insertion order is not cosmetic either: two concurrent mints sharing steps
would otherwise take PostgreSQL's speculative-insertion locks in opposite orders and
deadlock.

### 5.2 Pull (read path) — `GET /pull/{version_id}`

```
client_ip = trusted X-Forwarded-For (Traefik) — NEVER socket peer / client XFF
load version; 404 if missing; 410 if revoked_at IS NOT NULL
resolve playbook; assert_can_pull(request_ctx, playbook):          # single policy fn (§7)
  public  → allow, unless client_ip matches a deny rule
  private → default-deny; allow if client_ip ∈ allow rules
            (LATER: OR authenticated actor is authorized)
  denied  → 404 (not 403 — don't reveal a private playbook exists)
  ▼
for each step in step_index order:
  effective_context = { ...version.context, ...step.context }
  body = compile(step.payload, os_target)          # per-OS backend
  emit:  ( <context prologue> ; <body> )            # isolating subshell
  ▼
assemble script:
  #!/usr/bin/env bash
  set -euo pipefail
  # <risk banner + version id + "run at your own risk">
  <subshell 1>
  <subshell 2>
  ...
  ▼
return text/x-shellscript
```

> **Hard precondition — `/pull` may not ship before the blocking deterministic gate.**
> The typed-step store and the versioning spine land in Phase 1, but the gate (§6) is
> Phase 2. That is only safe while the chain step → script → someone's machine is severed:
> there is no compiler and no pull endpoint, so a version minted in Phase 1 cannot be
> executed. Ship `/pull` ahead of the gate and every version minted before it becomes
> executable having never been checked.

**Two URL forms.** `/pull/<version_id>` is the canonical, **pinned, immutable**
link — this is what the default share button hands out, and what a CI job should
reference. `/pull/<playbook_id>` is an **explicit opt-in "latest" link** that
resolves `playbooks.current_version_id` and serves whatever the current version
is (a deliberately moving target). Never make the moving link the default — the
pinned one is the reproducibility guarantee.

Compilation is deterministic given `(version, os_target, compiler_version)`.
**The compiled script is stored at publish time** in `compiled_scripts`, one row per version,
written when the gate passes and never rewritten — not compiled per request, as an earlier
draft of this section said. Three things follow. The gate checks exactly the bytes that will be
served rather than an approximation of them; a pinned URL returns identical bytes forever,
because a later compiler change cannot reach a row that is already written; and `/pull` does no
work beyond a primary-key read. A version with no row is one the gate never passed, which is
what keeps versions minted before it existed unexecutable. See `PIPELINE_SPEC.md` D4 and D5.

## 6. Validation gate

| Layer | Checks | MVP behavior |
|---|---|---|
| **Deterministic** | Pydantic schema; `command` binary allowlist; `package` name rules; `bashlex` parse of compiled output; **`shellcheck`** clean (esp. `raw_shell`) | **BLOCKING** — failure prevents publish |
| **AI validator** | LLM judges intent: destructive ops, exfiltration, obfuscation; returns verdict + findings + score | **ADVISORY** — stored in `version_analyses`, shown to owner; **never blocks**; if provider down → `status = pending`, pull still works |

**Neither layer is built yet.** Phase 1 ships the schemas and the store; the gate is
Phase 2. Versions minted before it exists were never checked — harmless while nothing
compiles or serves them (§5.2), and the reason `/pull` may not ship first.

Rationale: a script that can't parse/compile is useless, so blocking on that
costs nothing. Intent-safety is genuinely hard and is positioned as a *feature*
plus a *user-accepted risk*, not a platform guarantee (see ToS in §7).

## 7. Security model

**Threat framing.** The product deliberately serves executable Bash meant for a
root shell. It follows the `curl … | bash` social contract: **users run scripts
at their own risk.** This is made coherent by:

- **ToS acceptance** + a visible **risk banner** on the pull page and inside the
  emitted script — hard MVP requirements.
- **Revocation** — every version has `revoked_at`; a leaked/abused public URL
  can be killed (returns `410 Gone`).
- **Secrets never on the platform** — placeholders only; real values resolved on
  the target at runtime. With a *public* pull URL, server-side secret injection
  is forbidden (anyone with the link would receive the secret).
- **Subshell isolation** prevents *state leakage* between steps (a `cd`/`export`
  in one step can't bleed into the next). Be honest in code and docs: this is
  **not** a security sandbox — it does not contain a malicious script. True
  sandboxing (strace, containment) is the **[post-MVP]** AI-antivirus. The
  concept doc also cited subshells for "obfuscation" — that goal is **dropped**;
  subshells provide isolation, not obfuscation, and we do not obfuscate emitted
  scripts (they must stay auditable).
- **Global-CAS probing oracle (known limitation).** Because `steps` are global
  and content-addressed, the *existence* of an exact payload is technically
  probeable by hash. The "no secrets in `payload`" rule (§4) removes the
  high-value case; residual metadata leakage is accepted for MVP and revisited
  with per-tenant partitioning **[post-MVP]**.
- **Transport** — Traefik terminates TLS; pull is HTTPS-only.
- **Cost/abuse** — per-user **rate limit / daily quota** on AI generation
  (OpenAI calls cost money; an open generate endpoint is a cost-DoS). Tracked in
  Redis for MVP.

### Authentication & authorization

**Session model (unchanged across all methods).** Every auth method ends the
same way: verify the user, then **mint our own JWT** — short-lived **access** +
longer-lived **refresh**, with rotation and server-side revocation via the
`refresh_tokens` (`jti`) store. OAuth and OTP are just *additional front doors*
to that same session issuance — they add adapters behind an auth port, not a new
session system.

**Session mechanics (settled with the password baseline; all methods inherit them).**

- **Transport.** The **access** token is returned in the JSON response body and
  sent back as `Authorization: Bearer`. The **refresh** token is set as an
  `HttpOnly; Secure; SameSite=Strict; Path=/api/v1/auth` cookie, so it is
  unreachable from JavaScript and `SameSite=Strict` alone defeats CSRF on
  `/auth/refresh` — no CSRF token needed. Cookie attributes are settings-driven,
  so serving a *cross-site* frontend later is a config change plus a
  double-submit-token commit. `/auth/refresh` and `/auth/logout` read the cookie
  first and **fall back to the request body**, so `curl` and the future CLI can
  maintain a session; this concedes nothing, because an XSS attacker can already
  *use* an `HttpOnly` cookie via `credentials: include` — they merely cannot read
  it.
- **Deployment constraint the cookie imposes.** `SameSite=Strict` means the frontend
  and the API must sit on the **same registrable domain**. This is a deploy-time
  decision, not a code one, and it fails silently — the browser simply omits the
  cookie and refresh answers 401.

  | Frontend | API | Refresh works? |
  |---|---|---|
  | `localhost:3000` | `localhost:8000` | yes — same registrable domain |
  | `app.script.sh` | `api.script.sh` | yes — same registrable domain |
  | `script-sh.vercel.app` | `api.script.sh` | **no** — cross-site, cookie never sent |

  A preview deployment on a third-party domain therefore cannot hold a session. If
  that has to work, `REFRESH_COOKIE_SAMESITE=none` is the switch, and it *requires*
  the double-submit CSRF token this section defers, because `SameSite` is the only
  thing currently defending `/auth/refresh`.
- **Claims.** HS256 over `sub`, `jti`, `iat`, `exp`, `token_type`
  (`access | refresh`); access TTL 15 min, refresh TTL 30 days. `token_type` is
  **enforced on decode**, so an access token can never be presented as a refresh
  token or vice versa. It is named `token_type` rather than `typ` to avoid
  colliding with the registered JOSE header parameter.
- **Rotation & replay.** Every refresh rotates. Revocation is a *conditional*
  update — `UPDATE refresh_tokens SET revoked_at = now() WHERE jti = :jti AND
  revoked_at IS NULL RETURNING jti` — never a read-then-write, so two concurrent
  refreshes through the same token cannot both succeed. A token that fails to
  revoke **while its row still exists** is therefore a **replay**: revoke *every*
  refresh token for that user, log a security warning, return 401. Worst case a
  legitimate user re-authenticates; the alternative leaves a thief's rotated
  chain alive indefinitely.
- **No enumeration on login.** Unknown email, wrong password, an account with no
  `password_hash`, and a deactivated user all return an **identical** 401 — and
  the unknown-email path runs a dummy hash verification so response *timing* does
  not distinguish them either.
- **Registration returns 409 on a duplicate email, permanently.** This is now a
  settled trade rather than a deferral: because `/register` issues a session
  immediately, blindness is impossible — on a duplicate address there is no user to
  issue a session *for*, so a blind response would have to fabricate one. GitHub and
  Google make the same call. The oracle is mitigated by hard per-IP throttling on
  `/register` (which also closes the bcrypt CPU-exhaustion vector on that
  endpoint), and it reveals only that an address is registered, never that it is
  crackable — `/login` stays blind.
- **`JWT_SECRET_KEY` has no default — a missing secret is a startup crash, not a
  fallback.** A default signing key committed to the source is not a secret: in
  any environment that failed to inject the real key (compose not passing it
  through, a typo'd var name, a fresh host) the app would boot happily, log
  nothing unusual, and sign every token with a value anyone reading the repo
  knows — letting them forge a valid token for any `user_id`. Both the
  misconfiguration *and* the resulting requests are indistinguishable from
  correct ones, so there is nothing to detect. A required field turns that silent
  compromise into a crash-looping container.
- **Throttling** (see `AUTH_HARDENING.md` D4/D5). `/login` is limited **per-IP and
  per-account** with progressive backoff; `/register` and `/refresh` per-IP. Trips
  return 429 + `Retry-After`. Per-IP alone is defeated by a distributed botnet;
  per-account alone lets one host walk thousands of accounts; and *hard lockout* is
  rejected outright because it is a DoS primitive — anyone knowing your address
  could lock you out on demand. When Redis is unreachable, `/login` and `/register`
  **fail closed** (503): otherwise knocking Redis over *is* the brute-force
  exploit. `/refresh` fails **open**, because possession of a valid rotating token
  with replay detection already guards it, and failing closed there would turn a
  cache blip into a platform-wide logout once the access TTL lapsed.
- **Access-token revocation before `exp`** — a Redis denylist keyed on `jti`, TTL =
  the token's remaining life, populated on logout, logout-all and password-change.
  Nearly free, since the auth dependency already makes a DB round-trip per request.
  Note that *deactivation* was already instant: the dependency re-reads the user
  and filters `deleted_at`, so the residual window only ever affected logout and
  password-change.
- **Signing-key rotation** — the JWT header carries `kid` and config holds a small
  keyring: sign with the primary, accept any key in the ring during rollover. Without
  this, an emergency rotation *is* a platform-wide logout, and that cost is exactly
  why teams quietly never rotate. `JWT_SECRET_KEY` alone still works, as a
  single-key ring.

**Methods.**
- **Email + password** (bcrypt) — the confirmed MVP baseline.
- **Email OTP (passwordless)** — user enters a one-time code emailed to them
  instead of a password. Codes live in **Redis** (store a *keyed hash* — an HMAC, because
  a plain hash of a six-digit number is reversed in milliseconds — with a short TTL of
  ~5–10 min, single-use, **and destroyed after a handful of wrong guesses**, which is what
  actually bounds guessing; see `OTP_SPEC.md`). **Rate-limit both send and verify**, throttle sends to
  prevent email-bombing / SMTP-cost abuse, and return identical responses
  whether or not the account exists (no enumeration). No new table needed.
- **OAuth — GitHub then Google** — built, `OAUTH_SPEC.md`. Use a library
  (`authlib` / `httpx-oauth`), never hand-roll: enforce the `state` param (CSRF)
  and **PKCE**, an exact redirect-URI allowlist, and **discard the provider's
  tokens** after fetching the profile (we don't call their APIs). Identities are
  keyed on the provider's **stable subject id** in `user_identities`, never on
  email.

**Account-linking policy.** Auto-link an OAuth identity to an existing account
**only when the provider asserts `email_verified: true`** (for GitHub, fetch a
**verified, primary** email via `/user/emails`); otherwise require explicit
linking while logged in. Linking on an *unverified* email is an account-takeover
vector. Email-OTP inherently verifies the address (entering the code proves
ownership), which also satisfies the verified-email requirement above.

Concretely, that decision reads `users.email_verified_at`: auto-link only when it
is non-NULL (or when the provider itself asserts a verified address for a *new*
account). **Password registration leaves it NULL** — nothing in the password flow
proves the registrant owns the mailbox — so a password-created account must never
be auto-linked on email alone.

**Email delivery.** OTP/verification mail goes through the existing `EmailSender`
port (`infrastructure/email/`). **MVP stopgap: Gmail SMTP** via a dedicated
account with 2FA + App Password — free and fine for demo/low volume, but capped
(~500/day) and not a production strategy. **Before real users**, switch the
adapter (config-only change, thanks to the port) to a transactional provider
(**Amazon SES** / **Resend** / **Postmark**) on our own domain with
**SPF/DKIM/DMARC**. Because OTP puts email on the login critical path,
deliverability is a hard requirement, not a nicety.

### Implemented endpoints (identity)

`/auth/register`, `/auth/login`, `/auth/refresh`, `/auth/logout`, `/auth/logout-all`,
`/auth/verify-email/request`, `/auth/verify-email/confirm`, `/auth/password/forgot`,
`/auth/password/reset`, `/auth/password/change`, `/auth/otp/request`, `/auth/otp/verify`,
`/users/me`. The frontend-facing contract
for these is [`FRONTEND_INTEGRATION.md`](./FRONTEND_INTEGRATION.md).

One-time links (verification, reset) live in Redis as a **sha256 of the token** and are
consumed with `GETDEL`, so a link cannot be redeemed twice and a dump of the store yields
nothing usable. Purposes are namespaced: a verification link cannot set a password.

**Access-token revocation has two granularities.** Logout denylists the presented token by
`jti`. A password reset or change cannot — a reset arrives unauthenticated, so there is no
`jti` in hand — and instead records a **per-user cutoff**: every access token issued before
that moment is refused for one access lifetime. Without it a reset would leave alive the
very session it was meant to lock out.

### Account lifecycle — deactivate, then purge

**Deleting an account is a deactivation followed by a scheduled hard delete.**
`deleted_at` is the deactivation stamp; a job hard-`DELETE`s the row after a
**30-day grace period**. Deactivation revokes every refresh token immediately, and
access is cut off on the next request because the auth dependency re-reads the
user.

**Reactivation is triggered by a login attempt and delivered by email.** Submitting
a deactivated address to `/login` returns the **identical blind 401**, and as a
side effect mails a restore link to the real mailbox owner. Nothing leaks: the
response is byte-identical, and the mail reaches only whoever controls the
mailbox — which is a *stronger* proof of ownership than the password would be. It
also works for a user who has forgotten the password. This flow requires a hard
**per-address send cooldown**; without one, any stranger who knows a deactivated
address holds an email-bombing primitive aimed at that mailbox.

**What the purge does with authored content.** Private playbooks cascade away with the
row — their `title` and `context` are free text the departing user authored, and no third
party pulls a private link, so there is nothing to preserve and something to erase.
Everything else is **reassigned to a ghost account**, so a stranger's `curl … | bash` in
CI does not break because an author left. This still satisfies erasure: the obligation
covers *personal data*, and a compiled Bash playbook is not personal data. CAS `steps`
are untouched — they are global, shared, and hold no personal data by construction (§11).

**The ghost account**, modelled on the one GitHub uses for a departed user's content: a
real `users` row seeded by the migration, handle `ghost`, a `.invalid` address that can
receive no mail, `password_hash NULL`, and `deleted_at` permanently `NULL` so the purge
job can never eat its own detach target. It is unreachable through every credential path
without a single special case — login needs a password it does not have, password reset
short-circuits on an account with no password, and the handle is reserved so nobody can
register it. That is also why it needs no `is_system` column: there is no code path where
"is this the system user?" is the question being asked. It is looked up **by username**,
never by a hardcoded id, because three test fixtures truncate `users` with
`RESTART IDENTITY` and its `bigserial` id is not stable across environments.

**The reassignment predicate is the complement of private, not an equality on public.**
The purge moves every playbook that is *not* `private` to the ghost, then deletes exactly
the `private` ones. Stated that way the two branches are a total partition of the user's
rows for any value the column can hold, without depending on the `CHECK` — and if the
`CHECK` were ever dropped, an unrecognised value would be *preserved on the ghost* rather
than destroyed. An unknown value is not evidence that a row is private, and destruction is
the branch that must require a positive determination.

**Deleting a playbook revokes every one of its versions.** Soft-deleting stamps
`revoked_at` on all of them, so `/pull` answers `410 Gone` rather than continuing to serve
a script the owner believes they removed. This is the deliberate contrast with the ghost
rule above: there the account vanishes at the end of a grace period without the owner ever
deciding anything about their links, so public content is preserved; here the owner acts
explicitly on their own playbook, and the expectation to honour is theirs.

**The purge is a job, not a timer.** `python -m src.app.jobs purge-accounts` and
`prune-tokens`, invoked externally (a systemd timer, a compose profile, a CronJob). An
in-process scheduler would run in every API replica and duplicate the work. Both take a
Postgres **advisory lock** and exit without acting if another run holds it, commit per
batch so an interrupted sweep keeps its progress, and are idempotent. Token pruning keeps a
**seven-day tail** past expiry: pruning to the exact moment would make a replayed expired
token indistinguishable from an unknown one.

**Retired handles are never reused.** Usernames cannot be renamed once claimed, and
a purged handle moves to `retired_usernames` permanently — because the row that
would otherwise hold the reservation is gone. Reuse would let someone inherit a
departed user's identity along with every link that pointed at it. One exception,
deliberately narrow: a **system-generated** handle (OAuth/OTP accounts) may be
claimed **once**, since a generated handle was never a public identity anyone
linked to.

### Public identity — `/u/<username>`

The shareable profile URI is **`/u/<username>`**, not a bare root handle. `/pull/…`
already occupies root, and a root handle would mortgage that namespace forever:
every future top-level route would need a permanently-maintained blocklist entry,
and shipping one could break a live user's profile link. The API surface is
`GET /api/v1/users/{username}` either way.

Handle rules: 3–50 chars, lowercase ASCII, must start and end alphanumeric, no
doubled separators, no all-digit handles, not in the reserved-route list, and no
confusable-skeleton collision with an existing handle. The public projection
exposes **username and join date only** — never the email or its verification
state.

### Platform & infrastructure posture

- **Secrets reach the process as files** (`secrets_dir` / compose `secrets:`), not
  environment variables, which are readable via `docker inspect`, `/proc/1/environ`,
  crash dumps and every child process.
- **Least-privilege database roles.** `monolith_owner` (a plain role; the bootstrap superuser is known to `db` only) owns the schema and runs
  Alembic; `monolith_app` holds only DML. This matters because the official
  `postgres` image creates `POSTGRES_USER` as a **superuser** — left alone, the API
  holds full cluster authority and every other control has one bypass behind it.
- **Containers run non-root**, from a genuine multi-stage build, with digest-pinned
  bases, `cap_drop: [ALL]`, `no-new-privileges`, a read-only rootfs and resource
  limits. Postgres and Redis are not published to the host.
- **HTTP hardening:** security headers, `TrustedHost`, a request-size cap, a
  request-id bound to the log context, and API docs disabled unless explicitly
  enabled.
- **Client IP resolution is one shared function** driven by an explicit trusted-hop
  count. Throttling needs it now and `assert_can_pull` needs the identical function
  later — misconfiguring it silently allows everyone, so there must be exactly one
  implementation.
- **Auth events are logged** (login success/failure, throttle, replay, password change)
  and every line carries the request id. Never log passwords, raw tokens, or token hashes.
  Emitting them as **structured JSON** is specified but **not yet built** — see
  `AUTH_HARDENING.md` D19a and its slice 9.

**Authorization — one policy, from day one.** Route **every** access decision
through a single policy function (e.g. `assert_can_access_playbook(actor, pb)`)
in the application/domain layer — never inline `pb.user_id == current_user.id`
checks in handlers. Today it only checks ownership; when **multi-tenancy** lands
(§11) it becomes the *one* place that changes. This is the cheap hedge that
keeps tenancy a later, localized change instead of a codebase-wide hunt for leaks.

**Pull endpoint.** Public (unauthenticated capability URL) for MVP; the
**[post-MVP]** CLI client makes endpoints private.

### Access control — visibility + IP policy

Two **orthogonal** axes; do not conflate them:
- **Visibility** (`playbooks.visibility` = `public | private`) — the primary switch.
  The **column exists** from Phase 1; its API surface, the transition that can set it to
  `private`, and every read of it outside the purge job are **Phase 3**. **A new playbook
  is created private** (`Playbook.create`) — a plain create, a fork and an approved create
  request alike — and is made public only by an explicit `PATCH /playbooks/{id}/access`.
  The column's `DEFAULT 'public'` is the historical DDL; the application always writes the
  value and never relies on it.
- **IP policy** (`playbook_ip_rules`, allow/deny CIDRs) — a network-layer refinement.
  **Built** — `IP_RULES_SPEC.md` settles what this section leaves open: deny applies in both
  visibilities and wins, allow only opens a private playbook, an unresolved address serves
  public and refuses private, and a CIDR with host bits set is refused rather than widened.

**403 on the owner API, 404 on `/pull` — the split is deliberate.** An authenticated
owner-facing request for someone else's playbook answers `403` via `assert_can_access`:
the caller is a known actor and hiding existence from them buys nothing, while a `404`
would make "deleted" and "not yours" indistinguishable in a UI that must tell them apart.
An anonymous `/pull` of a private playbook answers `404` via `assert_can_pull`, because
there a `403` would confirm the URL names something real. Same policy seam, two answers,
chosen by who is asking.

**IP is not identity.** An allowlist controls *which network* a pull comes from,
not *who* is pulling — anyone behind an allowlisted egress (office NAT, VPN) can
pull. So IP policy **refines** visibility; it does not replace identity. It is
the best access control we can enforce **before PAT/CLI exist**, and the interim
enforcement for private playbooks. When PAT lands it composes with **AND**
(authorized actor **and** allowed network), like GitHub org IP allowlists.

**Evaluation** — single policy fn `assert_can_pull(request_ctx, playbook)`:
- `public`  → allow, unless `client_ip` matches a **deny** rule (abuse-blocking).
  Allow rules on a public playbook are stored and inert.
- `private` → **default-deny**; allow if `client_ip` ∈ **allow** rules and ∉ any deny rule
  (LATER: or an authenticated, authorized actor). Denied private pulls return
  **404, not 403** — don't reveal that a private playbook exists.

**Rules of thumb:** allowlist (default-deny) for private; denylist only for
abuse-blocking on public. Support **CIDR ranges** (and IPv6 prefixes), not single
IPs — individuals have dynamic IPs, so this is realistically a *company* feature
(static egress), not a private-script mechanism for solo devs.

**Access policy is LIVE, not frozen.** Unlike script *content* (immutable per
version), visibility and IP rules live on the **playbook** and are **mutable** —
revoking an IP or flipping to private takes effect **immediately on every
existing pull URL**. That is the desired behavior for access control (the
opposite of content reproducibility). Per-version visibility is a possible later
refinement.

**Real client IP is a footgun.** Read it from Traefik's **trusted**
`X-Forwarded-For`, never the socket peer (that's the proxy) and never a
client-supplied `XFF` header (spoofable). Misconfiguring this silently allows
everyone — configure the trusted-proxy hop count explicitly.

## 8. Compilation backends

`os_target` selects a backend; MVP ships two:

| Module | Ubuntu/Debian (apt) | Alpine (apk) |
|---|---|---|
| `package` present | `if ! dpkg-query -W -f='${db:Status-Status}' -- <p> 2>/dev/null \| grep -qx installed; then apt-get install -y -- <p>; fi` | `if ! apk info -e -- <p> \| grep -q .; then apk add -- <p>; fi` |
| `package` absent | the same guard, inverted, around `apt-get remove -y` | the same, around `apk del` |

> **Not `dpkg -s`, and not `||`.** `dpkg -s` exits 0 for a package removed but not purged, so a
> guard built on it skips the install for a package that is not installed and the step reports
> success having changed nothing. And `guard || action` returns non-zero whenever the guard is
> true, which under `set -e` aborts the run on the happy path — so every form is an `if`.
| `directory` | `install -d -m <mode> -o <owner> <path>` (idempotent) | same |
| `command` | exec allowlisted `argv` (no shell interpolation) | same |
| `raw_shell` | embed shellcheck-passed script verbatim in subshell | same |

**Idempotency is guard-before-act** in every backend (check state, then change).
`raw_shell` idempotency is the *user's* responsibility — and the risk banner
says so. Unsupported `os_target` → reject at publish time.

> **Forward-looking [post-MVP].** The *module* set
> (`package`/`directory`/`command`/`raw_shell`) grows as a **module library**
> (`service`, `file`/`template`, `user`, `cron`, `download`, `ufw`, `sysctl`) —
> each adds schema + backend cases + BATS. And because every backend consumes the
> same IR, additional **output targets** (Dockerfile, cloud-init, Ansible) are
> the identical pattern applied to new targets, not a rewrite. Runtime OS
> auto-detection (emit an apt/apk dispatcher) is a compiler mode over the two
> existing backends. See `FEATURES.md` for sequencing.

## 9. Testing strategy

- **Unit** — the JSON normalizer/hasher (canonicality is critical), each compiler
  backend (golden-output tests), validators.
- **Integration** — repositories against real Postgres via **testcontainers**;
  OpenAI mocked with **respx**.
- **Shell** — compiled output **executed on real Ubuntu, Debian and Alpine images**
  (idempotency: running twice = same end state, no errors). Built as pytest driving
  `docker exec` rather than BATS — one runner, one CI invocation, and the script under
  test has to come from Python anyway; `PIPELINE_SPEC.md` §9 records the reasoning.
  Runs as its own job: `make test-shell`.
- **Gates** — `make check` = ruff + mypy(strict) + pytest, run before every push; CI runs the static checks on PRs, and the compiled-script layer (`shell.yml`) on a change to the compiler, steps, signing or gate and on every push to main.

## 10. MVP vs post-MVP

**In MVP:** auth (JWT access+refresh, bcrypt password **+ email OTP**), playbook
CRUD + immutable versioning, public revocable pull, AI generation, CAS dedup,
all four step modules + context, deterministic blocking validation + advisory AI
analysis, apt+apk compilers, ToS/risk banner, generation quota, **public/private
playbook visibility + IP allow/deny policy**. Email via the Gmail SMTP stopgap.

**Post-MVP:** OAuth login (GitHub → Google); personal access tokens (PAT) for
identity-based private pulls; multi-tenancy (orgs/teams); CLI client + private
endpoints; transactional email provider (SES/Resend/Postmark);
Kafka+ClickHouse telemetry; Airflow/Dagster ETL + local-LLM fine-tuning; pgvector
RAG; LangGraph AI-antivirus + sandbox; self-healing agents; marketplace;
authenticated secret delivery; **multi-target
compilation (steps as IR → Dockerfile / cloud-init / Ansible / systemd)**;
SBOM/CVE scanning; runtime OS auto-detection. See `FEATURES.md` for the full,
dependency-ordered sequence.

## 11. Open items to revisit

- Secret delivery once pull becomes authenticated (server-side injection becomes
  viable then).
- Orphan-step GC over shared immutable CAS rows. **This now has a live producer:** the
  purge job hard-deletes a departing user's private playbooks, cascading to their versions
  and assembly rows and leaving those steps referenced by nothing. (The *GDPR erasure* half of this
  is now settled — see the account-lifecycle section in §7: personal data is
  hard-deleted after the grace period, public published versions are reassigned to
  a system owner, and CAS `steps` stay global because they hold no personal data.
  What remains open is purely the garbage-collection question: nothing reclaims
  steps that no surviving version references.)
- ~~Draft vs published lifecycle~~ — **settled: there are no drafts.** Every save mints
  an immutable version and unsaved editor state lives in the client. A mutable draft copy
  of the steps beside the immutable ones would be two storage formats for one thing. If
  throwaway versions ever pile up, the answer is deleting unreferenced ones, not a second
  store.
- **Multi-tenancy (orgs/teams)** **[post-MVP, far out — not built now]**.
  Committed strategy when it lands: **shared schema + `tenant_id` discriminator**
  (later hardened with Postgres row-level security). Migration path: add a
  `tenants` table, add nullable `tenant_id` to *owned* tables (`playbooks`,
  `playbook_versions`, `refresh_tokens`), **backfill one personal tenant per
  existing user**, then flip to `NOT NULL`. CAS `steps` stay **global** (shared
  substrate; ownership lives on the assembly layer). The only thing required
  *today* is the single-authorization-policy convention (§7) so this stays a
  localized change, not a codebase-wide rewrite.
- Fully-passwordless consolidation (drop `password_hash`, keep only OAuth +
  email OTP) once email deliverability is proven.
- Migrate email off the Gmail SMTP stopgap to a transactional provider
  (SES/Resend/Postmark) with SPF/DKIM/DMARC before real usage.
