-- A share is a revocable pointer to an exact draft and an existing control grant.
-- Never persist a copy of a user's rule text, task, transcript or evidence here.
CREATE TABLE workflow_shares (
    owner_id text NOT NULL,
    draft_id text NOT NULL CHECK (draft_id ~ '^[0-9a-f]{64}$'),
    viewer_id text NOT NULL CHECK (viewer_id <> owner_id),
    grant_revision bigint NOT NULL CHECK (grant_revision > 0),
    revision bigint NOT NULL CHECK (revision > 0),
    active boolean NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (owner_id, draft_id, viewer_id)
);
DO $$ BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='evolvmem_experience_coordinator') THEN
        GRANT SELECT, INSERT ON workflow_shares TO evolvmem_experience_coordinator;
        GRANT UPDATE (grant_revision,revision,active,updated_at) ON workflow_shares TO evolvmem_experience_coordinator;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='evolvmem_experience_reader') THEN
        REVOKE ALL ON workflow_shares FROM evolvmem_experience_reader;
    END IF;
END $$;
