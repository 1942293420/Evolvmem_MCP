-- EvolvMem Backfill Dead-Letter Isolation (Append-Only Migration 020)

ALTER TABLE backfill_jobs
  ADD COLUMN IF NOT EXISTS attempt_count INTEGER NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS last_error_detail TEXT NOT NULL DEFAULT '',
  ADD COLUMN IF NOT EXISTS dead_lettered_at TIMESTAMPTZ;

ALTER TABLE backfill_jobs DROP CONSTRAINT IF EXISTS backfill_jobs_status_check;
ALTER TABLE backfill_jobs
  ADD CONSTRAINT backfill_jobs_status_check
  CHECK (status IN ('queued', 'running', 'completed', 'deferred', 'skipped_zero_moments', 'failed', 'dead_letter'));

CREATE INDEX IF NOT EXISTS idx_backfill_jobs_dead_letter
  ON backfill_jobs (owner_id, is_shadow, dead_lettered_at DESC)
  WHERE status = 'dead_letter';

UPDATE backfill_jobs
SET attempt_count = GREATEST(attempt_count, 2)
WHERE status = 'failed'
  AND updated_at > created_at + interval '1 hour';
