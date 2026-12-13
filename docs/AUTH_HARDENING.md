# script.sh — Auth & Security Hardening Spec

The implementation contract for closing the gaps in the password-baseline auth
slice. Audience: whoever implements it (human or agent).

Status: **slices 1–4 implemented and reviewed; 5–10 outstanding** (see §15).
Decisions taken in a design interview on **2026-08-04**.

Relationship to the other docs: [`DESIGN.md`](./DESIGN.md) remains the source of
truth for *how the system works*. This document is the delta that gets us there;
§17 lists the precise amendments DESIGN.md and
[`FEATURES.md`](./FEATURES.md) need, several of which contradict what they
currently say.

---

## 1. Standing constraints

1. **MVP-sized, but nothing expensive to reverse.** Multi-tenancy, orgs, SSO and
   MFA are explicitly *not* built now. What matters is that no decision here
   makes them costly later.
2. **Hexagonal layering holds.** Every new external dependency gets a **port** in
   `application/common/ports/`, an **adapter** in `infrastructure/`, and wiring in
   `core/di`. No `redis`, `httpx` or `smtplib` import anywhere in `domain/` or
   `application/`.
3. **Existing CLAUDE.md invariants are unchanged** unless §17 amends them
   explicitly.
4. Tests weight toward **boundaries and odd behaviour**, not happy paths (§14).

## 2. What was missing (gap analysis)

The password baseline shipped correct primitives with no surrounding machinery.

**Dead code — entity methods with no caller and no flow:**

| Exists | Never invoked | Consequence |
|---|---|---|
| `User.verify_email()`, `email_verified_at` | no verification flow | column is permanently NULL; anyone can register with someone else's address; DESIGN §7's "auto-link only on a verified email" rule is unimplementable |
| `User.change_password()` | no change or reset flow | a user who forgets their password is locked out permanently |
| `User.soft_delete()` | no endpoint | no way to leave the platform |
| `Cache` port, `redis_cache.py` | `redis` absent from `pyproject.toml` | the port has no importable adapter, so throttling, OTP and quota are all unbuildable |

**Session & auth:** no throttling anywhere — `/register` is the sharp one, being
unauthenticated and burning ~250 ms of bcrypt CPU per call (a cheap
CPU-exhaustion vector *and* unlimited account spam). No `kid`, so rotating
`JWT_SECRET_KEY` is a platform-wide logout. `refresh_tokens` grows without bound.
No session metadata, so "list and revoke my devices" is impossible. No breach
screening; minimum password is 8 bytes.

**HTTP/platform** — `presentation/api/middleware/` contains only `__init__.py`:
no security headers, no Host validation, no request-size limit, no request-id.
`/docs` and `/openapi.json` are open in every environment. The DB URL carries no
`sslmode`, so Postgres traffic is plaintext.

**Containers:** the Dockerfile runs as **root**; `AS base` is the only stage, so
`uv` and the whole build context ship in the runtime image; base images are
unpinned; Postgres publishes 5432 on all host interfaces; secrets arrive via
`environment:` and are readable through `docker inspect` and `/proc/1/environ`;
no `cap_drop`, `no-new-privileges`, read-only rootfs, resource limits, healthcheck
or restart policy; and one Postgres **superuser** owns the schema, runs migrations
*and* serves every request.

**Username as a public URI:** no reserved-name list (`admin`, `api`, `pull`,
`health` are all registrable), a pattern that permits `---` and leading hyphens
and all-digit handles, no confusable handling, no rename story, and `/pull/<id>`
already occupying the root namespace that `/<username>` would want.

## 3. Decision register

Each decision records what was chosen, why, and what was rejected. Referenced as
**D<n>** throughout.

### Infrastructure

**D1 — Redis lands now, full scope.** Add the dependency, a compose service, and
a working adapter behind the existing `Cache` port. *Why:* throttling, email
verification, password reset, the access-token denylist and the Phase-3 quota all
require it; without it four of the decisions below are unimplementable and the
rest sit on a half-built layer.

**D15 — Secrets arrive as files, not environment variables.** Compose `secrets:`
mounts them under `/run/secrets/`; pydantic-settings reads them via
`secrets_dir`, which is a one-line config change. *Why:* environment variables
are visible in `docker inspect`, `/proc/1/environ`, crash dumps and every child
process. *Rejected:* `env_file:`, which relocates the secret without protecting
it.

**D16 — Split database roles.** `monolith_owner` (not a superuser; `DEPLOY_SPEC.md` P14) owns the schema and runs
Alembic; `monolith_app` holds only DML on the tables it needs.
`ALTER DEFAULT PRIVILEGES` keeps grants automatic as tables are added. *Why:* the
official `postgres` image creates `POSTGRES_USER` as a **superuser**, so the API
currently holds full cluster authority — every other control added here has a
single bypass sitting behind it. This downgrades a SQL-injection or container
compromise from "schema dropped, everything exfiltrated" to "bounded to granted
DML".

### Verification & registration

**D2 — Verification gates capabilities, not login.** `/register` still returns a
session; a verification email goes out. `email_verified_at` gates OAuth
auto-linking (already required by DESIGN §7), holding a public profile, and
publishing a public playbook. *Why:* no dead-end account states, and email
delivery never becomes a signup outage — which matters especially on the Gmail
SMTP stopgap. *Rejected:* a hard gate, which puts the stopgap SMTP account on the
critical path of every signup.

**D3 — `/register` keeps its 409, mitigated by throttling.** *Why:* returning a
session on register (D2) makes blindness impossible — on a duplicate address
there is no user to issue a session for, so blindness would require fabricating
one. GitHub and Google make the same trade. Because `/login` stays blind, the
oracle reveals only that an address is registered, never that it is crackable.

### Throttling

**D4 — Layered per-IP *and* per-account limits with progressive backoff.**
`/login` is limited on both axes; `/register` and `/refresh` per-IP. Trips return
**429** with `Retry-After`. *Why:* per-IP alone is defeated outright by a
distributed botnet (every IP gets a fresh budget); per-account alone lets one host
walk thousands of accounts. Backoff rather than hard lockout, because hard
lockout is a DoS primitive — anyone who knows your address could lock you out on
demand. Requires resolving the real client IP from Traefik's **trusted**
`X-Forwarded-For` (§11), which `assert_can_pull` will reuse verbatim later.

**D5 — Redis down: fail closed on `/login` and `/register`, open on `/refresh`.**
*Why:* if the brute-forceable endpoints served unprotected, knocking Redis over
*would be* the brute-force exploit. `/refresh` stays open because it already
requires possession of a valid rotating token with replay detection, so the
throttle adds little — and this keeps live sessions alive through a Redis blip
instead of causing a mass logout. *Rejected:* fail-closed everywhere, which turns
a cache outage into a total outage once the 15-minute access TTL lapses.

### Account lifecycle

**D6 — Reactivation is triggered by a login attempt and delivered by email.**
Submitting a deactivated account's address to `/login` returns the **identical
blind 401**, and as a side effect sends a reactivation email to the real mailbox
owner. The link restores the account. *Why:* nothing leaks to an attacker — the
response is byte-identical and the mail reaches only the owner — and it works
even if the password was forgotten. **Non-negotiable:** a per-address send
cooldown (§8), or any stranger who knows a deactivated address has an
email-bombing primitive aimed at that mailbox.

**D7 — 30-day grace, then hard `DELETE`.** `deleted_at` is the deactivation
timestamp; the purge job removes the row at `deleted_at + 30 days`.

**D8 — A departing user's non-private playbooks detach to a ghost account;
private ones cascade.** *Why:* erasure obligations cover *personal data*; a
compiled Bash playbook is not personal data, and third parties' CI should not
break because an author left. Private playbooks are the exception — their title
and context are free text the departing user authored and nobody else pulls them,
so they are erased with the row.

*Corrected (Playbooks/CAS slice).* This paragraph previously said "public
published **versions**" and "this is **not** the ghost-user model", and both were
wrong about §4 of this same document, which already mandates a seeded system user
with `password_hash IS NULL` and a reserved handle — that *is* the ghost-user
model. Ownership lives on `playbooks.user_id`, not on a version, so what moves is
the **playbook**. The departing user's own row is still genuinely hard-deleted;
what survives is their content, under a separate account that is nobody. The
detach predicate is the **complement of private** rather than an equality on
public, so the two branches partition every row the user owns whatever value the
column holds — see `DESIGN.md` §7.

**D9 — A dedicated entrypoint, triggered externally.**
`python -m src.app.jobs purge-accounts` (and `prune-tokens`), invoked by a systemd
timer / compose profile / K8s CronJob, guarded by a Postgres advisory lock. *Why:*
the logic stays a normal use case in the application layer — unit-testable, no SQL
duplication — and it cannot duplicate work across API replicas. *Rejected:*
APScheduler in-process (runs in every replica, actively fights the multi-replica
future); pg_cron (moves domain logic into SQL, and `postgres:17-alpine` doesn't
ship it).

### Username & public identity

**D10 — The public profile URI is `/u/<username>`.** *Why:* `/pull/<version_id>`
already occupies root and DESIGN pins it there. A bare-root handle would mortgage
the entire root namespace permanently, requiring a forever-maintained blocklist,
and shipping a new top-level route could break a live user's profile link. The
API surface is `GET /api/v1/users/{username}` regardless; `/u/` is the shareable
frontend route the reserved list must protect.

**D11 — Username is mandatory at password signup, auto-generated for OAuth/OTP.**
The column stays nullable in the DB, as DESIGN §3 pins, but every creation path
populates it.

**D12 — No renames.** A claimed handle is frozen forever.

**D21 — "Claim" is distinct from "rename".** A one-time change is permitted *only*
while the handle is still system-generated. *Why:* this is coherent rather than a
loophole — a generated handle was never a public identity anyone linked to, so the
impersonation and retirement concerns behind D12 don't apply to it. Without this,
D11 and D12 together would freeze every future OAuth user into a permanent
`user-a3f9k2` public URL.

**D13 — Purged handles are retired permanently.** Because D7 hard-deletes the row
that would otherwise hold the reservation, this needs a `retired_usernames`
table. *Why:* consistent with D12 and with security-first — nobody ever inherits a
departed user's identity, along with every link that pointed at it.

### Sessions & tokens

**D14 — Frontend is same-origin behind Traefik** (`script.sh` +
`script.sh/api/v1`). Consequence: **no CORS configuration, no CSRF token**, and
`SameSite=Strict` stays. This is the bet DESIGN §7 already makes. (Worth
recording: subdomains would have been nearly as cheap, since `SameSite` keys on
the registrable domain, not the origin — `app.` and `api.` are cross-*origin* but
same-*site*, so only CORS would have been owed. A fully separate domain is the
only shape that forfeits SameSite and requires a double-submit token.)
*Amended (D27):* Console is exactly that shape - a second client on `console.` that calls the API
cross-origin, same-site, with the refresh cookie - so `CORS_ALLOWED_ORIGINS` is no longer empty by
design and must list `CONSOLE_BASE_URL`; `SameSite=Strict` still holds and still needs no CSRF token.

**D17 — Access tokens are revocable before `exp`, via a Redis `jti` denylist**, on
logout, logout-all and password-change. *Why:* the marginal cost is near zero —
`get_current_user` already makes a DB round-trip per request — and password-change
in particular means "cut off whoever has my session, now", which today silently
doesn't happen for 15 minutes. **Note:** deactivation is *already* instant,
because `get_current_user` re-reads the user and `_fetch_active` filters
`deleted_at`; the residual window only ever affected logout and password-change.

**D18 — `kid` in the JWT header plus a keyring.** Sign with the primary key,
accept any key in the ring during rollover. *Why:* without it, emergency rotation
*is* a platform-wide logout, and that cost is precisely why teams quietly never
rotate. `JWT_SECRET_KEY` keeps working as a single-key ring so existing
deployments don't break.

**D19 — Session metadata + list/revoke; structured audit log; breach screening.**
`refresh_tokens` gains `user_agent`, `created_ip`, `last_used_at`, with
`GET`/`DELETE /api/v1/auth/sessions`. Auth events are emitted as **structured JSON
to stdout** (D19a) — no schema, no write on the auth path, and when companies
demand queryable in-product audit the event shapes already exist. HIBP
k-anonymity screening on register and password-change, with the minimum raised
above 8 bytes; NIST 800-63B prefers breach screening to composition rules.
*Rejected for the audit sink:* a `security_events` table, which would add a DB
write to every **failed** login — exactly the traffic an attacker floods.

**D22 — Re-authentication for what a stolen access token must not be able to do** (audit
W2). Connecting a provider (`link/start`), enrolling a second factor (`mfa/setup`), removing a
sign-in method (`DELETE /users/me/identities/{p}`) and creating a personal access token ask for
proof in the same request: the **current password** (the proof `ChangePassword` and
`DeactivateAccount` already ask for, body field `password`), or for an account **without a
password** a `code` - a current authenticator or recovery code when two-factor is on, else a
sign-in code mailed by `/auth/otp/request`. Nothing sent is `403 reauthentication_required`
(a client asks); a wrong proof is `401 invalid_credentials` and counts as a failure of the
account (D4a), so a thief gets five guesses per address, not unlimited ones. Gated at the *start*
of an OAuth link, not the finish, which comes back from the provider with nothing of the user's;
at `setup`, not `enable`, which needs the secret only `setup` shows; `disable` and
`recovery-codes` already cost a fresh second factor (M7) and now also a throttle (M11). One service,
`Reauthentication`, so there is one mechanism. *Rejected:* an `auth_time` claim ("signed in
within ten minutes"): it proves the session is young, not that its holder is the owner, and the
audit's own scenario is a token stolen minutes after sign-in.

**D23 — The first proof of an address removes what was set up before it** (audit W1).
Registering never proves the address (D2), so whoever registered it may not own it. Linking a
provider needs a verified address (`403 email_unverified`, `OAUTH_SPEC.md` O13), and the first time
an address becomes verified - by the verification link, by an emailed sign-in code, or by a
password reset - `FirstVerification` removes the linked identities, revokes the personal access
tokens and deletes any second factor enrolled before the proof (M8 amended). Proven by an **emailed
code**, the password is cleared as well and every session ends: the person has just shown they do
not need it. Proven by a **link**, the password and sessions stay: the registrant and the owner
cannot be told apart, and ending them would punish everyone who registers honestly and clicks the
mail. *Residual:* a victim who verifies by link keeps the attacker's password until a password reset,
which ends every session and token. *Rejected:* refusing every capability until verified (D2's
reason stands).

**D24 — Credentials that outlive a session.** A password **reset** revokes every personal access
token (W10): it arrives unauthenticated, usually because the account is thought compromised, and a
token outlives every session. A password **change** does not: it needs the current password, which a
thief of an access token lacks (D22 keeps one from minting a token), and revoking would break the
owner's pipelines at every routine rotation. The per-account access-token cutoff written by
`revoke_all_for` is now **read** (W3): `get_current_user` and the session probe refuse a token whose
`iat` precedes it (`TokenDenylist.refuses`, failing open like the jti check; the cutoff is floored to
the whole second `iat` has). Logout-everywhere writes it too. *Not done:* the refresh-replay branch
still writes no cutoff.

**D4a — The per-account block is per account and address, plus a looser cap** (audit W6, W7, AV-9).
D4's own rationale says backoff exists so that knowing an address cannot lock its owner out; the
per-account block, capped at 15 minutes and refreshed by five wrong passwords, was exactly that
lockout. Failures are now counted per **(account, address)** - five of them block that address -
and per account across addresses at `LOGIN_MAX_GLOBAL_ACCOUNT_FAILURES` (default 50 per window), the
number a guess spread over many addresses meets. Unknown addresses are counted identically, so the
`429` still reveals nothing. A correct credential resets the account's overall count and its own
address's. *Why not "verify the password before applying the block":* a correct guess would then
pass during a block, so the block would stop limiting guesses at all (every request would be an
unthrottled guess, bounded only by the per-IP window, and the 429-versus-success answer would be an
oracle). *Residual:* a botnet of ~10 addresses holds the global cap for a while; that is the price of
having a per-account bound on distributed guessing. Emailed codes (OTP_SPEC D5 amended): a re-issued
code **keeps the tries spent on the one it replaces**, and wrong guesses are also counted per account
across codes - `LOGIN_CODE_MAX_FAILURES` (20) per `LOGIN_CODE_FAILURE_WINDOW_SECONDS` (a day), after
which no code redeems until the window ends; the password and a provider still sign in.

**D25 — A provider's key is sealed for its endpoint** (audit W5). Changing a provider's
`base_url` needs `api_key` in the same request (`422 ai_key_required`); new seals bind the id, the
kind and the base URL into the AES-GCM associated data (`bound_sealing_context`). Rows sealed before
(id only) still open and are re-sealed the next time their key is sent - no migration; a row whose
address is changed behind the application's back no longer opens when it was sealed bound.

**D26 — `Cache-Control: no-store` on `/api/*`** (audit W12): the security-headers middleware sets it
unless the route sets its own (modules, signing key, `/pull` and the assistant stream do).

**D27 - Console handoff** (`ORGANIZATIONS_SPEC` r5 D20, D21, §8.8). Console is a second client of the
same API on a sibling host, and a person moves from the app to it in the same browser, so the
cookie jar is shared (the refresh cookie is host-only on the API host). What a handoff adds is the
organisation the person was looking at and a proof that the code goes no further than the browser
that asked for it.

- `POST /auth/handoff {organization_id?}` needs the access token **and** this browser's live
  refresh cookie of the same user (it decodes, names an unrevoked, unexpired row, and belongs to
  the access token's user; otherwise the usual `401 invalid_refresh_token`), so a script that lifted
  an access token cannot mint one. `organization_id` must be a live organisation the caller is in
  (`404 organization_not_found`). Limited per person, 10 a minute (`HANDOFF_RATE_LIMIT_PER_USER`,
  key `handoff:user:<id>`), failing **closed**. Unset `CONSOLE_BASE_URL`: `503 console_unavailable`.
- The code is 256 bits from `OneTimeTokens` (`TokenPurpose.CONSOLE_HANDOFF`, hash stored, `GETDEL`,
  60 s). Its subject is `user_id:refresh_jti:organization_id|-:sha256(binding)`.
- **Browser binding.** The same response sets `handoff_binding`: 32 random bytes, base64url,
  `HttpOnly`, `Secure` as the refresh cookie, `SameSite=Strict`, `Path=/api/v1/auth/handoff`,
  `Max-Age=60`, `Domain` as the refresh cookie. Script on the app origin can mint a code but cannot
  read the binding, so it cannot take the session to another machine. A second mint overwrites the
  cookie and so kills the first code.
- `POST /auth/handoff/exchange {code}` is anonymous and **clears `handoff_binding` on every
  outcome**. Without the cookie: `401 invalid_handoff_code`, **the code is not consumed** (it is
  useless without its binding, and the real browser's next try still works). Otherwise the code is
  consumed, then the hash of the cookie is compared with the subject's in constant time
  (`hmac.compare_digest`); unequal is the same `401`, with the code spent. The user must still load
  (`deleted_at` filter) and the source refresh row must still be live, else the same `401`.
- **Mismatch guard.** A refresh cookie of a live session of **another** user in this request is
  `409 handoff_account_mismatch` and nothing changes (login CSRF: an attacker's code carries no
  attacker binding, and this is the second barrier).
- **Session.** The source row's own cookie is rotated exactly as `RefreshSession` does (conditional
  `UPDATE ... RETURNING`, the browser ends with one live row); any other state gets a new refresh
  row from `SessionIssuer`. The access token and the cookie come back as for a sign-in, with
  `organization_id`, which is a hint: Console re-reads permissions through the API.
- **No MFA re-ask.** A refresh row exists only after `SecondFactor.sign_in`, and the handoff stays
  inside the browser that holds it, so it carries exactly the authority `/auth/refresh` already
  grants (`RefreshSession`). Asking again would add a prompt and no barrier.
- The code travels in the URL **fragment** (`{CONSOLE_BASE_URL}/handoff#code=...&org=...`), which
  never reaches a server log or a `Referer`; it is in no log line here either. The structured events
  `auth.handoff_issued` and `auth.handoff` name the user and the organisation only.
- *Known limit:* the source row is part of the code, so a refresh of that session in the app or
  another tab between mint and exchange (a rotation) ends it with `401 invalid_handoff_code`; the
  page mints again.

**D20 — MFA/TOTP deferred.** `SessionIssuer` is already the correct seam to insert
a second factor, so deferring costs nothing structurally. FEATURES.md Phase 4
keeps it. **Built** 2026-10-31 (`MFA_SPEC.md`), through `SecondFactor.sign_in` beside
`SessionIssuer`.

## 4. Data model changes

```sql
-- One-time-claim marker (D21). NULL = handle is still system-generated and may be
-- claimed once; non-NULL = frozen forever.
ALTER TABLE users ADD COLUMN username_claimed_at timestamptz;

-- Session metadata (D19).
ALTER TABLE refresh_tokens ADD COLUMN user_agent  text;
ALTER TABLE refresh_tokens ADD COLUMN created_ip  inet;
ALTER TABLE refresh_tokens ADD COLUMN last_used_at timestamptz;

-- REQUIRED by D7: the FK currently has no ondelete, so it defaults to NO ACTION
-- and a hard DELETE of any user holding token rows fails on a FK violation.
ALTER TABLE refresh_tokens DROP CONSTRAINT fk_refresh_tokens_user_id_users;
ALTER TABLE refresh_tokens ADD  CONSTRAINT fk_refresh_tokens_user_id_users
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE;

-- Drives the prune sweep (D9).
CREATE INDEX ix_refresh_tokens_expires_at ON refresh_tokens(expires_at);

-- Finds purge candidates without a full scan (D7).
CREATE INDEX ix_users_deleted_at ON users(deleted_at) WHERE deleted_at IS NOT NULL;

-- Holds handle reservations after the user row is gone (D13).
CREATE TABLE retired_usernames (
    username   varchar(50) PRIMARY KEY,
    retired_at timestamptz NOT NULL DEFAULT now()
);
```

**Uniqueness spans two tables.** A handle is available only if it is absent from
*both* `users.username` and `retired_usernames`, and absent from the reserved list
(§9). No single DB constraint expresses that, so the application checks all three
and the two unique indexes remain the backstop for races — the same
pre-check-plus-constraint-translation pattern `SqlAlchemyUserRepository` already
uses.

**System owner (D8).** A migration seeds one system user to be the detach target.
It has `password_hash IS NULL`, so the existing `user.password_hash is None` branch
in `AuthenticateUser` already makes it unauthenticatable. Its handle goes in the
reserved list. *Built in the Playbooks/CAS slice*, together with the detach step it
exists for: handle `ghost`, a `.invalid` address, `deleted_at` permanently `NULL` so
the purge cannot eat its own detach target, and looked up **by username** rather than
by id, because the fixtures that truncate `users` with `RESTART IDENTITY` make a
`bigserial` id unstable across environments.

## 5. Settings additions

All via pydantic-settings, following the existing nested-`BaseSettings` shape.

| Group | Keys |
|---|---|
| Redis | `REDIS_URL` (required once D5 is fail-closed) |
| Throttle | `LOGIN_RATE_LIMIT_PER_IP`, `LOGIN_RATE_LIMIT_PER_ACCOUNT`, `REGISTER_RATE_LIMIT_PER_IP`, `REFRESH_RATE_LIMIT_PER_IP`, `RATE_LIMIT_BACKOFF_BASE_SECONDS`, `RATE_LIMIT_BACKOFF_MAX_SECONDS` |
| Email | `EMAIL_BACKEND` (`smtp`\|`console`), `SMTP_HOST/PORT/USER/PASSWORD`, `EMAIL_FROM` |
| Token TTLs | `EMAIL_VERIFICATION_TTL_SECONDS` (86400), `PASSWORD_RESET_TTL_SECONDS` (3600), `REACTIVATION_TTL_SECONDS` (86400), `REACTIVATION_SEND_COOLDOWN_SECONDS` (900) |
| Lifecycle | `ACCOUNT_GRACE_PERIOD_DAYS` (30) |
| JWT keyring | `JWT_KEYS` (`kid:secret` pairs), `JWT_ACTIVE_KID`; `JWT_SECRET_KEY` still accepted as a single-key ring |
| Platform | `ALLOWED_HOSTS`, `ENABLE_API_DOCS` (default **false**), `MAX_REQUEST_BYTES`, `TRUSTED_PROXY_HOPS` |
| Console (D27) | `CONSOLE_BASE_URL` (bare origin, unset by default; when set it must also be in `CORS_ALLOWED_ORIGINS` or startup fails), `HANDOFF_RATE_LIMIT_PER_USER` (10), `HANDOFF_RATE_LIMIT_WINDOW_SECONDS` (60) |
| Database | `POSTGRES_SSLMODE`; separate migrator credentials used only by Alembic |
| Breach check | `HIBP_ENABLED`, `HIBP_TIMEOUT_SECONDS` |

`SecuritySettings` keeps its "no default, crash on missing" discipline for
signing material. The existing `_access_must_expire_before_refresh` validator
stays; add one asserting the active `kid` is present in the ring.

## 6. API surface

**New**

| Method | Path | Notes |
|---|---|---|
| `POST` | `/api/v1/auth/verify-email/request` | authenticated; 202; throttled |
| `POST` | `/api/v1/auth/verify-email/confirm` | `{token}` → 204; stamps `email_verified_at` |
| `POST` | `/api/v1/auth/password/forgot` | `{email}` → **always 202**, blind |
| `POST` | `/api/v1/auth/password/reset` | `{token, new_password}` → 204; revokes all sessions |
| `POST` | `/api/v1/auth/password/change` | authenticated, `{current_password, new_password}` → 204; revokes all sessions + denylists the presenting access token |
| `POST` | `/api/v1/auth/reactivate/confirm` | `{token}` → 204; clears `deleted_at` |
| `GET` | `/api/v1/auth/sessions` | authenticated; lists `jti`, UA, IP, issued/last-used |
| `DELETE` | `/api/v1/auth/sessions/{jti}` | authenticated; ownership via `assert_can_access` |
| `POST` | `/api/v1/users/me/deactivate` | authenticated, `{password}` → 204; revokes all sessions |
| `POST` | `/api/v1/users/me/username` | authenticated; the **one-time claim** (D21); 409 once claimed |
| `POST` | `/api/v1/auth/handoff` | access token **and** refresh cookie of the same user (D27); `{organization_id?}` -> `{code, expires_in, url}` + `Set-Cookie handoff_binding`; `429`, `503 console_unavailable` / `handoff_unavailable` |
| `POST` | `/api/v1/auth/handoff/exchange` | anonymous, needs the `handoff_binding` cookie (D27); `{code}` -> session + refresh cookie + `organization_id`; `401 invalid_handoff_code`, `409 handoff_account_mismatch`; clears the binding cookie on every outcome |
| `GET` | `/api/v1/users/{username}` | public projection: **username + join date only** — never email, never `email_verified_at` |

**Changed**

- `POST /auth/register` — `username` now required; sends verification mail; throttled per-IP; fail-closed on Redis down.
- `POST /auth/login` — throttled on both axes; fail-closed; fires the D6 reactivation mail as a side effect.
- `POST /auth/logout`, `/auth/logout-all` — additionally denylist the presenting access token (D17).

### The D6 lookup, stated precisely

`AuthenticateUser` continues to use the **active-only** `get_by_email` for the
credential decision, so a deactivated user can never obtain a session. The
reactivation side effect uses a **separate, side-effect-only** repository read
that includes deactivated rows. This is why DESIGN §3's invariant must be
reworded (§17): the guarantee is "no soft-deleted user may obtain a session", not
"no query may ever see a soft-deleted row". The extra read happens only on the
failure path, and the 401 response is byte-identical either way.

## 7. Ports and adapters

| Port (`application/common/ports/`) | Adapter (`infrastructure/`) |
|---|---|
| `rate_limiter.py` | `cache/redis_rate_limiter.py` |
| `token_denylist.py` | `cache/redis_token_denylist.py` |
| `one_time_token.py` (verification / reset / reactivation) | `cache/redis_one_time_token.py` |
| `email_sender.py` *(exists)* | `email/smtp_email_sender.py` + `email/console_email_sender.py` for dev/test |
| `breach_checker.py` | `external/hibp_breach_checker.py` |
| `audit_log.py` | `logging/structured_audit_log.py` |
| `clock.py` *(optional)* | — needed only if purge tests want injected time |

New use cases in `application/users/use_cases/`: `request_email_verification`,
`confirm_email_verification`, `request_password_reset`, `reset_password`,
`change_password`, `deactivate_account`, `confirm_reactivation`, `list_sessions`,
`revoke_session`, `claim_username`, `get_public_profile`. Purge and prune live in
`application/jobs/`, with the CLI shim at `src/app/jobs/__main__.py`.

Everything is wired explicitly in `core/di/providers.py`, matching the existing
"construct by hand, don't introspect" note in that module.

## 8. Redis keyspace

```
rl:login:ip:<ip>              sliding-window counter
rl:login:acct:<email_sha256>  sliding-window counter
rl:register:ip:<ip>           sliding-window counter
rl:refresh:ip:<ip>            sliding-window counter
bkoff:login:acct:<email_sha256>  next-allowed timestamp (progressive backoff)
deny:at:<jti>                 access-token denylist; TTL = token's remaining life
ott:verify:<token_sha256>     -> user_id
ott:reset:<token_sha256>      -> user_id
ott:react:<token_sha256>      -> user_id
ott:handoff:<code_sha256>     -> user_id:refresh_jti:organization_id|-:binding_sha256   (60 s, D27)
handoff:user:<user_id>        sliding-window counter (10 a minute, fails closed, D27)
cool:react:<email_sha256>     reactivation send cooldown (D6)
```

Two rules, both load-bearing:

- **Tokens are stored hashed.** Generate 32 bytes from `secrets.token_urlsafe`,
  mail the plaintext, persist only `sha256`. A Redis dump then leaks no usable
  token.
- **Single-use is atomic.** Consume with `GETDEL`, never `GET` then `DEL` — the
  same read-then-write hazard the refresh-token `revoke()` already avoids with a
  conditional `UPDATE`.

Email addresses are hashed in keys rather than embedded, so raw PII never lands
in Redis keyspace or `MONITOR` output.

## 9. Username policy

**Pattern.** 3–50 chars, lowercase, starts and ends alphanumeric, no doubled
separators:

```
^[a-z0-9](?:[a-z0-9]|[_-](?![_-]))*[a-z0-9]$
```

**Additional rejections:**
- all-digit handles (`^\d+$`) — they collide with numeric-id style lookups.
- anything in the reserved list.
- present in `users.username` or `retired_usernames`.

**Confusables.** Store a `confusable_skeleton` alongside the handle with a unique
index, computed by a small, documented, tested mapping (`0↔o`, `1↔l↔i`, `5↔s`,
`2↔z`). Deliberately **not** included: multi-character folds like `rn→m`, which
reject too many legitimate names. Full UTS #39 is out of scope; the pattern is
ASCII-only, so the entire non-ASCII homoglyph class is already excluded.

**Reserved list** (protects both `/u/<name>` and every current or plausible root
route): `admin`, `administrator`, `api`, `auth`, `login`, `logout`, `register`,
`signup`, `signin`, `me`, `self`, `user`, `users`, `u`, `pull`, `playbook`,
`playbooks`, `step`, `steps`, `health`, `healthz`, `status`, `docs`, `redoc`,
`openapi`, `static`, `assets`, `public`, `settings`, `account`, `billing`,
`pricing`, `support`, `help`, `about`, `terms`, `privacy`, `security`, `legal`,
`blog`, `news`, `root`, `system`, `script-sh`, `scriptsh`, `official`, `staff`,
`mod`, `moderator`, `null`, `undefined`, `true`, `false`, `new`, `edit`, `delete`,
`create`, `search`, `explore`, `feed`, `notifications`, `messages`, `invite`,
`oauth`, `callback`, `webhook`, `webhooks`, `cdn`, `img`, `images`, `css`, `js`,
`favicon`, `robots`, `sitemap`, `well-known`.

Keep it as a sorted frozenset in `domain/users/` with a test asserting every
mounted route prefix appears in it — so adding a root route without reserving it
fails CI rather than colliding with a live profile.

## 10. Job runner

`python -m src.app.jobs <command>`, sharing the app's DI container.

**`purge-accounts`** — for each user with `deleted_at < now() - grace`, batched,
one transaction per user:
1. reassign public published versions to the system owner (inert pre-Phase-1);
2. insert `username` into `retired_usernames` (D13);
3. `DELETE` the user row — cascading `refresh_tokens` and private content.

**`prune-tokens`** — delete `refresh_tokens` where
`expires_at < now() - interval '7 days'`, batched. The seven-day tail preserves a
short window for replay forensics; pruning to exactly `expires_at` would make an
expired-token replay indistinguishable from an unknown token.

Both wrap in `pg_try_advisory_lock` and **exit cleanly without running** if the
lock is held, so overlapping triggers are safe. Both are idempotent, log counts as
audit events, and are driven by injected time so tests don't sleep.

## 11. Platform & HTTP hardening

- **Security headers middleware** — HSTS (`max-age=31536000; includeSubDomains`,
  emitted only when TLS terminates upstream), `X-Content-Type-Options: nosniff`,
  `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, a minimal
  `Permissions-Policy`, and `Content-Security-Policy: default-src 'none';
  frame-ancestors 'none'` for API responses. **Note:** that CSP breaks Swagger UI,
  so it must relax when `ENABLE_API_DOCS` is on.
- **TrustedHostMiddleware** over `ALLOWED_HOSTS`.
- **Request-id middleware** — accept an inbound `X-Request-ID` or mint one, bind
  it to the logging context, echo it on the response. Every audit event carries it.
- **Body-size limit** at `MAX_REQUEST_BYTES`. Traefik should also cap this; do
  both, since the app must not depend on the proxy for its own safety.
- **Docs gated** — `docs_url`, `redoc_url` and `openapi_url` all `None` unless
  `ENABLE_API_DOCS`.
- **Client IP resolution** — one shared utility that walks
  `X-Forwarded-For` using `TRUSTED_PROXY_HOPS`, never trusting a
  client-supplied value and never falling back to the socket peer. D4 needs it
  now; `assert_can_pull` needs the identical function later, and DESIGN §7 already
  calls misconfiguring this a footgun that "silently allows everyone".
- **`sslmode`** on the database URL.

## 12. Container & compose

**Dockerfile** — real two-stage build:
- `builder`: `uv sync --frozen --no-dev` into `/app/.venv`.
- `runtime`: digest-pinned `python:3.14-slim`, `libpq5`, a non-root `app` user
  (uid 10001), copy the venv and `src/` only, then `USER app`. No `uv` in the
  runtime image. Pin the `uv` image by version **and** digest. Add `HEALTHCHECK`.

**Compose**
- `db` — stop publishing 5432 (a dev-only profile may bind `127.0.0.1:5432`),
  `no-new-privileges`, `cap_drop: [ALL]` plus the caps Postgres genuinely needs
  (`CHOWN`, `DAC_OVERRIDE`, `FOWNER`, `SETGID`, `SETUID`), an init script creating
  `monolith_app` with grants and `ALTER DEFAULT PRIVILEGES` (D16).
- `api` — `read_only: true` with a `tmpfs` for `/tmp`, `cap_drop: [ALL]`,
  `no-new-privileges`, `mem_limit`/`cpus`/`pids_limit`, healthcheck,
  `restart: unless-stopped`.
- `redis` — not published, password via secret. **Enable AOF**, because the
  denylist (D17) losing state on restart silently un-revokes tokens for up to the
  access TTL. One-time tokens are fine to lose — the user re-requests.
- `migrator` — one-shot service running Alembic as `monolith_migrator`.
- `traefik` — TLS termination plus explicit trusted-forwarded-headers config, which
  is what makes §11's IP resolution trustworthy.
- `secrets:` for JWT keys, both DB passwords, and the SMTP password (D15).
- All images pinned by digest.

**Two gotchas found while implementing this, both worth keeping:**

- **Secret files must be `0644`, inside a `0700` directory.** Compose bind-mounts a
  `file:`-backed secret with its *host* permissions, so `0600` owned by the developer's
  uid is unreadable to a container running as uid 10001. The directory mode is what keeps
  other host users out; the file mode only governs the container. `make secrets` enforces
  both.
- **Dropping `DAC_OVERRIDE` means even root cannot bypass file permissions.** This is the
  point of dropping it, but it makes the two facts above interact: a root-user container
  with `cap_drop: [ALL]` fails to read another uid's `0600` file *and* fails to write a
  volume owned by a different user. Redis therefore keeps `CHOWN`/`DAC_OVERRIDE`/`SETGID`/
  `SETUID` and runs through its own entrypoint, which chowns `/data` and then drops to the
  `redis` user itself.

## 13. Audit events

Structured JSON to stdout (D19a), one shape per event, each carrying
`request_id`, `client_ip`, `user_id` where known, and a UTC timestamp:

`user.registered`, `user.login_succeeded`, `user.login_failed`,
`user.login_throttled`, `email.verification_requested`, `email.verified`,
`password.reset_requested`, `password.reset_completed`, `password.changed`,
`session.refreshed`, `session.revoked`, `session.replay_detected`,
`account.deactivated`, `account.reactivation_requested`, `account.reactivated`,
`account.purged`, `username.claimed`, `auth.handoff_issued`, `auth.handoff` (D27; never the code or
the binding).

`session.replay_detected` replaces the current bare `logger.warning` in
`RefreshSession._handle_failed_revocation` — which is the only reason
`RefreshTokenReuseError` exists as a distinct type today.

**Never logged:** passwords, raw tokens, token hashes, or full email addresses in
event bodies (use the user id).

## 14. Testing

Weighted to boundaries and odd behaviour. Non-exhaustive, but these are required:

**Throttle** — exactly at the limit, limit + 1, backoff growth across successive
failures, window rollover, and Redis unreachable → 503 on `/login` and
`/register` but 200 on `/refresh` (D5).

**Reactivation (D6)** — the 401 body and headers are **identical** for unknown vs
deactivated addresses; the cooldown suppresses a second send; a deactivated user
with the *correct* password still cannot obtain a session.

**Purge (D7–D9)** — a user holding unrevoked refresh tokens hard-deletes cleanly
(the FK cascade — this fails today); the handle lands in `retired_usernames`;
re-registering a retired handle 409s; running the job twice is idempotent; a held
advisory lock makes it exit without acting.

**Username (D10–D13, D21)** — reserved words rejected; `a--b`, `-ab`, `ab_`
rejected; `12345` rejected; 2 and 51 chars rejected; confusable collision
rejected; claim succeeds once then 409s; a route prefix missing from the reserved
list fails the guard test.

**Denylist (D17)** — a token is rejected immediately after logout, and the entry
expires with the token's own remaining lifetime, not later.

**Keyring (D18)** — a token signed with a retired `kid` still verifies during
rollover; an unknown `kid` is rejected; a token with no `kid` is rejected;
`JWT_SECRET_KEY` alone still produces a working single-key ring.

**One-time tokens** — second use of a reset token 401s (atomic `GETDEL`); an
expired token 401s; a successful reset revokes every session.

**Verification (D2)** — `email_verified_at` stamps once and a second confirm does
not re-stamp; capability gates actually deny while it is NULL.

## 15. Implementation slices

Ordered by dependency. `make check` must pass at every boundary.

| # | Slice | Depends on |
|---|---|---|
| 1 | ✔ **Done** — Platform + container hardening (§11, §12) | — |
| 2 | ✔ **Done** — Redis, `RateLimiter`/`Cache` adapters, throttle, fail-closed policy | 1 |
| 3 | ✔ **Done** — JWT keyring (`kid`) + access-token denylist | 2 |
| 4 | ✔ **Done** — Email adapter + verification + password reset + change-password | 2 |
| 5 | ✔ **Done** (bar the claim endpoint, see below) — username policy, reserved list, `retired_usernames`, public profile | — |
| 6 | ✔ **Done** (bar the system-user seed, which slice 7 needs) — deactivate, reactivation-by-email | 4, 5 |
| 7 | ✔ **Done** — job runner: purge + token prune + advisory lock | 6 |
| 8 | ✔ **Done** — session metadata + list/revoke | 3 |
| 9 | Audit events + request-id + breach screening | 1 |
| 10 | Doc amendments (§17) | all |

Slice 1 is deliberately first and domain-free: it is the largest security win per
line changed, and it can ship while the rest is still being designed.

### Notes from implementing the throttle (slice 2)

- **The policy lives in the use cases**, with `client_ip` passed down from
  `resolve_client_ip`. A route dependency was rejected: it runs before the handler, so it
  cannot see whether the password was wrong, which is what progressive backoff needs.
  Splitting check from record would also mean two places deriving the same key.
- **Keys use the normalized `Email`**, hashed. Keying on the raw request string would let
  `A@B.com` and `a@b.com` occupy separate buckets and defeat the per-account limit.
- **Failures are recorded for addresses that do not exist.** If only real accounts
  accumulated failures, reaching a 429 would prove an address was registered — an
  enumeration oracle in exactly the place `verify_dummy()` exists to close.
- **`resolve_client_ip` returning `None` means two different things.** With no proxy
  configured it is a missing socket peer (a test transport), so the IP dimension is
  skipped; with `TRUSTED_PROXY_HOPS > 0` the configured proxy always sets the header, so
  its absence is a misconfiguration and the request is refused. Treating them alike would
  either break local runs or silently disable the limit in production.
- **Sorted-set members carry a random suffix.** Two hits in the same millisecond would
  otherwise collapse onto one member and the second would go uncounted.
- **`increment` sets its TTL on first write only.** Extending it on every hit would let a
  steady stream of attempts keep a block alive indefinitely.

### Notes from implementing slices 3 and 4

- **`UserRepository` had no `update()`**, and `to_domain()` returns a *detached* entity
  rather than a tracked row — so `user.change_password(...)` and `user.verify_email()` wrote
  nothing at all. Added, and it is a precondition for the account lifecycle in slice 6 too.
  This was not in the original spec.
- **Alembic disabled the application's loggers.** `fileConfig()` defaults to
  `disable_existing_loggers=True`, so any in-process migration silently switched off every
  logger already created — which is how the first mail-delivery tests came to fail. Now
  passed `False` explicitly.
- **Token purposes are namespaced** (`verify` / `reset`), so a verification link cannot be
  redeemed to set a password. Tested in both directions.
- **The new password is validated before the token is consumed**, or a typo would burn the
  user's only link.
- **A malformed *current* password on change-password answers 401, not 422.** It is simply
  wrong, and a different status from an ordinary mismatch would be an oracle.
- **The reset request is blind in three ways**: unknown address, malformed address and an
  account with no password all return 202 with an identical body.
- **The denylist check fails open** in the auth dependency (a Redis outage would otherwise
  take the whole API down), while revocation itself is best effort (a user must always be
  able to log out).

### Deviations from this document, recorded deliberately

- **Revoking a session does not go through `assert_can_access`,** which CLAUDE.md asks for.
  Ownership is a predicate in the `UPDATE` instead - `WHERE jti = :jti AND user_id = :uid
  AND revoked_at IS NULL` - which is the access check and the atomicity in one statement.
  Loading the row, asserting, then writing would reintroduce exactly the read-then-write
  race the refresh-token revocation is deliberately built to avoid, and would let a jti
  belonging to someone else be told apart from one that does not exist.

- **The reactivation mail is sent inline, which leaves a narrow timing signal.** The login
  response is byte-identical for a deactivated and an unknown address, but the deactivated
  path does one extra query and, on the first attempt per cooldown window, an SMTP send -
  so a patient attacker could distinguish them by latency. Accepted: the alternative is a
  fire-and-forget task, which would make delivery failures invisible and the tests racy,
  and the fact leaked is the weaker one (the address exists but cannot be used). Worth
  revisiting if a job queue ever exists.

- **The one-time claim endpoint (D21) was built with OAuth** (`OAUTH_SPEC.md` O9), the first
  path that creates an account without a chosen handle. Until then it would have been dead
  code, since password signup claims its handle at creation.

A review of slices 1–4 found these differences between the spec above and the code. The
code is right and the spec text is left as written, so the reasoning stays legible.

- **Per-account login control counts failures; it is not a second sliding window.** §8
  pins `rl:login:acct:<hash>` plus `bkoff:login:acct:<hash>`; the code uses
  `authn:login:fail:<hash>` and `authn:login:block:<hash>`, and §5's
  `LOGIN_RATE_LIMIT_PER_ACCOUNT` / `RATE_LIMIT_BACKOFF_*` became
  `LOGIN_MAX_ACCOUNT_FAILURES` / `LOGIN_BACKOFF_*`. Net effect: *successful* request volume
  against one address is bounded per-IP only. Accepted — the threat being bounded is
  guessing, and failures are what guessing produces.
- **A mail-dispatch limit was added** (`rl:email:ip:<ip>`, fail-closed) beyond D4's three
  endpoints. The per-address cooldown lives in the cache and fails open, so without this a
  Redis outage turned verification and reset into an unmetered way to mail a stranger.
- **`POSTGRES_SSLMODE` defaults to `prefer`,** which still accepts an unencrypted
  connection, so the default does not by itself close §2's plaintext gap. Deliberate: it
  keeps a local stack working. Deployments must set `require` or stronger.
- **The mailer's cooldown keys on user id, not `<email_sha256>`** as §8 specifies. Fine for
  these two flows, but D6's reactivation has no user in hand at that point and will need
  the address-keyed form.
- **`traefik` is not in the compose file** (§12). TLS termination and the trusted-hop
  configuration remain to be added; until then `TRUSTED_PROXY_HOPS` stays 0 and the socket
  peer is used.
- **`UserRepository.update()` writes `deleted_at`** and does not filter on it, so it can in
  principle resurrect a soft-deleted row. Intentional — D6's reactivation is exactly that
  write — but it means the "no soft-deleted user may obtain a session" invariant rests on
  the read path alone.

Known follow-ups that are tidying, not defects: the `try/except RedisError` translation is
repeated across the four cache adapters, the ASGI header scan across the three
middlewares, and the e2e helpers across the four e2e modules.

## 16. Flagged — not yet decided

1. **`MAX_EMAIL_LENGTH = 70`** (and `varchar(70)`, pinned in DESIGN §3) rejects
   legitimate addresses; RFC 5321 permits 254. Recommend raising to 254. Left
   alone pending a call, because it is a documented decision rather than an
   oversight.
2. **CI security gates** — recommend `pip-audit`, `bandit`, `gitleaks` and
   `trivy`, blocking on PRs except `trivy` (advisory initially). Confirm whether
   all four should start advisory.
3. **Redis AOF** for denylist durability (§12) — accepted as recommended, but it
   is a real durability/latency trade worth an explicit nod.
4. **Renaming a handle.** The frontend asked for `PATCH /api/v1/users/me` taking a
   `username` (B-09), which **D12 forbids** and which D21 permits only for a
   still-generated handle - a state no account reaches while username is mandatory at
   signup. So the endpoint is not built: with email, id and the timestamps all
   unwritable too, its body would be empty. Overturning D12 is a product call, not a
   gap. If it is taken, renaming must retire the old handle exactly as purging does,
   or the freed name is immediately claimable and inherits every link that pointed at
   it - and the rename itself then needs a limit, or retirement-by-rename becomes a
   way to squat the namespace.

## 17. Amendments required to the other docs

**`DESIGN.md`**
- **§3** — reword the soft-delete invariant. Current text ("every user read must
  filter `deleted_at IS NULL`") is contradicted by D6, which needs one
  side-effect-only read that sees deactivated rows. The real guarantee is **"no
  soft-deleted user may obtain a session."**
- **§3** — add `users.username_claimed_at`, the three `refresh_tokens` metadata
  columns, `ON DELETE CASCADE` on `refresh_tokens.user_id`, the two new indexes,
  and the `retired_usernames` table. Record that handle availability spans two
  tables plus the reserved list.
- **§3** — the "`UNIQUE(email)` + `deleted_at` means an admin hard-delete is
  required" note is now resolved by D7: the purge job frees the address after the
  grace period.
- **§7** — delete the "**Not yet, by decision**" paragraph. Both items it defers
  (login/refresh throttling, access-token revocation) now ship, per D4 and D17.
- **§7** — the blind-registration note ("waits for the email adapter") is now
  settled by D3: it stays 409 permanently, because D2 forecloses blindness.
- **§7** — add the keyring/`kid` rotation model (D18), the D6 reactivation flow,
  the D15 secrets mechanism, and the D16 role split.
- **§7** — record D14 explicitly, including *why* subdomains would not have
  required a CSRF token.
- **§11** — resolve "GDPR erasure over shared immutable CAS rows" with D7+D8.
  Keep the orphan-step GC item open; it is genuinely still open.

**`FEATURES.md`**
- Phase 1 — the JWT-sessions entry's "**Shipped without login throttling** and
  without access-token revocation" caveat is retired.
- Phase 3 — email OTP no longer "owns" the password throttle and the denylist;
  both move earlier. Add the account-lifecycle and username/profile work as
  🎯 MVP items with their dependencies.
- Phase 4 — MFA/TOTP stays, with a note that `SessionIssuer` is the seam (D20).

## 18. Security gap S8 - a tighter body cap on `/auth` (2026-11-27)

`BodySizeLimitMiddleware` takes `prefix_caps`, which only ever **tighten** the limit for every path under a
prefix (exact-path `overrides` still replace it). `/api/v1/auth/` is capped at **16 KiB**: the sign-in
routes take a few short fields, and the 1 MiB global limit let anonymous callers make each parse a megabyte
(AV-5). Over it is the usual `413 payload_too_large`. Test: `test_middleware.py`.
