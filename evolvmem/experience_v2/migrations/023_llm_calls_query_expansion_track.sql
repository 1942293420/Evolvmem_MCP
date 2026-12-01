-- Separate LLM token accounting for query-variant expansion from backfill extraction.
ALTER TABLE llm_calls DROP CONSTRAINT IF EXISTS llm_calls_track_check;
ALTER TABLE llm_calls
  ADD CONSTRAINT llm_calls_track_check
  CHECK (track IN ('live', 'backfill', 'query_expansion'));

UPDATE llm_calls
SET track = 'query_expansion'
WHERE stage = 'query_expansion' AND track = 'backfill';
