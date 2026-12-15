# Deploy — one server, two hostnames, images from CI

**Written:** 2026-10-30. **Status: built and verified locally; no server yet.** **Why:** the last item
of the next wave (`NEXT_WAVE.md`). Everything up to "point DNS at a VPS and run one script" is in
this repository; the rest needs a server, a domain and an e-mail address that only the owner has.

## D — decisions

| # | Decision |
|---|---|
| **P1** | **One VPS, Docker Compose, Traefik as the only edge.** The production overlay `deploy/compose.prod.yml` sits on top of the base `docker-compose.yml`, so development and production share one definition of the API, the database, Redis and the hardening. Only Traefik publishes ports (80, 443); the API, Postgres and Redis are reachable from the compose network only |
| **P2** | **`app.$DOMAIN` serves the web client, `api.$DOMAIN` the API and `/pull`.** One registrable domain, because the refresh cookie is `SameSite=Strict` (`AUTH_HARDENING.md` D14): verified — the cookie is set on `api.` (`Secure`, `HttpOnly`, `Strict`, path `/api/v1/auth`) and survives a reload of `app.` |
| **P3** | **TLS from Let's Encrypt** over the HTTP-01 challenge, HTTP redirected to HTTPS, HSTS from the API. Certificates persist in a volume |
| **P4** | **Images, not builds, on the server.** Each repository's `Release` workflow builds its image on every push to `main` and publishes it to GHCR as `sha-<7>` and `main`. The server pulls a named `sha-` tag, never `main`, so what runs is always a known commit and a rollback is one tag |
| **P5** | **The web client's image is per environment.** `NEXT_PUBLIC_API_URL` is inlined into the bundle at build time, so it is a build argument from the repository variable `API_ORIGIN`, not a runtime setting |
| **P6** | **Deploying is opt-in per repository** (`vars.DEPLOY_ENABLED == 'true'`) and goes over SSH with a dedicated key and a pinned `known_hosts`. Each repository moves only its own image: `deploy/deploy.sh API_IMAGE=…` or `FRONTEND_IMAGE=…` |
| **P7** | **Migrations run before the new API serves.** The base file's `migrator` service runs `alembic upgrade head` and the API waits for it, so a failing migration stops the rollout with the previous API still up |
| **P8** | **Secrets never leave the server.** They are files under `./secrets` (`make secrets`), mounted as Compose secrets as in development; `deploy/.env.prod` holds only non-secret settings. CI holds the SSH key and nothing else |
| **P9** | **Maintenance runs from the host's cron** (`deploy/crontab.example`): the analysis sweep every 10 minutes, the account purge and the token prune nightly. One container per run, never an in-process scheduler |
| **P11** | **The assistant is a fourth service on the API image** (`ASSISTANT1_SPEC.md` 5d): `python -m src.app.assistant`, `depends_on` `migrator`, `mcp` and `redis`, no published port (`/health` on 8002 inside the network). It connects **directly to `db`** (the LangGraph checkpointer needs session features PgBouncer's transaction mode breaks) as its own role `monolith_assistant`, which holds only schema `assistant` (`docker/postgres-init/assistant-grants.sql`, applied by the migrations when the role exists **and** by `docker/postgres-init/20-assistant-role.sh`, so the order of role creation and migration does not matter), and to Redis as the ACL user `assistant`, which may only publish and subscribe on `scriptsh:signal:*`. It reaches tools and the model only through `mcp` (`MCP_INTERNAL_URL`, in production only on the compose network). Capacity scales by replicas of `assistant` (`SKIP LOCKED` shares the queue); retention (90 days) and `messages_maintain()` run hourly inside it, so `deploy/crontab.example` gains nothing |
| **P12** | **Redis authenticates through an ACL file, not `--requirepass`.** `docker/redis/entrypoint.sh` writes `/run/redis/users.acl` from the secrets: `default` is **off**; `app` (`REDIS_USERNAME=app`, the password every application client and the healthcheck use) has `+@all -@admin -@dangerous ~* &*`, so `FLUSHALL`, `CONFIG`, `ACL`, `KEYS`, `MONITOR`, `DEBUG` and `SHUTDOWN` are refused; `assistant` has its own. The rate limiter's and the allowance's Lua (`EVALSHA`), pipelines and pub/sub are not in those categories (checked against Redis 8). Rolling back to an older image needs `default` back: change the first ACL line to `user default on >... ~* &* +@all` Config users and an ACL file cannot be mixed, which is why `--requirepass` is gone |
| **P10** | **Traefik ≥ 3.6.** 3.5 speaks Docker API 1.24, which Docker Engine 29 refuses; Traefik then sees no containers and answers 404 to everything. Found by the local run |
| **P13** | **Each service mounts only the secrets its process reads.** `api`: `postgres_app_password`, `jwt_secret_key`, `redis_password`, `smtp_password`, `signing_key`, `mfa_key`, `provider_key`, `github_client_secret`, `google_client_secret`, `generation_api_key`, `assistant_key`. `mcp`: `postgres_app_password`, `redis_password`, `provider_key`, `generation_api_key`, `web_search_api_key` (the assistant's web search, `WEB_SEARCH_SPEC.md`; an empty file leaves it off). `worker`: those four plus `smtp_password` and `signing_key` (signing v2: the worker signs a change-request rollout's jobs and an operator's drift-check jobs, `SIGNED_SCRIPTS_SPEC.md` S16). `jobs`: `postgres_app_password`, `redis_password`. `migrator`: `postgres_password` (the owner) only. A settings class no longer demands a secret its process does not hold: `Settings()` builds without `JWT_SECRET_KEY`; the token service, the login codes, the SMTP sender and the identity providers check theirs when they are built, and the API's lifespan builds all four at boot, so a missing key still stops the API. Signing, MFA and provider keys were already "off when unset". Left as before: `jobs analyze-pending` has no `GENERATION_*` settings or `provider_key`, so it analyses nothing on the platform key (the worker's ANALYZE task does); drop it from the crontab or mount both |
| **P14** | **Migrations run as `monolith_owner`, a non-superuser; the superuser exists for `db` only.** `POSTGRES_USER` of the `db` container is the bootstrap superuser (`postgres`, password `postgres_superuser_password`, mounted in `db` alone). `docker/postgres-init/05-owner-role.sh` creates `monolith_owner` (`NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS`, password `postgres_password`), makes it owner of the database, of schema `assistant` and of every object, and registers the app role's default privileges for it. The migrator, which also runs `python -m src.app.assistant setup`, holds only that password. `monolith_app` has DML except what P15 withdraws |
| **P15** | **The runtime role cannot rewrite the content store or the audit trail** (`docker/postgres-init/app-grants.sql`, applied by revision `e1a5c9d3f7b2` and by `10-app-role.sh`). No `UPDATE`/`DELETE`/`TRUNCATE` on `compiled_scripts`, `steps`, `playbook_version_steps`, `workspace_events`, `pull_events`, `version_runs`, `operator_events` (parent and every partition; `operator_events_maintain()` copies the parent's ACL onto each new partition), nor on `blobs` apart from `UPDATE (touched_at)` for `put`'s `ON CONFLICT`; no access to `alembic_version`. What legitimately removes rows is a SECURITY DEFINER function with a floor the caller cannot lower: `prune_blobs(grace, batch)` (grace at least 1 hour), `prune_workspace_events(cutoff, limit)` (never newer than 365 days), `prune_pull_events(cutoff, limit)` (90 days), `trim_version_runs(version, keep)` (at least 100). Foreign-key `CASCADE` (deleting a playbook) runs as the table owner and is unaffected. Not covered: `version_approvals` (its state is updated by the workflow itself) and the other tables, which keep DML |
| **P16** | **`EMAIL_BACKEND=console` is refused in production.** `APP_ENV=production` (set by `deploy/compose.prod.yml` on `api`, `mcp`, `worker` and `jobs`) makes `Settings()` fail with the console backend, which logs whole messages (reset links, sign-in codes). `deploy/.env.prod.example` names `smtp`. Development is unchanged |
| **P17** | **The agent installer, `GET /install.sh` (ONBOARDING_PLAN O0b).** It serves only with `PUBLIC_API_ORIGIN` (the API's https origin, e.g. `https://api.$DOMAIN`: the address the installed agent sends its machine token to, never taken from a request), `CLI_VERSION`, `CLI_SHA256_LINUX_AMD64`, `CLI_SHA256_LINUX_ARM64` and `SIGNING_KEY` all set, else `404 # not configured`. The answer is `Cache-Control: no-store`; any CDN in front of `api.` (Cloudflare) **must bypass its cache for `/install.sh`** - a Cache Rule `URI Path equals /install.sh` -> *Bypass cache*, above any rule that overrides the edge TTL - because one cached wrong variant would break or redirect every install |
| **P18** | **Pinning a CLI release is an operator's act, after verifying it.** The installer trusts only the SHA-256 the API pins; the release's provenance attestation is for the operator, not the installer. Procedure for each release `vX.Y.Z`: `gh release download vX.Y.Z --repo script-sh/cli -p 'scriptsh-linux-*' -p SHA256SUMS`; `gh attestation verify scriptsh-linux-amd64 --repo script-sh/cli` and the same for `arm64` (both must pass: built by `release.yml` on `script-sh/cli`); `sha256sum -c SHA256SUMS`; only then copy the two hashes into `CLI_SHA256_LINUX_AMD64` / `ARM64` with `CLI_VERSION=X.Y.Z` in `deploy/.env.prod` and redeploy the API. A hash copied from the release page without the attestation check pins whatever the page held |

## First deploy (once per server)

1. A VPS with Docker Engine and the Compose plugin; ports 80 and 443 open. DNS: `app.$DOMAIN`,
   `api.$DOMAIN` and `mcp.$DOMAIN` (`MCP_SPEC.md`) → the server.
2. `git clone` this repository to `$DEPLOY_PATH`, then `make secrets`.
3. `cp deploy/.env.prod.example deploy/.env.prod` and fill it: `DOMAIN`, `ACME_EMAIL`, the two image
   tags, and the values that follow from the domain.
4. `docker login ghcr.io` with a token that can read the two packages (or make them public).
5. `deploy/deploy.sh`. It creates the missing `assistant_key`, `postgres_assistant_password`,
   `redis_assistant_password` and `postgres_superuser_password` secrets, starts `db` and `redis` first, runs the owner
   and role scripts (`make owner-role` and `make assistant-role` do the same by hand on a running stack), then rolls `api`, `mcp`, `worker`,
   `assistant` and `frontend`. The migrator runs `alembic upgrade head` and then `python -m src.app.assistant
   setup`, which creates the LangGraph checkpoint tables as the schema owner and grants them, by an explicit
   list, to the role.
6. `crontab -e` from `deploy/crontab.example`.
6a. **Signing backfill** (`SIGNED_SCRIPTS_SPEC.md` S15), once after the first deploy of signing v2, and
   again whenever `SIGNING_KEY` is set for the first time or rotated. `jobs` does not mount the key,
   so it runs inside the running `worker`, which does:

   ```bash
   docker compose -f docker-compose.yml -f deploy/compose.prod.yml --env-file deploy/.env.prod \
     exec -T worker python -m src.app.jobs sign-existing
   ```

   It signs every servable version without a stored signature (batches of 200, idempotent, safe to
   re-run) and logs `signing backfill finished: N version(s)`; with no key it exits `1`. Until it has
   run, older versions answer `404 # not signed.` on `/signature`, and a v2 agent refuses them.
   (`docker compose run --rm --entrypoint "python -m src.app.jobs" worker sign-existing` works too,
   but starts the worker's dependencies, the migrator among them.)
7. In both repositories: variable `DEPLOY_ENABLED=true`, `DEPLOY_PATH`; secrets `DEPLOY_HOST`,
   `DEPLOY_USER`, `DEPLOY_SSH_KEY`, `DEPLOY_KNOWN_HOSTS`. In the web client's repository also the
   variables `API_ORIGIN=https://api.$DOMAIN` and the three `GCS_LOGO_*`.
8. Optional: sign-in with GitHub and Google, `OAUTH_SETUP.md` - the client ids in
   `deploy/.env.prod`, each secret in its file under `secrets/`.

## Upgrading an existing database (owner was the superuser)

Volumes created before P14 have `monolith_migrator` as the **bootstrap superuser** (PostgreSQL 16+ does not allow
demoting it, and `REASSIGN OWNED` refuses it, so the owner is replaced rather than demoted). `05-owner-role.sh`
does the move in place, idempotently:

1. Pull the change; `make secrets` (or `deploy/deploy.sh`) creates `secrets/postgres_superuser_password`. Keep
   `secrets/postgres_password` as it is: it becomes the new owner's password.
2. `make up` (production: `deploy/deploy.sh`). Before the stack starts it runs the script, which finds that
   `postgres` does not exist, connects as `monolith_migrator`, creates `postgres` as superuser, creates
   `monolith_owner`, runs `ALTER ... OWNER TO monolith_owner` for the database, schema `assistant` and every table,
   sequence, view, function and type, registers the default privileges, and sets `monolith_migrator` to `NOLOGIN`
   (the credential the migrator used to hold now opens nothing). No data moves.
3. The migrator then runs as `monolith_owner`, applies `e1a5c9d3f7b2` and the stack starts. Verify:
   `docker compose exec db psql -U postgres -d monolith -c "select rolname, rolsuper, rolcanlogin from pg_roles where rolname like 'monolith%'"`.
4. A `.env` that sets `POSTGRES_MIGRATOR_USER=monolith_migrator` (the old `.env.example` did) must drop the line or
   change it to `monolith_owner`.

**Rollback of P14:** `ALTER ROLE monolith_migrator LOGIN`, set `POSTGRES_MIGRATOR_USER=monolith_migrator` and put the
previous `postgres_password` content back for it; owned objects stay with `monolith_owner`, which still works.
**Rollback of P15:** `alembic downgrade c4e8a2d6b9f3` with the owner's credentials re-grants DML and drops the four
functions; run it only after rolling the image back (the previous image deletes from those tables directly).

**Rollback of signing v2 (`d2f6a9c3e7b1`):** expand-only (`version_signatures`, `jobs.signature`), so the
previous image runs on it and rolls back through the image alone; the downgrade drops both. A v2 agent then
refuses the previous release's v1 signatures - fail closed, by design.

**Rollback order for the assistant:** stop `assistant` (or roll 5d back) **before** rolling `mcp` or `api`
below `ASSISTANT1_SPEC.md` 5a - an older gate would treat the assistant's key as an ordinary `propose` operator
with no per-person cap. Rolling 5d back keeps the Redis ACL file (the default user is unchanged) and the role.
Rolling 5c back with 5d running pauses every turn at its first model call. `PLATFORM_AI_FALLBACK_AGENT=false`
or `ASSISTANT_DAILY_LIMIT_USD=0` stops platform spending without a deploy. A fresh volume initialises with
the role script and the grants file (a no-op until the migrations create the schema).

**Rollback:** `deploy/deploy.sh API_IMAGE=ghcr.io/…:sha-<previous>` (or `FRONTEND_IMAGE=`), for a
release that did not change the schema. One that did cannot go through `deploy.sh`: the previous
image's migrator does not know the newer revision and fails, holding `api` and `worker` behind it.
Roll the image back with `up -d --no-deps api worker` and the previous `API_IMAGE`, then, only if
wanted, downgrade with the newer image's migrator (`run --rm migrator alembic downgrade <rev>`).
Each schema change must therefore be safe under the previous release's code
(`BLOB_STORE_SPEC.md`, BS15). **Exception, `e8b1c4d7a2f6` (creating change requests,
`PROPOSE_PLAYBOOK_SPEC.md`):** the previous release cannot read an approved create, so here the order is
reversed - stop `api`, `mcp` and `worker` (the newer image reads `kind`, which the downgrade drops), downgrade
with the newer image's migrator (`alembic downgrade d4a8f2c6e1b7`, which deletes the creating requests),
then start the previous image.
**Exception, `b3e9a5c1d7f4` (teams and organisations, `ORGANIZATIONS_SPEC` r5):** the previous release cannot
read `kind = 'team'`, so the order is reversed, as for `e8b1c4d7a2f6`. Stop `api`, `mcp`, `worker` and
`assistant`. If any organisation exists, run the SQL of `ORGANIZATIONS_SPEC` r5 §7.3 first; it loses the
organisations' providers and their teams' references to them. Then run `alembic downgrade d5a1f7c3e9b2` with the
newer image's migrator, and start the previous image.

## Verified locally

The whole production stack ran under a separate Compose project, with `DOMAIN=scriptsh.test` on
ports 8080/8443 and Traefik's own certificate (Let's Encrypt cannot issue for `.test`):

- `api.` `/health` 200, `app.` `/login` 200, an unknown host 404, HTTP → HTTPS, HSTS present,
  `/pull` errors as `#` comments, CORS preflight from `app.` accepted, the API publishes no port;
- in Chromium: sign up on `app.`, reload — still signed in; the refresh cookie as in P2; no console
  errors; publish a playbook from a template; tick "Report runs back here";
- that exact command run in a real `ubuntu:24.04` container through Traefik: 5 of 5 steps, and the
  run landed in `version_runs` (`ok`, 5/5, 19 s, `ubuntu-24.04`).

**Not verifiable without a server, and the first thing to check after one exists:** the client
address. A request from the server itself reaches Traefik through Docker's userland proxy and shows
the bridge gateway (`172.28.0.1` in the local run). External clients keep their address under
Docker's default iptables NAT, which IP rules and every per-address limit depend on — confirm with a
pull from outside and the address in Recent runs.

## Out of scope

More than one server, zero-downtime rollout (the API restarts in place), off-host database backups,
log shipping, a status page.
