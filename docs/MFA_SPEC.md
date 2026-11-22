# Two-factor sign-in (TOTP)

**Written:** 2026-10-31. **Status: built** 2026-10-31. **Governs:** `TRUST_WAVE.md` T2, `AUTH_HARDENING.md` D20,
`FEATURES.md` Phase 4 "MFA / TOTP". **Builds on:** `AUTH_HARDENING.md` (sessions, throttle), `OTP_SPEC.md`.

A stolen password, or a stolen mailbox for the emailed-code sign-in, is today a whole account, and
since the organisations wave an account can publish what a fleet of servers runs. A second factor
from an authenticator app closes both.

## Decisions

| # | Decision | Reason |
|---|---|---|
| **M1** | Standard **TOTP** (RFC 6238): SHA-1, 6 digits, 30-second steps, one step of drift either way. A 160-bit secret, shown as base32 and as an `otpauth://totp/script.sh:<email>?…&issuer=script.sh` URI | What every authenticator app reads; anything else is a support burden |
| **M2** | The secret is stored **encrypted** (AES-256-GCM, the user id as associated data) under `MFA_KEY`: 64 hex characters, also the `mfa_key` secret file that `make secrets` writes. Unset → setting up answers `503 mfa_unavailable`, and so does signing in to an enrolled account; malformed → startup fails | Unlike a password the server must read the secret back, so a hash is impossible; encryption keeps a database dump from being every second factor. Without the key the only honest answer is to fail closed |
| **M3** | Enrolling is two calls: `POST /auth/mfa/setup` returns the secret (pending, replacing any earlier pending one; `409 mfa_enabled` once on), and `POST /auth/mfa/enable {code}` turns it on with a code from the app and returns **ten recovery codes, once** | Nothing is enforced until the user has proven the app produces codes |
| **M4** | Signing in to an enrolled account - with a password **or** an emailed code - answers **`202`** `{mfa_token, expires_in}` and no session. `POST /auth/mfa/verify {mfa_token, code}` exchanges it for the session. The challenge lives five minutes in Redis and dies after five wrong codes; every wrong code is also a login failure of the account, so the existing per-account block and per-IP window apply | The first factor is not repeated for a typo, and guessing is bounded by the challenge and the account alike. A `202` only ever follows a correct first factor, so it reveals nothing the session would not |
| **M5** | **A code works once**: the step it belongs to is stored, and that step or an earlier one is refused | Inside the 90-second window a code seen over a shoulder would otherwise work again |
| **M6** | Recovery codes: ten, each 80 random bits written `xxxx-xxxx-xxxx-xxxx` (base32, case and dashes ignored on entry), stored as SHA-256, each usable once, accepted wherever a code is. `POST /auth/mfa/recovery-codes {code}` replaces the set | 80 bits make a stored hash safe, which 6-digit codes are not (`OTP_SPEC.md`) |
| **M7** | `POST /auth/mfa/disable {code}` turns it off with an app code or a recovery code. `GET /auth/mfa` → `{enabled, enabled_at, recovery_codes_left}` | Possession of the factor is what removing it should cost |
| **M8** | A password reset, an email verification and a reactivation **do not touch** the second factor of an account whose address is already verified - with one exception: the **first** proof of an address deletes a factor enrolled before it (`AUTH_HARDENING.md` D23) | Otherwise the factor is only as strong as the mailbox, which is the thing it protects against; before the first proof, whoever registered the address may have enrolled it |
| **M9** | A refresh does not ask again: a session that passed the second factor stays passed until it ends. Enabling does not end other sessions; the session list can | The second factor guards how a session starts |

| **M10** | `POST /auth/mfa/setup` asks for proof of ownership (`AUTH_HARDENING.md` D22): `password`, or for a passwordless account a `code` mailed by `/auth/otp/request`. `403 reauthentication_required`, `401 invalid_credentials` | A factor enrolled with a stolen access token would be kept after the owner changes the password and the owner could not remove it |
| **M11** | A wrong code at `disable` and `recovery-codes` is a login failure of the account, and a blocked account is refused with `429` before the code is looked at | Unlimited guesses there, with a stolen token, were a second factor kept for good |

## As built

- `domain/users/mfa/` holds the RFC 6238 arithmetic, recovery codes and `MfaRepository`;
  `SecondFactor` (`application/users/services/second_factor.py`) is the one place a sign-in meets
  the factor; `ManageMfa` and `VerifyMfaSignIn` in `use_cases/mfa.py`.
- Found while building: clearing the account's login failures on a correct password would let its
  holder reset the block between rounds of guessed codes. Failures are now cleared only when a
  session is actually issued; pinned by a test and mutation-checked.
- Verified live: set up from the settings page with a code computed from the shown key, ten
  recovery codes shown, sign-out, sign-in asked for a code, a wrong one refused with the challenge
  kept, the right one signed in.

## Out of scope

Requiring MFA across an organisation, WebAuthn and passkeys, remembered devices, an admin reset for
a user who lost both the app and every recovery code (stated: there is no self-service way back).

## Tests that must exist

- RFC 6238 test vectors; one step of drift accepted, two refused; a code reused in its window refused.
- Password and emailed-code sign-in to an enrolled account give `202` and no refresh cookie; the
  challenge gives the session; a wrong code leaves the challenge usable, the fifth kills it.
- A recovery code works once and in any case or dash layout.
- A password reset leaves MFA on.
- The stored secret is not the secret; the wrong user id cannot decrypt it.
- No `MFA_KEY`: setup is `503`, and so is signing in to an enrolled account.
