#!/usr/bin/env bash
# Rolls the stack to the images named in deploy/.env.prod (docs/DEPLOY_SPEC.md).
#
#   deploy/deploy.sh                                  # re-apply what .env.prod names
#   deploy/deploy.sh API_IMAGE=ghcr.io/…:sha-abc1234  # move one side, keep the other
#
# Run from the repository root on the server. Migrations run in the `migrator` service, which the
# API waits for, so a failed migration stops the rollout before a new API serves traffic.
set -euo pipefail

env_file=deploy/.env.prod
compose=(docker compose -f docker-compose.yml -f deploy/compose.prod.yml --env-file "$env_file")

for assignment in "$@"; do
  name=${assignment%%=*}
  value=${assignment#*=}
  case "$name" in
    API_IMAGE | FRONTEND_IMAGE) ;;
    *) echo "deploy.sh: only API_IMAGE and FRONTEND_IMAGE can be set, not $name" >&2; exit 2 ;;
  esac
  if ! [[ "$value" =~ ^[a-z0-9./_-]+:[A-Za-z0-9._-]+(@sha256:[0-9a-f]{64})?$ ]]; then
    echo "deploy.sh: $value is not an image reference" >&2
    exit 2
  fi
  sed -i "s|^$name=.*|$name=$value|" "$env_file"
done

# Issued by GitHub and Google, so `make secrets` creates them empty rather than random; a server set
# up before they existed gets them here, empty, which leaves that sign-in off (docs/OAUTH_SETUP.md).
# The model provider's key is issued the same way (docs/GENERATION_SETUP.md).
for name in github_client_secret google_client_secret generation_api_key web_search_api_key; do
  [ -e "secrets/$name" ] || { : > "secrets/$name"; chmod 644 "secrets/$name"; }
done

install -d -m 700 secrets

for name in assistant_key postgres_assistant_password redis_assistant_password postgres_superuser_password; do
  [ -s "secrets/$name" ] || { openssl rand -hex 32 | tr -d '\n' > "secrets/$name"; chmod 644 "secrets/$name"; }
done

[ -s secrets/provider_key ] || { openssl rand -hex 32 | tr -d '\n' > secrets/provider_key; chmod 644 secrets/provider_key; }

"${compose[@]}" config --quiet
"${compose[@]}" pull --quiet traefik pgbouncer api mcp worker assistant frontend migrator
# The database role and the Redis ACL come first: the migrator's `assistant setup` grants the
# checkpoint tables to the role, and the assistant authenticates as the ACL's `assistant` user.
"${compose[@]}" up -d --wait db redis
"${compose[@]}" exec -T db sh /docker-entrypoint-initdb.d/05-owner-role.sh
"${compose[@]}" exec -T db sh /docker-entrypoint-initdb.d/20-assistant-role.sh
"${compose[@]}" up -d --remove-orphans traefik pgbouncer api mcp worker assistant frontend
"${compose[@]}" ps
