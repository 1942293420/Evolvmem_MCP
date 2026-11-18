-- Native execution observations and actual note deliveries have distinct lifetimes.
CREATE TABLE experience_pitfall_events (
    owner_id text NOT NULL,
    project text NOT NULL,
    session_id text NOT NULL CHECK (length(session_id) BETWEEN 1 AND 128),
    event_key text NOT NULL CHECK (event_key ~ '^[0-9a-f]{64}$'),
    signature text NOT NULL CHECK (signature ~ '^p1-(module|code|mechanism|diagnostic)-[0-9a-f]{64}$'),
    source_track text NOT NULL DEFAULT 'live' CHECK (source_track IN ('live','backfill')),
    delivery_id uuid UNIQUE,
    observed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (owner_id,session_id,event_key)
);
CREATE INDEX pitfall_events_by_scope ON experience_pitfall_events(owner_id,source_track,observed_at,project,signature);
CREATE INDEX active_pitfall_by_owner ON experience_notes(owner_id,id)
    WHERE kind='pitfall' AND status='active' AND deleted_at IS NULL;

DO $$ BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='evolvmem_experience_coordinator') THEN
        GRANT SELECT,INSERT,UPDATE(delivery_id,source_track,project) ON experience_pitfall_events TO evolvmem_experience_coordinator;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='evolvmem_experience_reader') THEN
        REVOKE ALL ON experience_pitfall_events FROM evolvmem_experience_reader;
    END IF;
END $$;
