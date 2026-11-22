# Sign in with GitHub and Google

**Written:** 2026-10-31. **Status: built** 2026-10-31. **Governs:** `FEATURES.md` Phase 4 "OAuth login
(GitHub → Google)". **Builds on:** `DESIGN.md` §3 (`user_identities`) and §7 (account-linking
policy), `AUTH_HARDENING.md` D11 and D21, `MFA_SPEC.md`.

Most people who run servers already have a GitHub account, and many have a Google one. Typing a
new password is the step where they leave. A provider sign-in is one more front door to the same
session issuance: it proves who the person is at the provider, and everything after it - our JWT
pair, the refresh cookie, the second factor - is unchanged.

## Decisions

| # | Decision | Reason |
|---|---|---|
| **O1** | **GitHub and Google**, each on only when its client id and secret are configured (`GITHUB_CLIENT_ID`, `GOOGLE_CLIENT_ID` in the environment; the secrets as the Compose secret files `secrets/github_client_secret` and `secrets/google_client_secret`, created empty by `make secrets` and by `deploy.sh`, as `DEPLOY_SPEC.md` P8 requires of every secret; setup in `OAUTH_SETUP.md`). `GET /auth/oauth/providers` names the ones that are on; any other provider answers `404` | A deployment without an app at a provider must not show a button that cannot work |
| **O2** | The **authorization code flow with `state` and PKCE (S256)**, through `httpx-oauth`; the provider's tokens are used once to read the profile and then dropped - never stored, never logged | `DESIGN.md` §7: a library, not hand-rolled, and we do not call their APIs on the user's behalf |
| **O3** | **The provider sends the browser back to the frontend**, at exactly `{PUBLIC_BASE_URL}/oauth/{provider}` (the one redirect URI registered with the app), and the page posts `{code, state}` to the API. The answer is the one every sign-in gives: a session, or `202 {mfa_token}` | The second factor, the error copy and the "where next" logic already live on the frontend; a redirect from the API would have to smuggle a challenge or an error through a URL |
| **O4** | `start` stores `{provider, intent, PKCE verifier, user}` in Redis under a hash of a fresh 256-bit `state` for ten minutes and sets the `state` as an **HttpOnly cookie** next to the refresh cookie. The finish reads the cookie, requires it to equal the posted `state`, and takes the Redis entry **once** (`GETDEL`) | The cookie ties the finish to the browser that started: an attacker who sends someone a link with their own code cannot sign that person in to the attacker's account (login CSRF). Single use stops a replayed callback |
| **O5** | What the profile must give: a **stable subject** (GitHub's numeric `id`, Google's `sub`) and a **verified email** (GitHub: the primary address from `/user/emails` with `verified`; Google: `email_verified`). Without a verified email the sign-in is refused, `422 oauth_email_unverified` | Identities are keyed on the subject, never the email; a verified address is what every linking rule below reads |
| **O6** | **Who signs in**: the account that holds the identity. Otherwise the active account with that email **if its address is verified**, and the identity is linked to it. Otherwise, with no account on that address, **a new account** is created: the email verified, no password, a personal workspace | `DESIGN.md` §7, word for word: auto-linking only to an address already proven to belong to the account holder |
| **O7** | An account holding that address **whose address is not verified** is not linked: `409 oauth_account_exists` - sign in to it (an emailed code verifies the address) and connect the provider in settings | Somebody can register a password account with a victim's address and wait; linking the victim's GitHub into it would hand the attacker the victim's sign-in |
| **O8** | A **deactivated** account behind the identity or the address answers `403 oauth_account_deactivated` and gets the reactivation mail, as a password sign-in does | The provider proved who it is, so there is nothing to hide; the mailbox remains what reactivates |
| **O9** | A new account's handle is **generated** from the provider's (GitHub `login`, the local part of a Google address), made valid and available, with a short random suffix when taken; it stays **unclaimed**, so `POST /users/me/username` may replace it once (D21). `UserResponse` gains `username_claimed` and `has_password` | D11 and D21 already decided this; the claim endpoint was waiting for the first account created without a chosen handle |
| **O10** | **Connecting while signed in**: `link/start` with a bearer token, finished at `POST /auth/oauth/{provider}/link` with the same user's token; a state started for one cannot finish the other. One identity per provider per account. An identity on another account is `409 oauth_identity_taken`; a second identity of the same provider is `409 oauth_provider_linked`. `GET /users/me/identities` lists them, `DELETE /users/me/identities/{provider}` removes one | The provider email need not match: the person proved the account by being signed in and the provider account at the provider |
| **O11** | Removing the last identity of an account with no password is allowed: an emailed code still signs in to its verified address. And **"forgot password" now mails accounts without a password whose address is verified**, which is how such an account sets one - deactivating still asks for it. The ghost has neither and still gets nothing | No dead end without a special case |
| **O12** | `start` and the finish share one per-IP window (`OAUTH_RATE_LIMIT_PER_IP`, 20 per 15 minutes) that fails closed. A wrong, expired or spent `state` or code is `401 oauth_state_invalid` / `401 oauth_code_invalid`, as a spent reset link is; a provider that cannot be reached is `503 oauth_unavailable` | The finish creates accounts and calls a third party, so it is budgeted like registration |

| **O13** | Connecting needs a **verified address** (`403 email_unverified`, at `link/start` and again at the finish) and **proof of ownership** at `link/start` (`AUTH_HARDENING.md` D22: `password`, or `code` for a passwordless account; `403 reauthentication_required`, `401 invalid_credentials`). Unlinking needs the same proof. The first proof of an address removes identities linked before it (D23) | O7 refuses to link *to* an unverified account from the provider's side; this closes the same hole from the account's side. Otherwise whoever registered a victim's address links their own GitHub, outlives the victim's verification and reset, and signs in for good |

## Contract

```
GET    /auth/oauth/providers                       → {providers: ["github", "google"]}
POST   /auth/oauth/{provider}/start                → {authorize_url}; Set-Cookie oauth_state
POST   /auth/oauth/{provider}/callback {code, state} → 200 session | 202 {mfa_token}
POST   /auth/oauth/{provider}/link/start {password?|code?} (Bearer) → {authorize_url}; Set-Cookie oauth_state
POST   /auth/oauth/{provider}/link {code, state} (Bearer) → 201 IdentityResponse
GET    /users/me/identities                        → {items: [IdentityResponse]}
DELETE /users/me/identities/{provider} {password?|code?} → 204
POST   /users/me/username {username}               → UserResponse; 409 username_already_claimed
IdentityResponse = {provider, login, created_at}
```

`user_identities(id, user_id → users ON DELETE CASCADE, provider, provider_user_id, login,
created_at)`, unique `(provider, provider_user_id)` and `(user_id, provider)`.

## As built

- `domain/users/identities/` holds the provider names, the profile and `IdentityRepository`;
  `OAuthGate` (`use_cases/oauth.py`) is the one place a start and a finish meet the provider, the
  throttle and the state; `GitHubIdentityProvider` and `GoogleIdentityProvider` are the adapters.
- The client secrets reach the API container as environment variables through Compose.
- Found on the way: "forgot password" now mailing passwordless accounts would have mailed the
  ghost a way in; it mails only a passwordless account whose address is verified, and the ghost's
  is not.
- Mutation-checked: without the cookie comparison a state from somebody else's link signs in; without
  the verified-address check a password account registered with somebody's address receives their
  GitHub; without the intent check a link started in settings finishes as a sign-in.
- Verified live against the real GitHub token endpoint (with a placeholder app, so only the refusal
  can be seen): the code is exchanged and refused as `oauth_code_invalid`; the authorize URL carries
  the S256 challenge and the exact redirect URI. A full sign-in needs a registered app.

## Out of scope

Other providers, signing in with a provider's passkey, refreshing the stored `login` when it
changes at the provider, an organisation requiring a provider, using provider tokens for anything
(importing repositories, gists).

## Tests that must exist

- e2e, the provider replaced at the HTTP level: a first sign-in creates a verified, passwordless
  account with an unclaimed handle and a personal workspace; the second one signs in to the same
  account; a verified password account with the address is linked; an unverified one is not
  (`409`, nothing linked); an unverified provider email is `422`.
- The finish without the cookie, with a cookie for another state, and a second time with the same
  state are all refused; the token request carries the verifier whose S256 is the challenge that
  went into the authorize URL.
- An enrolled account gets `202` and no cookie.
- Linking: another account's identity is `409`; a sign-in `state` cannot finish a link.
- The handle is claimed once; "forgot password" mails a passwordless account.
- unit: handles generated from awkward provider names are valid.
