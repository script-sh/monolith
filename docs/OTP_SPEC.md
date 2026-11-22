# Email one-time code sign-in

**Written:** 2026-10-28. **Governs:** `DESIGN.md` §7 "Methods", `FEATURES.md` Phase 3 "Email OTP".
**Builds on:** `AUTH_HARDENING.md` (throttle, session issuer, enumeration-blind login).

A user types their address, receives a six-digit code, types it back, and is signed in. No
password involved. This document records the decisions the existing one-time-*link* machinery
could not answer, because a code is a different object from a link.

## 1. Why the existing `OneTimeTokens` is the wrong tool

| | Link token | Six-digit code |
|---|---|---|
| Entropy | 256 bits | ~20 bits (10⁶ values) |
| Stored as | `sha256(token)` | **must not be `sha256(code)`** |
| Guessing | infeasible | **feasible: 10⁶ tries** |
| Single use | `GETDEL` is enough | `GETDEL` is not enough |

`sha256` of a number below a million is reversed by a loop of a million hashes — milliseconds — so
"store a hash" gives nothing against a Redis dump. The stored value is an **HMAC keyed with the
active signing key**, which a dump does not contain.

More important than the hash is the **attempt budget**. With a million possible codes, an attacker
limited only by a per-IP window and a per-account backoff still gets guesses; what bounds the
whole attack is that **the code dies after N wrong tries**, whoever is guessing.

## 2. Decisions

| # | Decision | Reason |
|---|---|---|
| **D1** | A code is **six digits**, `secrets.randbelow(10**6)`, zero-padded | Typeable from a phone lock screen; the attempt budget, not the length, is the defence |
| **D2** | Valid **10 minutes**, **5 attempts**, then destroyed | 5 guesses against 10⁶ is a 1-in-200 000 success chance per issued code. `DESIGN.md` suggested 5–10 minutes; the shorter end |
| **D3** | A correct guess on the **last** allowed attempt succeeds | The budget is five *guesses*; refusing the fifth because it is the fifth would make it four |
| **D4** | Verification is **one atomic Redis script**: read, count the attempt, compare, delete | Read-then-delete lets two concurrent correct submissions both succeed, which is exactly what "single use" forbids |
| **D5** | Requesting a new code **replaces** the old one and **keeps the tries already spent** on it; wrong guesses are also counted per account across codes (`LOGIN_CODE_MAX_FAILURES`, 20 per day), and past that nothing redeems until the window ends (`AUTH_HARDENING.md` D4a) | Amended (audit W7): resetting the budget on every re-issue made guessing bounded only by the account backoff. A code that exhausts its tries is destroyed, and the next one starts fresh, so a user who burned attempts still recovers |
| **D6** | Resend cooldown **60 s** per account, and a request inside it **does not issue a new code** | The link cooldown is 15 minutes, which is unusable for a code that did not arrive. Issuing anyway would let anyone who knows an address keep invalidating the owner's pending code |
| **D7** | `POST /auth/otp/request` **always answers 202** | Same blindness as `/password/forgot`: malformed, unknown and known addresses are indistinguishable |
| **D8** | `POST /auth/otp/verify` answers the **same 401** for unknown address, malformed code, wrong code, expired code and spent code | Enumeration-blind, like `/login` |
| **D9** | For an unknown address, verify still makes **one Redis call**, against a subject that cannot exist | A known account costs a round trip and an unknown one would not; the password flow spends a dummy hash for the same reason |
| **D10** | A failure counts against the **same per-account and per-IP counters as password login** | One limiter, one policy. Accepted consequence: someone who knows an address can push it into the shared backoff — true of password login already |
| **D11** | Success **stamps `email_verified_at`** if it was NULL | Entering the code proves the mailbox (`DESIGN.md` §7), and Phase 4 OAuth auto-linking reads that column |
| **D12** | **Existing accounts only.** A request for an unregistered address sends nothing | Creating accounts from a code needs the system-generated handle and the one-time username claim (`AUTH_HARDENING.md` D11, D21), a larger decision. The code path does not preclude it |
| **D13** | An unavailable Redis **fails closed** on verify (503) and on request | A sign-in method that degrades to "accept" or "silently drop the mail" is worse than one that is down |
| **D14** | The HMAC key is the **active** entry of the JWT keyring | One secret to manage. Rotating the active key invalidates codes in flight, at most ten minutes of them |
| **D15** | A **deactivated** account gets no code and no reactivation offer here | The password path already offers reactivation by mail; a second path to the same offer buys nothing |

### Accepted, and stated rather than hidden

Someone who knows an address can burn its five attempts with wrong codes, so the owner must request
another. This denies a **pending code**; it never reveals one. The per-IP window (D10) bounds how
often one source can do it, and D5 makes recovery one request away.

## 3. Endpoints

| Method | Path | Body | Answers |
|---|---|---|---|
| `POST` | `/api/v1/auth/otp/request` | `{ "email" }` | `202`, no body, always (D7). `429`/`503` from the throttle |
| `POST` | `/api/v1/auth/otp/verify` | `{ "email", "code" }` | `200` + the login `AccessTokenResponse` and refresh cookie; `401` for every failure (D8) |

The verify body is deliberately **unconstrained** — `code` is a bare string — for the reason
`LoginRequest` is: a `422` for a malformed code would say which inputs are worth trying.

## 4. Structure

New port `application/common/ports/login_code.py` (`LoginCodes`), Redis adapter
`infrastructure/cache/redis_login_codes.py`, settings section `LoginCodeSettings`
(`LOGIN_CODE_TTL_SECONDS`, `LOGIN_CODE_MAX_ATTEMPTS`, `LOGIN_CODE_RESEND_COOLDOWN_SECONDS`), use
cases `RequestLoginCode` and `LoginWithCode`, and a `LoginCodeMailer` beside `AccountMailer` —
separate because `AccountMailer` is built around links and a single shared cooldown.

Redis keyspace: `otp:<user_id>` → hash `{h: <hmac>, n: <attempts>}` with the TTL; `cool:otp:<user_id>`
for D6.

## 5. Test plan

Few, each aimed at a way this can be silently wrong, each pinned by a mutation that reds it alone.

| # | Under test | Mutation |
|---|---|---|
| 1 | Twenty concurrent correct redemptions yield **exactly one** success (D4) | skip the delete on success |
| 2 | Wrong, wrong, then correct within a budget of 3 succeeds (D3) | check exhaustion before comparing |
| 3 | After the budget is spent, the **correct** code is refused (D2) | `>=` becomes `>` |
| 4 | Reissuing resets the budget and kills the old code (D5) | reissue without resetting the counter |
| 5 | The stored value is neither the code nor `sha256(code)` (§1) | store `sha256(code)` |
| 6 | The code expires (TTL is set) | omit the expiry |
| 7 | Unknown, malformed and known addresses all get `202` and the unknown ones send nothing (D7) | answer 404 for unknown |
| 8 | A request inside the cooldown sends no second mail **and keeps the first code valid** (D6) | issue without checking the cooldown |
| 9 | Unknown address and wrong code raise the same error **and both record a failure** (D8, D10) | skip recording for unknown |
| 10 | Success stamps `email_verified_at` (D11) | skip the stamp |
| 11 | A Redis outage on verify is a 503, not a 401 and not a success (D13) | treat the outage as "wrong code" |
| 12 | End to end over HTTP: request, read the mailed code, verify, then replay it and get 401 | — |

## 6. Rollback

Additive: no migration, no table, no change to an existing endpoint. Reverting removes two routes;
codes in Redis expire on their own within ten minutes. A session minted by a code is an ordinary
session and is revoked like any other.

## 7. Out of scope

Account creation by code (D12); a code as a second factor (`AUTH_HARDENING.md` D20 defers MFA); SMS;
a frontend screen — the contract is here and in `FRONTEND_INTEGRATION.md`, and the client is a
separate change.
