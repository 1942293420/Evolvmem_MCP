-- Incremental live-session scan watermark to avoid full 13k+ scans every tick.
CREATE TABLE IF NOT EXISTS pipeline_live_scan_watermarks (
    owner_id TEXT PRIMARY KEY,
    last_scanned_at TIMESTAMPTZ NOT NULL,
    last_archive_id BIGINT NOT NULL DEFAULT 0,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'evolvmem_experience_coordinator') THEN
        GRANT SELECT, INSERT, UPDATE ON pipeline_live_scan_watermarks TO evolvmem_experience_coordinator;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'evolvmem_experience_reader') THEN
        GRANT SELECT ON pipeline_live_scan_watermarks TO evolvmem_experience_reader;
    END IF;
END $$;
