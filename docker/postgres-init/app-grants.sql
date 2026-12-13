DO $grants$
DECLARE
    app_role text := nullif(current_setting('app.role', true), '');
    guarded text;
    signature text;
    child record;
BEGIN
    IF app_role IS NULL OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = app_role) THEN
        RETURN;
    END IF;

    FOREACH guarded IN ARRAY ARRAY[
        'compiled_scripts', 'steps', 'playbook_version_steps',
        'workspace_events', 'organization_events', 'pull_events', 'version_runs', 'operator_events',
        'version_signatures'
    ] LOOP
        IF to_regclass('public.' || quote_ident(guarded)) IS NOT NULL THEN
            EXECUTE 'REVOKE UPDATE, DELETE, TRUNCATE ON public.' || quote_ident(guarded)
                || ' FROM ' || quote_ident(app_role);
        END IF;
    END LOOP;

    IF to_regclass('public.operator_events') IS NOT NULL THEN
        FOR child IN
            SELECT c.relname AS name FROM pg_inherits i
            JOIN pg_class c ON c.oid = i.inhrelid
            WHERE i.inhparent = 'public.operator_events'::regclass
        LOOP
            EXECUTE 'REVOKE UPDATE, DELETE, TRUNCATE ON public.' || quote_ident(child.name)
                || ' FROM ' || quote_ident(app_role);
        END LOOP;
    END IF;

    IF to_regclass('public.blobs') IS NOT NULL THEN
        EXECUTE 'REVOKE UPDATE, DELETE, TRUNCATE ON public.blobs FROM ' || quote_ident(app_role);
        EXECUTE 'GRANT UPDATE (touched_at) ON public.blobs TO ' || quote_ident(app_role);
    END IF;

    IF to_regclass('public.alembic_version') IS NOT NULL THEN
        EXECUTE 'REVOKE ALL ON public.alembic_version FROM ' || quote_ident(app_role);
    END IF;

    FOREACH signature IN ARRAY ARRAY[
        'public.prune_blobs(integer, integer)',
        'public.prune_workspace_events(timestamptz, integer)',
        'public.prune_organization_events(timestamptz, integer)',
        'public.prune_pull_events(timestamptz, integer)',
        'public.trim_version_runs(uuid, integer)'
    ] LOOP
        IF to_regprocedure(signature) IS NOT NULL THEN
            EXECUTE 'REVOKE ALL ON FUNCTION ' || signature || ' FROM PUBLIC';
            EXECUTE 'GRANT EXECUTE ON FUNCTION ' || signature || ' TO ' || quote_ident(app_role);
        END IF;
    END LOOP;
END
$grants$;
