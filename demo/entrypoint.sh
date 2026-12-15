#!/bin/bash
set -u

install -d -m 700 -o demo -g demo /home/demo/.ssh
install -m 600 -o demo -g demo /keys/id_ed25519.pub /home/demo/.ssh/authorized_keys
/usr/sbin/sshd

serve() { socat "TCP-LISTEN:$1,fork,reuseaddr" SYSTEM:'cat >/dev/null' >/dev/null 2>&1 & }
mkfifo /tmp/idle
hold() { while true; do socat - "TCP:$1:$2,connect-timeout=5" <> /tmp/idle >/dev/null 2>&1; sleep 2; done; }

case "${ROLE:-}" in
  db)
    serve 5432
    ;;
  web)
    serve 80
    serve 443
    for upstream in ${UPSTREAMS:-}; do
      hold "$upstream" 8080 &
      hold "$upstream" 8080 &
    done
    hold 1.1.1.1 443 &
    ;;
  app)
    serve 8080
    for _ in $(seq "${DB_CONNECTIONS:-1}"); do hold db-1 5432 & done
    ;;
esac

if [ "${PULSE_CPU:-0}" = "1" ]; then
  ( while true; do timeout 180 stress-ng --cpu 2 -q >/dev/null 2>&1; sleep 420; done ) &
fi

[ -f /state/agent.json ] || scriptsh --insecure agent enroll --server "$SERVER" --state-dir /state --name "$NODE_NAME"
exec scriptsh --insecure agent run --server "$SERVER" --state-dir /state --heartbeat 30s
