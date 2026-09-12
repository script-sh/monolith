# What the web client needs from the API

A work order, written from the frontend side. Companion to
[`BACKEND_ISSUES.md`](./BACKEND_ISSUES.md) — that document explains *what is
wrong and why it matters*; this one is *what to build*, in this repo's own idiom,
with open questions at the end.

Audience: whoever is writing the monolith. Item ids (`B-nn`) match
`BACKEND_ISSUES.md`.

Frontend state as of 2026-08-04: `feature/basic-auth` is planned in full
(`frontend/docs/ROADMAP.md`, 38 commits). Stages 0–4 build without any backend
change. **Stage 5 onward cannot run against a live API until M0 lands.**

> ### Superseded 2026-09-12. Every milestone in this document has shipped.
>
> M0–M4 are **all closed**. The web client is built against the current API and
> logs in against it for real. This file is kept for the reasoning; the live
> status is `BACKEND_ISSUES.md`, whose summary table now lists only what is
> genuinely open.
>
> The ten open questions at the end were answered by the implementation rather
> than by a reply. What the backend actually chose:
>
> | # | Question | What shipped |
> |---|---|---|
> | Q1 | `check-email` on a soft-deleted address | `exists: true` (`check_email.py:26-28`). Combined with `GET /users/{username}` returning 404 immediately, this is a deactivation oracle — logged as C-14 |
> | Q2 | Should `change-password` revoke the current session | **Yes, all of them.** The client warns before submit and sends the user to login afterwards |
> | Q3 | Grace window length, 401 or reissue | **401, 10 seconds** (`refresh_session.py:29`). The loser of a tab race is rejected alone |
> | Q4 | Option A or B for B-01 | **B**, with `revoked_reason` recorded. The `ROTATED` precondition at `:77` narrows mass revocation further than the question anticipated |
> | Q5 | `check-email` before rate limiting | Shipped with throttling in place |
> | Q6 | user-agent / IP on refresh tokens | **Yes** — the session list carries both, plus `is_current` |
> | Q7 | Should `GET /auth/session` accept a bearer token | **Yes**, cookie first then bearer |
> | Q8 | Is `username` cosmetic or a public handle | **A public handle.** Required at signup, immutable, reserved-word list, look-alike rejection, and a retired-handle rule. This was the single largest change to the frontend plan |
> | Q9 | Is `openapi.json` the authoritative contract | **For shapes, yes; for rules, no.** See the B-14 caveat in `BACKEND_ISSUES.md` |
> | Q10 | Production origins, non-same-site frontend | Still open. B-04 remains live |


---

## Milestones

| # | Contains | Unblocks |
|---|---|---|
| **M0** | B-03 CORS | **everything** — the frontend cannot make one request today |
| **M1** | B-01/B-15 revocation classification · B-05 `GET /auth/session` | correctness; both are session-loss bugs |
| **M2** | B-02 `check-email` · B-06 error envelope · B-07 field errors | the auth UX and its error handling |
| **M3** | B-09 account writes · B-10 password reset | the Settings surface |
| **M4** | B-04 deploy docs · B-14 OpenAPI contract in CI | production readiness |

M0 is ~30 minutes. M1 is the one to take seriously.

---

# M0 — Unblock the browser

## B-03 · CORS middleware

Without this, every request from `localhost:3000` fails preflight. Nothing else
on this list can be verified.

**`src/app/core/config/settings.py`**

```python
class CorsSettings(BaseSettings):
    """Credentialed CORS forbids a wildcard origin, so this must be an explicit list."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    allowed_origins: list[str] = Field(
        default_factory=lambda: ["http://localhost:3000"],
        alias="CORS_ALLOWED_ORIGINS",
    )

    @field_validator("allowed_origins", mode="before")
    @classmethod
    def _split_csv(cls, value: object) -> object:
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value

    @field_validator("allowed_origins", mode="after")
    @classmethod
    def _reject_wildcard_and_paths(cls, value: list[str]) -> list[str]:
        for origin in value:
            if origin == "*":
                raise ValueError(
                    "CORS_ALLOWED_ORIGINS cannot contain '*': browsers reject a "
                    "wildcard origin on a credentialed request, so the refresh "
                    "cookie would silently never be sent."
                )
            parsed = urlparse(origin)
            if not parsed.scheme or not parsed.netloc or parsed.path:
                raise ValueError(
                    f"{origin!r} is not a bare origin. Expected scheme://host[:port] "
                    "with no trailing slash or path."
                )
        return value
```

Add `cors: CorsSettings = Field(default_factory=CorsSettings)` to `Settings`.

**`src/app/bootstrap.py`**

```python
app.add_middleware(
    CORSMiddleware,
    allow_origins=resolved.cors.allowed_origins,
    allow_credentials=True,          # required: the refresh cookie
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
    max_age=600,
)
```

`create_app` currently resolves settings inline at the `setup_dishka` call — hoist
it to a local so the middleware and the container share one instance.

**`docker-compose.yml`** — pass `CORS_ALLOWED_ORIGINS: ${CORS_ALLOWED_ORIGINS:-http://localhost:3000}`.

**Traps.**
- A trailing slash (`http://localhost:3000/`) never matches. Hence the validator.
- `allow_credentials=True` with `["*"]` is silently useless — Starlette emits the
  wildcard and the browser discards the response. Hence the validator.
- `add_middleware` prepends, so CORS ends up outermost and its headers survive
  the `AppError` handler's `JSONResponse`. Verify this with a test that asserts
  `Access-Control-Allow-Origin` is present on a **401**, not just a 200 — a CORS
  setup that drops headers on errors turns every auth failure into an opaque
  network error in the browser.

**Tests.** `tests/unit/test_settings.py`: CSV parsing, wildcard rejected, trailing
slash rejected. `tests/e2e/test_cors.py`: preflight `OPTIONS` from an allowed
origin returns the headers; a disallowed origin does not; a 401 response still
carries them.

**Done when** `fetch('http://localhost:8000/api/v1/auth/login', {credentials:'include'})`
from `localhost:3000` succeeds and the `Set-Cookie` lands.

---

# M1 — Session-loss bugs

## B-01 + B-15 · Classify *why* a refresh token was revoked

Two distinct ways to lose every session today, one root cause.

**B-01 — concurrent refresh.** Two tabs cold-load, both present the same cookie.
Tab A rotates; tab B's `revoke` returns `False`, the row exists, so
`_handle_failed_revocation` runs `revoke_all_for_user` — destroying the token tab A
just minted one millisecond earlier.

**B-15 — logout then retry (newly found, not yet in `BACKEND_ISSUES.md`).**
`Logout.execute` discards `revoke()`'s boolean, which is right for idempotency,
but it stamps `revoked_at` exactly as rotation does. A client that logs out and
later presents that token again is therefore classified a replay and triggers
`revoke_all_for_user`. Browsers are largely safe (they never hold the refresh
token — see B-11), but **the planned CLI does**, via the `RefreshRequest` body
fallback. Log out on one machine, retry, and every other device is signed out.

The root cause in one line: **`revoked_at` records that a token was revoked, not
why**, so a benign revocation is indistinguishable from theft.

### Option A — grace window only (no migration, ~30 min)

`refresh_session.py`, replacing `_handle_failed_revocation`:

```python
ROTATION_GRACE = timedelta(seconds=10)

async def _classify_failed_revocation(self, jti: TokenJti, user_id: UserId) -> NoReturn:
    stored = await self._refresh_tokens.get(jti)
    if stored is None or stored.revoked_at is None:
        raise InvalidRefreshTokenError
    if datetime.now(UTC) - stored.revoked_at <= ROTATION_GRACE:
        # Two tabs raced through one cookie. The loser's retry will carry the
        # rotated cookie, so a plain 401 is the correct answer here.
        logger.info("Benign concurrent refresh for user %s", user_id)
        raise InvalidRefreshTokenError
    await self._refresh_tokens.revoke_all_for_user(user_id)
    ...
```

Fixes B-01. **Does not fix B-15** — a logout-revoked token presented a minute
later still reads as a replay.

### Option B — record the reason (one migration, recommended)

```sql
ALTER TABLE refresh_tokens
    ADD COLUMN revoked_reason varchar(10);   -- rotated | logout | replay
```

- `RefreshTokenRepository` gains `revoke(jti, reason)`, still one conditional
  `UPDATE … WHERE jti = :jti AND revoked_at IS NULL RETURNING jti`. The
  read-then-write prohibition in the port's docstring still holds.
- `SessionIssuer` / `RefreshSession` pass `reason="rotated"`; `Logout` and
  `LogoutEverywhere` pass `reason="logout"`.
- Classification on failure becomes explicit:

| Stored state | Response | Revoke all? |
|---|---|---|
| row absent | 401 `invalid_refresh_token` | no |
| `reason='logout'` | 401 `invalid_refresh_token` | **no** — user asked for this |
| `reason='rotated'`, within grace | 401 `invalid_refresh_token`, log info | **no** — tab race |
| `reason='rotated'`, outside grace | 401, log warning | **yes** — genuine replay |
| `reason='replay'` | 401 | already done |

Fixes both. Keeps the anti-theft property intact — an attacker replaying a stolen
token minutes or hours later still trips the alarm, which is the case the defense
was written for.

**Recommendation: B.** A is a fine same-day stopgap if M0 and M1 must ship
together, but B-15 will resurface the moment the CLI exists, and by then the
`revoked_reason` column is a harder migration on a live table.

**Tests.** `tests/integration/test_refresh_token_repository.py`: the conditional
update still cannot double-revoke; `reason` persists. `tests/unit/application/test_refresh_session.py`:
one case per row of that table. `tests/e2e/test_auth_flow.py`: two concurrent
refreshes with the same token — one 200, one 401, **and a third refresh with the
rotated token still succeeds** (that last assertion is the actual regression
guard; without it the test passes even when everything was revoked).

---

## B-05 · `GET /api/v1/auth/session` — a non-rotating probe

There is no cheap way to answer "am I logged in?". The refresh cookie is
`HttpOnly`, so JS cannot inspect it; the only option is `POST /auth/refresh`,
which **rotates**. Consequences: every cold page load performs two writes to
`refresh_tokens`, and probing-by-mutation is what makes B-01 fire in the first
place.

**Contract**

```http
GET /api/v1/auth/session
Cookie: refresh_token=…
```

```json
200 OK
{ "authenticated": true,
  "user": { "id": 1, "email": "…", "username": null,
            "email_verified_at": null, "created_at": "…" } }
```

```json
200 OK
{ "authenticated": false, "user": null }
```

**Always 200**, never 401. This is a probe, not a guarded resource — a 401 forces
the client to treat "not logged in" as an error, which means noisy console output
and an error path on the most common cold-load case.

Read-only: decode the refresh token, load the row, check `revoked_at IS NULL` and
`expires_at > now()`, load the user (`deleted_at IS NULL`). **No `UPDATE`, no
rotation, no commit.**

New use case `application/users/use_cases/get_session.py`; new
`SessionStatusResponse` in `auth_schemas.py`; route in `routers/auth.py` reading
`RefreshCookie`. Reuses `GetUser`.

Landing this **removes most of the traffic that triggers B-01**, because the
frontend stops rotating a token just to ask a question. It is the highest
value-per-line item on this list.

---

# M2 — Auth UX and errors

## B-02 · `POST /api/v1/auth/check-email`

Agreed 2026-08-04. Drives the progressive email-first funnel: step 1 takes an
address, step 2 becomes either "Enter your password" or "Create a password".

```http
POST /api/v1/auth/check-email
{ "email": "you@example.com" }
```

```json
200 OK
{ "exists": true }
```

- `422` in the **`{"error": {...}}` envelope** for a malformed address — this
  endpoint is new, so please emit the app envelope rather than FastAPI's `detail`
  shape (see B-06).
- `429` when rate-limited. The frontend degrades to an ambiguous password step
  rather than blocking the user, so a 429 is safe to return.
- Delegates to the existing `UserRepository.email_exists`.

**On enumeration:** this is deliberately an oracle. It concedes nothing new —
`RegisterUser` already returns `409 email_already_taken`, so the address space is
enumerable today by attempting registration. Rate-limiting it is the mitigation,
and it should be rate-limited as soon as Redis exists (see question **Q5**).

**Better shape once email OTP lands (Phase 3):** replace it with
`POST /auth/start` returning the *available methods* for an address —
`["password"]`, `["password","otp"]`, `["oauth:github"]` — instead of a raw
boolean. Same UI, strictly less disclosed, and the natural branch point once
there is more than one credential type. If you would rather build that directly
and skip `check-email`, say so and the frontend will target it instead; the
funnel's step machine does not care which it calls.

---

## B-06 · One error envelope

The API answers with three different bodies. `errors/handlers.py` produces
`{"error": {code, message}}`; FastAPI's `RequestValidationError` produces
`{"detail": [{loc, msg, type}]}`; Starlette's `HTTPException` produces
`{"detail": "…"}`. The frontend currently ships a normaliser with four parse
paths and a test for each.

Worse, **the same input yields different shapes on different endpoints**: a
malformed email hits `EmailStr` on `/auth/register` → shape 2, while
`LoginRequest.email` is a deliberately unconstrained `str` → `/auth/login`
answers 401 in shape 1.

Add two handlers to `presentation/api/errors/handlers.py`:

```python
async def _handle_request_validation(request, exc):     # RequestValidationError → 422
    return JSONResponse(422, {"error": {
        "code": "validation_error",
        "message": "Some fields are invalid.",
        "fields": [
            {"field": ".".join(str(p) for p in e["loc"][1:]),   # drop 'body'/'query'
             "code": e["type"], "message": e["msg"]}
            for e in exc.errors()
        ],
    }})

async def _handle_http_exception(request, exc):         # StarletteHTTPException
    ...  # code derived from status: not_found, method_not_allowed, …
```

Also add a catch-all `Exception` handler returning `500 internal_error` with **no
detail** — today an unhandled exception leaks a stack trace shape the frontend
cannot parse, and `_handle_app_error`'s `AppError(str(exc))` fallback can surface
internal text as a user-facing message.

Keep the `WWW-Authenticate` header behaviour on 401.

---

## B-07 · Field-level validation errors

`WeakPasswordError`, `InvalidEmailError`, `InvalidUsernameError`,
`EmailAlreadyTakenError`, `UsernameAlreadyTakenError` all serialise with no
indication of which field is at fault. The frontend maintains a hardcoded
`code → field` table to compensate, which is a duplicated contract that drifts
silently every time a code is added.

Two changes:

1. **Carry the field.** Add an optional `field: str | None` to `AppError` (class
   attribute, overridden per subclass) and emit it as
   `error.fields: [{field, code, message}]` — the same shape B-06 introduces, so
   the frontend has one parser for both.
2. **Collect, don't short-circuit.** `RegisterUser` checks email *then* username
   sequentially, so a user with both taken fixes the email, resubmits, and only
   then learns about the username. Two round trips for one form. Run both
   existence checks, gather the failures, raise once.

---

# M3 — Account surface

## B-09 · Account writes

The frontend ships Settings **read-only** because nothing can be written. Rendering
a disabled "change password" field would be a control that cannot work, so it is
omitted entirely. What's needed to fill it in:

| Endpoint | Body | Notes |
|---|---|---|
| `PATCH /api/v1/users/me` | `{username}` | 409 `username_already_taken`; `null` clears it |
| `POST /api/v1/auth/change-password` | `{current_password, new_password}` | verify current in a worker thread; see **Q2** on session revocation |
| `DELETE /api/v1/users/me` | — | soft delete + revoke all tokens. Note `UNIQUE(email)` + `deleted_at` means the address stays reserved (`DESIGN.md` §3) — see **Q1** |
| `GET /api/v1/auth/sessions` | — | list `refresh_tokens` rows; needs a UA/IP column to be meaningful — see **Q6** |
| `DELETE /api/v1/auth/sessions/{jti}` | — | revoke one session |

`change-password` must set `password_hash` through the existing `PasswordHasher`
port and run in the worker thread, same as register.

## B-10 · Password reset

Blocked on the `EmailSender` adapter, same dependency as email OTP. Until it
exists the frontend omits the "Forgot password?" link rather than linking to a
dead page.

- `POST /auth/forgot-password` → **always `202`**, regardless of whether the
  address exists. Any other behaviour is an enumeration channel, and it would be
  odd to protect login's blindness and then leak here.
- `POST /auth/reset-password` `{token, new_password}` → token hashed in Redis,
  short TTL, single-use. **Revoke every refresh token for the user on success** —
  a password reset is the one place where "sign out everywhere" is unambiguously
  correct, because the likely reason for the reset is a compromise.

---

# M4 — Production readiness

## B-04 · Document the same-registrable-domain constraint

`CookieSettings` defaults (`SameSite=Strict`, `Path=/api/v1/auth`, `Secure`) are
correct and well argued in `DESIGN.md` §7. They also impose an undocumented
deployment constraint now that the frontend is a separate origin:

| Frontend | API | Refresh works? |
|---|---|---|
| `localhost:3000` | `localhost:8000` | ✅ same registrable domain |
| `app.script.sh` | `api.script.sh` | ✅ same registrable domain |
| `script-sh.vercel.app` | `api.script.sh` | 🔴 cross-site — cookie never sent |

Add this to `DESIGN.md` §7 and to the deploy runbook **before** anyone points a
Vercel preview at a real API. If that ever has to work, `REFRESH_COOKIE_SAMESITE`
becomes `none` — which then requires the double-submit CSRF token §7 deliberately
deferred.

Also worth a line in the README: **dev `.env` needs `REFRESH_COOKIE_SECURE=false`.**
Chrome and Firefox permit `Secure` cookies on `http://localhost`; **Safari does
not**, and a Safari dev session loses the refresh cookie with no error anywhere.

## B-14 · Make `/openapi.json` the contract

Nothing consumes the schema today, so every frontend type is hand-transcribed and
can drift silently from the Pydantic models. Auth is six endpoints and survivable;
the playbook API will not be.

The frontend proposes generating types from `/openapi.json` in CI and failing on
drift. That only works if the schema is treated as authoritative — see **Q9**.

---

# Open questions

Ordered by how much they change the work. Each has the frontend's recommendation,
but they are genuinely your calls.

**Q1 — What should `check-email` say about a soft-deleted account?**
`UNIQUE(email)` plus `deleted_at` means a soft-deleted address stays reserved and
re-registration needs an admin hard-delete (`DESIGN.md` §3, accepted
deliberately). So if `check-email` reports `exists: false` for such an address,
the frontend sends the user to "Create a password" and they hit a `409` with no
recovery path — a dead end with a confusing error. If it reports `exists: true`,
they go to the password step and get a normal 401, which is wrong but at least
familiar.
*Recommendation: `exists: true` (the address is unavailable, which is what the
caller actually needs to know), plus a distinct error code on register so the
frontend can render "This address can't be used — contact support" instead of
"Email already registered". Is admin hard-delete really the intended recovery, or
should `DELETE /users/me` free the address?*

**Q2 — Should `change-password` revoke the current session too?**
Revoking everything is safest and is right when the motivation is a suspected
compromise; keeping the current session is friendlier and avoids an immediate
re-login on a routine rotation.
*Recommendation: revoke all **except** the presenting refresh token, and offer
"sign out of other devices" as a separate explicit action. Password **reset**
(B-10) should still revoke everything unconditionally.*

**Q3 — Grace window length, and 401 vs. reissue?**
The frontend's plan assumes the losing request gets a plain `401` and the client
retries (its retry then carries the rotated cookie). The alternative — returning
the replacement session to both callers — needs the refresh token string retained
somewhere, which is worse.
*Recommendation: 401, grace window 10s. Say if you want a different number so the
E2E test asserts the right thing.*

**Q4 — Option A or Option B for B-01/B-15?**
The migration in B is small; the question is whether you want it now or after the
CLI forces it.
*Recommendation: B.*

**Q5 — Is `check-email` acceptable before Redis rate limiting exists?**
It is an unmetered enumeration oracle until then. Register's `409` already leaks
the same information at the same cost, so nothing new is exposed — but "no new
leak" is not the same as "safe to leave unmetered".
*Recommendation: ship it now behind the frontend's feature flag, and add the rate
limit in the same commit as the login/refresh throttle in Phase 3. The frontend
already handles `429` on this endpoint.*

**Q6 — Do you want user-agent / IP on `refresh_tokens`?**
A session list is close to useless without "Chrome on Linux · Minsk · 2 hours
ago". It is also PII, arriving before the ETL/PII-scrubbing work in Phase 7.
*Recommendation: add `user_agent text` and `created_ip inet` when B-09's session
list is built, not before. Skip the session list in M3 if you would rather not
store it yet — the frontend can ship Settings without it.*

**Q7 — Should `GET /auth/session` also accept a Bearer access token?**
Cookie-only is enough for the browser. The CLI would benefit from one endpoint
that answers "is my session alive?" for either credential.
*Recommendation: cookie first, `Authorization: Bearer` as a fallback — the same
pattern `/auth/refresh` already uses for its body fallback.*

**Q8 — Is `username` cosmetic forever, or will it become a public handle?**
It is nullable and optional today. If it will eventually be a public `@handle`
(marketplace, shared playbooks — `FEATURES.md` Phase 5/7), then reserved-name
rules, case-insensitive uniqueness, and a change-history policy matter, and the
signup form should probably ask for it more prominently than the collapsed
disclosure currently planned.
*Recommendation: tell the frontend which it is. If it is destined to be public,
add a `LOWER(username)` unique index and a reserved-word list before people
register `admin`.*

**Q9 — Can `/openapi.json` be treated as the authoritative contract?**
Generating frontend types from it (B-14) only pays off if the schema is complete
and stable — which means the error envelope is modelled (B-06 makes this
possible), and response models are declared rather than inferred.
*Recommendation: yes, after B-06. The frontend will add the CI check in a
`chore/openapi-types` branch before the playbook API work starts.*

**Q10 — Which origins in production, and will there ever be a non-same-site frontend?**
Needed to fill `CORS_ALLOWED_ORIGINS`, and it decides whether the CSRF work in
B-04 is hypothetical or scheduled.

---

# Conventions the frontend now depends on

Changing any of these breaks the client silently. Flagged so they are not altered
casually.

| Depended-on behaviour | Where |
|---|---|
| `POST /auth/register` returns **201 with a session** (no second login) | `RegisterUser` |
| Login is enumeration-blind: identical 401 for every failure mode | `AuthenticateUser` |
| `expires_in` is **seconds** for the access token, not a timestamp | `SessionDTO` |
| Refresh cookie name/path/attributes come from settings, not hardcoded | `CookieSettings` |
| `/auth/logout` is idempotent and succeeds on an unknown token | `Logout` |
| `/auth/logout-all` requires a Bearer token; `/auth/logout` does not | `routers/auth.py` |
| `/health` is at the root, **not** under `/api/v1` | `router.py` |
| Error codes are stable strings (`invalid_credentials`, `email_already_taken`, …) | `user_errors.py` |

The last row matters most: the frontend maps codes to user-facing copy and to form
fields (B-07). **Renaming a `code` is a breaking API change** even though nothing
about the HTTP contract looks different. If B-07 lands, that coupling weakens
because the field pointer comes from the server — but the codes still drive the
copy.

---

## Note on file duplication

`BACKEND_ISSUES.md` now exists in both `monolith/docs/` and
`frontend/.claude/docs/`. The two will drift — **B-15 in this document is already
only in the monolith copy.** Suggest making `monolith/docs/BACKEND_ISSUES.md` the
single home (backend readers are the audience for the fixes) and replacing the
frontend copy with a one-line pointer.
