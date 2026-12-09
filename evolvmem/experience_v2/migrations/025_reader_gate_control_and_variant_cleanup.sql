-- Grant reader role SELECT on gate control / migration metadata tables
-- and purge orphan query variants whose parent notes are already retired/deleted.

DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'evolvmem_experience_reader') THEN
        GRANT SELECT ON experience_owner_gate_control TO evolvmem_experience_reader;
        GRANT SELECT ON experience_owner_gate_changes TO evolvmem_experience_reader;
        GRANT SELECT ON experience_pitfall_backfill_scans TO evolvmem_experience_reader;
        GRANT SELECT(version, applied_at) ON experience_schema_migrations TO evolvmem_experience_reader;
    END IF;
END $$;

DELETE FROM experience_query_variants v
USING experience_notes n
WHERE v.note_id = n.id
  AND v.owner_id = n.owner_id
  AND (n.status = 'retired' OR n.deleted_at IS NOT NULL);
