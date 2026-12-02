-- Separate LLM token accounting for lightweight post-delivery semantic outcome review.
ALTER TABLE llm_calls DROP CONSTRAINT IF EXISTS llm_calls_track_check;
ALTER TABLE llm_calls
  ADD CONSTRAINT llm_calls_track_check
  CHECK (track IN ('live', 'backfill', 'query_expansion', 'outcome_review'));
