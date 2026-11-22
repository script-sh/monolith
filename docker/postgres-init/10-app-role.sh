#!/bin/sh
# Creates the runtime role: DML only, and less than that on the content store and the audit
# tables (app-grants.sql, which the migrations apply as well). The schema owner is
# POSTGRES_MIGRATOR_USER (05-owner-role.sh); POSTGRES_USER is the bootstrap superuser.
set -eu

: "${POSTGRES_APP_USER:?POSTGRES_APP_USER is required}"
: "${POSTGRES_APP_PASSWORD_FILE:?POSTGRES_APP_PASSWORD_FILE is required}"

here="$(cd "$(dirname "$0")" && pwd)"

psql -v ON_ERROR_STOP=1 \
     --username "$POSTGRES_USER" \
     --dbname "$POSTGRES_DB" \
     -v app_user="$POSTGRES_APP_USER" \
     -v app_password="$(cat "$POSTGRES_APP_PASSWORD_FILE")" \
     -v owner="${POSTGRES_MIGRATOR_USER:-$POSTGRES_USER}" \
     -v db_name="$POSTGRES_DB" \
     -v grants="$here/app-grants.sql" <<'SQL'
SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', :'app_user', :'app_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'app_user')
\gexec

REVOKE ALL ON DATABASE :"db_name" FROM PUBLIC;
GRANT CONNECT ON DATABASE :"db_name" TO :"app_user";

REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO :"app_user";

-- Role defaults rather than per-connection options: PgBouncer in transaction mode rejects
-- startup parameters it does not know, while a role setting applies whenever it opens a server
-- connection. Not lock_timeout: a statement that waits on a lock is already bounded by
-- statement_timeout, and the jobs' advisory locks are meant to wait. The migrator is a different
-- role and is unaffected. Applies on first initialisation of the volume; an existing database
-- needs the two ALTER ROLE statements run once by hand.
ALTER ROLE :"app_user" SET statement_timeout = '30s';
ALTER ROLE :"app_user" SET idle_in_transaction_session_timeout = '30s';

GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO :"app_user";
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO :"app_user";

ALTER DEFAULT PRIVILEGES FOR ROLE :"owner" IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO :"app_user";
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner" IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO :"app_user";

SELECT set_config('app.role', :'app_user', false);
\i :grants
SQL
