-- Append-only control migration v9: Agent heartbeats, unified policies/exclusions,
-- and per-device release channel/pin overrides.
-- Trusted psql variables: database_name, owner_role, coordinator_role.
\set ON_ERROR_STOP on
SELECT current_database() = :'database_name' AND current_user = :'owner_role'
  AND EXISTS (SELECT 1 FROM pg_catalog.pg_roles r JOIN pg_catalog.pg_database d ON d.datdba = r.oid
    WHERE r.rolname = current_user AND d.datname = current_database()
      AND NOT (r.rolcanlogin OR r.rolsuper OR r.rolbypassrls OR r.rolcreaterole OR r.rolcreatedb))
  AND EXISTS (SELECT 1 FROM em_control.service_roles s
    WHERE s.login_role = :'coordinator_role' AND s.enabled AND s.can_coordinate)
  AS preflight_ok \gset
\if :preflight_ok
\else
  \quit 3
\endif

BEGIN;
SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('evolvmem.control.schema', 0));
DO $guard$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM em_control.schema_migrations WHERE version = 8)
     OR EXISTS (SELECT 1 FROM em_control.schema_migrations WHERE version >= 9) THEN
    RAISE EXCEPTION 'invalid_client_fleet_schema_version';
  END IF;
END $guard$;

CREATE TABLE em_control.agent_heartbeats (
    device_id text PRIMARY KEY CHECK (length(device_id) BETWEEN 1 AND 128 AND device_id !~ '[[:space:][:cntrl:]]'),
    user_id text NOT NULL CHECK (length(user_id) BETWEEN 1 AND 64),
    principal_id text NOT NULL DEFAULT '',
    client_kind text NOT NULL DEFAULT 'ps1',
    version text NOT NULL DEFAULT '',
    channel text NOT NULL DEFAULT 'stable',
    last_heartbeat_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    last_sync_ok_at timestamptz,
    pending_versions integer NOT NULL DEFAULT 0 CHECK (pending_versions >= 0),
    pending_failed_versions integer NOT NULL DEFAULT 0 CHECK (pending_failed_versions >= 0),
    error_codes jsonb NOT NULL DEFAULT '[]'::jsonb,
    hooks_status text NOT NULL DEFAULT 'unknown',
    disk_free_bytes bigint,
    source_ip text NOT NULL DEFAULT '',
    raw_status jsonb NOT NULL DEFAULT '{}'::jsonb,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX agent_heartbeats_user_idx ON em_control.agent_heartbeats(user_id, last_heartbeat_at DESC);

CREATE TABLE em_control.agent_policies (
    scope_type text NOT NULL CHECK (scope_type IN ('global', 'user', 'device')),
    scope_id text NOT NULL CHECK (length(scope_id) BETWEEN 1 AND 128),
    excluded_session_ids jsonb NOT NULL DEFAULT '[]'::jsonb,
    excluded_workspaces jsonb NOT NULL DEFAULT '[]'::jsonb,
    excluded_projects jsonb NOT NULL DEFAULT '[]'::jsonb,
    collectors jsonb NOT NULL DEFAULT '["codex"]'::jsonb,
    features jsonb NOT NULL DEFAULT '{}'::jsonb,
    policy_version integer NOT NULL DEFAULT 1 CHECK (policy_version >= 1),
    updated_by text NOT NULL DEFAULT '',
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (scope_type, scope_id)
);

CREATE TABLE em_control.agent_release_overrides (
    device_id text PRIMARY KEY CHECK (length(device_id) BETWEEN 1 AND 128 AND device_id !~ '[[:space:][:cntrl:]]'),
    channel text NOT NULL DEFAULT 'stable' CHECK (channel IN ('canary', 'early', 'stable')),
    pinned_version text NOT NULL DEFAULT '',
    updated_by text NOT NULL DEFAULT '',
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

ALTER TABLE em_control.agent_heartbeats ENABLE ROW LEVEL SECURITY;
ALTER TABLE em_control.agent_heartbeats FORCE ROW LEVEL SECURITY;
CREATE POLICY owner_only ON em_control.agent_heartbeats TO :"owner_role" USING (true) WITH CHECK (true);

ALTER TABLE em_control.agent_policies ENABLE ROW LEVEL SECURITY;
ALTER TABLE em_control.agent_policies FORCE ROW LEVEL SECURITY;
CREATE POLICY owner_only ON em_control.agent_policies TO :"owner_role" USING (true) WITH CHECK (true);

ALTER TABLE em_control.agent_release_overrides ENABLE ROW LEVEL SECURITY;
ALTER TABLE em_control.agent_release_overrides FORCE ROW LEVEL SECURITY;
CREATE POLICY owner_only ON em_control.agent_release_overrides TO :"owner_role" USING (true) WITH CHECK (true);

REVOKE ALL ON ALL TABLES IN SCHEMA em_control FROM PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA em_control FROM PUBLIC;

CREATE FUNCTION em_control.upsert_agent_heartbeat(
    p_device_id text, p_user_id text, p_principal_id text, p_client_kind text,
    p_version text, p_channel text, p_last_sync_ok_at timestamptz,
    p_pending_versions integer, p_pending_failed_versions integer,
    p_error_codes jsonb, p_hooks_status text, p_disk_free_bytes bigint,
    p_source_ip text, p_raw_status jsonb
) RETURNS void
LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, em_control AS $fn$
BEGIN
  PERFORM em_control._require_service('coordinate');
  INSERT INTO em_control.agent_heartbeats(
      device_id, user_id, principal_id, client_kind, version, channel,
      last_heartbeat_at, last_sync_ok_at, pending_versions, pending_failed_versions,
      error_codes, hooks_status, disk_free_bytes, source_ip, raw_status, updated_at
  ) VALUES (
      p_device_id, p_user_id, coalesce(p_principal_id, ''), coalesce(NULLIF(p_client_kind, ''), 'ps1'),
      coalesce(p_version, ''), coalesce(NULLIF(p_channel, ''), 'stable'),
      clock_timestamp(), p_last_sync_ok_at, greatest(0, coalesce(p_pending_versions, 0)),
      greatest(0, coalesce(p_pending_failed_versions, 0)),
      coalesce(p_error_codes, '[]'::jsonb), coalesce(NULLIF(p_hooks_status, ''), 'unknown'),
      p_disk_free_bytes, coalesce(p_source_ip, ''), coalesce(p_raw_status, '{}'::jsonb), clock_timestamp()
  )
  ON CONFLICT ON CONSTRAINT agent_heartbeats_pkey DO UPDATE
  SET user_id = EXCLUDED.user_id,
      principal_id = EXCLUDED.principal_id,
      client_kind = EXCLUDED.client_kind,
      version = CASE WHEN EXCLUDED.version <> '' THEN EXCLUDED.version ELSE em_control.agent_heartbeats.version END,
      channel = CASE WHEN EXCLUDED.channel <> '' THEN EXCLUDED.channel ELSE em_control.agent_heartbeats.channel END,
      last_heartbeat_at = EXCLUDED.last_heartbeat_at,
      last_sync_ok_at = coalesce(EXCLUDED.last_sync_ok_at, em_control.agent_heartbeats.last_sync_ok_at),
      pending_versions = EXCLUDED.pending_versions,
      pending_failed_versions = EXCLUDED.pending_failed_versions,
      error_codes = EXCLUDED.error_codes,
      hooks_status = EXCLUDED.hooks_status,
      disk_free_bytes = coalesce(EXCLUDED.disk_free_bytes, em_control.agent_heartbeats.disk_free_bytes),
      source_ip = EXCLUDED.source_ip,
      raw_status = EXCLUDED.raw_status,
      updated_at = EXCLUDED.updated_at;
END $fn$;

CREATE FUNCTION em_control.list_agent_heartbeats()
RETURNS TABLE(
    device_id text, user_id text, principal_id text, client_kind text, version text, channel text,
    last_heartbeat_at timestamptz, last_sync_ok_at timestamptz,
    pending_versions integer, pending_failed_versions integer,
    error_codes jsonb, hooks_status text, disk_free_bytes bigint,
    source_ip text, raw_status jsonb, updated_at timestamptz
)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, em_control AS $fn$
BEGIN
  PERFORM em_control._require_service('read');
  RETURN QUERY
  SELECT h.device_id, h.user_id, h.principal_id, h.client_kind, h.version, h.channel,
         h.last_heartbeat_at, h.last_sync_ok_at, h.pending_versions, h.pending_failed_versions,
         h.error_codes, h.hooks_status, h.disk_free_bytes, h.source_ip, h.raw_status, h.updated_at
  FROM em_control.agent_heartbeats h
  ORDER BY h.last_heartbeat_at DESC, h.device_id ASC;
END $fn$;

CREATE FUNCTION em_control.upsert_agent_policy(
    p_scope_type text, p_scope_id text,
    p_excluded_session_ids jsonb, p_excluded_workspaces jsonb, p_excluded_projects jsonb,
    p_collectors jsonb, p_features jsonb, p_updated_by text
) RETURNS integer
LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, em_control AS $fn$
DECLARE v_ver integer;
BEGIN
  PERFORM em_control._require_service('coordinate');
  INSERT INTO em_control.agent_policies(
      scope_type, scope_id, excluded_session_ids, excluded_workspaces, excluded_projects,
      collectors, features, policy_version, updated_by, updated_at
  ) VALUES (
      p_scope_type, p_scope_id,
      coalesce(p_excluded_session_ids, '[]'::jsonb),
      coalesce(p_excluded_workspaces, '[]'::jsonb),
      coalesce(p_excluded_projects, '[]'::jsonb),
      coalesce(p_collectors, '["codex"]'::jsonb),
      coalesce(p_features, '{}'::jsonb),
      1, coalesce(p_updated_by, ''), clock_timestamp()
  )
  ON CONFLICT ON CONSTRAINT agent_policies_pkey DO UPDATE
  SET excluded_session_ids = EXCLUDED.excluded_session_ids,
      excluded_workspaces = EXCLUDED.excluded_workspaces,
      excluded_projects = EXCLUDED.excluded_projects,
      collectors = EXCLUDED.collectors,
      features = EXCLUDED.features,
      policy_version = em_control.agent_policies.policy_version + 1,
      updated_by = EXCLUDED.updated_by,
      updated_at = EXCLUDED.updated_at
  RETURNING policy_version INTO v_ver;
  RETURN v_ver;
END $fn$;

CREATE FUNCTION em_control.list_agent_policies()
RETURNS TABLE(
    scope_type text, scope_id text,
    excluded_session_ids jsonb, excluded_workspaces jsonb, excluded_projects jsonb,
    collectors jsonb, features jsonb, policy_version integer,
    updated_by text, updated_at timestamptz
)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, em_control AS $fn$
BEGIN
  PERFORM em_control._require_service('read');
  RETURN QUERY
  SELECT p.scope_type, p.scope_id, p.excluded_session_ids, p.excluded_workspaces,
         p.excluded_projects, p.collectors, p.features, p.policy_version, p.updated_by, p.updated_at
  FROM em_control.agent_policies p
  ORDER BY CASE p.scope_type WHEN 'global' THEN 0 WHEN 'user' THEN 1 ELSE 2 END, p.scope_id ASC;
END $fn$;

CREATE FUNCTION em_control.upsert_agent_release_override(
    p_device_id text, p_channel text, p_pinned_version text, p_updated_by text
) RETURNS void
LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, em_control AS $fn$
BEGIN
  PERFORM em_control._require_service('coordinate');
  INSERT INTO em_control.agent_release_overrides(
      device_id, channel, pinned_version, updated_by, updated_at
  ) VALUES (
      p_device_id, coalesce(NULLIF(p_channel, ''), 'stable'),
      coalesce(p_pinned_version, ''), coalesce(p_updated_by, ''), clock_timestamp()
  )
  ON CONFLICT ON CONSTRAINT agent_release_overrides_pkey DO UPDATE
  SET channel = EXCLUDED.channel,
      pinned_version = EXCLUDED.pinned_version,
      updated_by = EXCLUDED.updated_by,
      updated_at = EXCLUDED.updated_at;
END $fn$;

CREATE FUNCTION em_control.list_agent_release_overrides()
RETURNS TABLE(
    device_id text, channel text, pinned_version text, updated_by text, updated_at timestamptz
)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, em_control AS $fn$
BEGIN
  PERFORM em_control._require_service('read');
  RETURN QUERY
  SELECT o.device_id, o.channel, o.pinned_version, o.updated_by, o.updated_at
  FROM em_control.agent_release_overrides o
  ORDER BY o.device_id ASC;
END $fn$;

REVOKE ALL ON ALL FUNCTIONS IN SCHEMA em_control FROM PUBLIC;
INSERT INTO em_control.schema_migrations(version, migration_name) VALUES (9, '009_client_fleet_state');
COMMIT;
