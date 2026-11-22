# Personal access tokens — pulling a private playbook by identity

**Written:** 2026-10-30. **Governs:** `FEATURES.md` Phase 4 "Personal Access Tokens".

Today a private playbook opens only to networks on its allow list. That fits an office NAT and
fails a laptop, a CI runner with a changing address, or a fleet behind many egress IPs. A token
says *who* is pulling, which is what "private" means to most people.

## Decisions

| # | Decision | Reason |
|---|---|---|
| **T1** | A token is `sspat_` + 43 url-safe characters (32 random bytes), shown **once** at creation | The prefix makes a leaked token greppable by secret scanners; the entropy makes guessing pointless |
| **T2** | Stored as **sha256 hex** with a unique index, plus the first 12 characters for display | Unlike a six-digit code (`OTP_SPEC.md`), 256 random bits cannot be brute-forced from their hash, so a keyed hash buys nothing here |
| **T3** | Sent as `Authorization: Bearer sspat_…` on `/pull` | A header, never a query string: URLs end up in logs, shell history and proxies |
| **T4** | Private pull is allowed when **the token's owner owns the playbook, or** the address is on the allow list. **A deny rule still wins** over a token | Deviation from `DESIGN.md` §6 ("AND"): requiring both would make a token useless without an allow list, which is the case it exists for. Deny-wins keeps "block this network" absolute |
| **T5** | A token that is unknown, revoked, malformed or whose owner is deactivated is **ignored**, never an error | The answer stays the same 404 a private playbook gives anyone; `/pull` must not become a token oracle |
| **T6** | A token opens the owner's playbooks only, and only for pulling | It is not an API credential; scopes are a later decision |
| **T7** | At most 20 active tokens per account; revoking is `revoked_at`, not delete | The list keeps what existed and when it last worked |
| **T8** | `last_used_at` is written on a successful pull, in its own transaction, failing open | Same reasoning as pull counts: bookkeeping must never cost a response |
| **T9** | Tokens cascade with the user row | The purge hard-deletes the user; a token outliving its owner would be a key to nothing - or to the ghost |
| **T10** | Creating one needs proof of ownership (`AUTH_HARDENING.md` D22: `password`, or `code` for a passwordless account). A password **reset** revokes every token; a password change does not (D24) | A token outlives every session, so a stolen access token must not be able to mint one, and a reset must end the ones an intruder made |

## Endpoints `A`

| Method | Path | Answers |
|---|---|---|
| `GET` | `/api/v1/users/me/tokens` | `{items: [{id, name, prefix, created_at, last_used_at, revoked_at}]}`, newest first |
| `POST` | `/api/v1/users/me/tokens` `{name}` | `201 {id, name, prefix, created_at, token}` — the only time `token` appears; `409 token_limit` |
| `DELETE` | `/api/v1/users/me/tokens/{id}` | `204`; `404` if not the caller's or already revoked |

## Tests

Private playbook: no token → 404; owner's token → 200; another user's token → 404; revoked
token → 404; a deny rule beats the owner's token. A deactivated owner's token stops working. The
token is never stored in clear and never returned by the list. Limit of 20.
