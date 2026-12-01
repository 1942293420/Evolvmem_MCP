-- NULL marks proposals that have never been assessed against human reasons.
ALTER TABLE experience_proposals ADD COLUMN review_guidance jsonb
    CHECK (review_guidance IS NULL OR jsonb_typeof(review_guidance)='array');
CREATE INDEX review_decisions_with_reasons ON review_decisions
    (owner_id,source_track,category,created_at DESC)
    WHERE NULLIF(trim(note),'') IS NOT NULL OR edited_payload IS NOT NULL
          OR (user_reason IS NOT NULL AND user_reason <> 'other');
