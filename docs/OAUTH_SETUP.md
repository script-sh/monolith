# Setting up sign-in with GitHub and Google

The code is in `OAUTH_SPEC.md`; this is what a person has to do once per environment. A provider is
offered only when **both** its client id and its secret are set, so until then the buttons simply do
not appear.

| | Where it goes | Secret? |
|---|---|---|
| `GITHUB_CLIENT_ID`, `GOOGLE_CLIENT_ID` | `.env` locally, `deploy/.env.prod` on the server | no - it is in every authorize URL |
| GitHub client secret | the file `secrets/github_client_secret` | yes |
| Google client secret | the file `secrets/google_client_secret` | yes |

`make secrets` (and `deploy/deploy.sh`) create both secret files **empty**, which leaves that
sign-in off. A trailing newline in a secret file is trimmed. A secret never goes into `.env`:
`DEPLOY_SPEC.md` P8 keeps every secret in a file.

The redirect URI is always `{PUBLIC_BASE_URL}/oauth/{provider}` - the **frontend**, not the API:

| Environment | GitHub | Google |
|---|---|---|
| local | `http://localhost:3000/oauth/github` | `http://localhost:3000/oauth/google` |
| production | `https://app.<domain>/oauth/github` | `https://app.<domain>/oauth/google` |

It must match character for character, or the provider refuses before anybody signs in.

## GitHub

1. github.com → your avatar → **Settings** → **Developer settings** → **OAuth Apps** → **New OAuth
   App**. (For a shared app: the organisation's **Settings** → **Developer settings** instead.) An
   *OAuth App*, not a *GitHub App*.
2. **Application name** `script.sh (local)`; **Homepage URL** `http://localhost:3000`;
   **Authorization callback URL** from the table above. Leave **Enable Device Flow** off.
3. **Register application**. Copy the **Client ID**. Press **Generate a new client secret** and
   copy it at once - GitHub shows it only now.
4. `GITHUB_CLIENT_ID=<client id>` in `.env`; the secret into the file:
   `printf '%s' '<client secret>' > secrets/github_client_secret`.

A GitHub OAuth App has **one** callback URL, so production needs its own app. GitHub signs a person
in only with a **verified primary** email (`OAUTH_SPEC.md` O5): one without gets
`oauth_email_unverified`.

## Google

1. [console.cloud.google.com](https://console.cloud.google.com) → the project picker → **New
   project** (`script-sh`), and select it.
2. **APIs & Services** → **OAuth consent screen** (shown as **Google Auth Platform** in newer
   consoles) → **Get started**:
   - **App name** `script.sh`, **User support email** yours;
   - **Audience**: **External**;
   - **Contact information**: your email; accept the policy; **Create**.
3. **Data access** → **Add or remove scopes**: `openid` and `.../auth/userinfo.email`. Both are
   non-sensitive, so no Google review is needed. **Save**.
4. **Audience** → **Test users** → add the Google accounts that will try it. While the app is in
   **Testing**, only these can sign in; **Publish app** opens it to everybody (with these two
   scopes it goes live without a review).
5. **Clients** (or **Credentials** → **Create credentials** → **OAuth client ID**) → **Web
   application**, name `script.sh (local)`. **Authorized redirect URIs**: the Google URI from the
   table - add the production one here too when there is one. **Authorized JavaScript origins**
   can stay empty: the code is exchanged by the API, not the browser.
6. **Create**. Copy the **Client ID** and the **Client secret** (download the JSON as well: newer
   consoles show the secret only once).
7. `GOOGLE_CLIENT_ID=<client id>` in `.env`; the secret into the file:
   `printf '%s' '<client secret>' > secrets/google_client_secret`.

## Console and the CORS list

Console is a second browser client on a sibling host (`console.<domain>`; locally its own port). It
calls the API with the refresh cookie, so its origin must be allowed, and `POST /auth/handoff` needs
to know where to send the browser:

| Variable | Value |
|---|---|
| `CONSOLE_BASE_URL` | Console's bare origin: `http://localhost:3001` locally, `https://console.<domain>` in production. No path, no trailing slash. Unset keeps the handoff off (`503 console_unavailable`) |
| `CORS_ALLOWED_ORIGINS` | must list the same origin next to the app's, comma-separated; otherwise the API refuses to start |

The provider's redirect URI is unchanged: signing in with GitHub or Google still returns to the app
(`{PUBLIC_BASE_URL}/oauth/{provider}`), never to Console, so nothing is registered at GitHub or
Google for it. Console signs in on its own or arrives through the handoff
(`AUTH_HARDENING.md` D27).

## Turning it on

Locally, from the repository root: `docker compose up -d api` (or `make up`). Then
`curl -s localhost:8000/api/v1/auth/oauth/providers` should name the provider, and the sign-in page
shows its button. On the server: `deploy/deploy.sh`.

## When it does not work

| What you see | Why |
|---|---|
| No button | the id or the secret file is empty, or the API was not restarted |
| The API does not start: "must be set together" | one half is set and the other is not |
| GitHub: "The redirect_uri is not associated with this application" / Google: `redirect_uri_mismatch` | the URI in the app differs from `{PUBLIC_BASE_URL}/oauth/{provider}` |
| Google: "Access blocked: app has not completed verification" | the account is not a test user while the app is in Testing |
| "The provider did not confirm the sign-in" (`oauth_code_invalid`) | a wrong secret, or the code was used twice |
| `oauth_account_exists` | an account has that email but never verified it: sign in to it (an emailed code verifies the address), then connect the provider in Settings |
