-- An owner may explicitly connect an observed failure to a reviewed note revision.
CREATE TABLE experience_pitfall_bindings (
    owner_id text NOT NULL,
    project text NOT NULL CHECK (btrim(project) <> ''),
    signature text NOT NULL,
    note_id text,
    note_revision integer CHECK (note_revision > 0),
    session_id text NOT NULL,
    event_key text NOT NULL,
    revision integer NOT NULL CHECK (revision > 0),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (owner_id, project, signature),
    FOREIGN KEY (owner_id, session_id, event_key)
        REFERENCES experience_pitfall_events (owner_id, session_id, event_key),
    CHECK ((note_id IS NULL) = (note_revision IS NULL))
);
DO $$ BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='evolvmem_experience_coordinator') THEN
        GRANT SELECT,INSERT,UPDATE ON experience_pitfall_bindings TO evolvmem_experience_coordinator;
    END IF;
END $$;
