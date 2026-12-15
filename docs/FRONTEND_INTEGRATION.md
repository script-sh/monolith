# script.sh — Backend contract for the frontend

What the backend exposes today, how its auth works, and what it does **not** have yet.

Audience: whoever (human or agent) builds the UI client. This is a description of the
running code, not a plan — anything listed under [Not built yet](#not-built-yet) has no
endpoint behind it, so do not write UI against it.

Source of truth for the *reasoning* behind any of this:
[`DESIGN.md`](./DESIGN.md) §7 and [`AUTH_HARDENING.md`](./AUTH_HARDENING.md).

---

## 1. Shape of the API

| | |
|---|---|
| Base path | `/api/v1` |
| Health check | `GET /health` (unversioned, no auth) |
| Content type | `application/json` everywhere |
| OpenAPI | `/docs`, `/redoc`, `/openapi.json` — **404 unless `ENABLE_API_DOCS=true`** |
| Contract | [`openapi.json`](./openapi.json) is committed and CI fails if it drifts |

**Generate your types from [`openapi.json`](./openapi.json)** rather than transcribing
anything below. This document explains behaviour the schema cannot express; the schema is
what is authoritative about shapes.

**Origins.** CORS is configured and credentialed. `CORS_ALLOWED_ORIGINS` is a
comma-separated allowlist that defaults to `http://localhost:3000`; a wildcard is refused
outright, because a browser discards a credentialed response carrying one and the refresh
cookie would go missing with no error anywhere. Preflights are cached for 10 minutes, and
the CORS headers survive error responses too — a `401` or a rejected `Host` still arrives
as a readable status rather than an opaque network failure.

**But the cookie still constrains where you deploy.** `SameSite=Strict` means the frontend
and the API must share a **registrable domain**. `localhost:3000` → `localhost:8000` and
`app.script.sh` → `api.script.sh` both work; `script-sh.vercel.app` → `api.script.sh`
does **not** — the browser omits the cookie and refresh answers 401, silently. Making that
work needs `REFRESH_COOKIE_SAMESITE=none` plus the double-submit CSRF token that is
deliberately not built. Raise it before deploying that way.

## 2. Auth model

Two tokens, deliberately carried differently:

**Access token** — returned in the JSON body, TTL **15 minutes**. Send it as
`Authorization: Bearer <token>`. Keep it in memory; putting it in `localStorage` hands it
to any XSS.

**Refresh token** — set as a cookie by the backend, TTL **30 days**:

```
refresh_token=…; HttpOnly; Secure; SameSite=Strict; Path=/api/v1/auth
```

Unreachable from JavaScript, and the `Path` means the browser only sends it to
`/api/v1/auth/*`. A browser client therefore never touches the refresh token itself: call
`POST /api/v1/auth/refresh` with credentials and the cookie rides along. (The endpoint also
accepts `{"refresh_token": "…"}` in the body, which exists for `curl` and a future CLI —
a browser app should not use it.)

**Rotation.** Every refresh issues a new pair and invalidates the old one. Presenting a
refresh token that was already rotated is treated as theft — **every** session for that
user is revoked — but only outside a 10-second grace window, and only when the token was
retired by *rotation* rather than by a logout.

That distinction is what makes two browser tabs safe: if both cold-load and refresh at
once, one wins and the loser simply gets a `401` with every other session left alone.
Serialising refreshes behind one shared promise is still worth doing, since the loser's
request is wasted, but a race is no longer a mass logout. The same rule means a client
that logs out and later retries with the stale token gets a plain `401` instead of losing
its other devices.

**Cheaper still: do not refresh to find out whether you are signed in.** `GET
/auth/session` answers that read-only — see §3.

## 3. Endpoints

`A` = requires `Authorization: Bearer`.

| | Method | Path | Body | Success |
|---|---|---|---|---|
| | `POST` | `/auth/check-email` | `{email}` | `200` `{exists}` |
| | `GET` | `/auth/session` | — (cookie, or `Bearer`) | `200` `{authenticated, user}` |
| | `POST` | `/auth/register` | `{email, password, username}` | `201` + session |
| | `POST` | `/auth/login` | `{email, password}` | `200` + session |
| | `POST` | `/auth/otp/request` | `{email}` | `202` **always** |
| | `POST` | `/auth/otp/verify` | `{email, code}` | `200` + session |
| | `POST` | `/auth/refresh` | — (cookie) | `200` + session |
| | `POST` | `/auth/logout` | — (cookie) | `204` |
| A | `POST` | `/auth/logout-all` | — | `204` |
| A | `GET` | `/users/me` | — | `200` + user |
| A | `PUT` | `/users/me/onboarding-intent` | `{intent: "solo" \| "team" \| "company"}` | `200` + user; `422 invalid_onboarding_intent` |
| | `GET` | `/users/{username}` | — | `200` + public profile |
| A | `POST` | `/auth/verify-email/request` | — | `202` |
| | `POST` | `/auth/verify-email/confirm` | `{token}` | `204` |
| | `POST` | `/auth/password/forgot` | `{email}` | `202` **always** |
| | `POST` | `/auth/password/reset` | `{token, new_password}` | `204` |
| A | `POST` | `/auth/password/change` | `{current_password, new_password}` | `204` |
| A | `POST` | `/users/me/deactivate` | `{password}` | `204` |
| | `POST` | `/auth/reactivate/confirm` | `{token}` | `204` |
| A | `GET` | `/auth/sessions` | — | `200` + session list |
| A | `DELETE` | `/auth/sessions/{jti}` | — | `204` |

**Session response** (register / login / refresh):

```json
{ "access_token": "eyJ…", "token_type": "bearer", "expires_in": 900 }
```

**Session probe** (`GET /auth/session`) — **always `200`**, never `401`, because not being
signed in is the commonest cold-load case rather than an error:

```json
{ "authenticated": true,  "user": { "id": 1, "email": "a@b.co", "…": "…" } }
{ "authenticated": false, "user": null }
```

It is **read-only**: no rotation, no writes, so a page load can ask as often as it likes.
It reads the cookie first and falls back to `Authorization: Bearer`, so a CLI holding only
an access token can ask the same question. A revoked access token reports `false`.

**Email probe** (`POST /auth/check-email`) — `{"exists": true|false}`, for an email-first
sign-in funnel: step one takes an address, step two becomes either "enter your password"
or "create one". It agrees with what registration will do, deactivated accounts included,
so a `false` here will not be met by a `409` on submit. Rate-limited per IP (30 / 15 min);
on `429` fall back to asking for a password and resolving after submit.

**User response** (`GET /users/me`):

```json
{ "id": 1, "email": "a@b.co", "username": "marat",
  "email_verified_at": null, "created_at": "2026-08-20T10:00:00Z",
  "onboarding_intent": null }
```

`onboarding_intent` is `"solo"`, `"team"`, `"company"` or `null`. `PUT /users/me/onboarding-intent {intent}`
overwrites it at any time and answers the user.

**Session list** (`GET /auth/sessions`) — the account's live sessions, newest first:

```json
[ { "jti": "9f1c…", "user_agent": "Mozilla/5.0 …", "created_ip": "203.0.113.7",
    "issued_at": "2026-08-20T10:00:00Z", "last_used_at": "2026-08-20T10:15:00Z",
    "expires_at": "2026-09-19T10:00:00Z", "is_current": true } ]
```

`is_current` marks the caller's own session, so a "sign out this device" row can be
labelled instead of guessed at. `DELETE /auth/sessions/{jti}` ends one; a `jti` belonging
to another account answers the same `404` as one that does not exist. Note it ends only the
refresh chain — that device's access token keeps working for the rest of its 15 minutes,
because the denylist is keyed per token and this is not the one being presented.

**Public profile response** (`GET /users/{username}`) — no auth, and deliberately narrow:

```json
{ "username": "marat", "joined_at": "2026-08-20T10:00:00Z" }
```

**Field rules.** Password 8–72 bytes (bcrypt's own ceiling). Email max 70 chars — short,
and a known limitation.

**Username is required at signup and can never be changed.** It is a public identity, so
the rules are strict: 3–50 chars, lowercase letters, digits, `_` and `-`, must start and
end alphanumeric, no repeated separator, not all digits, not a reserved word (`admin`,
`api`, `pull`, `me`, `docs`, …). Two further rejections are worth handling in the UI
because they are not guessable from the input alone:

- A handle that merely **looks like** an existing one is refused — `paypa1` beside
  `paypal`. It answers `409 username_already_taken`, the same as a plain collision, and
  deliberately does not say which handle it resembles.
- A handle **retired with a purged account** is never reissued: `409 username_retired`.

So a signup form should validate the shape client-side, then still be ready for a `409` on
submit. Shape rules answer `422` and collisions `409`, both in the one envelope of §4, and
both naming the offending field — registering with the address *and* the handle already
taken reports both at once, so the form is corrected in a single round trip.


### Signing in with an emailed code

A six-digit code replaces the password. `POST /auth/otp/request` takes an address and **always
answers 202**, whether or not it is registered — the same blindness as `/password/forgot`. A
registered address is mailed a code valid for **10 minutes** and usable **once**.
`POST /auth/otp/verify` takes `{email, code}` and answers exactly like `/auth/login` on
success: `200`, an `access_token` and the refresh cookie. **Every failure is the same `401`** —
unknown address, malformed code, wrong code, expired, already used — so do not try to tell the
user which one it was; there is nothing in the response to read.

What the screen has to own:

- **Five wrong guesses destroy the code**, and the correct one is refused after that. Say "request
  a new code", not "try again". Requesting one replaces the old code and gives a fresh budget.
- **A resend inside 60 seconds mails nothing** and still answers 202. Disable the button for a
  minute rather than letting people hammer it; a second press does not make the first mail late.
- Failures share the **per-account backoff with password login**, so after five of them in a row
  expect `429` with `Retry-After`, for the password form too. Existing accounts only: an address
  nobody registered gets a `202` and no mail, and cannot be told from one that did.
- A deactivated account gets no code. It still reaches the reactivation offer by the password
  route.

Treat the code as a secret: it signs somebody in. Never log it, never put it in a URL.

### Playbooks and versions `A`

A **playbook** is a mutable container; a **version** is an immutable snapshot of its ordered
steps. Every save mints a version — there are no drafts, so unsaved editor state is yours to
hold. A published version is never edited and never disappears except by revocation.

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/v1/playbooks` | Creates the playbook **and its version 1** in one transaction |
| `GET` | `/api/v1/playbooks?limit=&offset=&q=&tag=&workspace=` | One workspace's playbooks (personal by default), most recently updated first. **No steps**. Optional title search and tag filter |
| `GET` | `/api/v1/playbooks/{id}` | One playbook **with its current version's steps** — the editor's single cold-load request |
| `PATCH` | `/api/v1/playbooks/{id}` | Renames it. `title` is the only editable field |
| `POST` | `/api/v1/playbooks/{id}/delete` | Soft-deletes it **and revokes every version** |
| `GET` | `/api/v1/playbooks/{id}/versions?limit=&offset=` | That playbook's history, newest first |
| `POST` | `/api/v1/playbooks/{id}/versions` | Mints a new version from a complete step array |
| `GET` | `/api/v1/versions/{id}` | One version by its own id |
| `GET` | `/api/v1/versions/{id}/script` | The compiled Bash `/pull` serves for that version, as JSON |
| `PUT` | `/api/v1/playbooks/{id}/tags` | Replaces the playbook's tags |
| `GET` | `/api/v1/tags` | The caller's tags with how many live playbooks use each |

Create and mint take the same `steps` shape — a `payload` (the typed action) plus an optional
per-step `context`:

```jsonc
{ "title": "Nginx on a fresh box",
  "targets": ["ubuntu", "debian", "alpine"],
  "context": { "cwd": "/opt/app", "env": { "NODE_ENV": "production" } },
  "steps": [
    { "payload": { "module": "package", "name": "nginx" },
      "context": { "cwd": "/opt/app" } },
    { "payload": { "module": "command", "argv": ["systemctl", "enable", "nginx"] } }
  ] }
```

Fourteen modules exist: `package`, `directory`, `command`, `raw_shell`, and the library added on
2026-10-30 — `file`, `line_in_file`, `service`, `user`, `download`, `sysctl`, then `group`,
`assert`, `cron`, `template`. `GET /api/v1/modules` lists them with schemas and examples. Shapes and examples
are in `DESIGN.md` §4, the decisions behind them in [`MODULES_SPEC.md`](./MODULES_SPEC.md). Every
payload and every context object **forbids unknown keys** — a stray field is a `422`, not a
silent drop.

What an editor has to say about the library, because the schema cannot:

- **`file.content` is literal.** `${NAME}` is written as those characters; it is not a secret
  placeholder here.
- **`service` needs `state`, `enabled` or both.** Neither is a `422`.
- **`user.groups` comes back sorted and deduplicated**, and is only ever added to. On Alpine,
  `shell` and `home` apply when the account is created, not afterwards.
- **`download` needs `https://` and a lowercase 64-hex `sha256`.** A minimal Ubuntu or Debian
  image has neither `curl` nor `wget`; the step then fails with a message saying so — worth a
  hint when the target is not Alpine.
- **`sysctl` needs the `sysctl` binary** (`procps` on Debian/Ubuntu, built into Alpine).
- **`template` expands `${NAME}` on the target and nothing else**; its placeholders appear in
  `required_variables`. `file` is the literal one — offer both, and say which is which.
- **`cron` needs a cron daemon on Ubuntu/Debian** (`package: cron`); Alpine has `crond`. `%` is
  escaped for the author; `@reboot` is refused.
- **`assert` stops the run** with a named reason; it belongs first.

**`run_as` is storable and not compilable.** The field is in the context schema and
`DESIGN.md` §3 documents its pattern, but the gate refuses it in either context layer with
`422 context_not_supported` — the compiler has no form for it, and emitting one quietly as
`su`/`sudo` would change who the script runs as without saying so. Do not offer it in the
editor. It was in this section's own example until 2026-10-24, when the first publish against
a live stack refused that example.

**Editing sends the whole array, never a delta.** The client holds the full step list and
posts all of it; the server mints from that. An array identical to the current version
(same steps, same context, same `targets`) answers **`409 version_unchanged`** and mints
nothing — that is the double-clicked Save, and it is deliberately distinguishable from a
successful save rather than silently succeeding.

**Playbook fields are named `default_targets` and `default_context`; version fields are
named `targets` and `context`.** The names differ because the things differ: the playbook's
are defaults for the *next* mint, and editing them changes nothing about an already-issued
link. A version's are frozen at mint. Changing the targets between versions is fine — supply
`targets` on the next mint.

**A version runs on a set of targets** (`UNIVERSAL_SPEC.md`): `targets` is a non-empty list
from `ubuntu`, `debian`, `alpine`, always answered in that order; a new playbook without one
gets all three. One script serves them all - it detects the machine first and stops before any
step on one it was not made for. A `package` step whose name differs on Alpine carries
`names: {"apk": "<name>"}`. `os_target` is still **accepted** in requests as the shorthand for
one target (both at once is `422`), and still **answered**, deprecated: the target when there
is exactly one, `null` otherwise. Read `targets`; `os_target` will be removed.

**Rolling back** (`ROLLBACK_SPEC.md`): `POST /api/v1/playbooks/{id}/restore {version_id}`
mints the **next** version with that version's steps, contexts and targets - through the same
gate, denylist and four-eyes approval as any edit - and answers it like a mint (`201`, a version).
It names what it restores in `restored_from_version_id`, which every version and version summary
carries (`null` otherwise). `404 version_not_found` for a version of another playbook, `409
version_revoked`, `409 version_unchanged` when the current version already is that content;
editors and up only.

**The fleet** (`FLEET_SPEC.md`): servers enrol themselves with a machine token (`POST
/api/v1/agent/enroll`, done by `scriptsh agent`) and check in with their own credential. The UI
reads and labels them: `GET /api/v1/workspaces/{id}/machines?selector=role=web,env=prod&q=&status=
online|offline|revoked&playbook_id=<uuid>` (view; `{items, total}`, sorted by name; `playbook_id` keeps
only the machines that pulled or applied that playbook in the last 30 days, before the page is cut, so
`total` counts only them), `GET /api/v1/machines/{id}` (view;
with `facts` - OS, kernel, arch, CPUs, memory, disks, installed packages, services, uptime),
`PATCH /api/v1/machines/{id} {name?, labels?: ["key=value"]}` and `DELETE /api/v1/machines/{id}`
(manage; revokes, the row stays). Labels come back as an object `{key: value}`. **A machine keeps the
labels it sent at enrolment only when its token has `agent_labels: true`** (security gap S12); by default
it enrols with none and an admin labels it here, so say "label it" beside a freshly enrolled machine.
Enrolment is throttled - 10 per address and 60 per token every 10 minutes, `429` with `Retry-After`,
and also `429` for a minute when the limiter is down. `online` is "seen in
the last 15 minutes". On a playbook's Machines tab an enrolled server is its own row, keyed
`host:<machine id>`, with the machine's name as `token_name`. Every machine in the list and the
detail carries `playbooks: [{playbook_id, title, version_id, version_number, current, last_at, via:
"pull" | "apply"}]` - what it fetched or was made to apply in the last 30 days, newest first, at most
20; `current: false` means a newer version has been published since
(`CAPABILITIES_WAVE2_SPEC.md` W6).

**Payloads come back as stored, not as sent.** They are returned post-canonicalisation, with
defaults materialised and strings NFC-normalised, because that is what was hashed. Send
`{"module":"package","name":"nginx"}` and the response carries
`{"module":"package","name":"nginx","state":"present"}`. Do not diff a response against your
request expecting equality.

Each step also carries its `hash_id` — a stable list key, and a way to see that two steps are
literally the same stored action. There is no endpoint that looks a step up by hash.

**Deleting is not casual.** `POST /{id}/delete` (not `DELETE`) takes
`{"confirm_title": "<the exact current title>"}` and answers `204`. It revokes every version,
so any pull URL for that playbook dies permanently. There is no undo. Worth a confirmation
dialog that says so.

**Limits:** 256 steps per version, 64 KiB per step payload. In practice the **1 MiB request
body cap bites first** — see §4.

`GET /api/v1/versions/{id}` is owner-only and is **not** the public pull URL. It shares an id
with the future `/pull/<version_id>`, which will be an unauthenticated capability link; the
two are not the same endpoint and must not be treated as one.

### The pull endpoint `P`

**`GET /pull/{id}` is not in `openapi.json`, on purpose**, so it is specified here instead.
The route is registered for every HTTP method in order to answer 405 itself, and six generated
operations that exist only to do that would be contract noise.

No credentials. The id is a **version id** (the pinned form) or a **playbook id** (the moving
"latest" form, which answers 404 until its owner enables it with the access endpoint below).

| Status | Body | When |
|---|---|---|
| `200` | the script, `text/x-shellscript; charset=utf-8` | servable |
| `304` | empty | the caller sent a matching `If-None-Match` |
| `404` | `# script.sh: …` | unknown or malformed id, a live private playbook, or a latest link that is off |
| `405` | `# script.sh: …` | anything but `GET` or `HEAD` |
| `409` | `# script.sh: …` | the version predates the gate and was never checked; the owner republishes |
| `410` | `# script.sh: …` | the version is revoked, which includes every version of a deleted playbook |
| `429` | `# script.sh: …` | throttled per IP |

**An Alpine target needs `bash` and `curl` installed first.** Every compiled script is bash —
`#!/usr/bin/env bash`, `set -euo pipefail`, and `raw_shell` is checked as bash — and a fresh
Alpine has neither: busybox `ash` is its shell by design, on servers as well as in containers.
For a version whose `targets` include `alpine`, show `apk add bash curl` above the command, or the
first thing a user sees is `bash: not found`. The Debian family ships `bash`; its minimal
*container* images lack `curl`, its server images do not. Found by executing the scripts, not by
reading them — `PIPELINE_SPEC.md` §9.

**Nothing here ever answers the JSON error envelope**, unlike every other endpoint. The body is
piped into a shell, so every non-200 is plain text whose lines all begin with `#` — a pipeline
that ignores the status code then executes nothing. Do not parse these bodies; read the status.

Caching: the pinned form sends `Cache-Control: private, no-cache` with an `ETag`, so a repeat
fetch costs a 304 but revocation and a visibility change take effect on the next request. The
latest form sends `no-store`.

**A new playbook is private.** Every create starts `visibility: "private"` — a plain create, a
fork, and a playbook created by approving a change request — so its `/pull` link answers `404`
to everyone until it is made public, and it cannot be listed in the catalog. Say so after
creating, and offer the switch below rather than letting a copied run command fail silently.

**`PATCH /api/v1/playbooks/{id}/access`** `A` — `{"visibility": "public"|"private", "latest_link_enabled": bool}`,
both optional, and an omitted field is left alone rather than reset. Returns the playbook
summary. Separate from the rename PATCH because the write underneath is a targeted update of
only the supplied columns.

**IP rules** `A` — `GET /api/v1/playbooks/{id}/ip-rules` → `{items: [{id, mode, cidr, created_at}]}`,
oldest first; `POST` the same path with `{mode: "allow"|"deny", cidr}` → `201` the rule;
`DELETE /api/v1/playbooks/{id}/ip-rules/{rule_id}` → `204`. A bare address is one host and comes
back as `/32` or `/128`. A network written with host bits set, such as `10.0.0.1/8`, is
**`422 invalid_cidr`** whose message names both readings — show it as is; a duplicate is
`409 ip_rule_exists`; more than fifty is `409 ip_rule_limit`.

What the screen has to say, because the rules alone do not:

- **Deny applies whether the playbook is public or private, and wins over allow.**
- **Allow only matters on a private playbook.** On a public one it is stored and has no effect —
  show such rules as inactive rather than hiding them, so going private does not surprise anyone.
- A private playbook with **no allow rule is refused to everyone**, the owner included. IP is not
  identity: anyone behind an allowed office NAT or VPN can pull.
- A rule takes effect **on the next pull** of every existing link, including a client that holds
  a cached copy.

Two fields appear on existing shapes: `visibility` and `latest_link_enabled` on every playbook
response, and **`pullable`** on every version object — false for a version minted before the
gate existed, which is how an owner learns it is not servable without waiting for somebody's
`curl` to answer 409.

### Short ids and `/r/{short}` `P`

Every playbook and every version carries **`short_id`**: eight characters of `[0-9A-Za-z]` from a
CSPRNG, unique across playbooks and versions together, never changing. It is on every playbook
response (`short_id` at the top level) and every version object (detail, summary, list).

- **`GET /r/{short}`** (and `HEAD`, and **`GET /r/{short}/signature`**) `P` — the public short link,
  for `curl -fsSL https://<api>/r/<short> | bash`. A version's short id serves that version (pinned);
  a playbook's serves its latest servable version **only while its latest link is on**, exactly as
  `/pull/<playbook id>` does. It runs the same `PullScript` as `/pull`, so every check applies -
  IP rules, the analysis gate, four-eyes, expiry and counted uses (a `GET` here spends a use like
  one on `/pull`) - and every answer above, status and `#`-commented body, is the same.
  **Anonymous only:** an `Authorization` header is ignored, so a private playbook is the plain
  `404` here even for its owner. A uuid is not accepted (`404`). Show the curl line only for a
  public playbook; for a private one show `scriptsh run <short>`.
- **`/pull/{id}` and `/pull/{id}/signature` accept a short id too**, behind the same checks and
  with a token honoured as for a uuid - this is what `scriptsh run <short>` fetches.
  `POST /pull/{version_id}/runs` stays uuid-only.
- **`GET /api/v1/short-ids/{short_id}`** `A` → `{short_id, playbook_id, version_id | null}`
  (`version_id` null when the short id is the playbook's). For a member who can view the playbook;
  anybody else, a deleted playbook and an unknown id are all **`404 short_id_not_found`** - a short
  id is handed around like a link, so a 403 would confirm it is live. A malformed one is `422`.

The served bytes are the same whichever form asked for them (signing v2): nothing about the
caller, the form or the query reaches the script.

### Forking a playbook `A`

Specified in [`FORK_SPEC.md`](./FORK_SPEC.md).

- **`POST /api/v1/playbooks/fork {version_id, workspace_id?, title?}`** → `201` with the new playbook,
  exactly like a create. `workspace_id` omitted means the caller's personal workspace; creating there
  needs editor or above (`403`). The title defaults to `<source> (fork)`.
- A version the caller cannot read - private and not their workspace's, revoked, awaiting approval,
  rejected, or unknown - is **`404 version_not_found`** with one body. For anybody outside the
  workspace the test is exactly what an anonymous pull from the caller's address would be served now,
  so a held version, an expired or used-up link and an address a deny rule names are the same `404`
  (security gap S9); a member still forks them. A member of the source's
  workspace can fork any of its versions; anybody signed in can fork a public one, which is how a
  pull link someone shared becomes their own playbook.
- **A fork starts private**, whatever the source, as every new playbook does.
- The target workspace's rules apply: a denylisted step is `422 policy_violation` on the step field,
  four-eyes puts version 1 up for approval.
- The playbook response has **`forked_from_version_id`** (`null` when not a fork). It grants nothing:
  `GET /versions/{id}` on it may well be `403`, so show it as a link only when that read succeeds.

### Two-factor sign-in `A`

Specified in [`MFA_SPEC.md`](./MFA_SPEC.md).

- **Signing in.** `POST /auth/login` and `POST /auth/otp/verify` answer **`202`
  `{mfa_required: true, mfa_token, expires_in}`** for an account with two-factor sign-in, and set
  no cookie. Ask for a code, then `POST /auth/mfa/verify {mfa_token, code}` → the usual session
  (`200`, access token, refresh cookie). A recovery code goes in the same `code` field.
  - `401 invalid_mfa_code`: wrong code; the token stays valid, let them try again.
  - `401 mfa_challenge_expired`: five minutes passed or five wrong codes; back to the first step.
  - `429` as for a login: wrong codes count against the account.
  - `503 mfa_unavailable`: the server cannot check codes right now.
- **Proof of ownership.** `POST /auth/mfa/setup` now takes a body `{password}` - or `{code}` for an
  account with no password (`has_password: false`): a sign-in code the user asks for with
  `POST /auth/otp/request {email}`. See "Proof of ownership" below.
- **Settings** (access token): `GET /auth/mfa` → `{enabled, enabled_at, recovery_codes_left}`.
  `POST /auth/mfa/setup {password | code}` → `{secret, otpauth_uri}`: render the URI as a QR code and show the
  secret for manual entry (`409 mfa_enabled` if already on, `503 mfa_unavailable`).
  `POST /auth/mfa/enable {code}` → `{recovery_codes: [10]}`, **shown once**; `422
  invalid_mfa_code` on the field. `POST /auth/mfa/disable {code}` → `204`. `POST
  /auth/mfa/recovery-codes {code}` → a new set; the old one stops working. Wrong codes at `disable`
  and `recovery-codes` now count against the account: `429` with `Retry-After` after five.
- Say: a password reset does **not** turn it off, and without the app and the recovery codes there
  is no way back into the account.

### Signing in with GitHub or Google

Specified in [`OAUTH_SPEC.md`](./OAUTH_SPEC.md).

- `GET /auth/oauth/providers` → `{providers: ["github", "google"]}`: only these get a button. An
  empty list means none is set up here.
- **Signing in.** `POST /auth/oauth/{provider}/start` (`credentials: 'include'`) → `{authorize_url}`
  and an HttpOnly `oauth_state` cookie; set `window.location` to the URL. The provider sends the
  browser back to **`/oauth/{provider}?code=…&state=…`** on the frontend; that page posts
  `POST /auth/oauth/{provider}/callback {code, state}` (with credentials, so the cookie goes) and
  gets what every sign-in gets: `200` with a session, or `202 {mfa_token}` for the code step. A
  `?error=access_denied` in that query means the person cancelled at the provider.
  - `401 oauth_state_invalid`: expired (ten minutes), already used, or started in another
    browser; start again. `401 oauth_code_invalid`: the provider refused the code.
  - `409 oauth_account_exists`: an account has this address but never verified it. Say: sign in
    to it (the emailed code verifies the address), then connect the provider in settings.
  - `422 oauth_email_unverified`: the provider has no verified address for them.
  - `403 oauth_account_deactivated`: a reactivation link went to the address.
  - `503 oauth_unavailable`, `429` as for a login.
- **A new account** has a verified address, **no password** (`has_password: false` on
  `UserResponse`) and a generated handle (`username_claimed: false`).
  `POST /users/me/username {username}` replaces the handle **once** (`409 username_already_claimed`
  afterwards; the usual `username_*` conflicts). "Forgot password" now mails such an account too:
  it is how one sets a password, which deactivating asks for.
- **Settings.** `GET /users/me/identities` → `{items: [{provider, login, created_at}]}`.
  Connecting: `POST /auth/oauth/{provider}/link/start {password | code}` with the access token
  (`403 email_unverified` for an account whose address is not verified - offer "verify your
  address" first), the same redirect,
  and the page posts `POST /auth/oauth/{provider}/link {code, state}` with the access token →
  `201 {provider, login, created_at}`. The page tells the two apart by what it stored before
  leaving. `409 oauth_identity_taken` (another account has it), `409 oauth_provider_linked` (this
  account already has one there). `DELETE /users/me/identities/{provider}` with a JSON body
  `{password | code}` → `204`; allowed for the last one, an emailed code still signs in. A `DELETE`
  with a body: `fetch` sends it, but check nothing in the client strips it.
- **Proof of ownership** (also `POST /auth/mfa/setup` and `POST /users/me/tokens`). Body fields
  `password` (an account with one) or `code` (an account without: a current authenticator or
  recovery code when two-factor is on, else the sign-in code from `POST /auth/otp/request {email}`).
  `403 reauthentication_required`: nothing was sent - ask, then repeat the call. `401
  invalid_credentials`: wrong; show it on the field, **do not treat it as a dead session** (do not
  refresh-and-retry, do not sign out). `429` after five wrong proofs from one address.
- **Verifying an address for the first time** (link, emailed code or reset) removes what was set up
  before it: linked providers, personal access tokens and two-factor; by emailed code also the
  password (`has_password` becomes `false`) and every session (the call that verified returns a
  fresh one). Say so on the verification page.

### Opening Console from the app (handoff) `A`

`AUTH_HARDENING.md` D27. For a person already signed in to the app who clicks through to Console
(`console.<domain>`, which shares the browser's cookie jar). Off unless `CONSOLE_BASE_URL` is set.

- `POST /auth/handoff {organization_id?}` with the access token **and** `credentials: 'include'`
  (the refresh cookie must go; `fetch` omits it by default cross-origin) → `{code, expires_in: 60,
  url}`. It also sets the HttpOnly `handoff_binding` cookie, which the page cannot read and does not
  need to: navigate to `url` (`{console}/handoff#code=…&org=…`) **in the same browser**, within a
  minute. `organization_id` is a hint about what Console opens first and must be an organisation
  the caller is in (`404 organization_not_found`).
  - `401 invalid_refresh_token`: no live refresh cookie of this user (refresh or sign in again).
  - `503 console_unavailable`: Console is not configured - hide the link. `503 handoff_unavailable`:
    Redis is down. `429`: ten a minute.
- Console's `/handoff` page reads the fragment, **removes it with `history.replaceState` before doing
  anything else**, and posts `POST /auth/handoff/exchange {code}` with credentials (no
  `Authorization` header) → `200 {access_token, token_type, expires_in, organization_id}` and a
  rotated refresh cookie, exactly as `POST /auth/refresh` answers. The code works once. Whatever
  the answer, the binding cookie is cleared.
  - `401 invalid_handoff_code`: unknown, used, expired, minted in another browser (or two mints in a
    row - the second replaces the first), the person was deactivated, or the app's session it came
    from ended or rotated in between. Go back and mint again; do not retry the same code.
  - `409 handoff_account_mismatch`: this browser holds another account's session. Say so and offer
    to sign out of it first; nothing was changed.
  - No second-factor prompt follows: the app session already passed it.
- A new browser, another machine or an incognito window cannot use a code minted elsewhere; for
  those, Console signs in on its own.

### Public catalog

Specified in [`CATALOG_SPEC.md`](./CATALOG_SPEC.md).

- **Listing** (access token, admin and up): `GET /playbooks/{id}/listing` → `{listed, listed_at}`,
  `PUT` lists it, `DELETE` → `204` unlists it. `422 listing_requires_public` for a private playbook;
  making a playbook private unlists it, and making it public again does **not** relist it. Say it
  plainly in settings: public lets anybody with the link run it, listed lets anybody find it.
- **Browsing** (no credentials): `GET /catalog?q=&tag=&os_target=&author=&sort=popular|recent&limit=&offset=`
  → `{items, total}`; an item is `{playbook_id, title, author: {kind: "user"|"team", name},
  tags, targets, os_target (deprecated), version_id, version_number, step_count, published_at, pulls_30d, forks}`.
  `GET /catalog/{playbook_id}` adds `steps: [{index, hash_id, payload, context}]`, `required_variables` and
  `review: {verdict, risk_score, summary} | null`; `404 catalog_entry_not_found` otherwise.
- Running is the ordinary pull link of `version_id`; forking is `POST /playbooks/fork`. Say that
  nothing in the catalog is vetted and the review is advisory, and show the steps before the
  command.

### Signed scripts

Specified in [`SIGNED_SCRIPTS_SPEC.md`](./SIGNED_SCRIPTS_SPEC.md).

- **`GET /api/v1/signing-key`** (no credentials) → `{enabled, key_id, public_key}`; both strings
  are `null` when `enabled` is false. `public_key` is exactly what `minisign -P` takes.
- **`GET /pull/{id}/signature`** `P` — the script's `.minisig`, `text/plain`. Same id forms, same
  credentials and **the same refusals as `/pull`** (a private playbook's signature is the plain
  404), plus `404 # this server does not sign scripts.` when signing is off, and `404 # not
  signed.` for a version that has no stored signature (one published before signing was turned on
  and not yet backfilled). It never counts a pull and never spends a use of a counted link.
- **Signing v2.** A signature is made once, when a version becomes servable (published without
  four-eyes, approved, or released by turning four-eyes off), and stored; it is never made on
  request. Its trusted comment is `script.sh 2 playbook=… version=… number=… sha256=… compiler=…
  key=…`. A version waiting for approval has no signature yet, and its `/signature` is the same 404
  as its `/pull`.
- **The verifying command fetches the signature first**, then the script, verifies, and only then
  runs it; the other order makes a one-time link refuse the signature after its single use:

  ```bash
  d=$(mktemp -d) && curl -fsSL <link>/signature -o "$d/s.minisig" && curl -fsSL <link> -o "$d/s.sh" \
    && minisign -Vqm "$d/s.sh" -x "$d/s.minisig" -P <public_key> && bash "$d/s.sh"
  ```

- Say what it proves: the bytes were compiled and passed this platform's safety gate and have not
  changed since. Not who wrote the steps. The user should pin the key once (store it with their
  infrastructure), not copy it fresh from the page each time.

### Account overview `A`

**`GET /api/v1/overview`** → `{playbooks, private, versions, tags, pulls: {count, last_pulled_at},
most_pulled: [{id, title, count}], recently_updated: [{id, title, updated_at}]}`. Owner-scoped,
deleted playbooks excluded everywhere; `tags` counts distinct tags; both lists hold at most five,
and `most_pulled` only playbooks pulled at least once. For the top of the home page.

### Script view, pull counts, tags and search `A`

Specified in [`INSIGHTS_SPEC.md`](./INSIGHTS_SPEC.md).

**`GET /api/v1/versions/{id}/script`** → `{script, content_hash, byte_size, compiler_version,
gate_version, created_at}`. Exactly the bytes `/pull` serves; `content_hash` is the ETag there.
Owner-only (`403` for someone else's), and still readable for a revoked version.
**`409 version_not_compiled`** for a version minted before the gate — the same versions whose
`pullable` is false, so a client that checks `pullable` first never sees it. Render it as code;
it is for reading, not a second pull URL.

**`pulls: {count, last_pulled_at}`** appears on every version shape, and on every playbook shape
as the total over all its versions (revoked ones included, they were real runs). A pull is
counted for a **GET that passed every check**, answering 200 **or 304** — a 304 is a run from a
cached copy. `HEAD`, refusals (404/409/410) and throttled requests are not counted. No address or
user agent is stored. Counting fails open, so under a database hiccup a number can be slightly
low; it is never used to decide anything. A freshly minted version shows `count: 0`.

**`tags: string[]`** appears on every playbook shape, alphabetical. `PUT /playbooks/{id}/tags`
with `{tags: [...]}` replaces the whole set (`[]` clears) and answers the playbook summary. Each
tag is trimmed and lowercased and duplicates collapse, so send what the user typed; what is left
must match `[a-z0-9][a-z0-9-]{0,31}`, otherwise **`422 invalid_tag`** naming the value, and at
most ten distinct tags fit (**`422 too_many_tags`**). A refused PUT changes nothing. **Tagging
does not change `updated_at`**, so it never reorders the list. `GET /api/v1/tags` →
`{items: [{tag, count}]}`, alphabetical, counting only the caller's playbooks that are not
deleted — the filter chips.

**Search:** `GET /playbooks?q=` matches a case-insensitive substring of the title, literally —
`%` and `_` are not wildcards — 1 to 100 characters. `tag=` matches one tag exactly. Both
together must both hold, and `total` counts what matched, so pagination keeps working under a
filter. An empty `q` is a `422`: omit the parameter instead.

### Personal access tokens `A`

Specified in [`ACCESS_TOKENS_SPEC.md`](./ACCESS_TOKENS_SPEC.md). `GET/POST /api/v1/users/me/tokens`,
`DELETE /api/v1/users/me/tokens/{id}`. `POST {name, password | code}` (proof of ownership, see
"Settings" under OAuth; `403 reauthentication_required`, `401 invalid_credentials`) answers `201` with **`token` — shown once,
never again** (only its hash is stored); say so and offer a copy button. `409 token_limit` past 20
active tokens. The list carries `prefix`, `last_used_at` and `revoked_at`, never the secret.

On `/pull`, `Authorization: Bearer sspat_…` opens the **token owner's own** private playbooks,
whatever their allow list — but **a deny rule still wins**. For a private playbook, offer the
command `curl -fsSL -H "Authorization: Bearer $SCRIPTSH_TOKEN" <url> | bash`. A bad, revoked or
foreign token is simply ignored: the answer is the same 404 anybody gets.

### Module catalog, dry run, required variables

Specified in [`GROUNDWORK_SPEC.md`](./GROUNDWORK_SPEC.md).

**`GET /api/v1/modules`** — no credentials, cacheable for an hour. `{items: [{name, summary,
example, json_schema}]}` in menu order, typed modules first and `raw_shell` last. `json_schema`
is exactly what a step is validated against, so a form or a generator can be built from it.

**`POST /api/v1/playbooks/validate`** `A` — `{targets, context?, steps}`, the create shape
without a title. Runs the whole publish gate and **stores nothing**.

- A malformed step is the usual `422`.
- A gate refusal is **`200 {ok: false, findings: [{field, code, message}]}`** — the same
  findings a publish would answer with, so they map onto the editor's fields the same way.
- `ok: true` carries `script` (what the gate checked; its header shows the nil id and version 0,
  because no version exists) and `required_variables`.
- Throttled per account (60 per 10 minutes) → `429` with `Retry-After`; `503 gate_unavailable`
  when the checker is down. Every path that runs the gate (create, mint, fork, restore, validate,
  generate, approving a change request) may also answer **`503 gate_busy`** when the server's few
  check slots stayed taken for 10 seconds (S5): nothing was saved, retry in a moment.

**`required_variables: string[]`** on every version shape. Variables the target must provide or
the run stops under `set -u`: every `${NAME}` placeholder in an `env` value (exact), plus what an
author's `raw_shell` reads and never sets (a best effort — lowercase names, defaults like
`${X:-y}` and shell-provided names such as `HOME` are left out). Show them next to the run
command; the variables have to reach **bash**, not curl: `curl -fsSL … | API_TOKEN=… bash`.

**Run report.** Compiled scripts (compiler v4) print `script.sh: [i/n] <module> <subject>`
before each step, `script.sh: stopped at step i of n (exit c)` on failure and `script.sh: done, n
steps` on success — all on stderr. Worth one line next to the run command: the person running it
will see these.

**Heredocs pass the gate.** `cat > /etc/x <<'EOF'` in a `raw_shell` used to be refused with
`compiled_script_invalid`; it publishes now.

### Generation `A`

Specified in [`GENERATION_SPEC.md`](./GENERATION_SPEC.md). Generation fills the editor; it never
publishes. Everything it returns went through the same step models and the same gate as typing.

**`GET /api/v1/generation?workspace=`** — `{available, daily_limit, used, source, model}`. Omitted
`workspace` is the caller's personal one; member of it, else `403`. `source` is `workspace` (its own
provider answers), `platform` or `none`; `model` names the model that will write. **`daily_limit` and
`used` are `int | null`**: they exist only when `source` is `platform` (the per-account daily count);
on a workspace route nothing is counted per person. Hide or disable the "describe it" box when
`available` is false. `used` is a read, never a hit.

**`POST /api/v1/playbooks/generate`** — `{description (1-2000 chars), targets, steps?, history?, workspace_id?}`. `workspace_id` (absent = personal) needs **edit** there (`403` for a viewer) and chooses whose provider and model answer. `history` is the refining chat so far, oldest first, `[{role: "user" | "assistant", content}]`, at most 12 turns of up to 2000 characters (`REFINE_CHAT_SPEC.md`); the client keeps it, the server stores nothing, and each turn costs one generation. `steps`
is the current draft in the create shape; send it to revise ("also open 443"), omit it to start
from nothing. The answer:

- `200 {ok, title, steps: [{payload, context: null}], notes, findings, required_variables,
  attempts, remaining}` — **`remaining` is `int | null`**: null when the workspace's own provider
  answered (nothing is counted against the person). `steps` is the create shape, so load it into the draft and publish it
  unchanged. `ok: false` means the best of three attempts still has gate findings; load it anyway
  and show `findings` exactly as a dry run's. `notes` are the model's sentences for the person
  who asked (assumptions, what was left out) — show them, they are not errors.
- `422 generation_refused` — the model refused; `message` is its own sentence. `field` is
  `description`.
- `422 generation_failed` — no attempt produced valid steps; ask for a more concrete description.
- `429` — the daily allowance (default 30 per rolling 24 h) is spent; `Retry-After` says when one
  frees up.
- `503 generation_disabled` / `generation_unavailable` / `gate_unavailable` / `gate_busy` — try again later.
  Losing Redis refuses generation (it costs money per call), unlike the dry run.
- Only on a workspace's own provider: `402 ai_insufficient_funds` (the provider reports no funds),
  `503 ai_invalid_key`, `503 ai_providers_disabled` (the deployment cannot open sealed keys),
  `503 ai_provider_disabled` (the assigned provider is disabled - there is **no fallback** to the
  platform; remove the assignment to return to it), `429 ai_rate_limited` (the provider's own limit,
  with `Retry-After`). Show the message; the fix is in Settings → AI.

A call takes seconds, up to about a minute and a half in the worst case (three attempts). Not
idempotent: the same description may give different steps, and every call is counted.

### Run history `A`

Specified in [`RUN_HISTORY_SPEC.md`](./RUN_HISTORY_SPEC.md). A script compiled by compiler v5 or
later reports its own outcome when run with `SCRIPTSH_REPORT` set to the API origin:

```
curl -fsSL <link> | SCRIPTSH_REPORT=<api origin> bash
```

Off unless that variable is in the command — offer it as a switch next to the run command, off by
default. Versions published before compiler v5 do not report; republishing makes them. For a
private playbook the script forwards `SCRIPTSH_TOKEN` when it is exported, as the pull does.

**`GET /api/v1/playbooks/{id}/runs?limit=`** (1-100, default 20) → `{items: [{id, version_id,
version_number, status: "ok"|"failed"|"clean"|"drift", step, total, exit_code, seconds, os,
client_ip, reported_at, drifted, unchecked}]}`, newest first across every version. `step` is where it stopped (or the last step
when it finished); `os` is like `debian-12`, or null. A report is a **claim** — anyone who can pull
a version can post one — so present it as "reported", with the address.

**Drift check** ([`DRIFT_SPEC.md`](./DRIFT_SPEC.md)). A script from compiler v6 or later, run with
`SCRIPTSH_CHECK=1`, changes nothing and reports what a run would change:

```
curl -fsSL <link> | SCRIPTSH_CHECK=1 SCRIPTSH_REPORT=<api origin> bash
```

It exits `0` when nothing would change and `3` when something would - fit for a cron line. Its run
has `status: "clean"` or `"drift"`, `drifted` (step numbers that would change, 1-based) and
`unchecked` (`raw_shell` and `command` steps, which a check never runs). Offer it as its own
command beside the run command; say that it needs the same variables and that commands are not
checked. A drift sends the `run.drift` notification. Versions before v6 ignore the variable and
**apply** - say "republish to check" for them, and do not offer the check command for a version
whose script is older.

### Explaining a version `A`

Specified in [`EXPLAIN_SPEC.md`](./EXPLAIN_SPEC.md). **`POST /api/v1/versions/{id}/explain`**, no
body → `200 {summary, steps: [{index, text}], cautions: [string], cached, remaining}`. The version's
workspace chooses the model; `remaining` is null on a workspace route as well as on a cache hit.

- Advisory text written by a model (or the offline explainer): label it as such. The steps remain
  the truth; nothing is stored on the version and nobody else sees it.
- `steps` has at most one entry per step, ordered by `index`, every index inside the version — render
  each beside its step. A step may have none.
- `cautions` name step numbers (index + 1) in prose; show them prominently.
- Cached for 30 days per version: a repeat is instant, `cached: true`, `remaining: null`, and costs
  nothing. Otherwise it spends one of the generation allowance (`GET /generation`).
- The cache key includes the provider and the model: changing a workspace's model or provider never
  serves the old one's text.
- Errors: 403/404 as for reading the version; `429`; `503 generation_disabled` /
  `generation_unavailable`; `422 explanation_refused`; the workspace-route codes of generation
  (`402 ai_insufficient_funds`, `503 ai_invalid_key` / `ai_providers_disabled` / `ai_provider_disabled`,
  `429 ai_rate_limited`). Offer it only when `GET /api/v1/workspaces/{id}/ai/routes` says the
  `explain` route is `usable`.

### One version, four targets `A`

Specified in [`COMPILE_TARGETS_SPEC.md`](./COMPILE_TARGETS_SPEC.md).
**`GET /api/v1/versions/{id}/targets/{target}`**, `target` one of `bash`, `dockerfile`,
`cloud-init`, `ansible` (anything else is 422) → `{target, ok, content, filename, media_type, findings}`.

- `bash` is the stored script, the same bytes `/pull` serves and the Script tab shows.
- `dockerfile` is one `RUN` per step built from the same fragments, re-checked by the whole gate —
  throttled like the dry run. Steps an image build cannot hold (`service`, `sysctl`, a `command`
  running `systemctl`/`service`/`sysctl`/`hostname`) make it `ok: false`, `content: null`, with a
  finding per step (`steps.N`, `not_in_an_image`). Required variables become `ARG` lines.
- `cloud-init` embeds the stored script byte for byte and runs it at first boot; the header carries
  its sha256. A version with required variables is `ok: false` (`needs_variables`, field `steps`).
- `ansible` ([`ANSIBLE_TARGET_SPEC.md`](./ANSIBLE_TARGET_SPEC.md)) is one play, `hosts: all`, one
  task per step running the same fragment, re-checked and throttled like the Dockerfile. Required
  variables are mandatory play variables (`-e NAME=…` or a vault). Never refused. Say that every step
  reports *changed* and that check mode skips them.
- Offer `content` for copy and download under `filename`. No partial document is ever returned.
- 403/404 as for the version; `409 version_not_compiled` for a version minted before the gate.

### Safety review (advisory analysis) `A`

Specified in [`ANALYSIS_SPEC.md`](./ANALYSIS_SPEC.md). Every published version is reviewed **after**
the publish responds, by a model or the offline rules. It never blocks anything.

**`GET /api/v1/versions/{id}/analysis`** → `{status, verdict, risk_score, summary, findings,
analyzer}`.
- `status`: `pending` (poll — it is usually seconds), `completed`, `failed` (3 provider attempts
  spent), `skipped` (the owner's 50-per-day analysis allowance, or the workspace's own provider is unfunded, invalid or disabled), `none` (never analysed — published
  before reviews existed), `unavailable` (no analyzer configured: show nothing, offer nothing).
- When `completed`: `verdict` `info` < `low` < `medium` < `high` < `critical`, `risk_score` 0-100, a
  two-sentence `summary`, and `findings: [{step_index|null, severity, category, message}]` with
  `category` one of `destructive`, `exfiltration`, `obfuscation`, `privilege`, `persistence`,
  `network`, `other`. Label it as advisory and as written by `analyzer`.

**`POST /api/v1/versions/{id}/analysis`** re-runs a `failed`, `skipped` or `none` review and answers
`pending`; anything else is `409 analysis_not_retryable`.

### Workspaces, roles and invitations `A`

Specified in [`WORKSPACES_SPEC.md`](./WORKSPACES_SPEC.md). Every playbook lives in a **workspace**:
the caller's personal one, or a **team** (`ORGANIZATIONS_SPEC` r5: what this section's older text calls an
organisation is a team). Every playbook shape carries `workspace_id`.

- **Scoping.** `GET /playbooks`, `GET /tags` and `GET /overview` take `?workspace=<id>`; omitted
  means the personal workspace, so nothing changes for a client that ignores workspaces. A
  workspace the caller is not in is `403`. `POST /playbooks` takes an optional `workspace_id`.
- **Roles.** `owner` > `admin` > `editor` > `viewer`. Viewer reads everything (and may explain);
  editor creates, renames, tags, publishes and retries analysis; admin changes access and IP
  rules, deletes and moves playbooks, manages members and invitations; owner deletes or
  restores the team. A refusal is `403` - hide what the role cannot do, using `role`
  from the workspace list.
- **`GET /api/v1/workspaces`** → `{items: [{id, kind, name, role, member_count, created_at,
  organization}]}`, personal first. `kind` is `"personal"` or `"team"` (it was `"organization"`);
  `organization` is `{id, name, role} | null` (`role` is the caller's *organisation* role), null for a
  personal workspace and a standalone team, and a team's own `role` stays non-null. **`POST /api/v1/workspaces {name}`** creates a standalone team (`409
  workspace_limit` past ten owned). `GET/PATCH/DELETE /api/v1/workspaces/{id}`, `POST
  /api/v1/workspaces/{id}/restore` (30 days). A personal workspace refuses rename, delete and
  invitations with `409 personal_workspace`.
- **Members.** `GET /workspaces/{id}/members` (email only for admin+), `PATCH
  /workspaces/{id}/members/{user_id} {role}`, `DELETE /workspaces/{id}/members/{user_id}` (your
  own id leaves). A member acts only on members below their own role and grants only roles below
  it; owners may do anything. `409 last_owner` when the team would have none.
- **Invitations.** (A team inside an organisation answers `409 organization_managed` to `POST`: people
  reach it through `POST /workspaces/{id}/members` or the organisation's join route.)
  `GET|POST /workspaces/{id}/invitations {email, role}` (role `admin` only by an
  owner; `409 already_member`, `409 invitation_limit`, `429` past 20 per hour; **`403
  email_unverified`** when the inviter's own address is not verified - send them to verify it, S11), `DELETE
  /workspaces/{id}/invitations/{invitation_id}`. The email links to `<frontend>/invite?token=…`:
  that page, signed in, calls `POST /api/v1/invitations/inspect {token}` → `{workspace_name,
  role, invited_by, email, expires_at}` and then `POST /api/v1/invitations/accept {token}` →
  the workspace. Only the account whose **verified** address was invited may accept (`403
  invitation_mismatch` - tell them which address to use); a used, revoked or expired link is
  `404 invitation_not_found`.
- **Moving.** `POST /api/v1/playbooks/{id}/move {workspace_id}` - admin where it is, editor where
  it goes. Links do not change. Into an organisation with four-eyes on, the playbook's current
  version waits for another admin there (`/pull` answers `404 # awaiting approval`); a release of the
  analysis gate does not travel.
- **Pulling.** A member's personal access token opens the organisation's private playbooks.
  Removing the member closes them on the next pull. A deleted organisation's links answer 410.
- **Leaving the service.** Deactivating is `409 sole_owner` while the caller is the only owner of
  an organisation with other members.

### Organisations `A`

Specified in `ORGANIZATIONS_SPEC` r5 (the core, invitations, the shared provider wallet and move/detach;
the console handoff comes in a later change). An organisation holds teams, and an org role
**grants nothing inside a team**: an org owner who has not joined a team gets `403` on its workspace
routes, `404` on a token pull and a chat, and sees only its aggregates. Use the team's own `role` and
the organisation's `role` separately. `OrganizationResponse = {id, name, role, member_count, team_count,
created_at}`; `TeamSummaryResponse = {id, name, member_count, machine_count, spend_month_usd (decimal
string), my_role | null, owners: [{user_id, username}], created_at}`.

| Method | Path | Needs (org role) | Answers |
|---|---|---|---|
| `GET` | `/api/v1/organizations` | - | `{items: [OrganizationResponse]}` |
| `POST` | `/api/v1/organizations` `{name}` | - | `201`; caller is owner, no team yet; `409 organization_limit` past ten owned |
| `GET` | `/api/v1/organizations/{oid}` | member | one; `404 organization_not_found` |
| `PATCH` | `/api/v1/organizations/{oid}` `{name}` | admin | renamed |
| `DELETE` | `/api/v1/organizations/{oid}` | owner | `204`; its live teams are archived with it (pulls answer 410) |
| `POST` | `/api/v1/organizations/{oid}/restore` | owner | `200` within 30 days; brings back exactly the teams archived with it |
| `GET` | `/api/v1/organizations/{oid}/teams` | admin | `{items: [TeamSummaryResponse]}` |
| `POST` | `/api/v1/organizations/{oid}/teams` `{name, user_id?}` | admin | `201` TeamSummaryResponse; `user_id` (an org member, the caller by default) becomes team `owner` when the caller is an org owner and team `admin` when an org admin - **an admin's new team has no owner** until an org owner grants one; `409 organization_team_limit` (50), `409 not_organization_member` |
| `DELETE` | `/api/v1/organizations/{oid}/teams/{wid}` | admin | `204`, without joining; `404 workspace_not_found` |
| `POST` | `/api/v1/organizations/{oid}/teams/{wid}/restore` | admin | TeamSummaryResponse; `409 organization_deleted` while the organisation is deleted |
| `POST` | `/api/v1/organizations/{oid}/teams/{wid}/members` `{user_id, role?}` | admin | the team member: "join" (yourself) and "assign" (somebody else); role capped at owner->`owner`, admin->`admin`, default the cap for oneself and `editor` for others; raises, never lowers; `403` above the cap, `409 not_organization_member`, `409 invitation_limit` |
| `GET` | `/api/v1/organizations/{oid}/members` | member | `{items: [{user_id, username, email, role, team_ids, joined_at}]}`; `email` only for admin+ |
| `PATCH` | `/api/v1/organizations/{oid}/members/{user_id}` `{role}` | admin (owner to touch an owner) | the member; `409 last_owner`, `422 invalid_role`, `404 member_not_found` |
| `DELETE` | `/api/v1/organizations/{oid}/members/{user_id}` | admin and outranking, or yourself | `204`; also removes the person from **every** team of the organisation, archived ones included; `409 last_owner` |
| `GET` | `/api/v1/organizations/{oid}/invitations` | admin | `{items: [{id, email, role, team: {workspace_id, role} \| null, created_at, expires_at}]}`, pending only |
| `POST` | `/api/v1/organizations/{oid}/invitations` `{email, role, team?: {workspace_id, role}}` | admin (owner to invite `admin`) | `201` the invitation. `role` is `admin` or `member`, `team.role` is `admin`, `editor` or `viewer` (never `owner`: an org owner grants that after accept with the join route). `403` above one's rank, **`403 email_unverified`** (the inviter's own address), `404 workspace_not_found` (the team is not a live team of this organisation), `409 already_member`, `409 invitation_limit` (50 pending, or 500 members plus pending), `429` (the 20 per hour are shared with team invitations) |
| `DELETE` | `/api/v1/organizations/{oid}/invitations/{invitation_id}` | admin | `204`; `404 invitation_not_found` |
| `POST` | `/api/v1/organization-invitations/inspect` `{token}` | signed in | `{organization_name, role, team_name \| null, invited_by, email, expires_at}`; `404 invitation_not_found` |
| `POST` | `/api/v1/organization-invitations/accept` `{token}` | signed in | `{organization: OrganizationResponse, team_id \| null, team_granted}`; `403 invitation_mismatch`, `404 invitation_not_found` (unknown, expired, revoked, used, or its organisation deleted), `409 invitation_limit` (organisation at 500 members) |

**Organisation invitations.** The email links to `<frontend>/invite/organization?token=…` (the team
invitation's page is `/invite`; the frontend needs this second route). That page, signed in, calls
`inspect` and then `accept`, with the same rule as team invitations: only the account whose **verified**
address was invited may accept. Accepting always makes the person an organisation member at the invited
role. A named team is joined at its invited role only if it is still a live team of the organisation and
the person is already in it (a lower role is raised, never lowered) or it has fewer than 100 members;
otherwise `team_granted` is `false` and the organisation membership stands - show "you are in the
organisation, ask an admin to add you to the team". `team_id` is the team the invitation named, whatever
`team_granted` says. A person who is already an organisation member keeps their role.

Ranks follow K12 for organisation roles. Deactivating an account is `409 sole_owner` while the caller is
the only owner of an organisation that has other members.

**One wallet, move and detach.** A team inside an organisation has no providers of its own: its provider
routes (`GET …/workspaces/{id}/ai/providers`, the catalogue, assignments, chat models) read the
**organisation's** providers, which carry `organization_id`, and every provider **write or test on the team
path answers `409 organization_managed`** - show "managed by <organisation>" and link to the organisation's
page. A team admin's *save* of an assignment or chat model on an organisation key still runs its paid probe,
recorded to the team and counted against the organisation key's ten tests a minute.

| Method | Path | Needs | Answers |
|---|---|---|---|
| `GET` | `/api/v1/organizations/{oid}/ai/providers` | admin | `{items: [Provider]}` |
| `POST` | `/api/v1/organizations/{oid}/ai/providers` `{kind, name, api_key, base_url?}` | **owner** | `201 Provider`; as the workspace route; the limit of ten and name uniqueness are per organisation |
| `PATCH` / `DELETE` | `/api/v1/organizations/{oid}/ai/providers/{pid}` | **owner** | `Provider` / `204`; `409 ai_provider_in_use` while any team of the organisation (an archived one too) references it |
| `POST` | `/api/v1/organizations/{oid}/ai/providers/{pid}/test` `{model}` | **owner** | as the workspace route; the usage row belongs to the organisation and to no team's budget; `429 ai_test_rate_limited` |
| `GET` | `/api/v1/organizations/{oid}/ai/providers/{pid}/catalog` | admin | as `GET …/ai/catalog` |
| `POST` | `/api/v1/organizations/{oid}/ai/providers/{pid}/catalog/refresh` | admin | `202`; `429 ai_catalog_rate_limited` |
| `POST` | `/api/v1/organizations/{oid}/teams/{wid}/move` | org owner **and** team owner | `WorkspaceResponse`; the team's providers become the organisation's (same ids; a clashing name becomes `name (8-char id)`), its members become organisation `member`s, its pending email invitations are revoked; `404 workspace_not_found`, `409 personal_workspace`, `409 team_in_organization`, `409 organization_team_limit`, `409 invitation_limit` (over 500 members) |
| `POST` | `/api/v1/organizations/{oid}/teams/{wid}/detach` | org owner | `{removed_chat_models, removed_assignments}`; the team leaves with no provider, its references to the organisation's providers are deleted and the platform model is its default; `409 team_without_owner` while the team has no owner (grant one with the join route first) |

A moved-in team's assignments and chat models keep working unchanged; after a detach they are gone and the
team falls back to the platform default, so warn before offering it.

### Workspace policies, link limits and the activity log `A`

Specified in [`POLICIES_SPEC.md`](./POLICIES_SPEC.md). Everything here applies to a personal
workspace as well as an organisation.

- **Policy.** `GET /api/v1/workspaces/{id}/policy` (any member) → `{denylist: [{kind, value}],
  analysis_gate}`; `PUT` the same shape replaces it (admin+, `422 invalid_policy`). `kind` is
  `module` (a step module name), `package` (a package being **installed**) or `command` (the
  program a `command` step runs, by basename); at most 100 entries. `analysis_gate` is `off`,
  `high` or `critical`.
- **What the denylist does.** Publishing (create, new version) and moving a playbook in answer
  `422 policy_violation` with `fields` in the gate's shape (`steps.<i>`, `steps.<i>.name`,
  `steps.<i>.argv.0`), so the existing gate-findings code lands them on the step. A version
  published before a ban is **held**: `/pull` answers `403` naming the rule.
- **Analysis gate.** With it on, a version whose **completed** review is at or above the
  threshold is held on `/pull` (`403`) until an admin releases it. Pending, failed or skipped
  reviews hold nothing.
- **Hold.** `GET /api/v1/versions/{id}/hold` (viewer+) → `{held, reason: "policy" | "analysis" |
  null, rules: [{step_index, kind, value}], verdict, releasable, released_by, released_at}`.
  `POST /api/v1/versions/{id}/release` (admin+) lifts an analysis hold (`409 not_held`
  otherwise); `DELETE` withdraws it. A denylist hold has no override - change the policy.
- **Workspace IP rules.** `GET|POST /api/v1/workspaces/{id}/ip-rules {mode, cidr}` and
  `DELETE .../ip-rules/{rule_id}`, the same shapes and errors as a playbook's (view to list,
  admin+ to change, at most 50). They apply to every playbook of the workspace: any deny,
  workspace or playbook, beats every allow and every token; any allow opens a private playbook.
- **Link limits.** `GET /api/v1/versions/{id}/limits` → `{expires_at, max_pulls, pulls_used}`;
  `PUT` with `{expires_at?, max_pulls?}` (editor+). Values only tighten - an earlier expiry, a
  lower count - else `422 limits_loosened`; an expiry must be in the future. `max_pulls: 1` is
  a one-time link. A GET of the script spends one use (a 304 too), HEAD spends none. Expired or
  used up, `/pull` answers `410`.
- **Activity.** `GET /api/v1/workspaces/{id}/activity?limit=&offset=` (admin+) →
  `{items: [{id, action, actor, details, created_at}], total}`, newest first, kept a year.
  Actions: `invitation.sent`, `invitation.revoked`, `member.joined`, `member.role_changed`,
  `member.removed`, `member.left`, `workspace.renamed`, `workspace.deleted`,
  `workspace.restored`, `machine_token.created`, `machine_token.revoked`,
  `machine_token.enrolment_closed`, `ip_rule.added`,
  `ip_rule.removed`, `policy.changed`, `version.released`, `version.release_withdrawn`,
  `link_limits.set`, `playbook.moved_in`, `playbook.moved_out`. `details` is per action and
  descriptive only.

### Four-eyes approval `A`

Specified in [`FOUR_EYES_SPEC.md`](./FOUR_EYES_SPEC.md).

- **Switch.** `four_eyes: bool` on `GET|PUT /api/v1/workspaces/{id}/policy`. Turning it on needs
  two or more admins/owners (`409 four_eyes_quorum`); while on, demoting, removing or leaving that
  would leave fewer than two answers the same `409`.
- **State.** `GET /api/v1/versions/{id}/approval` (viewer+) → `{state: "pending" | "approved" |
  "rejected", requested_by, requested_at, decided_by, decided_at, reason, can_decide, signed}`. A
  version minted without four-eyes is `approved` with nobody named, and so is a pending version the
  signing backfill approved because its workspace had switched four-eyes off (`reason` `four-eyes
  turned off`, `decided_by` null). **`signed: true`** means the version carries a signature and can
  no longer be rejected (S2): show only Approve for it.
- **Deciding.** `POST /api/v1/versions/{id}/approval {decision: "approve" | "reject", reason?}`
  (admin+, not the one who published it: `403 own_version`; `409 not_pending` once decided).
  **`409 version_signed`** on a reject of a version that already carries a signature: one approved
  or released earlier, or one that was servable in another workspace and was moved into this one
  (it waits, held from `/pull`, but can only be approved - or the playbook moved back or deleted).
  The UI offers only "Approve" when `GET …/approval` says `signed: true`; a 409 still means "this
  one cannot be rejected" if the state moved between the read and the click.
  `GET /api/v1/workspaces/{id}/approvals` (admin+) → `{items: [{version_id, playbook_id,
  playbook_title, version_number, requested_by, requested_at}]}`, oldest first.
- **Effect.** While four-eyes is on, a pending version is not served (`/pull` 404 with a
  reason); a rejected one never is (410). The latest link stays on the newest servable version.
  Turning four-eyes off **approves** pending versions at once (decided by the admin who switched it
  off, reason `four-eyes turned off`), so they leave the inbox and stay approved if it is turned on
  again.

### Notifications `A`

Specified in [`NOTIFICATIONS_SPEC.md`](./NOTIFICATIONS_SPEC.md). Admin+ for everything here.

- **Channels.** `GET /api/v1/workspaces/{id}/channels` → `{items: [{id, kind, target, events,
  created_by, created_at}]}`. `POST` the same path `{kind: "webhook" | "email", target, events}`
  → `201` with `secret` (`whsec_…`) for a webhook, **shown once**, `null` for email. A webhook
  target must be `https://` and not a private address; an email target must be a member's
  address (`422 invalid_channel`); at most 10 (`409 channel_limit`). `DELETE
  .../channels/{channel_id}`. `POST .../channels/{channel_id}/test` → `202`, a `test` event to
  that channel alone.
- **Events** a channel can subscribe to: `run.failed`, `run.drift`, `version.awaiting_approval`,
  `analysis.danger`, `member.joined`, `member.removed`, `machine_token.created`.
- **Delivery log.** `GET /api/v1/workspaces/{id}/deliveries?limit=` → `{items: [{id, channel_id,
  kind, target, event, status: "pending" | "delivered" | "failed", attempts, last_status,
  last_error, next_attempt_at, delivered_at, created_at}]}`, newest first, kept 30 days.
  Deliveries go out within about a minute; failures retry for about 15 hours.
- **What a receiver gets.** `POST` with JSON `{id, event, workspace_id, occurred_at, data}` and
  `X-ScriptSh-Signature: sha256=<HMAC-SHA256(secret, "<X-ScriptSh-Timestamp>.<body>")>`. Worth
  showing next to the secret.

### Known vulnerabilities `A`

Specified in [`VULNERABILITIES_SPEC.md`](./VULNERABILITIES_SPEC.md). A script from compiler v7 or
later, run with reporting on, tells which **source** package and version of each of the playbook's
packages the machine has; a job looks them up in OSV every 15 minutes.

**`GET /api/v1/playbooks/{id}/vulnerabilities`** (view) → `{items: [{key, kind, reported_at, os,
ecosystem, packages: [{name, version, checked_at, fixable: [{advisory, cve, summary, fixed}],
unfixed}]}]}`, one item per machine (`key` as in `/machines`), newest report first, last 30 days.

- `checked_at: null` means **not looked up yet** - say so; it is not "no vulnerabilities".
- `ecosystem: null` means a distribution OSV does not cover; nothing is looked up for it.
- `fixable` are advisories the distribution has a fixed version for: "upgrade to `fixed`". `unfixed`
  is a count of the rest, mostly rated unimportant by the distribution - show it as a number.
- Names are **source** packages: `libc6` arrives as `glibc`, `libcrypto3` as `openssl`.
- Say that the playbook installs packages but does not upgrade them: the fix is an upgrade on the
  machine. Versions before v7 report no packages.

### Machine tokens and the Machines tab `A`

Specified in [`MACHINES_SPEC.md`](./MACHINES_SPEC.md).

- **Machine tokens** belong to a workspace, not a person - for servers and CI. Admin+ only
  (`403` otherwise; hide the section using `role`). `GET /api/v1/workspaces/{id}/machine-tokens`
  → `{items: [{id, name, prefix, all_playbooks, playbooks: [{id, title}], created_by, created_at,
  expires_at, last_used_at, revoked_at, enroll_until, enrollments_left, purpose, agent_labels}]}`,
  newest first,
  revoked and expired included. `purpose` is `manual` or `onboarding`; `enroll_until` and
  `enrollments_left` are the **enrolment window** (null = no limit): past `enroll_until`, or at
  `enrollments_left = 0`, the token enrols no more machines - show "enrolment closed" - while the
  machines it already enrolled keep working. An onboarding token carries `expires_at = enroll_until`
  until its first enrolment, which clears it: an unused one expires with its window. `POST`
  the same path with `{name, playbook_ids?, expires_in_days?, agent_labels?}` → `201` with `token`,
  **shown once** (`ssmt_…`); `agent_labels` (default `false`, and `false` on every onboarding token)
  lets machines enrolling with it keep the labels they send - offer it as an advanced checkbox, "let
  servers label themselves"; `playbook_ids` left out means every playbook of the workspace, a list names
  1-100 of them (`422 invalid_token_scope` for one outside the workspace or an empty list),
  `expires_in_days` is 1-365 or left out; `409 token_limit` past 50 active. `DELETE
  .../machine-tokens/{token_id}` revokes (`404 token_not_found` if already revoked).
- **The onboarding token** (ONBOARDING_PLAN O1, for "Connect your first server"): `POST
  /api/v1/workspaces/{id}/machine-tokens/onboarding` (no body; manage - for a personal workspace,
  its owner) → `201`, the same shape as a create, with `token` shown once: named `Onboarding`,
  `purpose: "onboarding"`, every playbook, `enroll_until` and `expires_at` one hour ahead (the first
  enrolment clears `expires_at`), `enrollments_left: 5`. Each call **revokes** the caller's earlier
  onboarding tokens in that workspace that have no live machine and closes the window of the
  others, so calling it every time the screen opens leaves one usable token. Closed onboarding
  tokens do not count toward the 50. Show the command `curl -fsSL <api>/install.sh | sudo sh -s --
  --token <token>`; an enrolment past the window answers the agent `401` like a revoked token.
  `409 token_limit` past 50 active.
- **`GET /install.sh`** (no credentials, at the root like `/pull`, never JSON): the agent installer,
  `text/x-shellscript`. It downloads the configured CLI release from GitHub Releases, refuses it
  unless its SHA-256 equals the value pinned in the script, installs `/usr/local/bin/scriptsh` and runs
  `scriptsh agent install --server <this API> --key-id <signing key id> --token-stdin`. `404 # not
  configured` while `PUBLIC_API_ORIGIN`, the release (`CLI_VERSION`, `CLI_SHA256_LINUX_*`) or script
  signing is unset - hide the one-liner then and point to the manual steps. Run on a server that is
  already connected, the agent refuses (non-zero) and names the machine; the screen then keeps
  waiting, so say that a connected server must be moved with `scriptsh agent enroll --replace`.
- **Using one** is the same as a personal token: `curl -H "Authorization: Bearer ssmt_…"
  <api>/pull/<id> | SCRIPTSH_REPORT=<api> SCRIPTSH_TOKEN=ssmt_… bash` - the same token signs the
  run report. Since compiler v12 the script hands the token to curl in a private header file;
  on a machine with only BusyBox wget a report carrying a token is skipped (an anonymous one is
  still sent). A deny rule still wins; a revoked, expired or out-of-scope token is ignored.
- **Machines.** `GET /api/v1/playbooks/{id}/machines` (viewer+) →
  `{items: [{identity, kind, address, username, token_name, pulls, last_pull: {at, version_id,
  version_number} | null, last_run: {at, version_number, status, step, total, exit_code, os} |
  null, last_seen_at}]}`: one row per identity over 90 days, most recent first, at most 200.
  `kind` is `machine` (`token_name` is the token's name), `member` (`username` and `token_name`
  of their personal token; both null once the account or token is gone) or `anonymous`. An
  anonymous pull of a **public** playbook shows a network (`203.0.113.0/24`), never an address.
- **Timeline.** `GET /api/v1/playbooks/{id}/machines/timeline?identity=<identity>` →
  `{items: [{type: "pull" | "run", at, version_id, version_number, address, cached, user_agent,
  status, step, total, exit_code, seconds, os}]}`, newest first, at most 200; pull fields are
  null on a run and the other way round. `cached` is true for a 304.

### Jobs: apply or check a version on machines `A`

Specified in [`COMMAND_CHANNEL_SPEC.md`](./COMMAND_CHANNEL_SPEC.md).

- **Dispatch.** `POST /api/v1/versions/{id}/jobs {kind: "apply" | "check", machine_ids? |
  selector?}` - exactly one of the two. **Apply needs admin+, check editor+** (`403` otherwise;
  hide the button by `role`). `201 {dispatch_id, jobs: [{id, machine_id, machine_name}], skipped:
  [{machine_id, machine_name, reason}]}`; `reason` is `revoked`, `out_of_scope` (its machine token
  does not open this playbook) or `no_job_channel` (its agent has never polled for jobs - an agent
  older than the job poll). Show the skipped list beside the result. `422 no_machines` when nothing
  is left to run on (its message names the skipped machines), `422 unknown_machines` for an id that
  is not a machine of this workspace (nothing is dispatched), `409 version_revoked`,
  `version_rejected`, `awaiting_approval`, `version_not_compiled`, and for a check
  `check_unsupported` (compiled before drift checks). **`503 signing_off`** when the server has no
  signing key: an agent runs only signed jobs, so nothing is written - disable the Run buttons when
  `GET /signing-key` answers `enabled: false` (S1).
- **Say it beside Apply:** a machine that follows the playbook's latest link applies the newest
  version again within one interval, so applying an older version is momentary; **Restore** is the
  durable way back.
- **Read.** `GET /api/v1/playbooks/{id}/jobs?dispatch_id=&machine_id=&limit=&offset=` and `GET
  /api/v1/machines/{id}/jobs` (viewer+) → `{items: [Job], total}`, newest first; `GET
  /api/v1/jobs/{id}` → `Job`. `Job = {id, dispatch_id, machine: {id, name}, playbook_id,
  version_id, version_number, kind, state, outcome, error, attempt, exit_code, created_at,
  expires_at, started_at, finished_at, requested_by: {id, username} | null,
  requested_by_operator: {id, name} | null, change_request_id | null, steps: [{index, status,
  seconds}] | null, steps_rejected, steps_reported, has_log}`. A job an operator started (a drift
  check, or the rollout of an approved change request) has `requested_by: null` and names the
  operator.
  - `state`: `queued` → `running` → `finished`, or `cancelled` / `expired` (not taken within an
    hour). `outcome` on `finished` only: `ok` / `failed` (apply), `clean` / `drift` / `failed`
    (check). `error` says why when there is one: `superseded`, `machine revoked`, `the machine
    stopped reporting`, or the pull's refusal (`pull answered 410 …`). An operator's drift check
    stays `queued` until the worker has re-checked and signed it (seconds); one refused then is
    `cancelled` with `error` `refused: <code>` (e.g. `refused: operator_paused`, or `refused:
    signing_off` when the worker has no key). With signing off a person's dispatch is `503
    signing_off`, an operator's drift check is refused (`conflict`, reason `signing_off`), and a
    change request's rollout is `cancelled` with reason `signing off`.
  - **Jobs without a version (`MACHINE_INSIGHT_PLAN` 2.2).** `kind` may also be `inspect` or
    `reboot`; such a job has `playbook_id`, `version_id` and `version_number` all `null`
    (the Jobs tab must not assume a version: show "Inspection: <params.inspection>" or "Reboot"),
    `params` (an object, `null` for apply and check) and `has_result`. A reboot goes `running` →
    **`awaiting_reboot`** (`outcome` and `finished_at` stay `null`; the machine takes no other job)
    → `finished` `ok` when the machine reports a new boot, or `failed` with `error` `the machine
    did not come back` after 10 minutes. An inspection's result is kept 24 hours. A skipped
    machine may now carry the reason `agent_too_old`. No endpoint dispatches these yet: the
    inspections API comes with the live-mode work.
  - **Live metrics.** `POST /api/v1/machines/{id}/live` (viewer+) → `{live_until, interval_seconds: 2}`:
    call it when a machine page opens and again every 60 s while `document.visibilityState` is
    `visible`; the agent is woken at once. `GET /api/v1/machines/{id}/live/stream` is server-sent
    events: `id: <stream id>`, `event: sample`, `data: {"at", "metrics": {…the heartbeat sample's
    shape, incl. `cpu_per_core`…}}`; a comment line every 15 s; it closes after 5 minutes (reconnect
    with `Last-Event-ID`; without it the stream starts with what is kept, about the last five
    minutes). Use `fetch` with the bearer header, not `EventSource`. Errors: `404` revoked machine,
    `429 live_limit_reached` (20 live machines per workspace, 100 per deployment), `429
    too_many_streams` (4 per person), `429` after 10 requests a minute, `503 live_unavailable`. An agent
    too old to stream sends nothing: keep showing the last heartbeat sample with a "waiting" hint.
  - **Inspections.** `POST /api/v1/machines/{id}/inspections {inspection, params}` (editor+) →
    `201 {job_id}`; `inspection` is `top_processes {sort: cpu|memory, limit ≤ 30}`, `process_tree {}`,
    `service_log {unit, lines ≤ 500, priority: err|warning|info}` or `disk_usage {path, depth ≤ 3}`.
    `unit` must be a service the machine reported in its facts and `path` must lie under a reported
    mount; anything else is `422`. The server fills the defaults, so `GET` shows the completed
    params. `409 agent_too_old` (the agent cannot inspect: offer to update it), `422 no_machines`
    (revoked or never polled for jobs), `429` after 6 a minute, `503 signing_off`. One inspection of
    each kind waits per machine; asking again replaces the waiting one. `GET /api/v1/inspections/{job_id}`
    (viewer+) → `{job: Job, inspection, result | null, result_expired}`; poll it while `job.state` is
    `queued` or `running` (the agent answers at its next job poll, seconds). The result is kept 24
    hours. **A `service_log` is readable only by whoever asked for it and by admins** (`403`
    otherwise); show the other results to any viewer. Result shapes: `top_processes {sort, processes:
    [{pid, comm, user, cpu_percent, rss_mb, threads, started}]}`, `process_tree {nodes: [{pid, ppid,
    comm, rss_kb, total_rss_kb}], truncated}`, `service_log {unit, lines: [{time, priority, message}]}`,
    `disk_usage {path, entries: [{path, bytes}], truncated, complete}`.
  - Step `status`: `ok` (already so), `changed`, `ran` (a command - whether it changed anything is
    unknowable), `drift`, `unchecked`, `failed`. `steps_reported: false` means the version was
    compiled before per-step status (compiler < 9): show the outcome only.
  - Poll a dispatch's jobs while any is `queued` or `running`; a job is never longer than its run.
- **Log.** `GET /api/v1/jobs/{id}/log` (admin+) → `text/plain`, the last 256 KiB of what the run
  printed - it may hold anything a step echoed, hence admin only. `404 job_log_not_found` when
  there is none (`has_log` false).
- **Cancel.** `POST /api/v1/jobs/{id}/cancel` (the role its kind needed) → `204`; `409
  job_not_queued` once it started.
- The agent's side (`/api/v1/agent/jobs/*`) takes a machine credential, never a session.

### Operators: AI agents with their own keys `A`

Specified in [`OPERATORS_SPEC.md`](./OPERATORS_SPEC.md). Admin+ only (`403` otherwise; hide the
section by `role`). **Personal workspaces have the tab too**: nothing in the API refuses them, and the
owner is the admin.

- `GET /api/v1/workspaces/{id}/operators` → `{items: [Operator], frozen}`. `POST` the same path with
  `{name, risk_ceiling?, capabilities?, selector?, playbook_ids?, limits?: {calls_per_minute,
  max_machines, open_change_requests, checks_per_day}}` →
  `201 {operator, secret}`: the first key, **shown once** (`ssok_…`). `risk_ceiling` is `read`
  (default), `propose` or `act`; `capabilities` is an allowlist of names from `GET
  /api/v1/capabilities` (`[{name, summary, risk}]`), null for all up to the ceiling; `selector`
  (`role=web,env=prod`) and `playbook_ids` narrow where it may look, null for everything in the
  workspace.
- `PATCH /api/v1/operators/{id}` takes the same fields; **an explicit `null` clears one** (widening the
  bound), a missing field is left alone. `POST …/pause`, `POST …/resume` (`409 operator_not_paused`),
  `DELETE /api/v1/operators/{id}` revokes it and every key. `POST …/keys` → `201 {key, secret}`, at
  most 5 live; `DELETE …/keys/{key_id}`. `PUT /api/v1/workspaces/{id}/operators/frozen {frozen}`
  freezes every operator of the workspace.
- `GET /api/v1/operators/{id}/events?limit=&offset=` → `{items: [{id, created_at, capability, risk,
  outcome: ok|refused|failed, code, duration_ms, session_id}], total}`, newest first, a year;
  `session_id` is the assistant's chat, null for an external operator. Inputs and outputs
  are never stored. `chats: [{session_id, id_not_seen}]` (B5 F9) counts, per chat of the **assistant**
  operator (empty for an external one, at most 100, highest first), the cards and navigations its model
  asked for with an id no tool had returned - a sign that text it read was steering it. Show the counter
  beside the chat's events.
- Errors: `409 operator_limit` (20 live), `key_limit`, `operator_name_taken` (case-insensitive),
  `operator_revoked`; `422 invalid_operator` with `fields` naming `name`, `selector`, `playbook_ids`,
  `capabilities` or `limits`.
- `Operator = {id, kind: external|assistant, name, state: active|paused|revoked, risk_ceiling,
  capabilities, selector, playbook_ids, limits, created_by: {id, username} | null, created_at, revoked_at, keys: [{id, prefix,
  created_at, last_used_at, revoked_at}]}`. Nothing in the web app calls a capability: agents do,
  over MCP (A5).
- `limits` is sent **whole** on a `PATCH`: a field left out returns to its default
  (`calls_per_minute` 60, `max_machines` 20, `open_change_requests` 5, `checks_per_day` 50).
- Freezing cancels the operators' queued jobs and waiting rollouts; revoking an operator withdraws
  its pending change requests and cancels its waiting rollouts and queued jobs.
- **The assistant** (`ASSISTANT1_SPEC.md`, 5a) is an operator with `kind: "assistant"` and the name
  `Assistant`. **Every workspace has one from the start**, personal and organisation, with no enabling:
  ceiling `propose`, `calls_per_minute` 60 and `open_change_requests` 5 **per person**. It lists on the
  Operators tab like any other and `PATCH`, pause, resume and freeze work unchanged, except that its
  **name is fixed** (`422 invalid_operator`). It is not counted toward the 20, and an external operator
  may be named "Assistant". It has **no keys to manage**: `POST …/keys` and `DELETE …/keys/{id}` answer
  `409 operator_kind`, so hide the Keys panel for it.
- **Off**: `DELETE /api/v1/operators/{id}` on the assistant and `PUT /api/v1/workspaces/{id}/assistant
  {enabled: false}` (admin+) mean the same thing: the operator and its key are revoked, every chat is
  `ended` and the workspace stays off. `{enabled: true}` clears that and creates a **new** operator
  (a different `operator_id`) at once. `GET /api/v1/workspaces/{id}/assistant` (viewer+) → `{enabled,
  operator_id | null, usable, source: workspace|platform|none, model | null, dictation: {usable,
  source: workspace|platform|none, max_seconds, max_bytes}, allowance: {limit_usd, spent_usd} | null,
  modes: [ask|playbook|normal], models: [ChatModelChoice], default_model: uuid | null}`
  (`PUT` answers the same; `dictation` is in "Dictation" below); `usable` means a model would answer: the workspace's own `agent` assignment, or
  else the platform's key while `PLATFORM_AI_FALLBACK_AGENT` is on and the free allowance is above 0.
  `allowance` is the **caller's** free daily allowance in dollars (limit 0.50 by default, counted per UTC
  day across every workspace, platform route only) and is `null` when the workspace has its own model, no
  model, or the platform route is the offline `fake`. A workspace with its own `agent` assignment spends
  its own key and budget and is not bound by it; an organisation that wants a hard money bound sets a
  budget. A viewer may read it, only an admin changes it.
- **Dictation** (`POST /api/v1/assistant/transcribe?workspace_id=<uuid>`, X4b). A person's access token
  (viewer+, the assistant on; never an operator key). `multipart/form-data` with exactly one file field
  `audio` carrying its own `Content-Type`: **WebM/Opus** (`audio/webm`, parameters ignored), at most
  10 MiB (`dictation.max_bytes`) and 2 minutes (`dictation.max_seconds`) as the **server** measures it
  from the Opus packets, never from a claim; laced blocks are refused. Answers `200 {text (0-4000
  chars), seconds}`: the text is for the composer's box, never sent as a message, stored or logged;
  `seconds` is the billed length rounded up (normally 1-121, larger only when the provider reported
  more). It uses the workspace's `transcribe` assignment and spends that workspace's budget (no
  assignment: `503 transcription_unavailable`, never a fallback). Errors, in the order they happen
  (rows before `408` are decided before the body is read): `413 payload_too_large` (declared length over
  10 MiB + 64 KiB, answered before authentication), `401`, `422 validation_error` (`workspace_id`),
  `503 transcription_unavailable` (kill switch `ASSISTANT_DICTATION` or no route), `403`/`410`, `409
  assistant_disabled`, `429 dictation_rate_limited` (6 a minute per person, `Retry-After`), `503
  ai_provider_disabled` / `ai_providers_disabled` / `ai_invalid_key`, `402 ai_insufficient_funds`,
  `402 ai_person_limit_reached` (today's per-person cap on the workspace's own models, see Budget),
  `503 dictation_busy` (`Retry-After: 5`, retryable: the person already has a dictation running - one at a
  time per person (B5 F7) - or, after the body arrived, the server has no free slot), `413`, `408
  audio_upload_timeout` (the part must arrive within 30 s of admission, and after the first 3 s at no less
  than 16 KiB/s on average; retryable), `422 invalid_audio_form`, `415 unsupported_audio` (also a track whose `TrackEntry` carries anything but
  the plain Opus fields - `ContentEncodings` above all), `422
  audio_unreadable` / `audio_too_short` (under 0.5 s) / `audio_too_long`, `402 ai_budget_exceeded` /
  `ai_cost_unknown` / `ai_allowance_spent`, `503 ai_allowance_unavailable` (retryable), `429
  ai_rate_limited` (`Retry-After`), `503 ai_provider_down` (retryable). **A client-side timeout is not
  retryable**: the server may already have called and billed the provider, so discard the clip. `dictation`
  in the assistant state: `usable` is true only with the kill switch on, the assistant enabled and a
  `transcribe` route a model would answer; show the microphone only then. Today's platform route is
  `PLATFORM_TRANSCRIBE_PROVIDER=fake` (offline text naming the seconds) or none, so dictation needs a
  workspace's own OpenAI or OpenAI-compatible key (`docs/TRANSCRIPTION_SETUP.md`).
- In a chat the assistant works **as the person**: a viewer's chat may only read, an editor's or an
  admin's may also propose, and a person who left the workspace stops it at once. Change requests it opens
  carry `requested_for: {user_id, username} | null` (*Asked by*); a person's chat may withdraw or
  supersede only requests asked for that person unless the person is an admin.

### The assistant's chats `A`

`ASSISTANT1_SPEC.md` 5b. A **session is a chat**: a list of chats, continue one or start a new one. Everything
here is the person's JWT, and **a chat is reachable only by its own person**: another person's chat, an
admin's view of a member's chat, a deleted one, and a chat of a workspace the caller has left are all
`404 chat_not_found`. Nothing lists chats across people.

- `POST /api/v1/workspaces/{id}/assistant/sessions {text (1-4000), context?, mode?, targets?}` (viewer+) → `201 Session`.
  The first message is appended and a wake-up queued in one transaction. `409 assistant_disabled` when an
  admin switched the assistant off; `403` for a non-member; `429 assistant_rate_limited` (`Retry-After`).
- `GET /api/v1/workspaces/{id}/assistant/sessions?limit=&before=` → `{items: [Session]}`, the caller's own
  chats in that workspace, newest activity first (limit 1-100, default 30). Page with `before` = the last
  item's `last_activity_at`. `403` for a non-member.
- `GET /api/v1/assistant/sessions/{id}` · `PATCH … {title}` (1-200, trimmed) · `DELETE …` (`204`). The
  title starts as the first message cut at a word boundary within 80 characters with `…` appended when cut
  (no model call); a rename keeps it. Delete is immediate: the chat is invisible and refused, the audit
  trail of its tool calls (Activity, operator events) stays.
- `Session = {id, workspace_id, title, state: active|paused|ended, pause_reason | null, spent_usd,
  created_at, last_activity_at}`. A chat is `paused` when its allotment ran out or a model route needs
  attention; `pause_reason` is the code (`session_cap`, `ai_budget_exceeded`, `workspace_frozen`, ...).
- `POST /api/v1/assistant/sessions/{id}/messages {text (1-4000), context?, mode?, targets?}` → `202 {seq}`. **A message to a
  paused chat continues it** with a fresh per-chat allotment ($1 and 500 000 tokens beyond what it spent):
  there is no Resume button. It also releases a Stop. `409 session_ended`, `404`, `429
  assistant_rate_limited` (20 a minute per person). While a turn is running, further messages are
  queued behind it; the answer comes over the stream.
- **Modes** (`CHAT_MODES_MODELS_SPEC` phase 1, stage 1). `mode` applies to the submitted message only
  and defaults to `normal`; it is stored in the person part's `body.mode` and is independent of page
  context. **Ask**: the turn may call read capabilities only, whatever the role. **Playbook**: the
  person's role cap, minus `request_drift_check`, and a proposal (`propose_playbook`,
  `open_change_request`, `propose_rollback`) is refused when its `rollout` has a `machine_ids` or
  `selector` key at all (`mode_restricted` in the tool part, shown as *Not in Playbook mode*); a
  proposal with no rollout is allowed. **Normal**: today's behaviour. `auto` is reserved and refused
  (`422 assistant_mode_unavailable`). `targets` (`ubuntu|debian|alpine`, 1-3, unique) is accepted only
  with `mode: playbook` (`422 assistant_targets_need_playbook`); it is stored in canonical order as
  `body.targets` and the assistant is told to use those OS targets. Offer only the modes in `modes`
  from the assistant status: a viewer gets `[ask, normal]` (a viewer's Playbook would only read).
  Messages queued while a turn runs are answered together only when their mode and targets match;
  otherwise each group is its own turn, in order. If the message a turn answers was deleted, the chat
  pauses with `turn_message_missing`.
- **Model and effort** (stage 2b.2). `model` is `{provider_id, id}` or `{platform: true}` and must be an
  entry of the workspace's chat models (`422 ai_model_not_allowed`); without it the turn uses the default
  **when it runs**. `effort` (`low|medium|high`) needs a model whose `efforts` is not empty, the given one
  or else the default (`422 ai_effort_unsupported`); without it no effort is sent. Both are stored in the
  person part's body and apply to the turn that answers it; queued messages merge only when their model and
  effort match too. A model taken off the list before its turn runs pauses the chat with
  `ai_model_not_allowed`, one that became unusable with `ai_model_unavailable`; an effort the model stopped
  supporting is dropped. Claude models that refuse a forced tool choice are called with `auto`, and a
  supervisor that answers in prose is taken as its reply.
- `context` is where the person is: `{destination, params}` with `destination` one of `playbooks`,
  `playbook`, `version`, `compare`, `new_playbook`, `fleet`, `machine`, `requests`, `request`,
  `workspace_settings`, `operator`, `account_settings`, and string `params` of the allow-list (ids are UUIDs,
  `tab` one of the page's tabs). Anything else is `422 invalid_context`. It reaches the model as untrusted
  text.
- **Model codes a chat can pause on** (`ASSISTANT1_SPEC.md` 5c, A24/A46; the panel shows the sentence, a
  new message continues the chat with a fresh per-chat allotment): `session_cap` (the chat used its
  allotment), `ai_allowance_spent` (today's free allowance is gone, renews at midnight UTC),
  `ai_budget_exceeded`, `ai_insufficient_funds`, `ai_cost_unknown`, `ai_invalid_key`, `ai_unassigned`,
  `ai_provider_disabled`, `ai_providers_disabled`, `workspace_frozen`, `operator_paused`. Retried and
  then paused: `ai_rate_limited`, `ai_provider_down`, `ai_allowance_unavailable` (the allowance store is
  down; the allowance fails closed). The model gateway itself (`POST /assistant/model` on the `mcp`
  process) is internal to `app.assistant` and not part of the browser's API.
- `POST …/stop` → `202`. The running turn ends with a `stopped` part at its next call; the chat stays stopped
  until the person's next message.
- `GET …/messages?after=&limit=` (limit up to 200) → `{items: [Part]}` by `seq`.
  `Part = {seq, turn_id | null, role: person|assistant, agent | null, kind, body, created_at, answers_seq | null}`; a person's
  part is `kind: "text"` with `body = {schema: 1, text, context?}`. The assistant's parts are written by
  `app.assistant` (`ASSISTANT1_SPEC.md` 5d), each as its node ends, and every one carries `agent`
  (`supervisor`, `navigator`, `playbooks`, `fleet`, `insights`) and `body.schema = 1`:
  - `text {text}` - an answer, plain text; the process has already replaced every absolute URL and `www.`
    link with `[link removed]`, and a relative link survives only when it is a page of the product. Render
    it as text; it carries no HTML.
  - `handoff {to, task}` - the supervisor gave the request to a specialist (`agent` is `supervisor`, `to` is
    who answers next): show "who is answering".
  - `tool {capability, input, outcome: ok|refused, code?, local?}` - one capability call the specialist made; the
    result itself is not stored. Show it as a quiet step line. With `local: true` (B5 F9) it is a card,
    navigation, chart or table the process refused (`capability` is `show`, `navigate`, `chart` or `table`;
    `code` is `id_not_seen`, `invalid_params`, `invalid_card`, `unknown_destination`, `invalid_display` or
    `no_data_read`): show it like a refused call - an `id_not_seen` may mean the model read something trying to
    steer it.
  - `card {card, params}` - something to render inline. `card` is `machines`, `playbook`, `version`, `diff`,
    `stats`, `jobs` or `change_request`; `params` holds only ids the assistant read from the platform
    (`machine_ids` or `selector`; `playbook_id`; `version_id`; `base_version_id` + `head_version_id` or
    `change_request_id`; `playbook_id` + `days`; one of `machine_id`, `change_request_id`, `playbook_id`,
    `job_ids`; `change_request_id`). Fetch the data with the person's own endpoints.
  - `navigate {destination, params, label, auto}` - never a URL: `destination` is one of the `context`
    destinations above and `params` its allow-listed, string-valued params (every id was returned by a tool);
    `label` and text params have links removed like `text`.
    **Execute it only when `auto` is true and it arrives live over the stream in answer to the person's newest
    message**, after switching the current workspace to the chat's; otherwise, and when read back later, show it
    as a button labelled `label`. `auto` is `false` for every settings page (B5 F5): `workspace_settings`,
    `account_settings`, `operator` and a `playbook` whose `params.tab` is `settings` - the person clicks.
    It may carry `focus`, one section of that page (`FOCUS` in `src/app/assistant/destinations.py`: e.g.
    `account_settings` `sign_in_methods`, `workspace_settings` `policy`, `playbook` `run_command`; the model can
    no longer spotlight `danger_zone`, `access_tokens`, `two_factor`, `machine_tokens`, `invitations`, `members`,
    `ip_rules` or `access`); `params.tab` is already the tab the section lives on. After navigating, scroll to that section and highlight it; an
    unknown `focus` navigates without it.
  - `suggestions {items}` - up to 3 follow-up messages the person may send next (`items`: strings of 3 to 80
    characters, plain text, links removed like `text`), written by the supervisor after its `text`, before `done`;
    absent when it offered none. Show them as chips that send the string as a new message, captioned
    "suggested by the assistant" (B5 F5): a chip is the model's text, not the person's.
  - `chart {kind, title, unit?, x, series, sources}` - `kind` is `bar`, `line`, `area` or `pie` (a pie has one
    series); `x` is 1 to 200 labels, `series` 1 to 6 of `{name, values}` with exactly one finite number per `x`,
    every string at most 80 characters. The model composed it; the values are not checked against any tool output:
    caption it "Written by the assistant after reading: …" with `sources`, the capabilities the specialist called
    **successfully** in that turn (never empty; a chart after only refused calls is refused, B5 F8).
  - `table {columns, rows, sources}` - 1 to 12 column names, 1 to 100 rows each with one cell per column, a cell
    a string (at most 200 characters) or a finite number; `sources` as for `chart`. A chart or table the process
    refused writes no part.
  - `paused {reason}` - the turn stopped and the chat is `paused`; `reason` is one of the codes above or
    `tool_calls` (40 calls in one turn), `hops` (4 specialist runs in one turn), `deadline` (the turn ran past
    its wall clock, 5 minutes by default, S7) or `failed` (a turn that lost its worker three times). The next message continues the chat from where it stopped.
  - `stopped {}` - the person's Stop took effect. `error {code}` - the turn ended: `assistant_unavailable`
    (no key for the assistant on this server), `invalid_route`, `tools_unavailable`, `session_ended`,
    `operator_kind`, `session_required` or `failed`. `done {}` - the turn finished normally; nothing follows
    until the next message.
  `answers_seq` is the newest person message the turn had read when it wrote the part (`null` on a person's
  part): a part answers your message `m` exactly when `answers_seq >= m.seq`. A turn may stop without a
  terminal part when its worker is lost; only the newest turn of a chat can still be running, and its retry
  runs under a new `turn_id`. An `error` written before the turn read anything, and the `done` a re-claimed turn writes when it finds nothing left to do, carry the chat's highest person `seq`. When the retries run out the chat is `paused` and one `paused {failed}` part
  (`agent` and `turn_id` null) says so.
  A reply may legitimately contain no `text` at all when a specialist already answered. `POST …/sessions` and
  `…/messages` answer `503 assistant_unavailable` on a server with no `ASSISTANT_KEY`.
- **The stream** `GET …/stream?after=` is server-sent events: `id: <seq>`, `event: part`, `data: <Part>`,
  a comment line (`: keepalive`) every 15 s, and the server closes after 5 minutes. The cursor is the
  `seq` of the last part seen: `EventSource` reconnects with `Last-Event-ID` itself, and when that header is
  a number it wins over `after`. Each part is delivered once and in order; a client that kept the last
  `seq` loses and repeats nothing across reconnects. Open it with `fetch` and the bearer token (an
  `EventSource` cannot send one). The stream re-reads on every wake-up and every 5 s, so a person removed
  from the workspace or a deleted chat ends it within seconds, with no event. **A person holds at most 6
  open streams** (all chats, every tab); one more is **`429 too_many_streams`** with `Retry-After: 10`
  (S6) - close the streams of chats that are not on screen.

### Change requests: what an operator proposes `A`

Specified in [`CHANGE_REQUESTS_SPEC.md`](./CHANGE_REQUESTS_SPEC.md). An operator proposes new steps
for a playbook (and optionally the machines to apply them to); **a person publishes them** by
approving. The page is the inbox of A4.3.

- `GET /api/v1/workspaces/{id}/change-requests?state=&limit=&offset=` (viewer+) → `{items:
  [ChangeRequest], total}`, newest first; `state` is `pending`, `approved`, `rejected`, `withdrawn` or
  `superseded`. **An assistant's request (`requested_for` set) that no person has decided yet** - pending,
  withdrawn or superseded - is listed only to its person and to admins (B5 F2): its text was written by a
  model that may have read that person's private chat. Once approved or rejected everyone may see it.
- `GET /api/v1/change-requests/{id}` (viewer+) → `ChangeRequest` plus `context` (the proposed
  playbook context, `null` to keep the playbook's), `base_targets` and `base_context` (of the version
  it was opened against), `base_steps` and `proposed_steps` - both `[{index, hash_id, payload,
  context}]` in the **stored, canonical** form, so a step the agent left alone has the base step's
  `hash_id`, payload and context and diffs like two versions do; `base_steps` is `null` when that
  version is gone - and `jobs: [{job_id, machine_id, machine_name, state, outcome, error, steps}]`. A
  request hidden from the caller by the rule above is `404 change_request_not_found`.
- `POST /api/v1/change-requests/{id}/approve` `{reason?, confirm?}` · `/reject` `{reason?}` (admin+) → the
  same detail. **A high-impact assistant request needs a typed confirmation** (B5 F1c): while it is pending
  its `confirm_phrase` is not null - `"<N> machines"` for a rollout to more than 5 machines, otherwise the
  playbook's title for a `raw_shell`, `command`, `download` or `user` step or a `file` / `line_in_file` /
  `template` under `/root/.ssh`, `/home/*/.ssh`, `/etc/ssh` or `/etc/sudoers*` (or a path with a `${…}`
  placeholder). Ask the person to type it and send it as `confirm` (case and spacing are ignored); without
  it, or with another text, approval is `409 confirmation_required` with `error.details.expected` the phrase.
  Four-eyes, where on, applies on top.
  Approval publishes the proposed steps as the playbook's next version **with the approver as its
  publisher** (gate, denylist and four-eyes as any publish), then the rollout, if any, runs in the
  background: poll while `rollout_state` is `waiting`.
- `ChangeRequest = {id, workspace_id, kind: "change" | "create", title, operator: {id, name},
  playbook_id, playbook_title, base_version_id, restored_from_version_id, rationale, state, superseded_by,
  decided_by: {id, username} | null, decided_at, reason, version_id, targets, rollout: {kind: "apply",
  machine_ids, skipped: [{machine_id, reason}]} | null, rollout_state, rollout_reason, dispatch_id,
  created_at}`, plus `requested_for: {user_id, username} | null` (the person whose chat the assistant was
  in; null for an external operator), `confirm_phrase: string | null` (above) and `provenance:
  {capabilities: [string], machines: [{id, name}], more_machines} | null` (B5 F1a): for an assistant's
  request, the capabilities that succeeded in the turn that opened it, in the order first called, and the
  machines whose own reports (facts, names, job output) that turn read - at most 50 named, `more_machines`
  counting the rest; `null` for an external operator. Show a banner on the request page and its card:
  "Drafted by the assistant after reading facts from web-3"; machine-sourced input is lower-trust. A **create** (`PROPOSE_PLAYBOOK_SPEC.md`) proposes a new playbook: `title` is its name,
  `playbook_id` is `null` until approval and then the new playbook, `base_version_id` and `base_steps`
  are always `null` (show every proposed step as added). Approving it creates a **private** playbook with
  the approver as author; its errors are the create path's (`gate_failed`, `policy_violation`,
  `invalid_title`), never `change_request_stale`.
- `rollout_state`: `none` (no machines asked for, or not approved), `waiting` (approved; under
  four-eyes it waits for the second admin), `dispatched` (jobs created: show them), `cancelled` with
  `rollout_reason` (`version revoked`, `version rejected`, `version superseded`, `operators frozen`,
  `operator paused`, `operator revoked`, `out of scope`, `playbook moved`) or `failed` (`no machine
  could take it`, every machine skipped).
- Errors: `404 change_request_not_found`, `403` outside the workspace or below admin for a decision,
  `409 change_request_decided`, `409 change_request_stale` (the playbook got a newer version since
  the request was opened: reject it and let the agent propose again), and a publish's own (`422
  gate_failed`, `policy_violation`, `409 version_unchanged`), which leave the request `pending`.
- Notifications gain `change_request.opened` and `change_request.decided`, each carrying `kind` (an
  assistant's `opened` carries no `rationale`, B5 F2); for a create, `opened` has `playbook_id: null` and the proposed `title`, and `decided` the new playbook's id when approved or `null` when rejected; the activity log gains
  `change_request.approved` and `change_request.rejected`.

### Model providers: a workspace's own AI key `A`

Specified in [`AI_PROVIDERS_SPEC.md`](./AI_PROVIDERS_SPEC.md) (4a). Admins and owners only; a
provider of another workspace is `404`.

- `GET /api/v1/workspaces/{id}/ai/providers` → `{items: [Provider]}`. `Provider = {id, kind, funding:
  "byok", name, base_url, key_hint, status, last_error, last_error_at, last_used_at, last_tested_at,
  disabled, created_by, created_at, organization_id}`; `organization_id` is the owning organisation, or null for a provider of the workspace itself (a team inside an organisation lists the organisation's, and answers `409 organization_managed` to a write);
  `kind` is `openrouter`, `openai`, `anthropic` or
  `openai_compatible`; `status` is `ok`, `unfunded`, `invalid` or `down`. **The key is never returned**:
  `key_hint` is its last four characters, or `""` for a key under 16 characters.
- `POST …/ai/providers {kind, name, api_key, base_url?}` → `201 Provider`. `base_url` only for
  `openai_compatible`: https, no credentials, query or fragment, and a host that resolves to public
  addresses only - else `422 ai_invalid_base_url`. `409 ai_provider_name_taken` / `ai_provider_limit`
  (ten per workspace); `503 ai_providers_disabled` when the deployment has no `PROVIDER_KEY`.
- `PATCH …/ai/providers/{pid} {name?, api_key?, base_url?, disabled?}` → `Provider`. A new key resets
  `status` to `ok` and `last_tested_at` to `null` - ask the admin to test again. Changing `base_url`
  needs `api_key` in the same request: `422 ai_key_required` (field `api_key`); the form must ask for
  the key again when the address field is edited.
- `DELETE …/ai/providers/{pid}` → `204`.
- `POST …/ai/providers/{pid}/test {model}` → `200 {ok, outcome, latency_ms, reply, cost_usd,
  balance_usd, status}`: one tiny paid call. A provider failure is an `outcome` (`insufficient_funds`,
  `invalid_key`, `rate_limited`, `provider_down`, `model_rejected`, `no_structured_output`), never an
  error status; `status` is the provider's status after the test. `reply` is the model's own text -
  render it as text. Ten per minute per workspace (`429 ai_test_rate_limited`).

**Model catalogue** (console stage 2a). Each provider's model list is read in the background: when it is
added, when its key changes, when it is enabled again, and every 20 hours (`refresh-ai-catalogs` job).
Nothing in chat or assignments reads it yet; it is what the model picker will list.
- `GET …/ai/catalog?provider_id=` → `{provider_id, refreshed_at, outcome, complete, models: [CatalogModel]}`.
  `outcome` is null until the first read, then `ok`, `invalid_key` or `unsupported` (an OpenAI-compatible
  server without `/models`; earlier rows are kept). `complete` false means the listing was cut (over 2000
  models or 8 MiB) or failed, so absence from it proves nothing. `CatalogModel = {model, name,
  context_window, max_output_tokens, input_usd_per_mtok, output_usd_per_mtok, price_source, tool_calling,
  effort, forced_tools, image_input, missing, last_seen_at}`; every capability is `null` when the provider
  does not say. Prices come from OpenRouter's listing (`price_source: provider`) or, for OpenAI and
  Anthropic, from the server's dated table (`table`); both are `null` together. `missing` models were absent
  from the last complete listing and disappear 30 days later. `forced_tools: false` marks models that
  refuse a forced tool choice. Admin or owner; another workspace's provider is `404 ai_provider_not_found`.
- `POST …/ai/providers/{pid}/catalog/refresh` → `202`, a read queued. Once a minute per provider
  (`429 ai_catalog_rate_limited`); poll the `GET` for `refreshed_at` to change.

**Chat models** (console stage 2b.1). The assistant's model is no longer an assignment: a workspace keeps a
list of models its chats may use, with one default, and the `agent` route is the default entry. Every
workspace starts with the script.sh platform model as its only entry. A workspace that had its own `agent`
assignment gets that model as the default, and the platform model as a non-default choice; remove the
platform entry to keep members on your own model. Removing the last entry leaves the assistant with no model
(`usable: false`).
- `ChatModelChoice = {id, source: platform|workspace, provider_id, provider_name, provider_kind, model, name,
  label, is_default, efforts: [low|medium|high], context_window, input_usd_per_mtok, output_usd_per_mtok,
  price_known, usable, unavailable_reason: null|missing|no_tools|provider|price}`. It is the picker's view,
  in the assistant status for viewers and up. `price` means the workspace has a budget and the model's price
  is unknown, so a call would pause with `ai_cost_unknown`; hide such entries. `efforts` lists the levels a
  message may send with this model; it is empty when the model takes no effort (the platform entry offers
  them only while the deployment sets `PLATFORM_AGENT_EFFORT`).
- `GET /api/v1/workspaces/{id}/ai/chat-models` (admin+) → `{items: [ChatModel]}`, the default first.
  `ChatModel` = `ChatModelChoice` plus `{max_output_tokens, price_source: override|provider|table|null,
  override, tool_calling, forced_tools, missing, created_at}`.
- `POST …/ai/chat-models {provider_id?, model?, label?, max_output_tokens?, input_usd_per_mtok?,
  output_usd_per_mtok?, tool_calling?, context_window?, effort?}` → `201 ChatModel`. Without `provider_id` it adds the
  platform entry. A provider's model must:
  - be in its catalogue (`422 ai_model_not_in_catalog`); an OpenAI-compatible id may be typed while the
    catalogue is incomplete;
  - not be missing from it (`422 ai_model_unavailable`);
  - call tools. Listed as not calling them: `422 ai_model_no_tools`. Unknown: `422 ai_model_needs_details`
    with field `tool_calling`; send `tool_calling: true` to have it tested with one paid call
    (`422 ai_test_failed`, field code `no_tool_calls`);
  - have a known price: OpenRouter, a listed price, or the two prices sent together
    (`422 ai_model_needs_details`, field `input_usd_per_mtok`).

  `effort: true` asks for reasoning effort: refused when the catalogue denies it
  (`422 ai_effort_unsupported`), tested with a paid two-call probe when the catalogue does not say
  (OpenRouter's Claude models; `422 ai_test_failed`, field code `effort_rejected`). A model the catalogue
  lists with effort offers it without asking.

  Other refusals: `409 ai_chat_model_exists`, `409 ai_chat_model_limit` (30), `409 ai_provider_is_disabled`,
  `422 ai_budget_needs_cost`. The first entry becomes the default.
- `PATCH …/ai/chat-models/{entry_id} {label?, context_window?, input_usd_per_mtok?, output_usd_per_mtok?}`
  → `ChatModel`. A field sent as `null` is cleared; clearing the prices under a budget may answer
  `422 ai_budget_needs_cost`.
- `PUT …/ai/chat-models/default {entry_id}` → `ChatModel`. A message uses the default at the time it runs.
- `DELETE …/ai/chat-models/{entry_id}` → `204`, also when it is already gone; the default goes last
  (`409 ai_chat_model_is_default`).
- A provider with chat-model entries cannot be deleted (`409 ai_provider_in_use`).
- A default that its provider no longer lists pauses the chat with `ai_model_unavailable`.

**Assignments and routes** (4b). A provider serves nothing until a purpose is assigned to it; a purpose
without an assignment is served by the platform's own model while the deployment allows it
(`source: platform`) and is `none` otherwise. Purposes: `generate`, `explain`, `analyze` (the safety
review), `agent` (read-only now: `PUT …/assignments/agent` answers `422 ai_purpose_moved`, the list omits it,
and its route in `…/ai/routes` is the default chat model), `transcribe` (dictation in the assistant
composer, `POST /api/v1/assistant/transcribe`).

- `GET /api/v1/workspaces/{id}/ai/assignments` (admin+) → `{items: [{purpose, provider_id, provider_name,
  kind, model, max_output_tokens, updated_at, input_usd_per_mtok, output_usd_per_mtok, usd_per_minute}]}`.
- `PUT …/ai/assignments/{purpose} {provider_id, model (1-120), max_output_tokens? (256-32000, 4096),
  input_usd_per_mtok?, output_usd_per_mtok?}` → the assignment. The two prices (dollars per million
  tokens, 0 to 999999.9999, four decimals) go **together or not at all** (`422 validation_error`); omitting
  them clears them. They are the cost source for a model that reports no cost itself (anything but
  OpenRouter), and `422 ai_budget_needs_cost` refuses a save that would leave a budget beside an assignment
  with neither OpenRouter nor prices. **It makes one paid test call with that model first** and stores nothing unless it
  passes: `422 ai_test_failed` with `fields: [{field: "model", code: <outcome>}]` (the outcomes of the
  test above), so show the outcome next to the model field. `409 ai_provider_is_disabled`, `404
  ai_provider_not_found`, `503 ai_providers_disabled`; shares the ten-per-minute allowance of the
  provider test (`429 ai_test_rate_limited`). The test also updates the provider's `status`.
- **`transcribe`** takes only an `openai` or `openai_compatible` provider (`422 ai_purpose_unsupported`, `fields`
  names `provider_id`: offer no other kind in its select), is priced by `usd_per_minute?` (dollars per audio
  minute, same range and four decimals) instead of tokens, and any token price or `max_output_tokens` on it is
  `422 validation_error`; the reverse holds for every other purpose (`usd_per_minute` is `422`, and `null` in
  the answer). Its test sends one second of silence; `ai_budget_needs_cost` applies when a budget exists and
  `usd_per_minute` is absent. Without an assignment it is `none` in the routes (the platform offers no
  dictation in this release). Local runs may set `PLATFORM_TRANSCRIBE_PROVIDER=fake`.
- `DELETE …/ai/assignments/{purpose}` → `204`, idempotent; the purpose returns to the platform.
- `DELETE …/ai/providers/{pid}` is `409 ai_provider_in_use` while any purpose points at it.
- `GET /api/v1/workspaces/{id}/ai/routes` (any member) → `{items: [{purpose, source: "workspace" |
  "platform" | "none", provider_kind, provider_name, model, usable}]}`. This decides whether AI controls
  show: a `generate` route that is `none` or not `usable` shows no generation controls; show `model`
  beside the control. `usable` is false when the chosen provider is disabled, `unfunded` or `invalid`.
  It never carries a key hint or a status, and reading it, `GET /generation` or a version's analysis
  never fails with 402 or 503 for that.
- The safety review (`GET /versions/{id}/analysis`): `analyzer` is `kind:model` for a workspace route
  (the account is not shown); `unavailable` when the version's workspace has no usable route; a review
  that could not run because the provider is unfunded, invalid or disabled ends `skipped`, and
  `POST …/analysis` runs it again once an admin has fixed the provider.

**Budget and usage** (4c), admin+ only, both `403` for an editor or viewer.

- `GET /api/v1/workspaces/{id}/ai/budget` → `{monthly_usd, daily_usd, spent_month_usd, spent_today_usd,
  held_usd}`; the caps are `null` when unset. Month and day are **UTC** calendar periods. `held_usd` is what
  calls in flight, or lost before they settled, still count for: a call that timed out after it left is
  counted at its estimate until the nightly job turns it into a row. Only the workspace's **own** providers
  count (`source = workspace`); a provider test counts, because it spends the workspace's key.
- `PUT …/ai/budget {monthly_usd: decimal | null, daily_usd: decimal | null}` → the same shape. Each cap is
  0.01 to 1 000 000 in whole cents (`422 validation_error`, `fields` names the cap); both `null` removes the
  budget. `422 ai_budget_needs_cost` when an assigned model is neither OpenRouter nor priced: show it with a
  link to the assignment's price fields.
- `GET …/ai/usage?days=` (1-90, default 30) → `{items: [{purpose: generate | explain | analyze | agent |
  test | transcribe, source: workspace | platform, provider_id, provider_kind, model, calls, input_tokens,
  output_tokens, cost_usd, unknown_cost_calls, audio_seconds}], total_cost_usd}`. `audio_seconds` is the
  audio of the line rounded up (0 unless dictation or a dictation test). `unknown_cost_calls` are calls whose cost
  could not be measured; show them as "n calls of unknown cost" rather than as zero. `people: [{user_id,
  username, calls, cost_usd, unknown_cost_calls}]` (B5 F4) is the same window's spend on the workspace's own
  models per person who caused it, highest first.
- `GET …/ai/person-limit` → `{daily_usd}`; `PUT …/ai/person-limit {daily_usd}` → the same (B5 F4). What one
  person may spend per UTC day on the workspace's **own** `agent` and `transcribe` models; `5.00` until an
  admin changes it, `0` turns it off, otherwise 0.01 to 1 000 000 in whole cents (`422 validation_error`,
  `fields` names `daily_usd`). A call over it is `402 ai_person_limit_reached` (a chat pauses with that reason;
  a new message the next day continues it); the counter lives in Redis and fails closed (`503
  ai_allowance_unavailable`). An unpriced, non-OpenRouter model counts each call at 0.01.
- New errors on a call that spends a workspace's money (`POST /playbooks/generate`, `POST
  /versions/{id}/explain`): `402 ai_budget_exceeded` (the cap has no room for this call; nothing was sent and
  no draft exists) and `402 ai_cost_unknown` (a budget exists but the model has no cost source, which the
  saves above prevent, so it only appears if prices were removed some other way). Both are also what an
  analysis ends `skipped` on. A provider that answers `401`, `402` or an outage changes its `status` as a
  result of a real call, not only of a test; a success lifts only `down`.

### Machine inventory and fleet search `A`

The agent's deep scan (`MACHINE_INSIGHT_PLAN.md` 4): packages, kernels, Python and Node libraries,
containers, images and the reboot marker, taken at start, every 6 h, on request and after an apply.

| Method | Path | Who | Answer |
|---|---|---|---|
| POST | `/agent/inventory` | machine credential | `202`; gzip or plain JSON, 2 MiB as sent, 8 MiB unpacked (`413 payload_too_large`); one per 5 min per machine (`429`); a document that breaks the shape is `422 invalid_inventory`, whole |
| GET | `/machines/{id}/inventory?section=` | viewer | `{machine_id, scanned_at, duration_ms, counts, errors, sections}`; `404 inventory_not_found` until a scan arrived; `section` is one of `packages kernels python node containers images reboot_required last_used` |
| POST | `/machines/{id}/scan` | editor | `202`; the next heartbeat answer carries `scan: true` once |
| GET | `/workspaces/{id}/fleet/search?q=&kind=&version=&page=` | viewer | `{items: [{kind, name, hits: [{machine_id, machine_name, version, location, detail}]}], total, page, page_size}`; `version` is `=1.2`, `<1.2`, `<=1.2`, `>1.2` or `>=1.2` |

Search rows are written by the worker after the upload, so a search a second behind the machine page
is normal. A section that failed is named in `errors` (`timeout`, `unavailable`, `failed`) and is
absent from `sections`; a machine without Docker has neither `containers` nor `images` and no error.
Two virtualenvs holding one version are two hits with different `location`.

### Recommendations: what could be tidier on a machine `A`

Recomputed by the task `fleet.recommend` every time an inventory is stored (not on a schedule yet: an
idle window only moves when a scan arrives). Rules: `security_update`, `update`, `autoremove`,
`residual_config`, `old_kernel`, `reboot_pending`, `unused_program`, `large_unused`,
`duplicate_runtime`, `public_database_port`, `old_docker_images`. `fixable_vulnerability`,
`idle_service` and `outdated_library` do not exist yet. Nothing the guard list names, no package a
playbook applied to the machine in 30 days manages, and no package owning a running executable is ever
offered for removal; an access time is used only when the mount tracks it.

| Method | Path | Role | Notes |
|---|---|---|---|
| GET | `/machines/{id}/recommendations?group=&include_dismissed=` | viewer | `{items[{rule, subject, group, confidence, evidence, step, saves_mb, dismissed, computed_at}], saves_mb}`; `group` is `security updates cleanup maybe_unused exposure`; `step` is a typed step payload or `null` for advice; `evidence` is the facts that produced it, shown as is |
| POST | `/machines/{id}/recommendations/dismiss` `{rule, subject, reason?}` | editor | `204`; holds while the evidence is equal and lapses when it changes; `404 recommendation_not_found` |
| POST | `/machines/{id}/recommendations/draft` `{items[{rule, subject}]}` | editor | the draft of `POST /playbooks/generate` (`ok`, `steps`, `notes`, `findings`) plus `targets`, the ones it was checked against, run through the whole gate, targets from the machine's OS; advice is `422 recommendation_without_step` |
| GET | `/workspaces/{id}/recommendations/summary` | viewer | `{rules[{rule, group, machines, findings, saves_mb}], saves_mb}`, dismissed excluded |
| POST | `/workspaces/{id}/recommendations/draft` `{rule, subjects, selector?}` | editor | one draft for the same finding on the machines the selector matches (at most 200) |

### Health: one number per machine `A`

Read from what the platform holds now, never from a stored number; a check whose input is missing deducts nothing and lowers `coverage` (`MACHINE_INSIGHT_PLAN` 7.1). Five categories (security 30, reliability 25, performance 15, hygiene 15, compliance 15), grade `good` >= 90, `fair` >= 70, `poor` >= 50, else `critical`. A machine that is silent (no heartbeat inside the window) has `score: null`, grade `unknown`.

| Method | Path | Role | Returns |
|---|---|---|---|
| GET | `/machines/{id}/health` | viewer | `{score, grade, categories{security, reliability, performance, hygiene, compliance}, deductions[{check, category, points, evidence}], coverage, computed_at}`; deductions are sorted by points; `evidence` is a sentence |
| GET | `/machines/{id}/health/history?days=` | viewer | `{days[{day, score, categories}]}`, one snapshot per day written by the task after each inventory scan; `days` 1-90, default 30 |
| GET | `/workspaces/{id}/health?days=` | viewer | `{machines, scored, average, grades{grade: count}, categories, worst[{machine_id, name, score}], trend[{day, score, categories}]}`; every machine weighs the same, at most 200 are read |

Checks today: pending security updates, fixable vulnerabilities, a database port open to everyone, failed units, a pending reboot, a full disk, memory and CPU at the 95th percentile over 24 h, cleanup items, unused software, a pile of updates and drift on the last check. The rest of the plan's table waits for its inputs.

### Changes: what changed on a machine between scans `A`

A task diffs the inventory the moment a scan changes it (`MACHINE_INSIGHT_PLAN` 9). The first scan of a machine lists nothing, and a section the agent did not report before (a newer agent, a first deep scan) is a baseline: one `inventory_extended` event, never a wave of installs. More than 200 changes of one kind become one `bulk` event (`subject` is the kind, `after: {count, subjects[first 20]}`). Two scans stored before the task ran are compared as one step.

| Method | Path | Role | Returns |
|---|---|---|---|
| GET | `/machines/{id}/changes?since=&kinds=&attribution=&cursor=` | viewer | `{items[{id, machine_id, at, since, kind, subject, before, after, attribution, job_id, version_id, approved_by, severity}], next_cursor}`, newest first, 50 a page |
| GET | `/workspaces/{id}/changes?...` | viewer | the same feed for the whole fleet |
| GET | `/workspaces/{id}/changes/calendar?days=` | viewer | `{days[{day, managed, unmanaged}]}`, only days with changes; `managed` includes `managed_indirect` |

`kind` is one of `package_installed`, `package_removed`, `package_upgraded`, `python_*`, `node_*` (same three suffixes), `kernel_changed`, `container_added`, `container_removed`, `container_updated`, `inventory_extended`, `bulk`. `before` / `after` carry `{version}`, `{image}` or `{running}`. `at` is the time of the scan that saw the change and `since` the scan before it: the change happened in between. `attribution`: `managed` - a playbook run on that machine in that interval names the package (`job_id`, `version_id`, `approved_by` filled: the four-eyes approver, else who ran it); `managed_indirect` - a run ended within 15 minutes of the scan (or was still running) without naming it, so a dependency or a config a package rewrote; `unmanaged` - nobody the platform knows. Facts-based kinds (users, sudo, ports, services, reboots) and watch rules are not built yet.

## 4. Errors — one shape

Every failure, whatever produced it, arrives in the same envelope:

```json
{ "error": { "code": "invalid_credentials", "message": "Invalid email or password." } }
```

When the failure blames particular inputs, it also names them, and the list is the same
whether the check was a schema rule or a domain one:

```json
{ "error": {
    "code": "validation_error",
    "message": "Some fields are invalid.",
    "fields": [ { "field": "email", "code": "value_error", "message": "…" } ] } }
```

`fields` is **absent**, not empty, when no single input is at fault — a wrong password
blames nothing in particular. Registering with both the address and the handle taken
reports both at once, so the form is corrected in one round trip.

A few errors carry what the client needs to recover in `details` (absent otherwise):
`409 confirmation_required` has `details: {expected}`, the phrase to type to approve a change request.

| Status | When | Notes |
|---|---|---|
| `400` | `Host` not in `ALLOWED_HOSTS` | rejected before routing |
| `401` | bad credentials, bad/expired/rotated token, revoked access token | carries `WWW-Authenticate: Bearer` |
| `402` | a workspace's own model provider has no funds (`ai_insufficient_funds`), its budget has no room (`ai_budget_exceeded`) or cannot be measured (`ai_cost_unknown`), or the person's daily share is spent (`ai_person_limit_reached`) | fix it in Settings → AI |
| `403` | not allowed to touch the resource | |
| `404` | missing resource | |
| `409` | email taken; the handle is taken, look-alike, reserved, or retired; or a version is unchanged | `fields` names which |
| `413` | body over `MAX_REQUEST_BYTES` (1 MiB), over 16 KiB on any `/api/v1/auth/*` route (S8), or over 10 MiB + 64 KiB on `POST /assistant/transcribe` (the one exception that loosens it) | fires **before** any per-step check — see below |
| `422` | schema or domain validation | `fields` names each one |
| `429` | throttled | carries **`Retry-After`** in seconds; the per-account block is per address, so it no longer follows a person to another network |
| `500` | unexpected | message is always generic, by design |
| `503` | Redis unreachable on a protected endpoint | see below |

Every `/api/*` response carries `Cache-Control: no-store` unless the route sets its own; nothing there
may be cached by the client either.

Error codes you may branch on: **`reauthentication_required`**, **`email_unverified`**,
**`ai_key_required`**, `invalid_credentials`, `invalid_refresh_token`,
`invalid_verification_token`, `invalid_reset_token`, `invalid_reactivation_token`,
`email_already_taken`,
`username_already_taken`, `username_retired`, **`username_reserved`**, `weak_password`,
`invalid_email`, `invalid_username`, `validation_error`,
`too_many_requests`, `service_unavailable`, `payload_too_large`, `session_not_found`,
`not_found`, `method_not_allowed`, `forbidden`, `internal_error`,
and for playbooks: `playbook_not_found`, `version_not_found`, `version_unchanged`,
`invalid_os_target`, `invalid_playbook_title`, `confirmation_mismatch`,
`step_payload_too_large`,
and for model providers: `ai_provider_not_found`, `ai_provider_name_taken`, `ai_provider_limit`,
`ai_provider_in_use`, `ai_provider_is_disabled`, `ai_provider_disabled`, `ai_invalid_base_url`,
`ai_test_failed`, `ai_test_rate_limited`, `ai_providers_disabled`, `ai_insufficient_funds`,
`ai_invalid_key`, `ai_rate_limited`.

**Step-count violations are `validation_error`, not a playbook code.** An empty or
over-long `steps` array is caught by the request schema before any domain code runs, so
you get `validation_error` with `fields[0].code` of `too_short` or `too_long` on the field
`steps`. Domain-level `empty_version` and `too_many_steps` exist for callers that are not
HTTP requests and are unreachable from the browser — do not branch on them.

**`step_payload_too_large` is reachable only for non-ASCII payloads**, and that is not a
quirk to work around. The per-field character bounds fire first for ASCII; the byte bound
behind them is the one that matches the documented 64 KiB limit, because it is measured on
the canonical stored form. 40 000 Cyrillic characters are inside the 65 536-character
bound and outside the byte one.

**A field path inside a step payload includes the module name**, because the payload is a
discriminated union: a bad `raw_shell.script` reports
`steps.0.payload.raw_shell.script`, not `steps.0.payload.script`. Split on `.` and take
what you need rather than matching the whole path.

**`username_reserved` is a `409`, not a `422`.** A reserved handle is an availability
answer, the same kind as taken or retired — not a malformed input. If you were branching
on `422 invalid_username` to cover reserved words, move that branch.

**The 1 MiB cap** (10 MiB + 64 KiB on the one dictation path, `/api/v1/assistant/transcribe`) **is enforced by middleware before any per-step validation runs**, so an
over-size save answers `413` with no `fields` array and nothing naming a step — you cannot
tell the user which step was the problem, because the server never looked. Check the
serialised body size client-side before posting a large step array. The per-step limits
(256 × 64 KiB) are far above the request ceiling and will rarely be what you hit.

Rather than transcribing any of this by hand, generate types from
[`openapi.json`](./openapi.json), which CI keeps in step with the code.

**Send a `User-Agent`.** It is recorded against the session and is the only handle a user
has on "which one is my phone" in the device list. It is truncated to 400 characters.

Every response also carries `X-Request-ID` — echoed if you send one, generated otherwise.
Include it in bug reports; it ties the request to the backend logs.

## 5. Throttling and degraded modes

Limits are per IP and, for login, per account as well, with exponential backoff after
repeated failures. Defaults: login 20/15 min per IP and 5 failures per account; register
5/hour per IP; refresh 60/15 min; `check-email` 30/15 min; mail-sending endpoints
10/hour per IP.

On `429`, honour `Retry-After`. Do not retry blind — a retry loop makes the backoff worse.

**When Redis is down the backend deliberately refuses some requests.** `login`, `register`,
`check-email` and the two mail-sending endpoints answer **503**, because serving them unprotected would
make knocking Redis over the way to brute-force the platform. `refresh` keeps working, so
existing sessions survive a cache blip. `POST /auth/handoff` also fails closed (10 a minute per
person); the exchange is limited per address like a refresh. Treat 503 as "try again shortly", never as bad
credentials.

## 6. Flows the UI has to implement

**Register.** `POST /auth/register` returns a session *and* mails a verification link. The
account is usable straight away; `email_verified_at` stays `null` until the link is
followed. Do not gate the app on verification — the backend does not.

**Email-first sign-in.** `POST /auth/check-email` tells you which of the two step-twos to
show. It is a deliberate enumeration oracle and concedes nothing new, since registration
already answers `409` for a taken address; that is why it is rate-limited. Keep the
post-submit fallback for the `429` and `503` cases: try login, and on
`invalid_credentials` offer "create an account instead" rather than silently registering.

**Login.** Note it is **enumeration-blind on purpose**: an unknown address, a wrong
password, and an account with no password all return the same `401` with the same body.
Never render "this email is not registered" — the backend refuses to tell you, and the UI
must not invent it.

**Cold load.** Call `GET /auth/session` once to decide what to render. Do not open with a
refresh: it writes twice, and rotating a token merely to ask a question is what used to
make two tabs collide.

**Refresh.** On a `401` from any authenticated call, try `POST /auth/refresh` once, then
replay the original request. If refresh also fails, drop to the login screen. Serialise
concurrent refreshes so the loser's request is not wasted (see §2).

**Two routes the frontend must own.** Emailed links point at the frontend, built from
`PUBLIC_BASE_URL`:

| Link the user receives | The page must POST to |
|---|---|
| `{PUBLIC_BASE_URL}/verify-email?token=…` | `/auth/verify-email/confirm` |
| `{PUBLIC_BASE_URL}/reset-password?token=…` | `/auth/password/reset` |

A third route is yours to own: **`/u/<username>`** is the canonical shareable profile
page, and it reads `GET /api/v1/users/{username}`. The backend deliberately does not sit
at the root, so adding a top-level page later cannot break a live profile link.

Both tokens are **single use** and purpose-bound; a verification token cannot reset a
password. Verification links last 24 h, reset links 1 h. A used or expired one answers
`401` — show "this link is no longer valid, request a new one", not a crash.

**Forgot password.** Always `202`, whatever the address. Show "if that address is
registered, a link is on its way" — anything more specific reintroduces the enumeration
leak the endpoint exists to avoid. There is also a per-address cooldown (~15 min), so a
second request inside it sends nothing while still answering `202`.

**Change password.** Requires the current password even though the caller is
authenticated. On success **every session is invalidated, including the caller's** — the
access token you just used stops working immediately. So: after a `204`, clear local state
and send the user to login. Do not try to keep them signed in.

**Logout.** Ends the refresh chain and revokes the access token that called it, so it takes
effect at once rather than 15 minutes later. `logout-all` does the same for every session.

**Deactivate.** `POST /users/me/deactivate` with the current password — required even
though the caller is authenticated, so a stolen token cannot lose somebody their account.
On `204` every session is dead: clear local state and go to the login screen. The account
is recoverable for 30 days, then deleted for good, and the public profile 404s immediately.

**Reactivate.** There is no "reactivate" button to build, because a deactivated user cannot
authenticate. Instead, a login attempt on a deactivated address mails a restore link, and
the response is the **same blind 401** as any other failed login — so the UI must not
say anything about deactivation. The mailed link lands on a third frontend route:

| Link the user receives | The page must POST to |
|---|---|
| `{PUBLIC_BASE_URL}/reactivate?token=…` | `/auth/reactivate/confirm` |

Confirming restores the account but issues **no session** — the user then logs in normally.
A per-address cooldown means a second login attempt inside ~15 minutes mails nothing.

## 7. Local development

```bash
make secrets && make up      # API on http://127.0.0.1:8000
```

`EMAIL_BACKEND=console` is the default: mail is **printed to the API log** instead of sent,
so verification and reset links are followable with no SMTP server:

```bash
docker compose logs -f api | grep -A6 'Email to'
```

Set `ENABLE_API_DOCS=true` to browse Swagger at `/docs` while developing. Keep it off
elsewhere — the schema enumerates every endpoint and payload; the committed
[`openapi.json`](./openapi.json) is the copy to generate clients from.

Two settings matter for a dev frontend:

- `CORS_ALLOWED_ORIGINS` already includes `http://localhost:3000`. Add yours if the dev
  server runs elsewhere, comma-separated, with no trailing slash — a slash never matches
  the origin a browser sends, and the request fails as an opaque CORS error.
- **On Safari, set `REFRESH_COOKIE_SECURE=false`.** Chrome and Firefox allow a `Secure`
  cookie on `http://localhost`; Safari does not, so the refresh cookie is dropped and
  every refresh 401s with nothing in any log to explain it.

Every browser call that touches the refresh cookie — `refresh`, `logout`, `session` —
needs `credentials: 'include'`. Without it the cookie is never sent and the endpoint
answers as though there were no session.

## 8. Not built yet

No endpoint exists for any of this; do not build UI against it:

- Breach-password warnings.
- **Account edits** — `PATCH /users/me` will not be built. A handle is frozen once
  claimed ([`AUTH_HARDENING.md`](./AUTH_HARDENING.md) D12), and email, id and the
  timestamps are not user-writable either, so the request body would be empty. Changing
  a password, listing and revoking sessions, and deactivating all exist and cover the
  Settings surface. Renaming needs D12 overturned first — flagged in §16 there.
- ~~**AI generation**~~ — **shipped.** See §3's generation section.
- ~~**The compiler and `/pull/<version_id>`**~~ — **shipped.** See §3's pull section.

Planned shapes for the first two are specified in
[`AUTH_HARDENING.md`](./AUTH_HARDENING.md) §6 if you want to design ahead — but they are
specified, not implemented.
