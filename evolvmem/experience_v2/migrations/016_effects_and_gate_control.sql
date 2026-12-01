-- Earlier calls without an owner are left unattributed. A session ID is not an owner.
ALTER TABLE llm_calls ADD COLUMN owner_id text;
ALTER TABLE llm_calls ADD COLUMN usage_reported boolean;
CREATE INDEX llm_calls_owner_effect_window ON llm_calls(owner_id, track, created_at)
    WHERE NOT is_shadow;
CREATE INDEX habit_observations_owner_track_rule
    ON habit_observations(owner_id, source_track, project, group_uid, recorded_at);
CREATE INDEX retrieval_impressions_owner_hook_window
    ON retrieval_impressions(owner_id, recipient_id, delivered_at) WHERE delivery_state='delivered';

CREATE TABLE experience_pitfall_backfill_scans (
    owner_id text NOT NULL,
    source_ref text NOT NULL,
    status text NOT NULL CHECK(status IN ('checked','partial','unavailable')),
    missing_time integer NOT NULL CHECK(missing_time >= 0),
    checked_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (owner_id,source_ref)
);

CREATE TABLE experience_owner_gate_control (
    owner_id text PRIMARY KEY,
    force_review boolean NOT NULL,
    revision bigint NOT NULL CHECK (revision > 0),
    changed_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE experience_owner_gate_changes (
    owner_id text NOT NULL REFERENCES experience_owner_gate_control(owner_id),
    revision bigint NOT NULL,
    force_review boolean NOT NULL,
    changed_at timestamptz NOT NULL,
    PRIMARY KEY (owner_id, revision)
);
DO $$ BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='evolvmem_experience_coordinator') THEN
        GRANT SELECT, INSERT, UPDATE ON experience_owner_gate_control TO evolvmem_experience_coordinator;
        GRANT SELECT, INSERT ON experience_owner_gate_changes TO evolvmem_experience_coordinator;
        GRANT SELECT(version, applied_at) ON experience_schema_migrations TO evolvmem_experience_coordinator;
        GRANT SELECT,INSERT,UPDATE ON experience_pitfall_backfill_scans TO evolvmem_experience_coordinator;
        GRANT UPDATE(input_tokens,output_tokens,cost_estimate,outcome,usage_reported) ON llm_calls TO evolvmem_experience_coordinator;
    END IF;
END $$;
