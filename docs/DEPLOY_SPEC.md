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
| **P12** | **Redis authenticates through an ACL file, not `--requirepass`.** `docker/redis/entrypoint.sh` writes `/run/redis/users.acl` from the secrets: `default` keeps the password every existing client and the healthcheck use, `assistant` has its own. Config users and an ACL file cannot be mixed, which is why `--requirepass` is gone |
| **P10** | **Traefik ≥ 3.6.** 3.5 speaks Docker API 1.24, which Docker Engine 29 refuses; Traefik then sees no containers and answers 404 to everything. Found by the local run |

## First deploy (once per server)

1. A VPS with Docker Engine and the Compose plugin; ports 80 and 443 open. DNS: `app.$DOMAIN`,
   `api.$DOMAIN` and `mcp.$DOMAIN` (`MCP_SPEC.md`) → the server.
2. `git clone` this repository to `$DEPLOY_PATH`, then `make secrets`.
3. `cp deploy/.env.prod.example deploy/.env.prod` and fill it: `DOMAIN`, `ACME_EMAIL`, the two image
   tags, and the values that follow from the domain.
4. `docker login ghcr.io` with a token that can read the two packages (or make them public).
5. `deploy/deploy.sh`. It creates the missing `assistant_key`, `postgres_assistant_password` and
   `redis_assistant_password` secrets, starts `db` and `redis` first, runs the role script
   (`make assistant-role` does the same by hand on a running stack), then rolls `api`, `mcp`, `worker`,
   `assistant` and `frontend`. The migrator runs `alembic upgrade head` and then `python -m src.app.assistant
   setup`, which creates the LangGraph checkpoint tables as the schema owner and grants them, by an explicit
   list, to the role.
6. `crontab -e` from `deploy/crontab.example`.
7. In both repositories: variable `DEPLOY_ENABLED=true`, `DEPLOY_PATH`; secrets `DEPLOY_HOST`,
   `DEPLOY_USER`, `DEPLOY_SSH_KEY`, `DEPLOY_KNOWN_HOSTS`. In the web client's repository also the
   variables `API_ORIGIN=https://api.$DOMAIN` and the three `GCS_LOGO_*`.
8. Optional: sign-in with GitHub and Google, `OAUTH_SETUP.md` - the client ids in
   `deploy/.env.prod`, each secret in its file under `secrets/`.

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
