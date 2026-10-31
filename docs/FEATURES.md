# script.sh — Feature Roadmap & Build Sequence

Every feature mentioned across [`PROJECT_DESCRIPTION.md`](./PROJECT_DESCRIPTION.md)
and [`DESIGN.md`](./DESIGN.md), plus the candidate ideas we've discussed —
collected here and **ordered by dependency** (what must exist before what).

This is the *sequence*; the *how* stays in `DESIGN.md`. When a feature graduates
from idea → committed, update its status here.

## Legend

| Mark | Meaning |
|---|---|
| ✅ | Scaffolded / partially exists in the repo today |
| ✔ | **Done** — implemented and covered by tests |
| 🎯 | **MVP** — required for first working product |
| ⏩ | **Fast-follow** — right after MVP |
| 🔮 | **Post-MVP** — later, non-blocking |
| 💡 | **Idea** — discussed, not yet committed to a milestone |

Reading rule: implement phases top-to-bottom. Within a phase, respect the
_Depends on_ notes. A feature never ships before its dependencies.

---

## Phase 0 — Foundation ✅ (mostly done)

The scaffolding already in the repo; finish anything unchecked before Phase 1.

- ✅ **Repo skeleton** — modular-monolith DDD/hexagonal layout (`domain` /
  `application` / `infrastructure` / `presentation` / `core`).
- ✅ **Tooling & CI** — uv, ruff, mypy(strict), pytest + testcontainers,
  pre-commit, GitHub Actions, Docker Compose, Traefik.
- ✅ **Config & DB wiring** — pydantic-settings, SQLAlchemy 2.0, Alembic, psycopg 3.
- ✔ **Single authorization policy function** (`assert_can_access` /
  `assert_can_pull`) — introduce the *seam* now, even trivial, so visibility, IP
  policy, PAT, and tenancy all plug into one place later.
  _Depends on: nothing. Do it first — it's the cheapest lever in the project._
  _Done: `application/common/policies/access_policy.py`. Nothing owned exists yet,
  so only its unit test exercises it — that is the point._

## Phase 1 — Identity & core data model 🎯

Everything downstream needs users, the CAS, and the versioning spine.

- ✔ **Users + registration/login** — email/username, bcrypt password hashing.
  _Depends on: Phase 0._
  _Done. Login is by email only and enumeration-blind; `username` is optional and
  cosmetic. Adds `users.email_verified_at` (see `DESIGN.md` §3)._
- ✔ **JWT sessions** — short access + long refresh, rotation, server-side
  revocation via `refresh_tokens` (`jti`). _Depends on: users._
  _Done. Access token in the response body, refresh token in an `HttpOnly` cookie
  with a request-body fallback for CLI clients; replaying a rotated refresh token
  revokes every session for that user. The original "shipped without throttling or
  access-token revocation" caveat is retired — both are now specified in
  `AUTH_HARDENING.md` and land in Phase 1b below._

### Phase 1b — Auth & security hardening 🎯

Closes the gaps left by the password baseline. Full contract:
[`AUTH_HARDENING.md`](./AUTH_HARDENING.md) (decisions **D1–D21**). The first four items
below are **done**; the rest are outstanding, in the order given there.

- ✔ **Platform & container hardening** — non-root multi-stage image,
  digest-pinned bases, `cap_drop`/`no-new-privileges`/read-only rootfs/limits,
  Postgres & Redis unpublished, file-based secrets, split
  `monolith_migrator`/`monolith_app` DB roles, security headers, `TrustedHost`,
  gated API docs, request-id, body cap, `sslmode`. _Depends on: nothing — do it
  first, it is the largest security win per line changed._
- ✔ **Redis + rate limiting** — `Cache`/`RateLimiter` adapters; layered per-IP +
  per-account throttle with progressive backoff; fail-closed on `/login` and
  `/register`, open on `/refresh`; one shared trusted-`X-Forwarded-For` resolver
  that `assert_can_pull` reuses later. _Depends on: Redis._
- ✔ **JWT keyring (`kid`) + access-token denylist** — rotatable signing keys, and
  revocation before `exp` on logout/logout-all/password-change.
  _Depends on: Redis._
- ✔ **Email verification, password reset, change password** — via the
  `EmailSender` port (Gmail SMTP stopgap, console adapter in dev).
  `email_verified_at` gates OAuth auto-linking, holding a public profile, and
  publishing publicly. _Depends on: Redis, email adapter._
- ✔ **Account lifecycle** — deactivate; reactivation triggered by a login attempt
  and delivered by email behind a send cooldown; 30-day grace then hard delete;
  public published versions reassigned to a system owner.
  _Depends on: email, username policy._
- ✔ **Job runner** — `python -m src.app.jobs`: account purge + expired-token
  prune, advisory-locked, externally triggered. _Depends on: account lifecycle._
- ✔ **Username as public identity** — mandatory at signup, one-time claim for
  generated handles, no renames, reserved-route list, confusable check,
  `retired_usernames`, and `GET /api/v1/users/{username}` behind the `/u/<username>`
  URI. _Depends on: nothing._
- ✔ **Session management** — `refresh_tokens` metadata plus list/revoke
  endpoints. _Depends on: denylist._
- 🎯 **Audit events + breach screening** — structured JSON auth events; HIBP
  k-anonymity check on register and password-change. _Depends on: platform slice._
  _The **only** item still outstanding in Phase 1b, and deliberately deferred past the
  core data model: it blocks nothing, while CAS and versioning block everything. It also
  gets more useful once there is something to audit besides logins — version published,
  playbook deleted, account purged._

## Phase 1 (continued) — core data model 🎯

- ✔ **CAS steps store** — `steps` table, canonical JSON normalization, SHA-256
  `hash_id`, dedup upsert, `modules` table. _Depends on: DB._
  _Done. Hashing is **semantic**: the payload is validated by its module model and the
  *model* re-serialised — defaults materialised, `None` dropped, NFC, recursive key sort —
  so two spellings of one action share a hash. All four module schemas ship, `extra="forbid"`
  throughout. The normalizer was built and pinned in isolation first, as the note asked._
- ✔ **Playbooks + immutable versioning** — `playbooks`, `playbook_versions`,
  `playbook_version_steps` (PK `(version_id, step_index)`). Version minted on
  save/publish. _Depends on: users, CAS._
  _Done, as a full vertical slice with an HTTP API over hand-authored IR — the AI is one
  way to author steps, not the only one. **No drafts:** every save mints a version. No
  compiler and no `/pull`. `visibility` lands as a column with **no API surface**, because
  the purge job needs to partition on it; everything else about it is Phase 3. Deleting a
  playbook revokes every version. A departing user's non-private playbooks move to a ghost
  account so existing pull URLs survive._

## Phase 2 — The core pipeline (generate → compile → pull) 🎯

The product's reason to exist. This is the critical path.

- 🎯 **AI generation** — prompt → typed JSON steps via OpenAI Structured
  Outputs. _Depends on: CAS, versioning._
- 🎯 **Step modules** — `package`, `directory`, `command` (allowlisted binaries).
  _Depends on: generation, CAS._
  _**Partly delivered:** all four payload schemas and their storage exist (Phase 1); the
  compiler, the binary allowlist and the blocking gate do not. `raw_shell`'s dependency on
  the gate is unchanged — shipping its *schema* early is safe only because `/pull` does not
  exist, and that is a precondition, not an accident._
- 🎯 **`context` block** — layered `playbooks.context` ⊕ per-step override;
  compiled into a subshell prologue (replaces `cd`/`export`).
  _Depends on: step modules._
  _**Partly delivered:** the typed model and both storage layers exist and are returned
  separately; the merge is deliberately **not** implemented, since it happens at compile
  time and its shallow-vs-deep semantics stay changeable until then._
- ✔ **Compiler backends** — Ubuntu/Debian (apt) + Alpine (apk); each step in an
  isolating subshell; idempotent guard-before-act. _Depends on: modules, context._
  _Done. Pure by contract — no clock, no environment, no unordered iteration — so the gate can
  check the exact bytes that get stored. Guards are `if`, never `guard && action`, which under
  `set -e` aborts on the happy path; the apt guard queries installed state rather than using
  `dpkg -s`, which exits 0 for a package removed but not purged. Every operand is
  `shlex.quote`d, because the payload validators accept `/tmp/x;id`._
  _**Executed, 2026-10-24:** `tests/shell/` runs the output twice on `ubuntu:24.04`,
  `debian:12-slim` and `alpine:3.22`, and every claim held — the first time any `apk` form
  was run. It also found that **a fresh Alpine has no `bash`**, which the emitted shebang
  needs; stated as a precondition for now (`PIPELINE_SPEC.md` §9 lists the alternatives)._
- ✔ **Deterministic validation gate (blocking)** — Pydantic schema + binary/
  package allowlist + `bashlex` parse + `shellcheck`. _Depends on: compiler._
  _Done. Collects every finding rather than stopping at the first, and names the step each
  belongs to. `shellcheck` runs at `--severity=info` behind a port, with two measured
  suppressions. SC2154 fires on a lowercase `${db_password}` and not on `${DB_PASSWORD}`, so
  without it a legitimate secret would be unpublishable depending on its case. SC2030/SC2031
  are dropped **from the assembly only**, added 2026-10-24 after a live publish showed that any
  version with two steps and one `context.env` key was refused: the per-step subshell that
  provides isolation is what makes shellcheck call the re-applied `export` a lost change. They
  stay live per step, where the same codes still catch a `raw_shell` body losing an assignment._
- ✔ **`raw_shell` module** — custom scripts, gated by `shellcheck`, isolated in a
  subshell. _Depends on: validation gate (needs shellcheck to be blocking)._
  _Done by the gate shipping: the schema and storage existed since Phase 1, and the blocking
  check is what the module was waiting for._
- 💡 **Module library expansion (own track)** — grow the module set by demand,
  starting with `service` (systemd) and `file`/`template` (the two you'll miss
  first), then `user`/`group`, `cron`, `download` (checksum-verified fetch),
  `ufw`/firewall, `sysctl`. Each = schema + compiler cases + BATS. Runs alongside
  Phases 2–5. _Depends on: compiler backends._
  _**First six done** (`MODULES_SPEC.md`, 2026-10-30): `file`, `line_in_file`, `service`,
  `user`, `download`, `sysctl`, each executed twice on Ubuntu, Debian and Alpine. **Part 2 done**
  the same day: `group`, `assert` (the roadmap's "preflight" step), `cron` (per OS) and
  `template`. Still to come: firewall rules, `git` checkouts._
- 💡 **Preflight / assertion step** — checks preconditions (OS version, arch, disk
  space, port free) and aborts early with a clear message; hardens `curl | bash`.
  _Depends on: step modules._
- ✔ **Public pull endpoint** — `GET /pull/<version_id>` (pinned) +
  `/pull/<playbook_id>` (opt-in "latest", gated by `playbooks.latest_link_enabled`,
  default false); `revoked_at` kill switch (410); `text/x-shellscript` output.
  _Done. Serves stored bytes rather than compiling per request, so the gate checked exactly
  what ships. Revocation is evaluated before visibility, or a deleted playbook would answer
  404 and the documented 410 would be unreachable. Pinned links are `private, no-cache`
  rather than `public, immutable`: the bytes never change but the authorisation can, and a
  shared cache would keep serving a playbook that has since been made private._
- 🎯 **ToS / "run at your own risk" banner** — acceptance + banner on pull page
  and inside emitted script. _Depends on: pull endpoint._
  _Partly delivered: the banner is in the emitted script, including what an unset `${NAME}`
  does. **Acceptance moves to Phase 3** — it needs a document, a screen and a column, none of
  which are the compiler._

## Phase 3 — Safety, delivery & access control 🎯

Completes the MVP: the trust story and who-can-pull.

- 🎯 **Advisory AI validator** — intent analysis stored in `version_analyses`;
  never blocks; provider-down → `pending`. _Depends on: generation, versioning._
- 🎯 **Generation quota / rate limit** — per-user, Redis-backed (cost-DoS
  guard). _Depends on: generation, Redis._
- ✔ **Email OTP (passwordless)** — code emailed, hashed in Redis, TTL,
  single-use, rate-limited send+verify, no enumeration. Uses `EmailSender` port
  with the **Gmail SMTP stopgap**. _Depends on: users, Redis, email adapter._
  _No longer owns the password throttle or the access-token denylist — both moved
  earlier to Phase 1b, along with Redis itself and the email adapter. What remains
  here is the OTP flow proper. Stamping `users.email_verified_at` on a successful
  OTP is what makes Phase 4 OAuth auto-linking safe._
  _**Done, for existing accounts** (`OTP_SPEC.md`). The stored value is an HMAC rather than a
  hash, because a plain hash of a six-digit number is reversed in milliseconds, and the code
  dies after five wrong guesses, because that — not the length — is what bounds guessing.
  Creating an account from a code is **not** built: it needs the system-generated handle and the
  one-time username claim, a larger decision (`OTP_SPEC.md` D12)._
- ✔ **Public/private visibility + IP allow/deny policy** — `playbooks.visibility`
  + `playbook_ip_rules` (CIDR), evaluated live in `assert_can_pull`. Real client
  IP from Traefik's trusted `X-Forwarded-For`.
  _Depends on: pull endpoint, authorization policy function._
  _**The `visibility` column already exists** (Phase 1), because the purge job partitions
  on it. What this phase adds: its API surface, the transition that can set a playbook to
  `private`, `playbook_ip_rules`, and `assert_can_pull` itself. Until then nothing can
  create a private playbook, so the purge's private branch is correct but unreachable
  through HTTP._
  _**Done** (`IP_RULES_SPEC.md`). Rules are read on every pull, uncached, and the policy runs
  before the ETag comparison, so a rule refuses even a client revalidating a copy it holds.
  `DESIGN.md` §3 had declared the table without `ON DELETE CASCADE`, which would have failed the
  purge for any departing user with a rule on a private playbook; corrected before shipping._
- ✔ **Script view, pull counts, tags and search** — the owner reads the exact compiled Bash
  a version serves; `pulls` on every version and playbook; tags with a per-owner list; title
  search and tag filter on the playbook list. _Depends on: pull endpoint._
  _**Done** (`INSIGHTS_SPEC.md`). Pulls are counted for a GET that passed every check, 304
  included, in a transaction of their own that fails open. Counts only — the audit log stays a
  Phase 4 decision. Tags do not move `updated_at`, so tagging never reorders the list._
- 💡 **Structured run result** — the emitted script prints a machine-readable
  per-step summary (JSON trailer); cheap now, and the seed for the run beacon →
  telemetry → self-healing chain. _Depends on: compiler, pull endpoint._
  _**Human half done** (`RUN_REPORT_SPEC.md`, compiler v4): `[i/n]` progress per step, the step and
  exit code on failure, `done` on success, all on stderr. The beacon is still to decide._

> **MVP done here.** Phases 0–3 = a user can go prompt → version → working
> `curl … | bash` on Ubuntu & Alpine, public or private, with AI review.

## Phase 4 — Identity expansion & trust features ⏩

Right after MVP; small, high-value, mostly independent of each other.

- ✔ **OAuth login (GitHub → Google)** — `user_identities`, `state`+PKCE,
  verified-email-only auto-linking. _Depends on: JWT sessions._
  _**Done** (`OAUTH_SPEC.md`): both providers through `httpx-oauth`, the redirect lands on the
  frontend and the second factor applies; a new account gets a generated handle it may claim once
  (`POST /users/me/username`), and providers are connected and removed from settings._
- ⏩ **Personal Access Tokens (PAT)** — `api_tokens`; identity-based private
  pulls via `Authorization: Bearer`; composes with IP policy as AND.
  _Depends on: users, visibility/IP policy._
  _**Done** (`ACCESS_TOKENS_SPEC.md`) — with one deliberate change: the owner's token **or** the
  allow list opens a private playbook, and a deny rule beats both. "AND" would have made a token
  useless without an allow list, which is the case it exists for._
- ⏩ 💡 **Explain-this-script** — plain-English AI summary of a version (trust
  builder; pairs with the advisory validator). _Depends on: generation, versions._
- ⏩ 💡 **Version diff** — show step/context changes between two versions.
  _Depends on: immutable versioning._
- ⏩ 💡 **Dry-run / check mode** — compile a `--check` variant that reports intended
  changes without applying. _Depends on: compiler backends._
- ⏩ 💡 **Audit log** — who pulled which version, when. Unlocked once pulls are
  authenticated. _Depends on: PAT / visibility._
- ⏩ 💡 **Runtime OS auto-detection ("universal" playbook)** — emit a script that
  detects the OS at runtime and dispatches to apt/apk; removes the `os_target`
  friction. _Depends on: both compiler backends._
- ✔ **MFA / TOTP** — second factor for accounts; near-free given the OTP/Redis
  infra already built. _Depends on: users._
  _**Done** (`MFA_SPEC.md`): authenticator-app codes on both sign-ins, secrets sealed with
  `MFA_KEY`, ten single-use recovery codes._
  _Deliberately deferred past MVP (`AUTH_HARDENING.md` D20): `SessionIssuer` is
  already the seam a second factor slots into, so waiting costs nothing
  structurally. Real scope is enrollment + QR provisioning + recovery codes + a
  partial-auth state, and every recovery flow must then respect it._
- ⏩ 💡 **Bring-your-own API key / model choice** — users supply their own OpenAI
  key or pick a model; offloads generation cost (eases the cost-DoS pressure).
  _Depends on: generation._

## Phase 5 — Product depth 💡

Reusability and workflow features. Independent; pick by user demand.

- 💡 **Parameterized playbooks (templates)** — `{{ var }}` filled at generation/
  pull time (same "no secrets on public pull" rule). _Depends on: generation, pull._
- 💡 **Refine-by-chat** — "also install redis" → new version of an existing
  playbook. _Depends on: generation, versioning._
- 💡 **Inverse / rollback generation** — AI produces the undo/uninstall steps.
  _Depends on: generation._
- ✔ **Signed scripts** — sign emitted Bash (minisign/cosign) + a verify step;
  strong trust feature, pairs with private scripts. _Depends on: pull endpoint._
  _**Done** (`SIGNED_SCRIPTS_SPEC.md`): minisign signatures made on request with one platform key,
  verified by stock `minisign`; nothing stored, because Ed25519 is deterministic._
- 💡 **Tags / labels & search** — organize playbooks. _Depends on: playbooks._
- ✔ **Fork / clone / remix** — build on someone's playbook (marketplace
  precursor). _Depends on: playbooks, versioning._
  _**Done** (`FORK_SPEC.md`): from any version the caller may read into any workspace where they
  may create, re-gated under the target's rules; a fork of a private playbook starts private._
- 💡 **Per-account module/binary allowlist policies** — org admin restricts which
  modules/binaries are permitted. _Depends on: authorization policy._
- 💡 **Webhooks / public API** — programmatic playbook creation. _Depends on: PAT._
- 💡 **Lightweight run beacon** — script pings success/fail at the end; cheap
  precursor to full telemetry. _Depends on: pull endpoint._

## Phase 6 — Enterprise & scale 🔮

Larger investments; several gate on tenancy.

- 🔮 💡 **Multi-target compilation (steps as portable IR) — flagship bet** — compile
  the same validated, content-addressed IR to **Dockerfile, cloud-init/user-data,
  Ansible, systemd units**. The moat is **not** generation (commodity — any AI
  does that) but **determinism + cross-target equivalence + validate-once**: all
  targets provably describe the *same* desired state, inherit the *same* safety
  gate, and stay pinnable/auditable. The AI becomes one replaceable way to author
  IR. _Depends on: a rock-solid single (Bash) backend + validation. Don't start
  until the one-backend contract is proven._
  _**Bash, Dockerfile, cloud-init** (`COMPILE_TARGETS_SPEC.md`) **and Ansible**
  (`ANSIBLE_TARGET_SPEC.md`) are built, all from the same checked fragments._
- ✔ **SBOM + CVE scanning** — from `package` steps you know exactly what a
  playbook installs; cross-reference OSV / a vuln DB and flag known-vulnerable
  packages. Sibling of the advisory validator / AI-antivirus.
  _Depends on: package module, advisory validator._
  _**Done** (`VULNERABILITIES_SPEC.md`): machines report the source package and version they
  installed, `scan-packages` looks them up in OSV, the Machines tab shows fixable advisories._
- 🔮 **Multi-tenancy (orgs/teams)** — shared-schema + `tenant_id`; backfill
  personal tenants; CAS stays global. _Depends on: the single-authz-policy seam._
  _**Done** (`WORKSPACES_SPEC.md`): `workspace_id` on playbooks, four fixed roles, email
  invitations; machine tokens and the pull audit (`MACHINES_SPEC.md`); workspace policies, link limits and
  the activity log (`POLICIES_SPEC.md`); the rest of the
  organisations wave is planned in `ORGS_WAVE.md`._
- 🔮 **SSO / SAML** — enterprise login. _Depends on: tenancy._
- 🔮 **CLI client + private endpoints** — log in via CLI; lock endpoints behind
  it (successor to public pull). _Depends on: PAT._
- 🔮 **Transactional email provider** — move OTP mail off Gmail SMTP to
  SES/Resend/Postmark + SPF/DKIM/DMARC (before real usage). _Depends on: email OTP._
- 🔮 **Fully-passwordless consolidation** — drop `password_hash`, keep OAuth +
  OTP. _Depends on: proven email deliverability._
- 🔮 **Authenticated secret delivery** — real secret injection once pull is
  private. _Depends on: PAT / private pull._
- 🔮 **Compiled-artifact audit history** — a second row per version when the
  compiler changes, keyed by `(version, compiler_version)`.
  _Superseded in part: `compiled_scripts` shipped in Phase 2, keyed on `version_id` alone and
  written once. What remains for later is the **history** — keeping the output of an older
  compiler beside a newer one. A pinned URL deliberately keeps serving the row it was published
  with, so this buys an audit trail rather than a behaviour change._
- ✔ **Scheduled pulls / drift detection** — re-run to keep target in desired
  state. _Depends on: pull endpoint, run beacon._
  _**Check built** (`DRIFT_SPEC.md`): `SCRIPTSH_CHECK=1` makes the served script report what would
  change without changing it; scheduling stays the user's cron._

## Phase 7 — Data engineering & advanced AI 🔮 (diploma capstone)

The "enterprise-level" / thesis extensions.

- 🔮 **Streaming telemetry** — Kafka + ClickHouse for real-time execution events
  (duration, success/fail). _Depends on: run beacon._
- 🔮 **ETL & fine-tuning** — Airflow/Dagster nightly exports, PII scrubbing,
  `.jsonl` datasets to fine-tune a local LLM. _Depends on: telemetry._
- 🔮 **pgvector + semantic search / RAG** over playbooks. _Depends on: playbooks._
- 🔮 **AI-antivirus (LangGraph)** — vector-proximity attack detection + sandbox
  detonation (strace). _Depends on: pgvector, advisory validator._
- 🔮 **Self-healing agents** — ingest failure logs → auto-generate fixed steps.
  _Depends on: telemetry, generation._
- 🔮 **Marketplace** — public catalog of vetted playbooks. _Depends on: OAuth,
  tags/search, signing, RAG._
  _**First half done** (`CATALOG_SPEC.md`): an opt-in public catalog with search, tags, OS,
  author and a 30-day popularity order; steps readable before running, forking from it. Not
  vetted - the advisory review is shown as advisory._

---

## Cross-phase dependency notes

- **The IR is the product's center of gravity, not the AI.** Steps are a
  validated, content-addressed intermediate representation; the AI is just one
  way to author them (hand-writing / importing IR is possible later). Every
  guarantee — dedup, pinning, cross-target equivalence, safety — lives on the IR
  + deterministic compilers. That is exactly what makes multi-target (Phase 6)
  defensible versus "ask an AI for a Dockerfile," which is a commodity.
- The **single authorization policy function** (Phase 0) is the spine for
  visibility, IP policy, PAT, per-account policies, and tenancy — build it first.
- The **versioning spine** (Phase 1) is what makes version diff, refine-by-chat,
  compiled-artifact caching, and audit meaningful.
- **PAT** (Phase 4) is the hinge: it unlocks audit log, the CLI, webhooks, and
  authenticated secret delivery.
- The **run beacon** (Phase 5) is the cheap seed that grows into full
  telemetry → ETL → self-healing (Phase 7).
