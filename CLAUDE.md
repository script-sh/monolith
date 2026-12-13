# CLAUDE.md

Guidance for AI agents working in this repository.

## What this project is

**script.sh** — an AI-driven infrastructure-automation platform. Users describe
a desired server state in natural language; an LLM turns it into strictly-typed
JSON steps; the backend stores them in a **Content-Addressable Store** (SHA-256,
deduplicated, immutable) and **compiles** them into safe, idempotent, isolated
Bash for a target OS, served over an immutable, revocable URL run as
`curl https://platform/pull/<version_id> | bash`.

- **Full "what/why":** [`docs/PROJECT_DESCRIPTION.md`](docs/PROJECT_DESCRIPTION.md)
- **Full "how" (schema, pipeline, decisions):** [`docs/DESIGN.md`](docs/DESIGN.md)
- **Feature roadmap & build sequence:** [`docs/FEATURES.md`](docs/FEATURES.md)
- **Product direction (translator between people and their infrastructure):** [`docs/PRODUCT_ROADMAP.md`](docs/PRODUCT_ROADMAP.md)
- **Auth/security hardening contract:** [`docs/AUTH_HARDENING.md`](docs/AUTH_HARDENING.md)
  (decision register D1–D21, schema deltas, endpoints, Redis keyspace, build order)
- **What the frontend can call today:** [`docs/FRONTEND_INTEGRATION.md`](docs/FRONTEND_INTEGRATION.md)
  (live endpoint contract, auth model, error shapes, and what is *not* built yet)
- **DB schema (source of truth):** `docs/DESIGN.md` §3 (ER diagram: `docs/script.sh.drawio`)

Read `DESIGN.md` before touching data models, the compiler, validation, or the
pull endpoint.

**Secrets and privileges** (`docs/DEPLOY_SPEC.md` P13-P16): a compose service mounts only the
secrets its process reads, so a settings class must not demand a secret only one service holds
(check it where the dependency is built, as the JWT key, SMTP password and OAuth apps are); the
runtime database role cannot `UPDATE`/`DELETE` the content store or the audit tables, so a new
retention or maintenance delete on them is a SECURITY DEFINER function listed in
`docker/postgres-init/app-grants.sql`; migrations run as a non-superuser owner; the application's
Redis user is `app`, with no admin or dangerous commands; `APP_ENV=production` refuses the
console mail backend.

## Stack

Python **3.14** · FastAPI · Pydantic v2 · SQLAlchemy 2.0 · Alembic · psycopg 3 ·
PostgreSQL **17** (`jsonb`) · uv · OpenAI (`gpt-4o-mini`, Structured Outputs) ·
PyJWT · bcrypt · dishka (DI) · bashlex + shellcheck · Redis · Docker/Compose ·
Traefik · GitHub Actions.

## Architecture — modular monolith, DDD / hexagonal

Layers under `src/app/`, dependencies point **inward**:

```
presentation → application → domain            (domain depends on nothing framework-specific)
infrastructure implements application "ports"  (wired via core/di)
core/ = config, di, errors, logging, types
```

- `domain/` — entities, value objects, aggregate roots, domain events, repo interfaces (`domain/shared/` has the base types).
- `application/` — use cases + `common/ports/` (interfaces the app needs).
- `infrastructure/` — adapters: `persistence/sqlalchemy` (models, mappers, repositories, unit_of_work), `security`, `cache`, `email`, `messaging`.
- `presentation/api/v1/` — routers, schemas, dependencies, error handlers.

**Identity**, **CAS/Steps**, **Playbooks**, the **compiler**, the **blocking gate**,
**`/pull`** and **AI generation** are built. Generation is one source of steps; the API has always
accepted hand-authored IR, and generated steps take exactly the same path.

**Keep the DDD ceremony proportional.** Playbooks/Steps have real invariants and
deserve it; don't gold-plate trivial CRUD. Domain events are optional for MVP —
add one only when a second context must react (candidate: `VersionPublished` →
AI analysis).

## Non-negotiable domain invariants

- **CAS purity:** `steps.payload` is the *pure action only* — never put cwd, env,
  or secrets in it. `hash_id = sha256(canonical(payload))`. **Context is never
  part of the hash.** Violating this fragments dedup.
- **Canonical normalization** (recursive key sort, fixed separators, UTF-8) is
  load-bearing — the hash is the identity. Change it only with great care and
  full tests.
- **Steps are the IR / center of gravity.** The typed, content-addressed steps
  are the source of truth; the AI is one way to author them and Bash is one
  compile target. Keep the compiler **deterministic** — future output targets
  (Dockerfile/cloud-init/Ansible) and the whole moat rely on same-IR →
  equivalent, pinnable output.
- **Immutable versions:** the pull URL is `playbook_versions.id`, frozen forever.
  Editing mints a *new* version; never mutate a published one. PK of
  `playbook_version_steps` is `(version_id, step_index)` — NOT `(version_id,
  step_id)`.
- **Context is layered:** `playbooks.context` (defaults) merged under
  `playbook_version_steps.context` (per-step override); emitted as a subshell
  prologue (replaces `cd`/`export`, which can't persist across subshells).
- **Secrets:** placeholders `${NAME}` only; resolved **on the target at
  runtime**. With a public pull URL, never inject real secret values
  server-side.
- **Validation:** deterministic checks (schema + allowlist + bashlex +
  shellcheck) are **blocking**; the AI validator is **advisory** (stored, shown,
  never blocks; provider-down → `pending`).
- **Isolation ≠ sandbox:** subshells prevent state *leakage*, not malicious
  behavior. Don't describe them as a security boundary.
- **One authorization policy:** route every access check through a single policy
  function (e.g. `assert_can_access_playbook`) in the app/domain layer — never
  inline `user_id == current_user.id` in handlers. Tenancy arrived as exactly that
  change: `assert_can(principal, workspace_id, Permission.X)` (`docs/WORKSPACES_SPEC.md`).
  A playbook belongs to a **workspace** (personal or organisation); `playbooks.user_id` is
  only its author. Roles are owner > admin > editor > viewer, read fresh per request into a
  `Principal`, never from a token.
- **Access control:** playbooks are `public | private` (`playbooks.visibility`)
  with an IP allow/deny policy (`playbook_ip_rules`, CIDR). Access policy is
  **live/mutable** (on the playbook), **not** frozen into versions — revoking
  access applies to every existing pull URL immediately. Evaluate via the same
  policy fn (`assert_can_pull(request_ctx, playbook)`). IP ≠ identity: allowlist
  for private, denylist only for public abuse. Resolve client IP from Traefik's
  **trusted** `X-Forwarded-For` only. Denied private pulls return **404**, not
  403 — but an authenticated owner API request for someone else's playbook
  returns **403** via `assert_can_access`, since hiding existence from a known
  actor buys nothing and would make "deleted" and "not yours" the same answer.
  **Status:** built. `assert_can_pull` is the single policy function `/pull` goes through;
  `visibility` and `latest_link_enabled` are set by `PATCH /playbooks/{id}/access`, and
  `playbook_ip_rules` by `/playbooks/{id}/ip-rules` (`docs/IP_RULES_SPEC.md`). **Deny
  applies in both visibilities and wins; allow only opens a private playbook.** Rules are
  read on every pull and evaluated before the ETag comparison. **Personal access tokens**
  (`docs/ACCESS_TOKENS_SPEC.md`): a token whose owner is a **member of the playbook's workspace**
  opens a private playbook on `/pull` without an allow rule; a deny rule still wins; any other
  token is ignored and the answer stays the plain 404.
- **Ghost account:** the purge moves the **non-private** playbooks of a departing user's
  personal workspace to the seeded `ghost` user's personal workspace so existing pull URLs
  survive, and hard-deletes the private ones; what they wrote in an organisation stays there
  with the ghost as author. The reassignment predicate is the **complement** of private, never
  an equality on public — that makes the two branches a total partition whatever
  the column holds, and makes an unrecognised value preserved rather than
  destroyed. Look the ghost up **by username**; its `bigserial` id is not stable
  across environments.
- **Deleting a playbook revokes every version** (`revoked_at`), so `/pull` will
  answer 410. Deliberate contrast with the ghost rule: there the owner decided
  nothing, here they acted explicitly on their own playbook.
- **Emailed codes are not links.** Six digits is ~20 bits, so a code's stored form is an
  **HMAC** (never `sha256` — reversed in milliseconds) and it **dies after N wrong guesses**,
  which is what bounds guessing; verification is one atomic Redis script. Never reuse
  `OneTimeTokens` for one. See `docs/OTP_SPEC.md`.
- **Auth:** every method (password/bcrypt, email OTP via Redis, OAuth
  GitHub/Google) ends by minting our own JWT access+refresh;
  `password_hash`/`username` are nullable for OAuth/OTP-only accounts. OTP codes
  are HMAC'd, attempt-limited and rate-limited in Redis; email goes through the `EmailSender` port
  (Gmail SMTP stopgap → transactional provider for production).
- **Session invariants** (see `DESIGN.md §7`): tokens carry a `token_type` claim
  that is **checked on decode** — an access token must never work as a refresh
  token. Refresh revocation is a *conditional* `UPDATE … WHERE jti = :jti AND
  revoked_at IS NULL RETURNING jti`, never read-then-write; a token that fails to
  revoke while its row exists is a **replay** → revoke every refresh token for
  that user. Login is enumeration-blind (identical 401 + dummy hash verify).
  `JWT_SECRET_KEY` has **no default** — a missing secret must crash startup, not
  fall back. bcrypt always runs in a worker thread.
- Every user read filters `deleted_at IS NULL`; a soft-deleted user must not be
  able to authenticate. `email_verified_at` is NULL for password signups and
  gates OAuth auto-linking.
- Timestamps are `timestamptz`; soft-delete via `deleted_at`.

## Commands (Makefile)

```
make install     # uv sync (deps incl. dev)
make run         # uvicorn with autoreload
make check       # lint + typecheck + test  ← run before considering work done
make test        # pytest, minus the shell layer
make test-shell  # compiled scripts executed on real Ubuntu/Debian/Alpine images
make lint        # ruff check
make format      # ruff format + --fix
make typecheck   # mypy (strict)
make revision m="msg"   # autogenerate Alembic migration
make migrate     # alembic upgrade head
make up / down   # docker compose stack
```

## Conventions

- **uv** for everything Python — never call `pip`. Prefix ad-hoc commands with
  `uv run`.
- **ruff** (line length 100) is formatter + linter; **mypy strict** must pass.
  Both gate CI (on PRs) and pre-commit.
- Settings come from `src/app/core/config/settings.py` (pydantic-settings, env
  vars / `.env`); the DB URL is built there and injected into Alembic `env.py`.
- Migrations live in `src/app/infrastructure/persistence/migrations/versions/`
  and are excluded from ruff/mypy.
- **Test file basenames must be unique across all of `tests/`.** The subdirectories have no
  `__init__.py`, so `tests/unit/domain/test_x.py` and `tests/e2e/test_x.py` import as the same
  module: each passes on its own and the full run fails at collection, which is what CI runs.
- Match the existing hexagonal layout: new external dependency → define a **port**
  in `application/common/ports/`, implement the **adapter** in `infrastructure/`,
  wire it in `core/di`.
- Don't add AI attribution trailers to commits. Branch before committing on
  `main`; commit/push only when asked.

## Current state

Identity is complete. The **CAS + playbook versioning spine** is built: typed step
payloads, the canonical normalizer/hasher, content-addressed `steps`, immutable
`playbook_versions`, and an owner-facing HTTP API over hand-authored IR.

The **compile → gate → pull** pipeline is built, specified by `docs/PIPELINE_SPEC.md`
(five adversarial review rounds). A publish compiles, checks and stores the script it will
serve; `GET /pull/{id}` reads those stored bytes. The ordering constraint that `/pull` may
not ship before the gate is now satisfied **by construction**: a version with no
`compiled_scripts` row has nothing to serve, so versions minted before the gate existed
stay unexecutable without a backfill.

`/pull` never answers JSON — its client pipes the body into a shell, so every error is
`#`-commented text and the router answers each status itself rather than letting an
exception reach the app-global handlers.

Fourteen step modules exist: the original four and the library in `docs/MODULES_SPEC.md`
(`file`, `line_in_file`, `service`, `user`, `download`, `sysctl`, `group`, `assert`, `cron`,
`template`). A new module also needs a `catalog.py` entry, a migration seeding `modules`, and a
place in `test_module_library_gate.py`. Author text in a compiled body goes
through `literal()` (double-quoted), never `shlex.quote`: shellcheck's SC2016 would refuse any
single-quoted `$X`. bashlex cannot parse a heredoc inside a subshell, so the gate parses
`bashlex_view(script)` - heredocs turned into `</dev/null`, quote-aware across lines - while
shellcheck sees the real text. Every compiled script reports progress on stderr
(`docs/RUN_REPORT_SPEC.md`); a change to emitted text bumps `COMPILER_VERSION`.

Generation groundwork (`docs/GROUNDWORK_SPEC.md`): `GET /modules` describes the vocabulary from
`domain/steps/catalog.py`, `POST /playbooks/validate` runs the gate and stores nothing, and every
version carries `required_variables`.

AI generation (`docs/GENERATION_SPEC.md`): `POST /playbooks/generate` returns a **draft**, never a
version - produce, check with the whole gate, repair, at most three attempts. The provider is the
`StepGenerator` port: `disabled` by default, `fake` (offline, deterministic) for local runs and
tests, `openai` for any OpenAI-compatible endpoint (OpenRouter included; the key is the secret file
`secrets/generation_api_key`, `docs/GENERATION_SETUP.md`). The daily quota **fails closed** - the only
throttle that does, because the endpoint costs money per call. A refining chat sends its earlier
turns as `history` (`docs/REFINE_CHAT_SPEC.md`); the client keeps the conversation, the server
stores nothing.

Run history (`docs/RUN_HISTORY_SPEC.md`): a v5+ script posts its outcome to `POST
/pull/{version_id}/runs` **only when run with `SCRIPTSH_REPORT=<api origin>`** - the reporting code is
compiled into every script and dormant without it, so the served bytes stay identical for every
caller. Reports go through `assert_can_pull`, are claims (30 per address per hour, 100 kept per
version) and are listed to the owner by `GET /playbooks/{id}/runs`.

Explaining a version (`docs/EXPLAIN_SPEC.md`): `POST /versions/{id}/explain`, owner-only and
advisory, through the `ScriptExplainer` port with the same three providers. Never stored in the
database; cached per version **and provider** for 30 days, so a repeat costs nothing and a new model
never serves the old one's text. It spends the generation allowance only on a cache miss.

Compile targets (`docs/COMPILE_TARGETS_SPEC.md`): `GET /versions/{id}/targets/{bash|dockerfile|cloud-init}`
derives the other targets on demand from the immutable version (`domain/compiler/targets.py`, pure).
The Dockerfile is one BuildKit-heredoc `RUN` per step from the **same** fragments, re-checked by the
whole gate; cloud-init embeds the **stored** script byte for byte. A step a target cannot express
refuses the whole target with per-step findings - never a partial document.

Version analysis (`docs/ANALYSIS_SPEC.md`): the advisory review of `DESIGN.md` §7. Create and mint
schedule it as a **background task after the response**; `python -m src.app.jobs analyze-pending`
sweeps what a restart dropped. One `version_analyses` row per version, claimed with `FOR UPDATE SKIP
LOCKED`; identical content (`content_key`) shares one judgement per analyzer; the verdict is never
below the worst finding; its own allowance (50/day) **fails closed** to `skipped`. Nothing in publish
reads it; `/pull` reads it only when a workspace turns on its analysis gate (`POLICIES_SPEC.md`).

Deploy (`docs/DEPLOY_SPEC.md`): `deploy/compose.prod.yml` overlays the base file with Traefik
(the only published ports, Let's Encrypt, `app.`/`api.` hosts); images come from the `Release`
workflow (GHCR, `sha-<7>` tags) and `deploy/deploy.sh` rolls one side at a time. Traefik must be
≥ 3.6 - 3.5 cannot talk to Docker Engine 29.

Workspaces (`docs/WORKSPACES_SPEC.md`, wave plan `docs/ORGS_WAVE.md`): every user has a personal
workspace, **teams** (`kind = 'team'`, once 'organization'; `docs/ORGANIZATIONS_SPEC` r5) are workspaces with owners, admins, editors and viewers, joined by
emailed invitation (7 days, verified matching address only; the inviter's own address must be verified too,
`403 email_unverified`). Listings, tags and the overview take
`?workspace=`; a deleted team answers 410 on every link and is purged after 30 days. A provider has a
**scope** (`ProviderScope`: a workspace's own, or from PR 2 an organisation's); every provider read and every
assignment or chat-model reference joins through the workspace's scope (`provider_scope.resolved_by`), so a
miss is never the platform. Provider tests and save probes take the **workspace row lock first** in their second
transaction, and `spend_test` is keyed by scope (`ai:test:{workspace}`, `ai:test:org:{id}`). A provider row is
locked or updated only after the workspace row on team paths and after the organisation row on organisation paths.

Organisations (`docs/ORGANIZATIONS_SPEC` r5, `docs/WORKSPACES_SPEC.md`): a team stands alone or belongs to an
organisation (`workspaces.organization_id`) with org roles `owner` > `admin` > `member`, members and
`organization_events` (a year, `prune_organization_events()` in `prune-activity`). **An org role grants nothing
inside a team**: `can()` reads team roles only, `Principal.organizations` feeds the sibling `OrgPermission` policy
(`can_in_organization`), and the five reads that bypass `Principal` (`pull_identity`, `assistant_sessions`,
`assistant_chats`, `approvers_in`, the notification email check) read `workspace_members`, so an org owner who has not
joined a team is a stranger there; entry is the explicit join `POST /organizations/{oid}/teams/{wid}/members`, capped
by `GRANT_CAP`. Team members of an organisation's team are organisation members (application-enforced; no email
invitations into such a team, `409 organization_managed`), and leaving or being removed from the organisation deletes
the person's membership in **every** team of it, archived ones included, so they cannot restore one. Deleting an
organisation soft-deletes it and its live teams with one timestamp; restore returns exactly those; the purge takes
teams first and an organisation only when no team row is left. K13 walks owned organisations, then standalone teams. One wallet (PR 4): an organisation's providers are written by its owner on `/organizations/{oid}/ai/providers`, a team inside it reads them and answers `409 organization_managed` to a provider write or test on its own path (the scope re-read under the workspace lock, `lock_standalone`); move-in re-homes the team's providers under the same ids (a clash becomes `name (8-char id)`), detach deletes the team's references to the organisation's providers and restores the platform chat default (inserting the row if missing) and refuses `409 team_without_owner`.

Machines (`docs/MACHINES_SPEC.md`): a workspace mints **machine tokens** (`ssmt_…`, admin+), all
playbooks or a chosen list, optional expiry; they open `/pull` and run reports only. Every counted
pull writes a `pull_events` row (90 days, `prune-pulls` job) keyed by the identity that granted it;
an anonymous pull or report of a **public** playbook stores only its /24 or /48.
`GET /playbooks/{id}/machines` groups pulls and reports per identity.

Policies (`docs/POLICIES_SPEC.md`): a workspace has **IP rules** evaluated with every playbook's
own (any deny wins), a **denylist** of modules, installed packages and `command` programs (refused at
publish and on a move with `422 policy_violation`, held at pull with `403`), and an **analysis gate**
that holds a version whose completed review is at or above `high`/`critical` until an admin releases
it. A version's link can **expire** or be **counted** (`max_pulls`, spent atomically, fails closed);
both only tighten and answer `410`. Every admin change lands in `workspace_events` in the same
transaction (a year, `prune-activity`).

Four-eyes (`docs/FOUR_EYES_SPEC.md`): a policy switch that needs two admins and keeps them. Every
version minted while it is on gets a `pending` row in `version_approvals`; another admin approves or
rejects it. `/pull` answers `404 # awaiting approval` while it waits and four-eyes is on, `410` once
rejected (always); the latest link stays on the newest servable version. Turning it off **approves** what
waits (signing v2); a move into a four-eyes workspace holds even an already-signed version, which its admins
may approve but not reject (F11, F12).

Notifications (`docs/NOTIFICATIONS_SPEC.md`): a workspace's **channels** are HMAC-signed webhooks
(`https://` only, public addresses only - checked at creation and again, with the resolved address
pinned, at delivery) or a member's email. Events go into an **outbox** in the transaction of the
change; `python -m src.app.jobs deliver-notifications` (every minute) sends them with `SKIP LOCKED`
claims and retries at 1 m, 5 m, 30 m, 2 h, 12 h. `WEBHOOK_ALLOW_PRIVATE` is for local development.

Signed scripts (`docs/SIGNED_SCRIPTS_SPEC.md`, wave plan `docs/TRUST_WAVE.md`, signing v2 S11-S16): a version is
**signed once, when it becomes servable, never on request** - a publish that opens no approval row, an approval,
turning four-eyes off or moving into a workspace without it (both approve the pending rows with one conditional
`UPDATE … RETURNING` and sign exactly those) - all through `VersionSigning`, into the insert-only
`version_signatures` (`ON CONFLICT DO NOTHING`). The trusted comment is `script.sh 2 playbook= version= number=
sha256= compiler= key=` (`domain/signing/comments.py`, byte-exact, the agent matches it), the hash computed from the
blob's bytes. `GET /pull/{id}/signature` keeps the checks of a `HEAD` and serves the stored row (`404 # not signed.`
without one); signing off (`SIGNING_KEY` unset) keeps `404 # this server does not sign scripts.`. **A signed version
cannot be rejected** (`409 version_signed`; `DecideApproval` locks the playbook, then checks), so a rejected version
never carries a signature. **Jobs are signed at dispatch** (`job_signature` in the claim, over `script.sh-job 1 job=
machine= kind= version= not_after= key=`); the claim never hands out an unsigned row, and an operator's drift check is
inserted unsigned by `mcp` and signed - after `DriftChecks.authorize` runs again - or cancelled by the worker task
`machine_jobs.sign_checks`. The key is mounted in `api` and `worker` only; `sign-existing` (run in the worker,
`DEPLOY_SPEC.md`) backfills servable versions - first approving (reason four-eyes off, decided by nobody) and
signing the pending rows of workspaces whose four-eyes is already off. With signing off every dispatch refuses up
front: a person's is `503 signing_off`, a rollout is cancelled `signing off`, an operator's check of an unsigned
version is refused (`conflict`, reason `signing_off`). `GET /versions/{id}/approval` carries `signed`. Compiler v12: with `SCRIPTSH_REPORT_FILE` the script writes its report
there and sends nothing (the agent posts it); a `SCRIPTSH_TOKEN` reaches curl only through a `mktemp` header file, and
a BusyBox-only machine skips a token's report with a stderr line. The public key is `GET /api/v1/signing-key`.

Two-factor sign-in (`docs/MFA_SPEC.md`): TOTP from an authenticator app, the secret sealed with
AES-GCM under `MFA_KEY`. Every sign-in that starts a session goes through `SecondFactor.sign_in`; an
enrolled account gets `202 {mfa_token}` and finishes at `POST /auth/mfa/verify`. Wrong codes count
as login failures, and a correct password does **not** clear them while a code is owed. A code's
time step is spent once; ten recovery codes (80 bits, SHA-256). A password reset leaves it on.

Forking (`docs/FORK_SPEC.md`): `POST /playbooks/fork {version_id, workspace_id?}` makes a new playbook
from one version through the **create path** (gate, target denylist, four-eyes). A member may fork
anything in their workspace, anybody a version an anonymous pull would serve; everything else is
the plain `404` - for a stranger, exactly what `PullScript.servable` (every check of a `HEAD` from the caller's
address) allows, so a held, expired, used-up or address-denied version is refused too. **A fork starts private, as every new playbook does.** `forked_from_version_id` is history
only and grants nothing.

Ansible (`docs/ANSIBLE_TARGET_SPEC.md`): `targets/ansible` is one play with one `ansible.builtin.shell`
task per step running the **same** fragment, re-gated like the Dockerfile. Every string from a
playbook is tagged **`!unsafe`** - without it Ansible evaluates `{{ }}` in author text on the
controller (the shell layer proves it). Required variables are `{{ NAME | mandatory }}` in the
play's `environment`.

Drift check (`docs/DRIFT_SPEC.md`, compiler v6): the served script run with `SCRIPTSH_CHECK=1` changes
nothing. Every branch that mutates starts with `DRIFT` (`exit 3` in a check); `raw_shell` and
`command` start with `UNCHECKED` (`exit 4`, never run); the runner reads each step's status with
`set +e` around it and **never through `||`**, which would switch errexit off inside the step. A
new module must guard each of its mutations the same way.

Vulnerabilities (`docs/VULNERABILITIES_SPEC.md`, compiler v7): a report carries `packages=` - the
**source** package and version of each package the playbook installs (`dpkg-query
${source:Package}`, Alpine's `{origin}`), `+` sent as `%2B` or it arrives as a space. The
`scan-packages` job (every 15 min) looks the triples up in OSV through the `VulnerabilityDatabase`
port, never in the report request; a finding is fixable only with a fixed version for **that**
ecosystem and package. `GET /playbooks/{id}/vulnerabilities`.

OAuth (`docs/OAUTH_SPEC.md`, setup in `docs/OAUTH_SETUP.md`): GitHub and Google, each on when its client
id (environment) and its secret (the file `secrets/<provider>_client_secret`) are set. The
provider redirects to the **frontend** (`{PUBLIC_BASE_URL}/oauth/{provider}`), which posts `{code,
state}`; the state is single-use in Redis **and** must equal the HttpOnly `oauth_state` cookie set by
`start`, which is what stops login CSRF. An identity is keyed on the provider's subject; it is
auto-linked **only** to an account whose `email_verified_at` is set (`409 oauth_account_exists`
otherwise), and a new account is verified, passwordless, with a generated handle it may claim once.
Provider tokens are never stored.

Catalog (`docs/CATALOG_SPEC.md`): **public is not listed** - an admin opts a public playbook in
(`PUT /playbooks/{id}/listing`), and making it private or moving it to another workspace unlists it. `GET /catalog` and
`GET /catalog/{id}` need no credentials and show the current version only while an anonymous fork
would be allowed (alive, not revoked, compiled, not waiting or rejected). It does not evaluate IP
rules, the analysis gate or link limits; the pull still does.

Universal playbooks (`docs/UNIVERSAL_SPEC.md`, compiler v8): a version carries a **set** of
`targets` (canonical order ubuntu, debian, alpine; a new playbook gets all three), not one
`os_target`. The compiler works per **family** (apt, apk): a step whose body differs dispatches on
`_scriptsh_family`, defined inside the step so a Dockerfile `RUN` stands alone; every script first
matches `/etc/os-release` (`ID`, then `ID_LIKE`) against its targets and stops before step 1 on any
other machine. `package.names: {apk?, apt?}` names a package that differs; absent, it is `null` and
canonicalisation drops it, so old hashes hold. `os_target` survives as a deprecated shorthand in
requests and a nullable echo in responses.

Rollback (`docs/ROLLBACK_SPEC.md`, first item of `docs/AGENT_WAVE.md`): `POST
/playbooks/{id}/restore {version_id}` restores **forward** - the next version gets the old one's steps,
contexts and targets through the unchanged mint path (gate, denylist, four-eyes), and records
`restored_from_version_id`. The latest link follows the newest servable version, so a pointer back
would have done nothing. A revoked version is refused (`409 version_revoked`).

Fleet (`docs/FLEET_SPEC.md`, A2 of `docs/AGENT_WAVE.md`): a server **enrols** with a machine token
(`POST /agent/enroll`) and gets its own credential (`ssmc_…`, shown once, sha256 stored). The
credential pulls and reports **as the enrolling token** (its scope read live) and checks in at `POST
/agent/heartbeat` (one per 20 s, failing open) with bounded, schema-checked **facts**; revoking the
machine or its token closes it (`live_machine`). Its pulls are keyed `host:<id>`, so each server is
its own row on the Machines tab. Labels `key=value`, selectors `role=web,env=prod` (AND, JSONB `@>`). A machine keeps
the labels it sends at enrolment only when its token has `agent_labels` (default false: an admin labels it);
enrolment is throttled per address and per token, failing closed.

Task queue (`docs/TASK_QUEUE_SPEC.md`, A0.1 of `docs/AGENT_PLATFORM.md`): durable work goes into `tasks`
**in the transaction of the change** (`TaskQueue.enqueue`) and runs in `python -m src.app.worker`:
claimed by **lease** (`lease_token`, database clock), at least once, so every handler is idempotent;
a kind is a typed `Task` that may only gain optional fields; a worker claims only kinds it has
handlers for. `EventBus` signals (Redis pub/sub) are **hints** published after the commit
(`UnitOfWork.after_commit`); without them the worker polls. Analysis is the task `analysis.analyze`;
notifications keep their own outbox and the worker drives it. A kind whose `TaskPolicy.fair` is set
(`analysis.analyze`) is claimed in turns per workspace. The gate's shellcheck runs in 2 slots per process;
10 s without one is `503 gate_busy`. import-linter (`make lint`) keeps
`domain` and `application` free of frameworks and outer layers.

Blob store (`docs/BLOB_STORE_SPEC.md`, A0.2): large immutable bytes live in `blobs`, named by their
SHA-256, behind the `BlobStore` port. A compiled script is the blob named by `content_hash`; a
machine's facts are a **stable** blob (`facts_hash`, everything but `collected_at`,
`uptime_seconds`, `disks`) plus `facts_volatile`, and the Fleet list reads only the summary columns.
**A reference is written only in a transaction that `put` its blob first** - the foreign keys are
`ON DELETE RESTRICT`, and `prune-blobs` (daily) deletes what nothing references after a day; a new
referencing column joins `REFERENCES` in `postgres_blob_sweep.py`, which a test compares with the
catalog. A schema change that the previous release's code cannot run under ships in stages
(expand, then contract), and a rollback goes image first, never through `deploy.sh`
(`DEPLOY_SPEC.md`).

Speed and sight (`docs/SPEED_AND_SIGHT_SPEC.md`, A0.3): `CachedBlobStore` keeps blob bytes in a
per-process LRU (`PULL_CACHE_BYTES`, 64 MiB), which never needs invalidating because a blob never
changes; every check of a pull still reads its own rows. The API runs `WEB_CONCURRENCY` uvicorn
processes, so **nothing may keep correctness state in process memory** - a test lists the
process-wide dependencies. `api` and `worker` reach Postgres through **PgBouncer in transaction
mode**, so psycopg's server-side prepared statements are off and nothing may hold session state
across transactions; `jobs` (session advisory locks) and `migrator` connect to `db` directly.
OpenTelemetry traces (`core/telemetry.py`) are on only when `OTEL_EXPORTER_OTLP_ENDPOINT` is set; a
hook strips the query from incoming URLs and everything but the origin from outgoing ones, and no
header, body, SQL parameter or Redis argument is recorded.

Command channel (`docs/COMMAND_CHANNEL_SPEC.md`, A3.1): a person addresses a **version** to machines -
`apply` (manage) or `check` (edit) - and each becomes a **job** row; a selector is expanded once, and a
machine is skipped when revoked, out of its token's scope or never polled. The agent long-polls
`GET /agent/jobs/next`, which **holds no database connection while it waits** on the keyed
`Signal.JOBS` and claims nothing after the wake if the agent hung up (`request.is_disconnected`); every transition is a conditional update on the database clock, `uq_jobs_running` (one
running job per machine) and `uq_jobs_queued` (one queued per machine, playbook and kind) settle the
races, and the worker's reaper requeues a lapsed lease once. Compiler v9: with
`SCRIPTSH_STATUS_FILE` set, the guards mark `changed` / `ran` and `_settle` writes one `step <i>
<status> <seconds>` line per step - dormant without it, so the served bytes stay one. `jobs.log_hash`
is in `REFERENCES`; its foreign key ships one release later.

Operators (`docs/OPERATORS_SPEC.md`, A4.1): an AI agent is an **operator** of a workspace with its own
keys (`ssok_…`, shown once, sha256 stored) and bounds an admin sets - a risk ceiling (`read` <
`propose` < `act`), a capability allowlist, a machine selector, a playbook list, calls per minute -
plus pause, revoke and a workspace-wide freeze (`workspace_policies.operators_frozen`, written only by
its own upsert). `OperatorPrincipal` is **not** a `Principal`: `can()` refuses it, so an operator
satisfies no person permission. A feature for agents is a **capability** (`application/capabilities/`,
an explicit `CAPABILITIES` list, resolved through the `CapabilityResolver` port), run only by
`InvokeCapability`, which **owns the transaction**: a refusal or failure rolls the capability's work back
and still commits its `operator_events` row. Scope goes through `assert_operator_can` beside
`assert_can`. `operator_events` is partitioned by month; `operator_events_maintain()` (SECURITY
DEFINER, the runtime role may only execute it) keeps three months ahead and drops a year back, and
`env.py`'s `include_object` hides the partitions from the metadata comparison.

MCP (`docs/MCP_SPEC.md`, A5, setup in `docs/MCP_SETUP.md`): `python -m src.app.mcp` is its own process
and compose service (`mcp`, port 8001, `mcp.$DOMAIN` in production): Starlette, the SDK's stateless
JSON Streamable HTTP. A bearer middleware on `/mcp` admits an operator key through `CapabilityGate`
(`application/capabilities/gate.py`) in its own request scope - else `401` with `WWW-Authenticate: Bearer`
and no body - and applies a per-key transport limit failing open. `tools/list` is `CapabilityGate.listable`,
decided by the same `refusal()` predicate `InvokeCapability` uses; `tools/call` is `InvokeCapability`, a
refusal coming back as an `is_error` tool result. `src.app.mcp` reaches the core only through
`application.capabilities` (an import-linter contract, with a test that it names every application
package), and `mcp` is forbidden inside `domain` and `application`.

Change requests (`docs/CHANGE_REQUESTS_SPEC.md`, A4.2): an operator **proposes** steps for an existing
playbook (`open_change_request`, `propose_rollback`), optionally with machines to apply them to; the
denylist and the whole gate run at open (after rolling back, so no connection is held through the
checker), and the operator's state, key and the freeze are re-read under the **operator row lock**,
which is also what bounds `open_change_requests`. A request opened in a chat stores `provenance` (what its turn read; `operator_events.machine_ids`
records the machines each successful call reported on), is visible only to its person and managers until approved or rejected, and its
notification carries no rationale; a high-impact one (more than 5 machines, a risky module, a guarded SSH/sudoers path) is approved only
with its `confirm_phrase` typed (`409 confirmation_required`, B5). An admin approves (`POST
/change-requests/{id}/approve`): playbook lock, decided, stale (`base_version_id`), then
`MintVersion.mint` - the commit-less core of `execute` - with the approver as publisher. A rollout is
the task `change_requests.rollout`, whose handler (`RunRollout`) decides every outcome on the state at
that moment and dispatches through `DispatchJobs.dispatch` (no commit, its race retried in a
savepoint) as the operator, within its current selector; `DecideApproval` and turning four-eyes off
wake it, and the reaper loop sweeps one lost for a minute. **Lock order: organisation row → playbook →
workspace row → operator row → change requests (id order) → jobs** (several organisations in id order, a team after
its organisation; a path that takes an organisation lock takes no playbook lock; the organisation a team belongs to
and the caller's org role are read again under the locks, because a detach or a removal may commit in between). A freeze locks the workspace row and cancels
operator jobs and waiting rollouts; revoking an operator or deleting or moving a playbook withdraws
pending requests.

Capabilities wave 2 (`docs/CAPABILITIES_WAVE2_SPEC.md`, stage 2 of `docs/ASSISTANT_SPEC.md`): nine read
capabilities in `application/capabilities/insights.py` and machine → playbooks (`MachinePlaybooks`:
latest pull by `host:<id>` or finished `apply` per playbook, 30 days) on `list_machines`, `get_machine`
and the Fleet REST responses. **A filter that bounds an output runs before any cap or page** (`JobQuery`
`kind` / `within_labels` / `playbook_ids` in SQL, `hosts_only` before the 200 cap); a machine listing keeps
only machines of the caller's workspace, not revoked, inside the selector, and never an address, user or
token. A capability wrapping a person read calls its scope-free core (`stats_of`, `vulnerabilities_of`),
so both answers stay equal.

Proposing a playbook (`docs/PROPOSE_PLAYBOOK_SPEC.md`, stage 3): a change request of `kind = 'create'`
has a `title`, no `base_version_id`, and `playbook_id` null until approval writes the playbook it created
(a CHECK ties kind to the columns). `propose_playbook` shares `open`'s pipeline (`ProposeChanges._submit`);
an operator with a playbook list is refused (`assert_operator_can(creates_playbook=True)`). Approval calls
`CreatePlaybook.create` - the commit-less core of `publish` - private like every new playbook, the approver as author, in the
request's workspace. **Its migration is rolled back downgrade-first** (`DEPLOY_SPEC.md`).

Model providers (`docs/AI_PROVIDERS_SPEC.md` 4a, stage 4 of `docs/ASSISTANT_SPEC.md`): a workspace's admins
add its own provider keys (`ai_providers`: `openrouter`, `openai`, `anthropic`, `openai_compatible`),
**sealed** with AES-GCM under `PROVIDER_KEY` and bound to the row's id, never returned (`key_hint` only).
A compatible `base_url` is checked at save (https, public addresses after resolving) and **pinned per
request** by `PinnedTransport`, which resolves and refuses any private address on every call. Model calls
go through LangChain in `infrastructure/ai/` only - `domain` and `application` may not name a LangChain or
provider SDK module, and any `LANGSMITH_*`/`LANGCHAIN_TRACING*` switch stops startup. **No transaction is
open while a model is called**: the core rolls the request back before the call (R1).

Model resolution (`docs/AI_PROVIDERS_SPEC.md` 4b): a workspace **assigns** a provider and model per purpose
(`ai_assignments`: `generate`, `explain`, `analyze`, `agent`; the save runs the connection test with the
assignment's own token budget). `ResolveModel` (`application/ai/resolve.py`) decides per call: the assignment
wins - a disabled provider is `503 ai_provider_disabled`, `unfunded` is `402`, `invalid` is `503`, and **none of
them falls back** to the platform - otherwise the platform route only when the caller may use it (people and the
worker, never an operator), `PLATFORM_AI_FALLBACK` is on, the purpose is not `agent` and `GENERATION_PROVIDER` is
not `disabled`. The per-person daily quota and the author's analysis allowance are spent **only on a platform
route**; `remaining`, `daily_limit` and `used` are null on a workspace route. A `Route` carries the workspace,
purpose, prices and an identity (`<kind>:<model>@<provider_id>`, platform strings unchanged) that keys the explain
cache and analysis sharing. The three ports are built per call by `AiAdapters` over LangChain
(`infrastructure/ai/adapters.py`), so they are no longer APP singletons; a `Caller` is threaded through for the
ledger of 4c. Read paths use `ResolveModel.usable` and never raise 402 or 503. A worker analysis whose provider
is unfunded, invalid or disabled ends `skipped`; a rate limit or an outage is a counted retry. The assignment's
foreign key to its provider is `ON DELETE NO ACTION`, so deleting a provider in use is `409 ai_provider_in_use`
while purging a workspace still cascades.

Metering and budgets (`docs/AI_PROVIDERS_SPEC.md` 4c): `ModelClients.for_` binds one `LedgerCallback`
(`infrastructure/ai/ledger.py`) to every model, keyed by LangChain's `run_id`: `on_chat_model_start` is the only
hook that may raise (R12) - it checks the OpenRouter balance hint and **reserves** against `ai_budgets` in its own
short transaction under `SELECT … FOR UPDATE` on the budget row, counting every `ai_reservations` row expired or
not (R21) plus `ai_usage` rows with `source = 'workspace'` (tests included); settle runs
`DELETE … RETURNING` on the reservation and writes the `ai_usage` row only if it got one (R26). An error before
a connection carried the body settles at 0, any other timeout at the estimate, an HTTP error at 0 (R25); a call
with no reservation records `cost_usd = NULL`. The `ai-usage` job (daily) turns expired reservations into
`outcome = 'unsettled'` rows and runs `ai_usage_maintain()` (partitions by month, like `operator_events`). A
budget needs a cost source on every assignment (OpenRouter or entered prices): `422 ai_budget_needs_cost` at
save, `402 ai_cost_unknown` at call. The provider test and the save test are recorded by their use case, never
reserved. A call's outcome also moves the provider's status (`record_failure` / `record_success`).

Dictation groundwork (`docs/AI_PROVIDERS_SPEC.md` 4e, X4a of the voice work): a fifth purpose, `transcribe`, assignable only
to `openai`, `openai_compatible` and `openrouter` providers (`TRANSCRIBING_KINDS`, else `422 ai_purpose_unsupported`) and priced per audio
minute (`ai_assignments.usd_per_minute`; token prices and `max_output_tokens` are refused for it, `usd_per_minute` for every
other purpose). Its save test is `OpenAiTranscriptionProbe`: a generated one-second silent WAV straight to
`/audio/transcriptions` through the pinned client, the one model call outside LangChain, recorded as a `test` row with
`audio_ms`. A workspace assignment wins and never falls back; the platform route is `PLATFORM_TRANSCRIBE_PROVIDER`
(`disabled` | `fake`, never the `GENERATION_*` endpoint) and exists only while `ASSISTANT_DICTATION` and
`PLATFORM_AI_FALLBACK_AGENT` are on. `has_cost_source` and `assignment_without_cost_source` are per purpose; usage lines carry
`audio_seconds`. **Its migration is rolled back by deleting `transcribe` assignments and reservations first** (the previous image
builds `Purpose(row.purpose)` for every row), then the image; the downgrade also deletes `transcribe` usage rows.

Dictation endpoint (`docs/TRANSCRIPTION_SETUP.md`, `docs/AI_PROVIDERS_SPEC.md` AP42-43, X4b): `POST /api/v1/assistant/transcribe?workspace_id=`
takes one multipart `audio` part (WebM/Opus without lacing, at most 10 MiB and 2 minutes) and answers `{text, seconds}` for the composer;
nothing is stored, sent or logged. Two phases like the model gateway: `TranscribeAudio.admit` (kill switch `ASSISTANT_DICTATION`, VIEW,
assistant on, throttle, `ResolveModel`, allowance pre-check) **rolls back**, the router takes a `DictationLocks` per-person lock (one dictation per person, Redis
`SET NX`), reads the body with its own bounded `python-multipart` reader into memory (no `UploadFile`, never the disk) under
`DICTATION_UPLOAD_SECONDS` and at least 16 KiB/s after 3 s, then takes a `DictationSlots` slot for `complete`, which
sniffs the signature, **measures the length itself** (`domain/assistant/audio.py`: Opus packets by their TOC and cluster timestamps, whichever
is larger, in `asyncio.to_thread`, bounded in elements and packets; a `TrackEntry` child outside the Opus whitelist is refused),
reserves and calls. The money rules of `LedgerCallback` are `CallMeter`
(`infrastructure/ai/meter.py`), shared with `OpenAiTranscriber`, the second model call outside LangChain (`ModelClients.spec_for` refuses
a non-offline platform `transcribe` route, so audio never meets the generation key). `BodySizeLimitMiddleware` has an exact-path override for
this one path, and `prefix_caps` only tighten it (`/api/v1/auth/` is capped at 16 KiB); `configure_logging` pins `openai`, `httpx` and `httpcore` to INFO so a debug root cannot dump the audio.
`GET /workspaces/{id}/assistant` carries `dictation {usable, source, max_seconds, max_bytes}`. The platform route may be `openrouter` (`PLATFORM_TRANSCRIBE_PROVIDER`): `openai/whisper-large-v3` through the generation key and `GENERATION_BASE_URL`, built only when that host is `openrouter.ai` (`on_openrouter`), billed to the free allowance at `PLATFORM_TRANSCRIBE_USD_PER_MINUTE` or OpenRouter's `usage.cost` / `usage.seconds` when larger; `spec_for` lets exactly this platform transcription through. A workspace may assign its own OpenRouter key to `transcribe` too. When `GENERATION_BASE_URL` is OpenRouter, the platform `Route.kind` is `openrouter`, so a call settles at the cost OpenRouter reports.

AI over MCP (`docs/AI_PROVIDERS_SPEC.md` 4d): `generate_steps` (propose) and `explain_version` (read) in
`application/capabilities/ai.py` call the scope-free cores of `GenerateSteps` and `ExplainVersion` with
`platform_allowed=False` and a `Caller` naming the operator, so an operator spends only its workspace's own model
and budget and never reaches the platform key (the per-person quota, which needs a `user_id`, refuses it too).
`explain_version` checks the playbook list through `assert_operator_can`. App errors become `OperatorRefusedError`:
no usable assignment is `ai_unassigned` with `bound: ai_assignment`, and the provider's throttle keeps
`ai_rate_limited` so an agent can tell it from its own `rate_limited`.

The assistant operator and its gate (`docs/ASSISTANT1_SPEC.md` 5a): every workspace, personal and organisation, has one
`operators` row of `kind = 'assistant'` (created in the transaction that creates the workspace - `WorkspaceRepository.add` - and
backfilled by the migration), never counted toward the 20, with no keys of its own (`409 operator_kind`) and switched off by
`DELETE /operators/{id}` or `PUT /workspaces/{id}/assistant` (`workspace_policies.assistant_off`). It acts only inside a chat
(`assistant.sessions`, read live through the `AssistantSessions` port): `standing()` (`application/common/policies/operator_standing.py`,
the one place for frozen, paused and session checks) feeds `refusal()` for `tools/list` and `tools/call` alike, the cap is
min(operator ceiling, `read` for a viewer / `propose` otherwise), `OperatorPrincipal.session` carries the grant and the limiter and
the pending-request limit count per person (`change_requests.requested_for_user_id`). A chat withdraws, supersedes, lists and reads
only requests asked for its person, an admin's chat included (`assert_chat_owns_request`, B5 F3). A call counts as a chat's only with the
running wake-up's lease (`X-Assistant-Lease`, checked in `AssistantSessions.live`; the worker's re-check uses `background_session`).
After output validation `fact_fields` (`get_machine.facts`) are nulled in a chat when no `agent` route exists and otherwise cut to
`chat_view` (names and numbers in a strict charset, no free text); `generate_steps` / `explain_version` run as the person in a chat. `list_machines` and the Fleet list
filter by `playbook_id` in SQL before the page. The grants live in `docker/postgres-init/assistant-grants.sql`, which the migration
applies (the `Dockerfile` copies it) and which a role script will apply again.

Assistant chats (`docs/ASSISTANT1_SPEC.md` 5b): a session is a chat (`assistant.sessions`), its parts are the append-only,
month-partitioned `assistant.messages` (seq from `UPDATE sessions SET last_seq = last_seq + 1` in the inserting
transaction, so commit order is `seq` order; RLS lets the process role insert only `role = 'assistant'`) and a message
and its `assistant.wakeups` row commit together or not at all (`application/assistant/chats.py`, `ChatRepository` in
`domain/assistant`). Only the person reaches a chat - `visible()` joins ownership, membership and a live workspace, and an
admin is no exception (`404 chat_not_found`). A message to a paused chat calls `assistant.continue_paused` under the chat's
row lock (fresh allotment from `ASSISTANT_SESSION_USD` / `ASSISTANT_SESSION_TOKENS`, stored as `grant_*` at creation);
the API also clears Stop. Titles are the first message truncated, never a model call. The SSE stream
(`StreamChat`) re-reads the table on every wake (`Signal.ASSISTANT_SESSION`, keyed by chat) and every 5 s and **rolls back
before it waits**, so an idle stream holds no connection; a person holds at most `ASSISTANT_STREAMS_PER_PERSON` (6)
streams (`StreamSlots`, a Redis counter failing open; `429 too_many_streams`); delete ends a chat, closes its wake-ups and keeps the audit rows.
The grants file guards each table with `to_regclass`, so it applies in any order against the migrations.

The model gateway (`docs/ASSISTANT1_SPEC.md` 5c): `POST /assistant/model` on the **mcp** process (`mcp_app` route; in
production only on the compose network) is the one way the assistant reaches a model - `AssistantModelGate`
(`application/capabilities/assistant.py`): key, then `kind != 'assistant'` -> `403 operator_kind` before the body is read, the
per-key limit, `standing()`, the chat's allotment (`409 session_cap`), `ResolveModel.resolve(agent, platform_allowed=True)`,
**`unit_of_work.rollback()`**, then `AgentModel.complete` through `ModelClients` and the unchanged `LedgerCallback` (a refusal sends
no request; one pooled connection at a time). Refusals on the A46 pausing list pause the chat with the same statement as `assistant.pause` (the app role has DML on `sessions`, not EXECUTE on the function).
`agent` resolves to the platform route only when `PLATFORM_AI_FALLBACK_AGENT` and `ASSISTANT_DAILY_LIMIT_USD > 0` and the platform
has prices (or `fake`); a workspace `agent` assignment never falls back and is never charged to the free allowance. The allowance
(`ASSISTANT_DAILY_LIMIT_USD`, default 0.50 per person per UTC day) lives in Redis (`RedisAiAllowance`, one Lua reserve, **fails
closed** -> `503 ai_allowance_unavailable`) and is held and settled by `LedgerCallback`; every call is an `ai_usage` row with
`session_id` and `agent`, and settle adds tokens and dollars to `assistant.sessions.spent_*` as the app role. `GET
/workspaces/{id}/assistant` carries the caller's `allowance`. On a workspace's own `agent` / `transcribe` model each person has a daily cap
(`workspace_policies.assistant_person_daily_usd`, default 5.00, 0 off, `…/ai/person-limit`), held by the same Lua reserve under
`ai:person:<workspace>:<user>:<day>` before the budget and failing closed (`402 ai_person_limit_reached`). The gateway's body is refused past
64 levels of nesting (`400 invalid_body`); OpenAI-compatible kinds bind tools with `parallel_tool_calls=False`.

The assistant process (`docs/ASSISTANT1_SPEC.md` 5d): `python -m src.app.assistant` (compose service `assistant`, the API image) is a
strict MCP client that imports **nothing** of the monolith - an import-linter contract (`allow_indirect_imports = "False"`) and a
second one forbidding the reverse; it has its own `settings.py`, raw-SQL `store.py` and `roster.py`. It connects directly to `db` as
`monolith_assistant` (schema `assistant` only; no `INSERT` on `sessions`, no person `messages` by RLS, `pause` / `continue_paused`
definer functions) and to Redis as the ACL user `assistant`. It claims `assistant.wakeups` (`SKIP LOCKED`, a 120 s lease, one turn per
person at a time) and runs one LangGraph turn per wake-up with the Postgres checkpointer: a supervisor forced to `route` / `reply` and
specialists whose **roster is data** (`roster.py`); each specialist's tools are the intersection of its roster list and what `tools/list`
returned with the chat header, tool output stays in the calling specialist's scratch, `navigate` / `show` accept only allow-listed
destinations and ids found at `format: uuid` positions of structured outputs (`seen_ids`), a turn is bounded to 4 hops and 40 calls
(local tools included) and to `ASSISTANT_TURN_SECONDS` (300) of wall clock (`paused {deadline}`), and every write runs under its wake-up's lease. The assistant key is minted by the API at the first chat
(`OpenChat`), sealed under `ASSISTANT_KEY`, and unsealed only inside a turn; it is in no checkpoint, part, log or exception. Models only
through `POST /assistant/model`. The supervisor's `reply` may carry `suggestions` (a part `suggestions {items}`, at most 3 items of 3-80 characters, links removed, before `done`); `fleet` and `insights` have local `chart` / `table` tools validated in the process like `navigate`, each part carrying `sources` (the capabilities the specialist called successfully this turn; refused when none). A local refusal is written as a `tool` part with `local: true` and its code; a `navigate` part carries `auto`, false for settings pages; only the first tool call of an answer runs (`one_call_per_answer`); every MCP and gateway request carries the wake-up's lease. Every assistant part carries `answers_seq` (nullable `messages` column), the highest person `seq` its
turn had read when it wrote it, so a client knows which message a part answers; the reaper that kills a wake-up and pauses the chat as
`failed` writes the `paused {failed}` part in the same transaction.

Chat modes (`CHAT_MODES_MODELS_SPEC` phase 1, stage 1): every person message carries `mode` (`ask`, `playbook`,
`normal`; `auto` is reserved and refused) and, in Playbook only, `targets`, stored in the part's body. The gateway
and the capability pipeline read the mode **only from the person row at the leased wake-up's `message_seq`**
(`AssistantSessions.live` with a lease), never from the process: Ask caps the turn at `read`; Playbook keeps the
role cap but refuses `machine_action` capabilities and any proposal whose `rollout_field` carries a `machine_ids` or
`selector` key (`mode_restricted`); a leased row that is gone is `ask` and the gateway pauses `turn_message_missing`.
Queued messages merge into one wake-up only with an equal mode and targets. The process's `turn.PAUSING` must
contain every code of the gateway's `PAUSING` (a test compares them).

Model catalogue (`CHAT_MODES_MODELS_SPEC` phase 1, stage 2a): `ai_model_catalog` keeps each provider's listed models
(`HttpModelCatalogSource`: OpenRouter's public `/models` with its prices, Anthropic's paged `/v1/models`, OpenAI and
OpenAI-compatible `/models` ids through the pinned client; 20 s, 8 MiB, 2000 models, anything cut is incomplete). The task
`ai.refresh_catalog` (deduped per provider) is queued in the transaction that adds a provider, changes its key or enables it,
by `POST …/catalog/refresh` (once a minute) and by the `refresh-ai-catalogs` job; it opens the key, **rolls back**, lists, then
in one transaction applies `domain/ai/price_table.py` to unpriced OpenAI/Anthropic rows and upserts. **Only a complete listing
marks the unlisted `missing_since`** (M12); rows missing 30 days are pruned. `invalid_key` and `unsupported` keep the rows; an
outage or rate limit is a counted retry. `forced_tools` false marks models that 400 on a forced `tool_choice`. Nothing in chat
reads the catalogue yet.

Chat models (stage 2b.1): the assistant's models are a per-workspace allow-list, `ai_chat_models` (platform row =
`provider_id NULL`; one `is_default`; at most 30; composite FK to the provider, so a listed provider cannot be deleted).
`WorkspaceRepository.add` inserts the platform row as the default; the migration gave every workspace one and copied an
`agent` assignment in as the default with its prices as the override. `ResolveModel.resolve(AGENT)` is `resolve_chat(ref=None)`:
the default entry, the provider refusals first, then `unusable()` (missing per M12, or no tool calling) ->
`ai_model_unavailable`, which pauses the chat (both pausing lists). Adding a provider model needs it in the catalogue,
known tool calling (a stated one is proven by `probe_agent`, one paid call) and a known price. `PUT …/assignments/agent` is
`422 ai_purpose_moved`; legacy `agent` rows are ignored by routing and the budget rule, and go with their provider.
`ai_usage` rows carry the price pair the call was costed at.

Model choice (stage 2b.2): a person message may carry `model` (`ModelRef.to_body()`, sorted keys) and `effort`,
checked in its transaction by `ChoiceCheck` (on the list, else `ai_model_not_allowed`; effort only where `ResolveModel.supports_effort`,
the platform only with `PLATFORM_AGENT_EFFORT`, else `ai_effort_unsupported`) and merged into a queued wake-up only when equal. The
gateway reads both from the leased person row (`LiveSession.model` / `effort`; an unparsable model is `choice_lost`) and calls
`resolve_chat(ref, effort)`, which drops an effort the model no longer supports (M14). `Route.effort` goes to exactly one place:
OpenRouter `extra_body.reasoning`, Anthropic `output_config.effort`, otherwise `reasoning_effort`, never with a temperature.
`Route.forced_tools` (the catalogue's `forced_tools is not False`, on assignment routes too) false makes the gateway send `auto`,
the supervisor's prose a reply, and structured output Anthropic's native format (`NATIVE_FORMAT`; a 400 on a forced tool also
falls back to it). `probe_agent(tools=, effort=)`: the effort step is a call at `low` with `auto` plus a replay of that tool turn;
no tool call or a 400 is `effort_rejected`. OpenRouter `anthropic/*` rows list effort as unknown, so an admin's `effort: true`
is probed.

Short ids (`docs/FRONTEND_INTEGRATION.md`, batch 2026-11-27): every playbook and version has `short_id`, 8 base62
characters from `secrets`, one namespace across both tables (`issue_short_id` checks both and redraws; the unique
index per table is the backstop; the column default `scriptsh_short_id()` exists for the backfill and the previous
image, to drop in a contract migration). `PullScript._resolve` takes a short id beside the uuids, so `/pull/<short>`
and `GET /r/<short>` (anonymous only, short ids only, plus `/signature`) run every check of `/pull`. `GET
/api/v1/short-ids/{short}` resolves one for a viewer (anybody else `404 short_id_not_found`), for `scriptsh run`.

Root and family checks (compiler v10): a script whose version has a `package`, `service`, `user`, `group` or `sysctl`
step stops **before the index refresh and step 1** when it is not root (`must run as root … sudo bash`), except in a
drift check, which changes nothing; a non-root run used to pass the steps that needed no change and fail half-way. The
gate refuses an `assert` that requires a package manager some target's family lacks (`assert_command_unavailable`) and
an install of a package known under another name in a target's family without `names` (`package_name_differs`,
`_NAMED_DIFFERENTLY` in `services/gate.py` - curated, so absence from it proves nothing).

Check integrity (compiler v11, security audit `AUDIT-agent-trust` F2/F3): every script freezes `SCRIPTSH_CHECK` and
`SCRIPTSH_STATUS_FILE` with `readonly` before step 1, so a step that sets either fails instead of turning a drift check into
an apply; the gate refuses step env names the script or the shell relies on (`SCRIPTSH_*`, `_*`, `LD_*`, `BASH_FUNC_*`,
`PATH`, `IFS`, `ENV`, `BASH_ENV`, `SHELLOPTS`, `BASHOPTS`, `PS4`, `PROMPT_COMMAND`, `GLOBIGNORE`, `CDPATH` -
`context_name_reserved`) and `${SCRIPTSH_*}` placeholders in env values and template content (`placeholder_reserved`).
The `assert` module's free-space message goes through `literal()`; it was the one operand emitted unquoted.

The MVP build-out follows `DESIGN.md` §5–§8.
