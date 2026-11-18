CREATE TABLE habit_observations (
    owner_id text NOT NULL,
    project text NOT NULL,
    group_uid text NOT NULL,
    session_id text NOT NULL,
    source_ref text NOT NULL,
    source_track text NOT NULL CHECK (source_track IN ('live','backfill')),
    event_index integer NOT NULL CHECK (event_index > 0),
    rule_text text NOT NULL,
    user_quote text NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (owner_id,project,group_uid,session_id)
);
CREATE INDEX habit_observations_group ON habit_observations(owner_id,group_uid,recorded_at);
CREATE TABLE habit_scanned_archives (
    owner_id text NOT NULL,
    source_ref text NOT NULL,
    source_version text NOT NULL,
    PRIMARY KEY (owner_id,source_ref)
);

DO $$ BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='evolvmem_experience_coordinator') THEN
        GRANT SELECT,INSERT ON habit_observations TO evolvmem_experience_coordinator;
        GRANT SELECT,INSERT,UPDATE ON habit_scanned_archives TO evolvmem_experience_coordinator;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='evolvmem_experience_reader') THEN
        REVOKE ALL ON habit_observations,habit_scanned_archives FROM evolvmem_experience_reader;
    END IF;
END $$;
