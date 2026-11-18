-- A confirmed intent is durable before the atomic filesystem replacement.
CREATE TABLE handbook_publications (
    owner_id text NOT NULL,
    project text NOT NULL,
    filename text NOT NULL CHECK (filename IN ('AGENTS.md', 'CLAUDE.md')),
    revision integer NOT NULL CHECK (revision > 0),
    preview_id text NOT NULL,
    directory text NOT NULL,
    before_sha256 text,
    after_sha256 text NOT NULL,
    managed_text text NOT NULL CHECK (octet_length(managed_text) <= 1500),
    sources jsonb NOT NULL,
    status text NOT NULL CHECK (status IN ('prepared', 'published', 'superseded')),
    confirmed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    published_at timestamptz,
    PRIMARY KEY (owner_id, project, filename, revision),
    UNIQUE (owner_id, project, filename, preview_id)
);
CREATE UNIQUE INDEX handbook_single_pending ON handbook_publications(owner_id, project, filename)
    WHERE status = 'prepared';

DO $$ BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='evolvmem_experience_coordinator') THEN
        GRANT SELECT, INSERT ON handbook_publications TO evolvmem_experience_coordinator;
        GRANT UPDATE (status, published_at) ON handbook_publications TO evolvmem_experience_coordinator;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='evolvmem_experience_reader') THEN
        REVOKE ALL ON handbook_publications FROM evolvmem_experience_reader;
    END IF;
END $$;
