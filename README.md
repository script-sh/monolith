# monolith

The first script.sh backend repository.

Docs: [what & why](docs/PROJECT_DESCRIPTION.md) · [design](docs/DESIGN.md) ·
[roadmap](docs/FEATURES.md)

## Running it

```bash
cp .env.example .env
echo "JWT_SECRET_KEY=$(openssl rand -hex 32)" >> .env   # required, no default

make install
make up        # Postgres
make migrate
make run       # http://localhost:8000
```

API reference is generated from the code: <http://localhost:8000/docs> when
`ENABLE_API_DOCS=true`. The same schema is committed as
[`docs/openapi.json`](docs/openapi.json) — generate clients from it rather than
transcribing types, and run `make openapi` after changing a route, which CI enforces.

On Safari, set `REFRESH_COOKIE_SECURE=false` in your `.env`. Chrome and Firefox allow
a `Secure` cookie on `http://localhost`; Safari does not, so the refresh cookie is
dropped with no error anywhere.

`make check` runs ruff, mypy and pytest. The container-backed tests need Docker;
`uv run pytest -m "not integration"` skips them.

## Auth

A session is a pair: a short-lived **access token** (15 min) returned in the JSON
body, and a long-lived **refresh token** (30 days) set as a cookie.

| Method | Path | What it does | Needs |
|---|---|---|---|
| `POST` | `/api/v1/auth/register` | Creates an account, then starts a session | — |
| `POST` | `/api/v1/auth/login` | Exchanges an email and password for a session | — |
| `POST` | `/api/v1/auth/refresh` | Issues a new access token and replaces the refresh token | refresh token |
| `POST` | `/api/v1/auth/logout` | Ends this session. Answers 204 even if the token was already dead | refresh token |
| `POST` | `/api/v1/auth/logout-all` | Ends the user's sessions on every device | access token |
| `GET` | `/api/v1/users/me` | Returns the signed-in user's id, email, username and timestamps | access token |

Send the access token as a header:

```
Authorization: Bearer <access_token>
```

## Playbooks

A playbook is a container; a **version** is an immutable snapshot of its ordered
steps. Every save mints a new version — there are no drafts, and a published
version is never edited. Steps are typed JSON, stored content-addressed and
deduplicated globally by the SHA-256 of their canonical form.

| Method | Path | What it does | Needs |
|---|---|---|---|
| `POST` | `/api/v1/playbooks` | Creates a playbook and its version 1 in one transaction | access token |
| `GET` | `/api/v1/playbooks` | Lists the caller's playbooks, newest first, `limit`/`offset` + `total` | access token |
| `GET` | `/api/v1/playbooks/{id}` | One playbook **with the steps and context of its current version** | access token |
| `PATCH` | `/api/v1/playbooks/{id}` | Renames it. Nothing else about a playbook is editable | access token |
| `POST` | `/api/v1/playbooks/{id}/delete` | Soft-deletes it **and revokes every one of its versions** | access token |
| `GET` | `/api/v1/playbooks/{id}/versions` | Lists that playbook's versions, newest first | access token |
| `POST` | `/api/v1/playbooks/{id}/versions` | Mints a new version from a complete step array | access token |
| `GET` | `/api/v1/versions/{id}` | One version by its own id, the way `/pull` will address it | access token |

Editing sends the **whole** step array, never a delta. Sending an array identical
to the current version answers `409` rather than minting an empty history entry.

**Not built yet:** AI generation, the compiler, the blocking validation gate, and
`/pull`. `/pull` must not ship before the gate — versions minted today were never
checked, which is only safe while nothing can execute them.

## Operating notes

**The ghost account must exist before the purge job runs.** The migration seeds a
`ghost` user that a departing account's non-private playbooks are reassigned to, so
that pull URLs already in use do not die with their author. `python -m src.app.jobs
purge-accounts` aborts loudly if it is missing rather than deleting anything — which
is what you want, but it means any fixture or script that truncates `users` has to
re-seed it. It is found **by username**, never by id.

The refresh token is an `HttpOnly` cookie scoped to `/api/v1/auth`, so JavaScript
can't read it and the browser only sends it to those endpoints. **Browsers must
therefore call refresh and logout with `credentials: 'include'`**, or the cookie
never arrives and the request fails with a 401. Clients without a cookie jar, like
`curl` or a CLI, can put `{"refresh_token": "..."}` in the request body instead.

Refreshing always replaces the refresh token. If a token that was already replaced
turns up again, we assume it was stolen and revoke every session that user has —
so a 401 from refresh means the session is over and the user has to sign in again.

## Things that look like bugs but aren't

- **Logout doesn't invalidate the access token.** It ends the refresh chain, so the
  session dies within 15 minutes. Killing a live access token needs a denylist, which
  arrives with Redis in phase 3. An e2e test pins the current behaviour.
- **Login has no rate limit.** bcrypt's cost is the only brake for now; the throttle
  ships with the same Redis work.
- **Every failed login looks identical.** Wrong password, unknown address and malformed
  input all return the same 401, on purpose — otherwise the endpoint tells you which
  accounts exist.
- **A deleted user's email stays taken.** `UNIQUE(email)` ignores `deleted_at`, so
  reusing the address needs an admin hard-delete.
- **`email_verified_at` is always NULL** after a password signup. Nothing in that flow
  proves the address is real, which matters when OAuth linking lands in phase 4.
