"""The runtime role cannot rewrite the content store or the audit trail.

Revision ID: e1a5c9d3f7b2
Revises: c4e8a2d6b9f3

`compiled_scripts`, `steps`, `playbook_version_steps` and `blobs` are written once; the audit
tables are append-only. What legitimately removes rows from them (the blob sweep, the retention
prunes, the per-version run cap) goes through SECURITY DEFINER functions with a floor the caller
cannot lower, as `operator_events_maintain` does. The grants themselves live in
docker/postgres-init/app-grants.sql, which `10-app-role.sh` also applies, so the order of role
creation and migration does not matter.
"""

import os
from collections.abc import Sequence
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision: str = "e1a5c9d3f7b2"
down_revision: str | None = "c4e8a2d6b9f3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

GRANTS = Path(__file__).resolve().parents[6] / "docker" / "postgres-init" / "app-grants.sql"

FUNCTIONS = (
    "prune_blobs(integer, integer)",
    "prune_workspace_events(timestamptz, integer)",
    "prune_pull_events(timestamptz, integer)",
    "trim_version_runs(uuid, integer)",
)

PRUNE_BLOBS = r"""
CREATE FUNCTION prune_blobs(p_grace_seconds integer, p_batch integer) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
  grace interval := make_interval(secs => greatest(p_grace_seconds, 3600));
  removed integer;
BEGIN
  DELETE FROM blobs WHERE hash IN (
    SELECT b.hash FROM blobs b
    WHERE b.touched_at < now() - grace
      AND NOT EXISTS (SELECT 1 FROM machines r WHERE r.facts_hash = b.hash)
      AND NOT EXISTS (SELECT 1 FROM compiled_scripts r WHERE r.content_hash = b.hash)
      AND NOT EXISTS (SELECT 1 FROM jobs r WHERE r.log_hash = b.hash)
    LIMIT least(greatest(p_batch, 1), 5000) FOR UPDATE SKIP LOCKED
  ) AND touched_at < now() - grace;
  GET DIAGNOSTICS removed = ROW_COUNT;
  RETURN removed;
END
$$;
"""

PRUNE_WORKSPACE_EVENTS = r"""
CREATE FUNCTION prune_workspace_events(p_cutoff timestamptz, p_limit integer) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
  removed integer;
BEGIN
  DELETE FROM workspace_events WHERE id IN (
    SELECT id FROM workspace_events
    WHERE created_at < least(p_cutoff, now() - interval '365 days')
    ORDER BY created_at LIMIT greatest(p_limit, 1)
  );
  GET DIAGNOSTICS removed = ROW_COUNT;
  RETURN removed;
END
$$;
"""

PRUNE_PULL_EVENTS = r"""
CREATE FUNCTION prune_pull_events(p_cutoff timestamptz, p_limit integer) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
  removed integer;
BEGIN
  DELETE FROM pull_events WHERE id IN (
    SELECT id FROM pull_events
    WHERE pulled_at < least(p_cutoff, now() - interval '90 days')
    ORDER BY pulled_at LIMIT greatest(p_limit, 1)
  );
  GET DIAGNOSTICS removed = ROW_COUNT;
  RETURN removed;
END
$$;
"""

TRIM_VERSION_RUNS = r"""
CREATE FUNCTION trim_version_runs(p_version uuid, p_keep integer) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
  DELETE FROM version_runs WHERE version_id = p_version AND id NOT IN (
    SELECT id FROM version_runs WHERE version_id = p_version
    ORDER BY reported_at DESC, id DESC LIMIT greatest(p_keep, 100)
  );
END
$$;
"""

MAINTAIN_BODY = r"""
DECLARE
  month date;
  child text;
  kept_from timestamptz := (now() AT TIME ZONE 'UTC' - interval '365 days') AT TIME ZONE 'UTC';
  existing record;
  acl record;
BEGIN
  FOR step IN 0..2 LOOP
    month := (date_trunc('month', now() AT TIME ZONE 'UTC') + make_interval(months => step))::date;
    child := 'operator_events_' || to_char(month, 'YYYY_MM');
    IF to_regclass(child) IS NULL THEN
      EXECUTE format(
        'CREATE TABLE %I PARTITION OF operator_events FOR VALUES FROM (%L) TO (%L)',
        child,
        month::text || ' 00:00+00',
        (month + interval '1 month')::date::text || ' 00:00+00'
      );
      __SYNC__
    END IF;
  END LOOP;
  FOR existing IN
    SELECT c.relname AS name FROM pg_inherits i
    JOIN pg_class c ON c.oid = i.inhrelid
    JOIN pg_class p ON p.oid = i.inhparent
    WHERE p.relname = 'operator_events'
  LOOP
    IF existing.name ~ '^operator_events_[0-9]{4}_[0-9]{2}$'
       AND ((to_date(right(existing.name, 7), 'YYYY_MM') + interval '1 month')::date::text || ' 00:00+00')::timestamptz < kept_from
    THEN
      EXECUTE format('DROP TABLE %I', existing.name);
    END IF;
  END LOOP;
END
"""

SYNC_CHILD_ACL = r"""FOR acl IN
        SELECT a.grantee::regrole::text AS role_name, string_agg(a.privilege_type, ', ') AS privileges
        FROM pg_class c CROSS JOIN LATERAL aclexplode(c.relacl) a
        WHERE c.oid = 'public.operator_events'::regclass AND a.grantee <> c.relowner AND a.grantee <> 0
        GROUP BY a.grantee
      LOOP
        EXECUTE format('REVOKE ALL ON %I FROM %s', child, acl.role_name);
        EXECUTE format('GRANT %s ON %I TO %s', acl.privileges, child, acl.role_name);
      END LOOP;"""


def _maintain(*, sync: bool, search_path: str) -> str:
    body = MAINTAIN_BODY.replace("__SYNC__", SYNC_CHILD_ACL if sync else "")
    return (
        "CREATE OR REPLACE FUNCTION operator_events_maintain() RETURNS void\n"
        f"LANGUAGE plpgsql SECURITY DEFINER SET search_path = {search_path} AS $$"
        f"{body}$$;"
    )


def _apply_grants() -> None:
    bind = op.get_bind()
    runtime = os.environ.get("POSTGRES_USER")
    if runtime:
        bind.execute(sa.text("SELECT set_config('app.role', :role, false)"), {"role": runtime})
        bind.exec_driver_sql(GRANTS.read_text())


def upgrade() -> None:
    for statement in (
        PRUNE_BLOBS,
        PRUNE_WORKSPACE_EVENTS,
        PRUNE_PULL_EVENTS,
        TRIM_VERSION_RUNS,
        _maintain(sync=True, search_path="public, pg_temp"),
    ):
        op.execute(statement)
    for signature in FUNCTIONS:
        op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")
    op.execute("ALTER FUNCTION ai_usage_maintain() SET search_path = public, pg_temp")
    _apply_grants()


def downgrade() -> None:
    runtime = os.environ.get("POSTGRES_USER")
    bind = op.get_bind()
    if runtime and bind.execute(
        sa.text("SELECT 1 FROM pg_roles WHERE rolname = :role AND rolname <> current_user"),
        {"role": runtime},
    ).first():
        role = bind.dialect.identifier_preparer.quote(runtime)
        for table in (
            "compiled_scripts",
            "steps",
            "playbook_version_steps",
            "blobs",
            "workspace_events",
            "pull_events",
            "version_runs",
            "operator_events",
        ):
            op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {role}")
        op.execute(
            "DO $restore$ DECLARE child record; BEGIN "
            "FOR child IN SELECT c.relname AS name FROM pg_inherits i "
            "JOIN pg_class c ON c.oid = i.inhrelid "
            "WHERE i.inhparent = 'public.operator_events'::regclass LOOP "
            f"EXECUTE 'GRANT SELECT, INSERT, UPDATE, DELETE ON public.' || quote_ident(child.name) "
            f"|| ' TO {role}'; END LOOP; END $restore$"
        )
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON alembic_version TO {role}")
    op.execute(_maintain(sync=False, search_path="public"))
    op.execute("ALTER FUNCTION ai_usage_maintain() SET search_path = public")
    for signature in FUNCTIONS:
        op.execute(f"DROP FUNCTION {signature}")
