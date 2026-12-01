-- A single attribution per confirmed delivery. Re-analysis replaces that evidence.
ALTER TABLE retrieval_impressions
    ADD COLUMN outcome_command_keys text[] NOT NULL DEFAULT '{}',
    ADD COLUMN usage_result jsonb,
    ADD COLUMN outcome_due timestamptz NOT NULL DEFAULT '-infinity',
    ADD COLUMN outcome_check_status text NOT NULL DEFAULT 'awaiting_analysis';
CREATE INDEX idx_impression_outcome_due ON retrieval_impressions(outcome_due,id)
    WHERE delivery_state='delivered';
