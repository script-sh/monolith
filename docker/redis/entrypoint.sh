#!/bin/sh
# Writes the Redis ACL file from the secrets and starts the server with it. The default user keeps
# the password every existing client and the healthcheck already use; `assistant` may only publish
# and subscribe on scriptsh:signal:* (docs/ASSISTANT1_SPEC.md A31). No --requirepass: config users
# and an ACL file cannot be mixed.
set -eu

secrets="${REDIS_SECRETS_DIR:-/run/secrets}"
directory="${REDIS_ACL_DIR:-/run/redis}"
acl="$directory/users.acl"

default_password="$(cat "$secrets/redis_password")"
assistant_password="$(cat "$secrets/redis_assistant_password")"

mkdir -p "$directory"
umask 077
printf '%s\n%s\n' \
  "user default on >${default_password} ~* &* +@all" \
  "user assistant on >${assistant_password} resetkeys resetchannels &scriptsh:signal:* -@all +publish +subscribe +psubscribe +unsubscribe +punsubscribe +ping +hello +auth" \
  > "$acl"
chown redis:redis "$directory" "$acl"

exec docker-entrypoint.sh redis-server --appendonly yes --appendfsync everysec --aclfile "$acl"
