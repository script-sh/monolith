#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"

[ -f id_ed25519 ] || ssh-keygen -q -t ed25519 -N '' -C scriptsh-demo -f id_ed25519

if [ ! -f .env ]; then
  if [ -z "${MACHINE_TOKEN:-}" ]; then
    echo "Create a machine token in the workspace (Settings, Machines) and run:" >&2
    echo "  MACHINE_TOKEN=ssmt_... make demo-up" >&2
    exit 1
  fi
  umask 077
  printf 'MACHINE_TOKEN=%s\n' "$MACHINE_TOKEN" > .env
fi

docker compose --env-file .env -f compose.yml up -d --build
