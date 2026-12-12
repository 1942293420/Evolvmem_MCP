-- Adjacent events in the SAME private archive. Never duplicate assistant text
-- or claim that a follow-up is permission to make a habit effective.
CREATE TABLE habit_observation_links (
    owner_id text NOT NULL,
    project text NOT NULL,
    group_uid text NOT NULL,
    session_id text NOT NULL,
    source_ref text NOT NULL,
    event_index integer NOT NULL CHECK (event_index > 0),
    before_event integer CHECK (before_event > 0 AND before_event < event_index),
    after_event integer CHECK (after_event > event_index),
    confirmation_event integer CHECK (confirmation_event IS NULL OR (after_event IS NOT NULL AND confirmation_event > after_event)),
    PRIMARY KEY (owner_id, project, group_uid, session_id),
    FOREIGN KEY (owner_id, project, group_uid, session_id)
        REFERENCES habit_observations(owner_id, project, group_uid, session_id) ON DELETE CASCADE
);
DO $$ BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='evolvmem_experience_coordinator') THEN
        GRANT SELECT,INSERT,UPDATE ON habit_observation_links TO evolvmem_experience_coordinator;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='evolvmem_experience_reader') THEN
        REVOKE ALL ON habit_observation_links FROM evolvmem_experience_reader;
    END IF;
END $$;
