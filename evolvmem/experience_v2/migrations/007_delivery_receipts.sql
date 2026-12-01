-- Historical rows were written at retrieval time and have no delivery proof.
ALTER TABLE retrieval_impressions
    ADD COLUMN delivery_id uuid,
    ADD COLUMN recipient_id text,
    ADD COLUMN project text,
    ADD COLUMN score double precision,
    ADD COLUMN match_types text[],
    ADD COLUMN delivery_state text NOT NULL DEFAULT 'legacy_unverified'
        CHECK (delivery_state IN ('legacy_unverified','offered','delivered')),
    ADD COLUMN delivered_at timestamptz,
    ADD COLUMN delivery_evidence text;
CREATE UNIQUE INDEX idx_impression_delivery_id ON retrieval_impressions(delivery_id)
WHERE delivery_id IS NOT NULL;
CREATE INDEX idx_impression_session ON retrieval_impressions(recipient_id,session_id,created_at)
WHERE delivery_id IS NOT NULL;
