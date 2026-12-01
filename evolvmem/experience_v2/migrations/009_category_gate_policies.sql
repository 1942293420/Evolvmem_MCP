CREATE TABLE category_gate_policy (
    owner_id text NOT NULL,
    source_track text NOT NULL CHECK (source_track IN ('live','backfill')),
    category text NOT NULL CHECK (category IN ('前端经验','业务经验','系统环境经验')),
    mode text NOT NULL DEFAULT 'review' CHECK (mode IN ('review','partial','auto')),
    reviewed integer NOT NULL DEFAULT 0,
    evaluable integer NOT NULL DEFAULT 0,
    agreed integer NOT NULL DEFAULT 0,
    recent_agreed integer NOT NULL DEFAULT 0,
    last_change_sample integer NOT NULL DEFAULT 0,
    evaluated_at timestamptz,
    PRIMARY KEY (owner_id,source_track,category)
);

CREATE TABLE category_gate_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    owner_id text NOT NULL,
    source_track text NOT NULL,
    category text NOT NULL,
    from_mode text NOT NULL,
    to_mode text NOT NULL,
    reason text NOT NULL,
    evaluable integer NOT NULL,
    agreed integer NOT NULL,
    recent_agreed integer NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (owner_id,source_track,category)
        REFERENCES category_gate_policy (owner_id,source_track,category)
);
CREATE INDEX category_gate_events_owner ON category_gate_events (owner_id,id DESC);

DO $$ BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='evolvmem_experience_coordinator') THEN
        GRANT SELECT,INSERT,UPDATE ON category_gate_policy TO evolvmem_experience_coordinator;
        GRANT SELECT,INSERT ON category_gate_events TO evolvmem_experience_coordinator;
        GRANT USAGE ON SEQUENCE category_gate_events_id_seq TO evolvmem_experience_coordinator;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='evolvmem_experience_reader') THEN
        GRANT SELECT ON category_gate_policy,category_gate_events TO evolvmem_experience_reader;
    END IF;
END $$;
