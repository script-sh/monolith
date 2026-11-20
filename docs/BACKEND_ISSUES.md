# Backend conflicts, gaps & frontend-visible problems

Running log of things in `../monolith` that the frontend either cannot implement,
must work around, or that will bite later. Written from the frontend side while
planning `feature/basic-auth`.

**Nothing here is fixed by frontend code alone unless the "Frontend workaround"
row says so.** Items are ordered by severity, not by discovery.

Legend:

| Mark | Meaning |
|---|---|
| 🔴 | Blocker or data-loss/UX-breaking. Needs a backend change. |
| 🟠 | Real problem. Frontend can mitigate, but the mitigation is a workaround. |
| 🟡 | Inconsistency or gap. Costs frontend code, no user-visible breakage. |
| 🔵 | Constraint to respect, not a bug. Documented so nobody "fixes" it wrongly. |

Reviewed against monolith commit state as of 2026-08-04.

> ### Re-verified 2026-09-12 against the running monolith. Eleven of fourteen
> ### entries are CLOSED and are kept only as history.
>
> This document had drifted badly. It still described a backend that stopped
> existing in August, and a frontend spec written from it inherited an invented
> method name — `RefreshSession._handle_failed_revocation`, quoted in B-01 below
> and **present nowhere in `src/`**. The real method is `_reject_unrevocable`.
> That is the concrete cost of leaving a closed entry open, and the reason for
> this pass.
>
> **Still live: B-04 and B-11.** Everything else is marked ✅ with the file that
> closed it. Section "Frontend-visible contract dependencies" at the end is new:
> it records what the *current* backend does that the web client now depends on.

| Entry | Closed by |
|---|---|
| B-01 concurrent refresh | **partially** — `refresh_session.py:29` (`ROTATION_GRACE = 10s`), `:57` (`ROTATED` written in exactly one place), `:68-88`. A tab race now rejects the loser alone. The residual ask is narrower: see the note under B-01 |
| B-02 no `check-email` | `check_email.py` |
| B-03 no CORS middleware | `bootstrap.py:39-46` |
| B-05 no session probe | `get_session.py` — non-rotating, always 200 |
| B-06 three error shapes | `handlers.py:55-60` — one envelope, including 422 |
| B-07 no field pointer | `handlers.py:82-89` |
| B-08 unsettable `email_verified_at` | `verify_email.py` |
| B-09 nothing to write to | `change_password.py`, `account_lifecycle.py`, `manage_sessions.py` |
| B-10 no password reset | `reset_password.py` |
| B-12 no rate limiting | `auth_throttle.py` |
| B-13 `/health` outside `/api/v1` | not a defect; the frontend depends on it staying at the root |
| B-14 no generated client | `docs/openapi.json` is committed and CI-checked. **Caveat below** |
| **B-04** | **live** |
| **B-11** | **live** |

> **B-14 is closed but its premise is wrong for validation.** `openapi.json` is
> fine for request/response *shapes* and useless for *rules*: `RegisterRequest`
> declares `username` as `^[A-Za-z0-9_-]+$`, which admits `Admin`, `---`, and
> `12345`, all of which the domain layer rejects. `UserResponse.username` is
> declared nullable though registration requires it. A client generating
> validation from the schema would be both too lax and wrong.

---

## ✅ B-01 (CLOSED) — Concurrent refresh from two tabs logs the user out everywhere

**Where:** `src/app/application/users/use_cases/refresh_session.py`

```python
if not await self._refresh_tokens.revoke(claims.jti):
    await self._handle_failed_revocation(claims.jti, claims.user_id)
# _handle_failed_revocation: row exists → revoke_all_for_user(user_id) → RefreshTokenReuseError
```

**What happens.** The refresh cookie is shared by every tab in the browser
profile. Two tabs cold-loading at the same moment both `POST /auth/refresh` with
the *same* token:

```
t0  tab A ─▶ /auth/refresh  (jti=X)
t0  tab B ─▶ /auth/refresh  (jti=X)
t1  tab A: revoke(X) → true   → issues jti=Y, sets cookie
t1  tab B: revoke(X) → false  → row exists → REPLAY
t2  tab B: revoke_all_for_user() → kills X *and Y*
t3  both tabs: 401. user is logged out of every device.
```

The replay heuristic cannot distinguish "attacker replaying a stolen token" from
"one browser, two tabs, one cookie". `revoke_all_for_user` then destroys the
*legitimate* session that tab A had just successfully minted one millisecond
earlier.

**Probability:** high. Triggered by ⌘-click, "restore previous session" on
browser start, a duplicated tab, or any two windows on the app.

**Frontend workaround (planned, in `feature/basic-auth`):** single-flight the
refresh across tabs with the Web Locks API plus an in-page promise cache — see
`ARCHITECTURE.md` § Session. Serializing the calls is sufficient, because the
second caller's request will then carry the *rotated* cookie:

```ts
await navigator.locks.request('auth-refresh', async () => { /* one refresh */ })
```

**Why that is not a fix.**
- Web Locks are scoped to one browser profile. Two profiles, or a browser plus a
  `curl`/CLI client sharing an exported token, still collide.
- `navigator.locks` is unavailable in non-secure contexts other than `localhost`,
  and absent in some embedded webviews. Needs a degraded fallback path.
- Any bug in the frontend lock becomes a **mass logout**, which is a
  disproportionate blast radius for a client-side mistake.

**Suggested backend fix.** Give the immediately-previous token a short grace
window instead of nuking every session. Store `replaced_by` / `rotated_at` on the
row; if a presented token was rotated less than ~10 s ago, return the
*replacement* session (or a plain 401) rather than treating it as a replay. Only
escalate to `revoke_all_for_user` when a token is replayed *outside* that window.
This keeps the anti-theft property while making the browser case survivable.

---

## ✅ B-02 (CLOSED) — The progressive "email first" auth flow has no endpoint to ask "does this email exist?"

**Where:** `presentation/api/v1/routers/auth.py` — there is no
`/auth/check-email` or equivalent.

**Why it matters.** The chosen auth UX (Notion's) is: step 1 collects an email,
step 2 adapts — existing account → "Enter your password"; new address →
"Create a password". Step 2 cannot adapt, because the frontend has no way to
learn which case it is before the user has typed a password.

**The bind.** `AuthenticateUser` is deliberately enumeration-blind (one identical
401 for unknown email / wrong password / no `password_hash` / soft-deleted, with
a dummy hash to equalise timing — `DESIGN.md` §7). But `RegisterUser` returns
**409 `email_already_taken`**, which leaks existence anyway. So the property the
login path spends effort protecting is already forfeited by the register path.

### Decision (2026-08-04): the backend will add the endpoint

The frontend is built against **`POST /api/v1/auth/check-email`**. Until it
exists, the frontend call sits behind the `NEXT_PUBLIC_FEATURE_CHECK_EMAIL` flag
and falls back to the optimistic-login path below, so the branch is reviewable
and runnable before the backend lands.

**Contract the frontend expects:**

```http
POST /api/v1/auth/check-email
Content-Type: application/json

{ "email": "you@example.com" }
```

```http
200 OK
{ "exists": true }
```

- `200` with `{ "exists": bool }` — the only success shape the client handles.
- `422` in the standard `{"error": {...}}` envelope for a malformed address
  (see **B-06** — this endpoint is new, so please emit the app envelope, not
  FastAPI's `detail` shape).
- `429` when rate-limited. The client degrades to the fallback path rather than
  blocking the user.
- Must be rate-limited per IP once Redis lands (Phase 3), because this endpoint
  is a deliberate enumeration oracle and an unlimited one is an address-harvesting
  API.

**Why conceding enumeration here is defensible:** `RegisterUser` already returns
`409 email_already_taken`, so an attacker can enumerate today by attempting
registration. This endpoint makes an existing leak cheap rather than creating a
new one, and it buys the entire auth UX. Worth revisiting only if register is
ever changed to a blind flow.

**Fallback path (used when the flag is off or the endpoint 429s/500s):** step 2
asks for a password with a single primary action and resolves the ambiguity
*after* submit — try `POST /auth/login`; on `invalid_credentials`, do **not**
silently register (on a new address that would create an account the user never
asked for). Instead surface an explicit branch:

> No account matches that email and password. **Create an account instead?**

**Better long-term shape, when email OTP lands (Phase 3):** replace
`check-email` with `POST /auth/start` returning the *available methods* for an
address (`["password"]`, `["password","otp"]`, `["oauth:github"]`) instead of a
raw existence boolean. It drives the same UI, reveals strictly less, and is the
natural place to branch the flow once there is more than one credential type.

---

## ✅ B-03 (CLOSED) — No CORS middleware, so no browser can call the API cross-origin

**Where:** `src/app/bootstrap.py` — `create_app` registers error handlers, the
router and dishka. No `CORSMiddleware`.

**Effect.** `http://localhost:3000` → `http://localhost:8000` fails the preflight
and every credentialed request. Nothing in the frontend works until this lands.

**Decision taken:** add CORS to the backend (user's call, 2026-08-04) rather than
proxy through Next.

**Required backend change:**

```python
from fastapi.middleware.cors import CORSMiddleware

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors.allowed_origins,  # explicit list, never ["*"]
    allow_credentials=True,                        # required for the refresh cookie
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
    max_age=600,
)
```

`allow_credentials=True` is incompatible with `allow_origins=["*"]` — browsers
reject the wildcard on a credentialed request — so this needs a real
settings-driven allowlist (`CORS_ALLOWED_ORIGINS`).

---

## 🟠 B-04 — `SameSite=Strict` silently constrains where the frontend may be deployed

**Where:** `core/config/settings.py::CookieSettings` — `samesite="strict"`,
`path="/api/v1/auth"`, `secure=True`.

This is **correct** and well-argued (`DESIGN.md` §7: Strict alone defeats CSRF on
`/auth/refresh`, so no CSRF token is needed). The problem is that it is an
undocumented *deployment* constraint once the frontend is a separate origin:

| Frontend | API | Same-site? | Refresh works? |
|---|---|---|---|
| `localhost:3000` | `localhost:8000` | ✅ same registrable domain (`localhost`) | ✅ |
| `app.script.sh` | `api.script.sh` | ✅ same registrable domain (`script.sh`) | ✅ |
| `script-sh.vercel.app` | `api.script.sh` | ❌ cross-site | 🔴 **cookie never sent** |
| `app.script.sh` | `script-sh-api.fly.dev` | ❌ cross-site | 🔴 **cookie never sent** |

**Action:** the frontend and API **must** share a registrable domain in every
environment. If that ever stops being true, `REFRESH_COOKIE_SAMESITE` has to
become `none` — which then *does* require the double-submit CSRF token that
`DESIGN.md` §7 deferred. Put this in the deploy runbook before anyone points a
Vercel preview URL at the production API.

**Also:** `REFRESH_COOKIE_SECURE` defaults to `true`. Chrome and Firefox permit
`Secure` cookies on `http://localhost`, but **Safari does not** — a Safari dev
session silently loses the refresh cookie with no error anywhere. Dev `.env`
needs `REFRESH_COOKIE_SECURE=false`, and that should be stated in the README
rather than discovered.

---

## ✅ B-05 (CLOSED) — Detecting an existing session requires burning a token rotation

There is no cheap `GET /auth/session` or `GET /auth/introspect`. The refresh
cookie is `HttpOnly`, so JS cannot even see whether it exists. The only way for a
returning visitor to find out if they are logged in is `POST /auth/refresh`,
which **rotates** — a state-changing write on every cold page load.

**Consequences:**
- Every cold load writes to `refresh_tokens` (an `UPDATE` + an `INSERT`).
- It is what makes **B-01** fire, since the probe is a mutation rather than a read.
- `logout` cannot be made idempotent from the client's point of view without
  first probing.

**Suggested backend fix:** `GET /api/v1/auth/session` that validates the refresh
cookie and returns `{ authenticated: bool, user: UserResponse | null }` **without
rotating**. Cheap, read-only, removes the probe-by-mutation pattern entirely and
defuses most of B-01.

---

## ✅ B-06 (CLOSED) — Three different error response shapes for one API

The frontend has to parse all of these:

| Source | Status | Body |
|---|---|---|
| `AppError` subclasses (`errors/handlers.py`) | 401/403/404/409/422 | `{"error": {"code": "...", "message": "..."}}` |
| FastAPI `RequestValidationError` (Pydantic on the request schema) | 422 | `{"detail": [{"loc": [...], "msg": "...", "type": "..."}]}` |
| FastAPI `HTTPException` / Starlette defaults (e.g. 405, 404 on an unknown route) | varies | `{"detail": "..."}` |

Worse, **the same user input produces different shapes on different endpoints**:
a malformed email hits `EmailStr` on `POST /auth/register` → shape 2, but
`LoginRequest.email` is deliberately an unconstrained `str` → `POST /auth/login`
returns a 401 in shape 1. So "bad email" is two unrelated parse paths.

**Frontend workaround (planned):** one `normalizeApiError()` in
`shared/lib/http` that flattens all three into a single
`{ code, message, fieldErrors }` before anything else sees a response. Every
call site handles exactly one shape.

**Suggested backend fix:** register a `RequestValidationError` handler and a
generic `HTTPException` handler that re-emit the `{"error": {...}}` envelope,
with an optional `error.fields` array for field-level detail. One shape, one
parser.

---

## ✅ B-07 (CLOSED) — Validation errors carry no field pointer

`WeakPasswordError`, `InvalidEmailError`, `InvalidUsernameError`,
`EmailAlreadyTakenError`, `UsernameAlreadyTakenError` all serialise to
`{"error": {"code": ..., "message": ...}}` with no indication of which form field
is at fault.

**Frontend workaround (planned):** a hardcoded `code → field` map in
`features/auth/model/error-map.ts`. This is a duplicated contract that drifts
silently the moment the backend adds an error code.

Additionally, `RegisterUser` checks email then username **sequentially**, so if
both are taken the user fixes the email, resubmits, and only then learns the
username is also taken. Two round trips for one form.

**Suggested backend fix:** add `error.fields: [{ "field": "email", "code": "...",
"message": "..." }]` and collect all validation failures before raising.

---

## ✅ B-08 (CLOSED) — `/users/me` exposes `email_verified_at`, but nothing can ever set it

`UserResponse.email_verified_at` is always `null` for password-registered
accounts, and there is no verification or OTP endpoint yet (Phase 3 in
`FEATURES.md`). Rendering a "Verify your email" banner would be a dead end with
no button that does anything.

**Frontend decision:** do not surface verification state at all on this branch.
Revisit with the email-OTP work.

---

## ✅ B-09 (CLOSED) — Settings has nothing to write to

The chosen scope includes the full app shell, which includes a Settings surface.
The API today offers **read-only** account data:

| Settings affordance | Endpoint | Status |
|---|---|---|
| View email / username / created date | `GET /users/me` | ✅ |
| Log out | `POST /auth/logout` | ✅ |
| Log out of all devices | `POST /auth/logout-all` | ✅ |
| Change username | — | 🔴 missing (`PATCH /users/me`) |
| Change password | — | 🔴 missing |
| Change email | — | 🔴 missing |
| Delete account | — | 🔴 missing (`deleted_at` exists in the schema) |
| List / revoke individual sessions | — | 🔴 missing (`refresh_tokens` rows exist) |

**Frontend plan:** Settings ships with the account panel (read-only fields +
theme + logout + logout-everywhere) and nothing else. No disabled inputs, no
"coming soon" rows.

**Suggested backend fix:** `PATCH /users/me` (username), `POST
/auth/change-password`, `DELETE /users/me`. Session listing is a nice follow-up
given the `refresh_tokens` table already holds `issued_at` / `expires_at`.

---

## ✅ B-10 (CLOSED) — No password reset flow, so "Forgot password?" cannot exist

No `POST /auth/forgot-password` / `POST /auth/reset-password`. The link that
belongs on any password step has no destination. Blocked on the `EmailSender`
adapter, same dependency as email OTP.

**Frontend plan:** omit the link entirely rather than ship one that opens a
"not implemented" page.

---

## 🔵 B-11 — `RefreshRequest.refresh_token` body fallback must NOT be used by the browser

`/auth/refresh` and `/auth/logout` accept the refresh token in the request body
as a fallback for `curl` and the future CLI. **The web client must never use
it** — doing so would require holding the refresh token in JavaScript, which
throws away the entire point of the `HttpOnly` cookie.

Recorded here because it reads like a convenience the frontend should adopt, and
it is the opposite.

---

## ✅ B-12 (CLOSED) — No rate limiting on login or refresh yet

Deliberate (`DESIGN.md` §7: needs Redis, ships with email OTP in Phase 3). The
frontend will therefore never see a `429` today.

**Frontend plan:** handle `429` with a retry-after-aware error state anyway, so
the UI does not need touching when throttling lands.

---

## 🔵 B-13 — `/health` is not under `/api/v1`

`router.py` mounts health at the root deliberately, so probes do not depend on an
API version. Frontend `env`/client config must not assume every path carries the
`/api/v1` prefix.

---

## ✅ B-14 (CLOSED) — No generated client; the contract is duplicated by hand

FastAPI serves `/openapi.json`, but nothing consumes it. Every request/response
type will be hand-written TypeScript that can silently drift from the Pydantic
schemas.

**Suggested improvement:** generate types from `/openapi.json` in CI
(`openapi-typescript`) and fail the build on drift. Deferred on this branch —
the auth surface is six endpoints — but it should land before the playbook API,
which has a far larger surface.

---

## Frontend-visible contract dependencies (added 2026-09-12)

Not defects. Behaviour of the **current** backend that the web client now relies
on, recorded so that changing it produces a conversation rather than a silent
breakage. Every line was verified against `src/` or observed over HTTP against
the running stack; the ones marked *observed* were reproduced with `curl`.

| # | What the backend does | What breaks if it changes |
|---|---|---|
| C-1 | CORS `allow_headers` excludes `x-request-id`; a preflight carrying it answers **400** (`bootstrap.py:44`, *observed*) | The client sends `X-Request-ID` only when same-origin. Adding the header to the allowlist would let it correlate dev requests with logs |
| C-2 | No `access-control-expose-headers` on any response (*observed*) | `Retry-After` and `X-Request-ID` are invisible to JS cross-origin, so a 429 cannot show a countdown in dev. Exposing both would remove a whole copy branch |
| C-3 | `handlers.py:74-92` rewrites FastAPI's `{detail:[…]}` into the envelope, which contradicts `FRONTEND_INTEGRATION.md` §3 | The client parses both shapes. The **doc** is what is wrong here |
| C-4 | A wrong `current_password` on `password/change` and on `users/me/deactivate` answers **401 `invalid_credentials`** with the same code *and the same message* as an expired token (*observed*) | Indistinguishable on the wire, so the client disambiguates with an extra `GET /auth/session`. The message reads "Invalid email or password." on a screen with no email on it. A distinct code would remove both the round trip and the wrong copy |
| C-5 | `UserResponse.username` is nullable although registration requires it | Dead branches the client must still handle |
| C-6 | Emailed link paths and the `?token=` parameter name (`account_mailer.py:74,84,94,116`) | A rename orphans three frontend routes with no build failure anywhere |
| C-7 | Reactivation TTL is **24 h**, not 1 h (`settings.py:162`) | Only copy, and the client states no duration |
| C-8 | Refresh throttling fails **open**; login, register, check-email and the mail endpoints fail **closed** (`auth_throttle.py:116` vs `:67,78,91,104`) | The 503 copy promises that an existing session survives a Redis outage |
| C-9 | `GET /auth/session` is non-rotating and always 200 (*observed*) | The entire client session model rests on this. If it ever rotated, every cold load would burn a rotation and re-open B-01 |
| C-10 | One-time tokens are `secrets.token_urlsafe(32)` — 43 url-safe base64 chars (*observed*) | The client pre-validates that alphabet, so a change of issuer would render valid links invalid **with no request ever sent** — the hardest possible failure to diagnose |
| C-11 | `RegisterRequest.email` is `EmailStr`; `LoginRequest` and `EmailSubmission` are bare `str` | Signup accepts addresses register refuses; the rejection arrives as an untranslated pydantic `value_error`. **Sharpened 2026-10-03, observed:** `check-email` answers `{exists:false}` for `probe@example.test` while `register` answers 422 `value_error` — "The part after the @-sign is a special-use or reserved name". `email-validator` rejects every reserved domain (`.test`, `.invalid`, `.localhost`, `example.com`), which is why the frontend E2E harness had to move off `@example.test`. The client has no key for `value_error`, so its fallback renders "Enter a valid email address (70 characters maximum)" — factually wrong twice over for an address that is valid and 30 characters long |
| C-12 | Password bounds are enforced **twice in different units**: 8–72 **bytes** in the value object (`password.py:6-7`), 8–72 **characters** in the request schemas (`user_schemas.py:12-19`, `auth_schemas.py:38,43`) | `пароль1` — 7 characters, 13 bytes — passes a byte-only client rule and is rejected with an English pydantic string (*observed*). The client now checks both units |
| C-13 | **Four coupled facts behind one behaviour.** (a) `ROTATION_GRACE = 10s` (`refresh_session.py:29`); (b) mass revocation is gated on `revoked_reason is ROTATED` at `:77`, and `ROTATED` is written in exactly one place, `:57` — every other revocation path writes `LOGOUT`; (c) `revoked_at` is `func.now()` (`refresh_token_repository.py:47`), PostgreSQL's *transaction* timestamp, compared against the API process's clock at `:79`; (d) `check_refresh` runs at `:54`, **before** the rotation at `:57` | The client's retry window is an inequality derived from all four. Shrinking the grace, widening the precondition to any revocation reason, switching to `statement_timestamp()`, moving the database off-host, or moving the throttle after the rotation each silently invalidate it |
| C-14 | `check-email` reports a deactivated address as `exists: true` (`check_email.py:26-28`) while `GET /users/{username}` 404s immediately | Together these are a deactivation oracle. A backend property the frontend neither creates nor can fix |

---

## Playbook-surface findings (added 2026-10-03)

Raised while specifying and building the web client's playbook stage against
`feature/playbooks-cas`. Each was verified against `monolith/src/` or against
`docs/openapi.json`; none is a blocker for the frontend, which ships with the
workaround named in the last column.

| # | What | Why it matters to the client | Ask |
|---|---|---|---|
| P-1 | **No author on any playbook response** (`PlaybookSummaryResponse`, `PlaybookResponse`) | Correct today — the list is owner-only — but a public catalogue needs a byline and there is nowhere to read one from | Add the owner's `username` to both responses when the catalogue lands |
| P-2 | **`POST /playbooks/{id}/versions` carries no optimistic-concurrency token** (`mint_version.py:49-67`) | **The only way a user can silently lose published work.** Two sessions editing one playbook both mint, and the second overwrites the first's base with no conflict reported. The client refetches immediately before every mint, which narrows the window from the lifetime of an open page to one round trip — it cannot close it | Accept an optional `base_version_id` and answer `409 version_conflict` when it is not the current version |
| P-3 | **`step_payload_too_large` names `steps` with no index** (`playbook_errors.py:45-47`) | With up to 256 steps the user is told one of them is too large once stored, and cannot be told which. The client deliberately guesses at none | Raise it with `field = f"steps.{index}"` |
| P-4 | **The 1 MiB body cap is prose only** (`FRONTEND_INTEGRATION.md:269`) | The client pre-flights the request body against a hand-transcribed constant. If the cap moves, nothing fails at build time on either side — the user just gets a 413 the client promised would not happen | Expose it, in `openapi.json` or in a documented constant |
| P-5 | **`hash_id` is not unique within a version**, while the doc calls it "a stable list key" | Both cannot hold: two identical steps are one stored action and share a hash, which is the whole point of the CAS. A client using it as a React key would collide | Doc fix — stable but **not unique**. No code change |
| P-6 | **`os_target` is an open `string` in the schema** | The client's three-value union is a hand transcription. A fourth target would render as unknown with no build failure anywhere | Declare the enum in the schema |
| P-7 | **`revoked_at` is unreachable over HTTP** (`read_playbooks.py:124-126`) | Within a reachable playbook it is always null, so the client renders a branch that cannot be exercised | None. Recorded so the dead branch is not mistaken for a defect |
| P-8 | Type generation was to land "before the playbook API" and did not (B-14) | Nine response and four request types are transcribed by hand in `features/playbooks/api/types.ts` | Frontend-side; tracked on `chore/openapi-types` |
| **P-9** ✅ | **Was ordered `created_at DESC, id DESC`** (`playbook_repository.py:102`) while the only timestamp a row renders is `updated_at` | A playbook edited today does not move up the list. With one page it is invisible; past 20 playbooks the one the user just worked on can sit on page 2 while the list is headed by things they have not touched in months. Added 2026-10-11, while building the GitHub-shaped sidebar: the sidebar shows page 1 as a shortcut back into recent work, and **for this reason it cannot be labelled "recent"** — it is labelled "your playbooks" | **Done 2026-10-12** — `playbook_repository.py:102` now orders `updated_at DESC, id DESC`. `updated_at` is maintained by the entity on rename, on `point_at` (publish) and on soft delete (`playbook.py:88-106`), so the order agrees with the only timestamp a row renders. Pinned by `tests/e2e/test_playbooks.py::TestSomebodyElses::test_the_listing_is_headed_by_what_was_touched_last`, which creates two playbooks, renames the older one and asserts it heads the listing; restoring the `created_at` order reds exactly that test. `?sort=` is **not** exposed — one order that matches what the row shows beats a parameter no caller asked for |

**The one to act on is P-2.** Every other row costs copy, a doc line or a dead
branch. P-2 costs a user their work, silently, and no amount of client-side care
closes it.

---

## Assistant-chat findings (added 2026-11-17)

| # | Finding | What breaks | Frontend workaround / fix |
|---|---|---|---|
| A-1 | **`AllowanceResponse.limit_usd` and `spent_usd` are JSON numbers** (`openapi.json`), unlike every other amount of money, which is a decimal string | A float cannot carry a micro-dollar exactly; rounding to the nearest cent can show more than is left | Workaround: `allowanceLeft` works in integer micro-dollars and floors to whole cents. Fix: decimal strings, and a `left_usd` |
| A-2 | **`GET /workspaces/{id}/assistant/sessions?before=` is strict on `last_activity_at`** | Two chats with the same timestamp on a page boundary lose one | Fix: a `(last_activity_at, id)` cursor |
| A-3 ✅ | Parts did not say which message they answer, and the reaper's `failed` pause wrote no part | The client could not tell a turn's answer from another's | Fixed by `ASSISTANT_PARTS_FIX.md` (`answers_seq`, the `paused {failed}` part); the client reads `answers_seq` when present and works per part without it |

## Summary of asks on the backend

Only what is still open. Everything else is ✅ above.

| # | Ask | Why |
|---|---|---|
| B-04 | Document the same-registrable-domain deploy constraint | The refresh cookie is `SameSite=Strict`, so a preview URL pointed at the production API never receives it. Nothing fails loudly; the user simply cannot stay signed in |
| B-11 | Keep the `refresh_token` body fallback out of browser use | Constraint to respect, not a bug |
| B-01 residual | Either widen the ten-second grace or state it in the contract | The grace closed the common case. What remains: a lost `Set-Cookie` after a successful rotation, or a tab suspended past ten seconds, still revokes every session — **observed live** while probing. The client cannot bound an abandoned request's arrival; only the server can |
| C-4 | A distinct error code for "wrong current password" | Removes one round trip per wrong password and one factually wrong message |
| C-2 | `expose_headers` for `Retry-After` and `X-Request-ID` | Lets a throttled user see how long to wait, and ties a dev bug report to a log line |
| C-12 | Align the password bounds on one unit | Two units means one of them produces an untranslatable error |
| **P-2** | **An optimistic-concurrency token on the mint** | The only remaining way a user can silently lose published work. The client's pre-publish refetch narrows the window to one round trip and cannot close it |
| P-3 | Name the offending step in `step_payload_too_large` | With 256 steps the user cannot be told which one is too large |
| P-4 | Expose the 1 MiB body cap | The client pre-flights against a transcribed constant; moving the cap breaks nothing loudly |
| P-6 | Declare `os_target` as an enum | The client's union is a hand transcription |
| P-1 | The owner's `username` on playbook responses | A public catalogue needs a byline with nowhere to read it from |
| P-5 | Doc fix: `hash_id` is stable but **not** unique within a version | The current wording invites a client to use it as a list key, where it collides |
