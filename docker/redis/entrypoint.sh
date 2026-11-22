#!/bin/sh
# Writes the Redis ACL file from the secrets and starts the server with it. `default` is off:
# the application authenticates as `app`, which has every command except the administrative and
# dangerous categories (no FLUSHALL, CONFIG, ACL, KEYS, MONITOR, DEBUG, SHUTDOWN); `assistant` may
# only publish and subscribe on scriptsh:signal:* (docs/ASSISTANT1_SPEC.md A31). No --requirepass:
# config users and an ACL file cannot be mixed.
set -eu

secrets="${REDIS_SECRETS_DIR:-/run/secrets}"
directory="${REDIS_ACL_DIR:-/run/redis}"
acl="$directory/users.acl"

default_password="$(cat "$secrets/redis_password")"
assistant_password="$(cat "$secrets/redis_assistant_password")"

mkdir -p "$directory"
umask 077
printf '%s\n%s\n%s\n' \
  "user default off" \
  "user app on >${default_password} ~* &* +@all -@admin -@dangerous" \
  "user assistant on >${assistant_password} resetkeys resetchannels &scriptsh:signal:* -@all +publish +subscribe +psubscribe +unsubscribe +punsubscribe +ping +hello +auth" \
  > "$acl"
chown redis:redis "$directory" "$acl"

# noeviction, not an LRU or TTL policy: every key here has a TTL, but they are not interchangeable.
# The access-token denylist is a revocation (evicting an entry un-revokes a token), the login block
# and the AI allowance are the counters an attacker would gain by having them dropped, and
# volatile-ttl evicts the shortest-lived first. With noeviction a full Redis refuses writes, which
# the limiters already map to fail-closed (login, register, generation) or fail-open (pull) per
# endpoint, instead of silently forgetting a limit. 160mb leaves the 256 MiB container room for
# the AOF rewrite and the client buffers, which maxmemory does not count.
exec docker-entrypoint.sh redis-server --appendonly yes --appendfsync everysec \
  --maxmemory 160mb --maxmemory-policy noeviction --aclfile "$acl"
