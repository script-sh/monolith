DO $grants$
DECLARE
    app_role text := nullif(current_setting('assistant.app_role', true), '');
    process_role text := coalesce(
        nullif(current_setting('assistant.role', true), ''), 'monolith_assistant'
    );
BEGIN
    IF to_regnamespace('assistant') IS NULL THEN
        RETURN;
    END IF;
    REVOKE ALL ON SCHEMA assistant FROM PUBLIC;
    REVOKE ALL ON ALL TABLES IN SCHEMA assistant FROM PUBLIC;
    REVOKE ALL ON ALL FUNCTIONS IN SCHEMA assistant FROM PUBLIC;

    IF app_role IS NOT NULL AND EXISTS (SELECT 1 FROM pg_roles WHERE rolname = app_role) THEN
        EXECUTE 'GRANT USAGE ON SCHEMA assistant TO ' || quote_ident(app_role);
        EXECUTE 'GRANT SELECT, INSERT, UPDATE, DELETE ON assistant.sessions, '
            || 'assistant.operator_keys TO ' || quote_ident(app_role);
        EXECUTE 'GRANT EXECUTE ON FUNCTION assistant.continue_paused(uuid) TO '
            || quote_ident(app_role);
        IF to_regclass('assistant.messages') IS NOT NULL THEN
            EXECUTE 'GRANT SELECT, INSERT, DELETE ON assistant.messages TO '
                || quote_ident(app_role);
            EXECUTE 'DROP POLICY IF EXISTS messages_app ON assistant.messages';
            EXECUTE 'CREATE POLICY messages_app ON assistant.messages FOR ALL TO '
                || quote_ident(app_role) || ' USING (true) WITH CHECK (true)';
        END IF;
        IF to_regclass('assistant.wakeups') IS NOT NULL THEN
            EXECUTE 'GRANT SELECT, INSERT, UPDATE, DELETE ON assistant.wakeups TO '
                || quote_ident(app_role);
        END IF;
        IF to_regprocedure('assistant.messages_maintain()') IS NOT NULL THEN
            EXECUTE 'GRANT EXECUTE ON FUNCTION assistant.messages_maintain() TO '
                || quote_ident(app_role);
        END IF;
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
        IF to_regclass('assistant.messages') IS NOT NULL THEN
            EXECUTE 'REVOKE ALL ON assistant.messages FROM ' || quote_ident(process_role);
            EXECUTE 'GRANT SELECT, INSERT, DELETE ON assistant.messages TO '
                || quote_ident(process_role);
            EXECUTE 'DROP POLICY IF EXISTS messages_process_read ON assistant.messages';
            EXECUTE 'DROP POLICY IF EXISTS messages_process_delete ON assistant.messages';
            EXECUTE 'DROP POLICY IF EXISTS messages_process_write ON assistant.messages';
            EXECUTE 'CREATE POLICY messages_process_read ON assistant.messages FOR SELECT TO '
                || quote_ident(process_role) || ' USING (true)';
            EXECUTE 'CREATE POLICY messages_process_delete ON assistant.messages FOR DELETE TO '
                || quote_ident(process_role) || ' USING (true)';
            EXECUTE 'CREATE POLICY messages_process_write ON assistant.messages FOR INSERT TO '
                || quote_ident(process_role) || ' WITH CHECK (role = ''assistant'')';
        END IF;
        IF to_regclass('assistant.wakeups') IS NOT NULL THEN
            EXECUTE 'REVOKE ALL ON assistant.wakeups FROM ' || quote_ident(process_role);
            EXECUTE 'GRANT SELECT ON assistant.wakeups TO ' || quote_ident(process_role);
            EXECUTE 'GRANT UPDATE (state, attempts, lease_token, lease_until, run_at) '
                || 'ON assistant.wakeups TO ' || quote_ident(process_role);
        END IF;
        IF to_regprocedure('assistant.messages_maintain()') IS NOT NULL THEN
            EXECUTE 'GRANT EXECUTE ON FUNCTION assistant.messages_maintain() TO '
                || quote_ident(process_role);
        END IF;
    END IF;
END
$grants$;
