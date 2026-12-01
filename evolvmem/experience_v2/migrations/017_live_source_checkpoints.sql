-- One live source version per owner and pipeline. Claim time survives a terminated tick.
CREATE TABLE pipeline_live_source_checkpoints (
    owner_id text NOT NULL, pipeline_version text NOT NULL,
    family text NOT NULL, source_version text NOT NULL, source_ref text NOT NULL,
    attempted_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    status text NOT NULL CHECK(status IN ('attempted','deferred_size','completed','skipped_zero_moments')),
    source_bytes bigint, source_order bigint,
    native_sha256 text, native_bytes bigint, last_event_index integer,
    PRIMARY KEY(owner_id,pipeline_version,family,source_version)
);
DO $$ BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='evolvmem_experience_coordinator') THEN
        GRANT SELECT,INSERT,UPDATE ON pipeline_live_source_checkpoints TO evolvmem_experience_coordinator;
    END IF;
END $$;
