#!/bin/sh
# Creates the schema owner, an ordinary role that migrations run as, so that no application
# container ever holds a superuser credential. POSTGRES_USER is the bootstrap superuser, known
# to this container only. Runs on first initialisation and again by hand or from `make up` and
# deploy/deploy.sh; idempotent, and it upgrades a volume created when the owner was the
# superuser (docs/DEPLOY_SPEC.md, "Upgrading an existing database").
set -eu

owner="${POSTGRES_MIGRATOR_USER:-}"
if [ -z "$owner" ] || [ "$owner" = "$POSTGRES_USER" ]; then
  echo "05-owner-role.sh: POSTGRES_MIGRATOR_USER is unset or is the superuser; the schema owner stays a superuser" >&2
  exit 0
fi

: "${POSTGRES_MIGRATOR_PASSWORD_FILE:?POSTGRES_MIGRATOR_PASSWORD_FILE is required}"
[ -s "$POSTGRES_MIGRATOR_PASSWORD_FILE" ] || {
  echo "05-owner-role.sh: $POSTGRES_MIGRATOR_PASSWORD_FILE is missing or empty" >&2
  exit 1
}

legacy="${POSTGRES_LEGACY_SUPERUSER:-monolith_migrator}"
super="$POSTGRES_USER"

if ! psql --username "$super" --dbname postgres -tAc 'SELECT 1' >/dev/null 2>&1; then
  [ "$legacy" != "$super" ] && psql --username "$legacy" --dbname postgres -tAc 'SELECT 1' >/dev/null 2>&1 || {
    echo "05-owner-role.sh: cannot connect as $super or as $legacy" >&2
    exit 1
  }
  : "${POSTGRES_PASSWORD_FILE:?POSTGRES_PASSWORD_FILE is required}"
  PW_FILE="$POSTGRES_PASSWORD_FILE" psql -v ON_ERROR_STOP=1 --username "$legacy" --dbname postgres \
       -v super="$super" <<'SQL'
\set super_password `cat "$PW_FILE"`
SELECT format('CREATE ROLE %I LOGIN SUPERUSER PASSWORD %L', :'super', :'super_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'super')
\gexec
SQL
fi

OWNER_PW_FILE="$POSTGRES_MIGRATOR_PASSWORD_FILE" psql -v ON_ERROR_STOP=1 \
     --username "$super" \
     --dbname "$POSTGRES_DB" \
     -v owner="$owner" \
     -v legacy="$legacy" \
     -v app_user="${POSTGRES_APP_USER:-}" \
     -v db_name="$POSTGRES_DB" <<'SQL'
\set owner_password `cat "$OWNER_PW_FILE"`
SELECT format(
    'CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD %L',
    :'owner', :'owner_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'owner')
\gexec
SELECT format(
    'ALTER ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD %L',
    :'owner', :'owner_password')
\gexec

ALTER DATABASE :"db_name" OWNER TO :"owner";

SELECT set_config('owner.role', :'owner', false);
SELECT set_config('owner.legacy', :'legacy', false);
DO $reown$
DECLARE
    new_owner text := current_setting('owner.role');
    old_owner text := current_setting('owner.legacy');
    item record;
BEGIN
    IF new_owner = old_owner OR old_owner = current_user
       OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = old_owner) THEN
        RETURN;
    END IF;
    FOR item IN
        SELECT n.nspname AS schema_name FROM pg_namespace n
        WHERE n.nspowner = old_owner::regrole
          AND n.nspname NOT IN ('pg_catalog', 'information_schema')
          AND n.nspname NOT LIKE 'pg_toast%' AND n.nspname NOT LIKE 'pg_temp%'
    LOOP
        EXECUTE 'ALTER SCHEMA ' || quote_ident(item.schema_name) || ' OWNER TO ' || quote_ident(new_owner);
    END LOOP;
    FOR item IN
        SELECT c.oid::regclass::text AS name,
               CASE c.relkind WHEN 'S' THEN 'SEQUENCE' WHEN 'v' THEN 'VIEW'
                              WHEN 'm' THEN 'MATERIALIZED VIEW' ELSE 'TABLE' END AS kind
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE c.relowner = old_owner::regrole
          AND c.relkind IN ('r', 'p', 'v', 'm', 'f', 'S')
          AND n.nspname NOT IN ('pg_catalog', 'information_schema')
          AND n.nspname NOT LIKE 'pg_toast%'
          AND NOT EXISTS (SELECT 1 FROM pg_depend d
                          WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid
                            AND d.deptype IN ('a', 'i') AND c.relkind = 'S')
        ORDER BY (c.relkind = 'S')
    LOOP
        EXECUTE 'ALTER ' || item.kind || ' ' || item.name || ' OWNER TO ' || quote_ident(new_owner);
    END LOOP;
    FOR item IN
        SELECT p.oid::regprocedure::text AS name FROM pg_proc p
        JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE p.proowner = old_owner::regrole
          AND n.nspname NOT IN ('pg_catalog', 'information_schema')
    LOOP
        EXECUTE 'ALTER ROUTINE ' || item.name || ' OWNER TO ' || quote_ident(new_owner);
    END LOOP;
    FOR item IN
        SELECT t.oid::regtype::text AS name, t.typtype AS kind FROM pg_type t
        JOIN pg_namespace n ON n.oid = t.typnamespace
        WHERE t.typowner = old_owner::regrole AND t.typtype IN ('e', 'd', 'r')
          AND n.nspname NOT IN ('pg_catalog', 'information_schema')
    LOOP
        EXECUTE 'ALTER ' || CASE item.kind WHEN 'd' THEN 'DOMAIN' ELSE 'TYPE' END
            || ' ' || item.name || ' OWNER TO ' || quote_ident(new_owner);
    END LOOP;
    EXECUTE 'ALTER ROLE ' || quote_ident(old_owner) || ' NOLOGIN';
END
$reown$;

SELECT format(
    'ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO %I',
    :'owner', :'app_user')
WHERE :'app_user' <> '' AND EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'app_user')
\gexec
SELECT format(
    'ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO %I',
    :'owner', :'app_user')
WHERE :'app_user' <> '' AND EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'app_user')
\gexec
SQL
