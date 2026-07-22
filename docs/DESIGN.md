# script.sh — Design Document

The **how**. Audience: current and future contributors. For the **what/why**,
see [`PROJECT_DESCRIPTION.md`](./PROJECT_DESCRIPTION.md).

Status: MVP design. Decisions here were made explicitly; where a decision was
deferred it is marked **[post-MVP]**.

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
| Auth | PyJWT (access + refresh), passlib[bcrypt] |
| AI | OpenAI SDK (`gpt-4o-mini`, Structured Outputs) |
| Shell tooling | `bashlex` (parse), `shellcheck` (lint, system binary), BATS **[test]** |
| Cache / quota | Redis (infra port present) |
| QA | pytest, pytest-asyncio, testcontainers, respx, mypy (strict), ruff |
| DevOps | Docker + Compose, Traefik (SSL/reverse proxy), GitHub Actions |

> Note: the concept doc says Python 3.11+/PG16+; the repo pins 3.14/PG17 — the
> repo wins.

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
    username      varchar(50)  NOT NULL UNIQUE,
    password_hash text         NOT NULL,
    created_at    timestamptz  NOT NULL DEFAULT now(),
    updated_at    timestamptz  NOT NULL DEFAULT now(),
    deleted_at    timestamptz
);

CREATE TABLE refresh_tokens (            -- server-side revocation for refresh
    jti        uuid PRIMARY KEY,
    user_id    bigint NOT NULL REFERENCES users(id),
    issued_at  timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz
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
CREATE TABLE playbooks (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id            bigint NOT NULL REFERENCES users(id),
    title              text   NOT NULL,
    os_target          varchar(30) NOT NULL,       -- ubuntu | debian | alpine
    context            jsonb  NOT NULL DEFAULT '{}',-- playbook-level default context
    current_version_id uuid,                        -- FK added after versions table
    created_at         timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now(),
    deleted_at         timestamptz
);

-- Immutable snapshot; THIS id is the pull target ----------------------------
CREATE TABLE playbook_versions (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    playbook_id    uuid NOT NULL REFERENCES playbooks(id),
    version_number int  NOT NULL,
    os_target      varchar(30) NOT NULL,            -- frozen at mint time
    context        jsonb NOT NULL DEFAULT '{}',     -- frozen playbook-level context
    revoked_at     timestamptz,                     -- kill switch for a leaked link
    created_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (playbook_id, version_number)
);

ALTER TABLE playbooks
    ADD CONSTRAINT fk_current_version
    FOREIGN KEY (current_version_id) REFERENCES playbook_versions(id);

-- Ordered assembly, per version --------------------------------------------
CREATE TABLE playbook_version_steps (
    version_id uuid        NOT NULL REFERENCES playbook_versions(id),
    step_id    varchar(64) NOT NULL REFERENCES steps(hash_id),
    step_index int         NOT NULL,
    context    jsonb       NOT NULL DEFAULT '{}',   -- per-step context override
    PRIMARY KEY (version_id, step_index)            -- NOT (version_id, step_id)!
);

-- Advisory AI analysis (first-class feature, non-blocking) ------------------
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

CREATE INDEX ix_playbooks_user        ON playbooks(user_id) WHERE deleted_at IS NULL;
CREATE INDEX ix_versions_playbook     ON playbook_versions(playbook_id);
CREATE INDEX ix_version_steps_version ON playbook_version_steps(version_id);
CREATE INDEX ix_steps_module          ON steps(module_id);
```

### Why these shapes (decisions, not defaults)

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
- **`revoked_at`** on the version is the abuse kill switch.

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
```

**`context`** (playbook-level and/or per-step) — the replacement for the `cd` /
`export` builtins, which cannot persist across isolated subshells:

```jsonc
{ "cwd": "/opt/app",
  "env": { "NODE_ENV": "production", "API_BASE": "${API_BASE}" },  // ${...} = target-resolved
  "run_as": "deploy",
  "umask": "022" }
```

**Secrets** appear only as `${NAME}` placeholders. They are emitted *literally*
into the script and resolved **on the target at runtime** (from the target's env
or a secrets file) — the platform never substitutes real values (§7).

## 5. The pipeline

### 5.1 Generate → publish (write path)

```
prompt + os_target
  │  Generation: OpenAI Structured Outputs → array of typed steps
  ▼
for each step:
  normalize payload (recursively sort keys, canonical JSON)
  hash_id = sha256(canonical)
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

### 5.2 Pull (read path) — `GET /pull/{version_id}`

```
load version; 404 if missing; 410 if revoked_at IS NOT NULL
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

**Two URL forms.** `/pull/<version_id>` is the canonical, **pinned, immutable**
link — this is what the default share button hands out, and what a CI job should
reference. `/pull/<playbook_id>` is an **explicit opt-in "latest" link** that
resolves `playbooks.current_version_id` and serves whatever the current version
is (a deliberately moving target). Never make the moving link the default — the
pinned one is the reproducibility guarantee.

Compilation is deterministic given `(version, os_target, compiler_version)`, so
it is safe to cache the output later **[post-MVP: `compiled_scripts` audit
table]**. For MVP, compile on the fly.

## 6. Validation gate

| Layer | Checks | MVP behavior |
|---|---|---|
| **Deterministic** | Pydantic schema; `command` binary allowlist; `package` name rules; `bashlex` parse of compiled output; **`shellcheck`** clean (esp. `raw_shell`) | **BLOCKING** — failure prevents publish |
| **AI validator** | LLM judges intent: destructive ops, exfiltration, obfuscation; returns verdict + findings + score | **ADVISORY** — stored in `version_analyses`, shown to owner; **never blocks**; if provider down → `status = pending`, pull still works |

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

**Auth.** JWT access + refresh; bcrypt hashing; refresh-token **rotation** with
server-side revocation via the `refresh_tokens` (`jti`) store. Pull is
**public** for MVP (unauthenticated capability URL); the **[post-MVP]** CLI
client makes endpoints private.

## 8. Compilation backends

`os_target` selects a backend; MVP ships two:

| Module | Ubuntu/Debian (apt) | Alpine (apk) |
|---|---|---|
| `package` present | `dpkg -s <p> >/dev/null 2>&1 \|\| apt-get install -y <p>` | `apk info -e <p> >/dev/null \|\| apk add <p>` |
| `package` absent | guarded `apt-get remove -y` | guarded `apk del` |
| `directory` | `install -d -m <mode> -o <owner> <path>` (idempotent) | same |
| `command` | exec allowlisted `argv` (no shell interpolation) | same |
| `raw_shell` | embed shellcheck-passed script verbatim in subshell | same |

**Idempotency is guard-before-act** in every backend (check state, then change).
`raw_shell` idempotency is the *user's* responsibility — and the risk banner
says so. Unsupported `os_target` → reject at publish time.

## 9. Testing strategy

- **Unit** — the JSON normalizer/hasher (canonicality is critical), each compiler
  backend (golden-output tests), validators.
- **Integration** — repositories against real Postgres via **testcontainers**;
  OpenAI mocked with **respx**.
- **Shell** — **BATS** over compiled output on real Ubuntu/Alpine images
  (idempotency: running twice = same end state, no errors).
- **Gates** — `make check` = ruff + mypy(strict) + pytest; CI runs on PRs.

## 10. MVP vs post-MVP

**In MVP:** auth (JWT+bcrypt), playbook CRUD + immutable versioning, public
revocable pull, AI generation, CAS dedup, all four step modules + context,
deterministic blocking validation + advisory AI analysis, apt+apk compilers,
ToS/risk banner, generation quota.

**Post-MVP:** CLI client + private endpoints; Kafka+ClickHouse telemetry;
Airflow/Dagster ETL + local-LLM fine-tuning; pgvector RAG; LangGraph
AI-antivirus + sandbox; self-healing agents; marketplace; `compiled_scripts`
audit cache; authenticated secret delivery.

## 11. Open items to revisit

- Secret delivery once pull becomes authenticated (server-side injection becomes
  viable then).
- Orphan-step GC / GDPR erasure over shared immutable CAS rows.
- Draft vs published lifecycle if per-keystroke autosave is ever introduced
  (would otherwise pile up throwaway versions).
