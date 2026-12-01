-- Pre-generated colloquial/symptom query variants for paraphrase recall.
CREATE TABLE IF NOT EXISTS experience_query_variants (
    id BIGSERIAL PRIMARY KEY,
    owner_id TEXT NOT NULL,
    note_id TEXT NOT NULL REFERENCES experience_notes(id) ON DELETE CASCADE,
    variant_idx SMALLINT NOT NULL CHECK (variant_idx BETWEEN 1 AND 8),
    query_text TEXT NOT NULL CHECK (btrim(query_text) <> '' AND char_length(query_text) <= 500),
    embedding public.vector(1024),
    embedding_contract TEXT,
    content_sha256 TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (note_id, variant_idx)
);

CREATE INDEX IF NOT EXISTS idx_exp_qv_owner_note
    ON experience_query_variants(owner_id, note_id);

CREATE INDEX IF NOT EXISTS idx_exp_qv_tsv
    ON experience_query_variants USING gin (to_tsvector('simple', query_text));

CREATE INDEX IF NOT EXISTS idx_exp_qv_hnsw
    ON experience_query_variants USING hnsw (embedding public.vector_cosine_ops);

DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'evolvmem_experience_coordinator') THEN
        GRANT SELECT, INSERT, UPDATE, DELETE ON experience_query_variants TO evolvmem_experience_coordinator;
        GRANT USAGE, SELECT ON SEQUENCE experience_query_variants_id_seq TO evolvmem_experience_coordinator;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'evolvmem_experience_reader') THEN
        GRANT SELECT ON experience_query_variants TO evolvmem_experience_reader;
    END IF;
END $$;
