#!/bin/sh
# Creates the assistant process role and applies the idempotent grants file. Runs on first
# initialisation and again by hand (`make assistant-role`), so the order of role creation and
# migration does not matter.
set -eu

: "${POSTGRES_APP_USER:?POSTGRES_APP_USER is required}"
: "${POSTGRES_ASSISTANT_PASSWORD_FILE:?POSTGRES_ASSISTANT_PASSWORD_FILE is required}"

[ -s "$POSTGRES_ASSISTANT_PASSWORD_FILE" ] || {
  echo "20-assistant-role.sh: $POSTGRES_ASSISTANT_PASSWORD_FILE is missing or empty" >&2
  exit 1
}

here="$(cd "$(dirname "$0")" && pwd)"

psql -v ON_ERROR_STOP=1 \
     --username "$POSTGRES_USER" \
     --dbname "$POSTGRES_DB" \
     -v role="${POSTGRES_ASSISTANT_USER:-monolith_assistant}" \
     -v role_password="$(cat "$POSTGRES_ASSISTANT_PASSWORD_FILE")" \
     -v app_user="$POSTGRES_APP_USER" \
     -v db_name="$POSTGRES_DB" \
     -v grants="$here/assistant-grants.sql" <<'SQL'
SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', :'role', :'role_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'role')
\gexec

SELECT format('ALTER ROLE %I PASSWORD %L', :'role', :'role_password')
\gexec

ALTER ROLE :"role" SET search_path = assistant;
REVOKE ALL ON DATABASE :"db_name" FROM PUBLIC;
GRANT CONNECT ON DATABASE :"db_name" TO :"role";

SELECT set_config('assistant.app_role', :'app_user', false);
SELECT set_config('assistant.role', :'role', false);
\i :grants
SQL
