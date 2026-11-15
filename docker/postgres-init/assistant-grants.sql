DO $grants$
DECLARE
    app_role text := nullif(current_setting('assistant.app_role', true), '');
    process_role text := coalesce(
        nullif(current_setting('assistant.role', true), ''), 'monolith_assistant'
    );
BEGIN
    REVOKE ALL ON SCHEMA assistant FROM PUBLIC;
    REVOKE ALL ON ALL TABLES IN SCHEMA assistant FROM PUBLIC;
    REVOKE ALL ON ALL FUNCTIONS IN SCHEMA assistant FROM PUBLIC;

    IF app_role IS NOT NULL AND EXISTS (SELECT 1 FROM pg_roles WHERE rolname = app_role) THEN
        EXECUTE 'GRANT USAGE ON SCHEMA assistant TO ' || quote_ident(app_role);
        EXECUTE 'GRANT SELECT, INSERT, UPDATE, DELETE ON assistant.sessions, '
            || 'assistant.operator_keys TO ' || quote_ident(app_role);
        EXECUTE 'GRANT EXECUTE ON FUNCTION assistant.continue_paused(uuid) TO '
            || quote_ident(app_role);
    END IF;

    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = process_role) THEN
        EXECUTE 'GRANT USAGE ON SCHEMA assistant TO ' || quote_ident(process_role);
        EXECUTE 'REVOKE ALL ON assistant.sessions, assistant.operator_keys FROM '
            || quote_ident(process_role);
        EXECUTE 'GRANT SELECT, DELETE ON assistant.sessions TO ' || quote_ident(process_role);
        EXECUTE 'GRANT UPDATE (last_seq, last_activity_at) ON assistant.sessions TO '
            || quote_ident(process_role);
        EXECUTE 'GRANT SELECT ON assistant.operator_keys TO ' || quote_ident(process_role);
        EXECUTE 'GRANT EXECUTE ON FUNCTION assistant.pause(uuid, text) TO '
            || quote_ident(process_role);
        EXECUTE 'GRANT EXECUTE ON FUNCTION assistant.continue_paused(uuid) TO '
            || quote_ident(process_role);
    END IF;
END
$grants$;
