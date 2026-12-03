-- Append-only control migration v10: Self-service registration requests
-- for central-SSO employees awaiting native EvolvMem onboarding.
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
  IF NOT EXISTS (SELECT 1 FROM em_control.schema_migrations WHERE version = 9)
     OR EXISTS (SELECT 1 FROM em_control.schema_migrations WHERE version >= 10) THEN
    RAISE EXCEPTION 'invalid_registration_requests_schema_version';
  END IF;
END $guard$;

CREATE TABLE em_control.registration_requests (
    open_id text PRIMARY KEY CHECK (length(open_id) BETWEEN 1 AND 200 AND open_id !~ '[[:space:][:cntrl:]]'),
    display_name text NOT NULL CHECK (length(btrim(display_name)) BETWEEN 1 AND 100),
    requested_user_id text NOT NULL DEFAULT '' CHECK (requested_user_id = '' OR requested_user_id ~ '^[a-z][a-z0-9_-]{1,31}$'),
    reason text NOT NULL DEFAULT '' CHECK (length(reason) <= 300),
    department text NOT NULL DEFAULT '' CHECK (length(department) <= 128),
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected')),
    approved_user_id text NOT NULL DEFAULT '',
    reviewed_by text NOT NULL DEFAULT '',
    review_note text NOT NULL DEFAULT '' CHECK (length(review_note) <= 300),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    reviewed_at timestamptz
);
CREATE INDEX registration_requests_status_idx ON em_control.registration_requests(status, updated_at DESC);

ALTER TABLE em_control.registration_requests ENABLE ROW LEVEL SECURITY;
ALTER TABLE em_control.registration_requests FORCE ROW LEVEL SECURITY;
CREATE POLICY owner_only ON em_control.registration_requests TO :"owner_role" USING (true) WITH CHECK (true);

REVOKE ALL ON ALL TABLES IN SCHEMA em_control FROM PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA em_control FROM PUBLIC;

CREATE FUNCTION em_control.submit_registration_request(
    p_expected_owner text, p_open_id text, p_display_name text,
    p_requested_user_id text, p_reason text, p_department text
) RETURNS TABLE(
    open_id text, display_name text, requested_user_id text, reason text, department text,
    status text, approved_user_id text, reviewed_by text, review_note text,
    created_at timestamptz, updated_at timestamptz, reviewed_at timestamptz
)
LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, em_control AS $fn$
DECLARE v_enabled boolean; v_row em_control.registration_requests;
BEGIN
  PERFORM em_control._require_service('coordinate');
  PERFORM em_control._require_console_owner(p_expected_owner);
  SELECT u.enabled INTO v_enabled FROM em_control.console_users u WHERE u.open_id = p_open_id FOR SHARE;
  IF FOUND THEN
    IF v_enabled THEN
      RAISE EXCEPTION USING ERRCODE = '23505', MESSAGE = 'already_registered';
    END IF;
    RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'account_disabled';
  END IF;
  INSERT INTO em_control.registration_requests(
      open_id, display_name, requested_user_id, reason, department,
      status, approved_user_id, reviewed_by, review_note, created_at, updated_at, reviewed_at
  ) VALUES (
      p_open_id, btrim(p_display_name), coalesce(p_requested_user_id, ''),
      coalesce(p_reason, ''), coalesce(p_department, ''),
      'pending', '', '', '', clock_timestamp(), clock_timestamp(), NULL
  )
  ON CONFLICT ON CONSTRAINT registration_requests_pkey DO UPDATE
  SET display_name = EXCLUDED.display_name,
      requested_user_id = EXCLUDED.requested_user_id,
      reason = EXCLUDED.reason,
      department = EXCLUDED.department,
      status = 'pending',
      approved_user_id = '',
      reviewed_by = '',
      review_note = '',
      reviewed_at = NULL,
      created_at = CASE
        WHEN em_control.registration_requests.status = 'pending'
        THEN em_control.registration_requests.created_at
        ELSE clock_timestamp()
      END,
      updated_at = clock_timestamp()
  RETURNING * INTO v_row;
  INSERT INTO em_control.console_audit(actor_id, action, target_id, after_json, outcome)
  VALUES (
      p_open_id, 'registration.submit',
      coalesce(NULLIF(v_row.requested_user_id, ''), p_open_id),
      jsonb_build_object(
          'display_name', v_row.display_name,
          'requested_user_id', v_row.requested_user_id,
          'department', v_row.department
      ),
      'allowed'
  );
  RETURN QUERY SELECT
      v_row.open_id, v_row.display_name, v_row.requested_user_id, v_row.reason, v_row.department,
      v_row.status, v_row.approved_user_id, v_row.reviewed_by, v_row.review_note,
      v_row.created_at, v_row.updated_at, v_row.reviewed_at;
END $fn$;

CREATE FUNCTION em_control.get_registration_request(p_expected_owner text, p_open_id text)
RETURNS TABLE(
    open_id text, display_name text, requested_user_id text, reason text, department text,
    status text, approved_user_id text, reviewed_by text, review_note text,
    created_at timestamptz, updated_at timestamptz, reviewed_at timestamptz
)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, em_control AS $fn$
BEGIN
  PERFORM em_control._require_service('read');
  PERFORM em_control._require_console_owner(p_expected_owner);
  RETURN QUERY
  SELECT r.open_id, r.display_name, r.requested_user_id, r.reason, r.department,
         r.status, r.approved_user_id, r.reviewed_by, r.review_note,
         r.created_at, r.updated_at, r.reviewed_at
  FROM em_control.registration_requests r
  WHERE r.open_id = p_open_id;
END $fn$;

CREATE FUNCTION em_control.list_registration_requests(p_expected_owner text, p_status text DEFAULT NULL)
RETURNS TABLE(
    open_id text, display_name text, requested_user_id text, reason text, department text,
    status text, approved_user_id text, reviewed_by text, review_note text,
    created_at timestamptz, updated_at timestamptz, reviewed_at timestamptz
)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, em_control AS $fn$
BEGIN
  PERFORM em_control._require_service('read');
  PERFORM em_control._require_console_owner(p_expected_owner);
  RETURN QUERY
  SELECT r.open_id, r.display_name, r.requested_user_id, r.reason, r.department,
         r.status, r.approved_user_id, r.reviewed_by, r.review_note,
         r.created_at, r.updated_at, r.reviewed_at
  FROM em_control.registration_requests r
  WHERE p_status IS NULL OR p_status = '' OR r.status = p_status
  ORDER BY CASE r.status WHEN 'pending' THEN 0 WHEN 'rejected' THEN 1 ELSE 2 END, r.updated_at DESC;
END $fn$;

CREATE FUNCTION em_control.resolve_registration_request(
    p_expected_owner text, p_actor_id text, p_open_id text,
    p_decision text, p_approved_user_id text, p_review_note text
) RETURNS TABLE(
    open_id text, display_name text, requested_user_id text, reason text, department text,
    status text, approved_user_id text, reviewed_by text, review_note text,
    created_at timestamptz, updated_at timestamptz, reviewed_at timestamptz
)
LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, em_control AS $fn$
DECLARE v_row em_control.registration_requests;
BEGIN
  PERFORM em_control._require_service('coordinate');
  PERFORM em_control._require_console_owner(p_expected_owner);
  IF p_decision NOT IN ('approved', 'rejected') THEN
    RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'invalid_registration_decision';
  END IF;
  SELECT * INTO v_row FROM em_control.registration_requests r WHERE r.open_id = p_open_id FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION USING ERRCODE = 'P0002', MESSAGE = 'registration_request_not_found';
  END IF;
  IF v_row.status <> 'pending' THEN
    RAISE EXCEPTION USING ERRCODE = '40001', MESSAGE = 'registration_request_already_resolved';
  END IF;
  UPDATE em_control.registration_requests r
  SET status = p_decision,
      approved_user_id = coalesce(p_approved_user_id, ''),
      reviewed_by = coalesce(p_actor_id, ''),
      review_note = coalesce(p_review_note, ''),
      reviewed_at = clock_timestamp(),
      updated_at = clock_timestamp()
  WHERE r.open_id = p_open_id
  RETURNING * INTO v_row;
  INSERT INTO em_control.console_audit(actor_id, action, target_id, before_json, after_json, outcome)
  VALUES (
      coalesce(p_actor_id, ''), 'registration.' || p_decision,
      coalesce(NULLIF(v_row.approved_user_id, ''), p_open_id),
      jsonb_build_object('status', 'pending'),
      jsonb_build_object('status', v_row.status, 'approved_user_id', v_row.approved_user_id, 'review_note', v_row.review_note),
      'allowed'
  );
  RETURN QUERY SELECT
      v_row.open_id, v_row.display_name, v_row.requested_user_id, v_row.reason, v_row.department,
      v_row.status, v_row.approved_user_id, v_row.reviewed_by, v_row.review_note,
      v_row.created_at, v_row.updated_at, v_row.reviewed_at;
END $fn$;

REVOKE ALL ON ALL FUNCTIONS IN SCHEMA em_control FROM PUBLIC;
INSERT INTO em_control.schema_migrations(version, migration_name) VALUES (10, '010_registration_requests');
COMMIT;
