-- Import identities belong to a single subject and permission epoch. The shared
-- immutable document may already exist from the CLI or another import session.
CREATE TABLE api_import (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id text NOT NULL,
    subject_id uuid NOT NULL,
    acl_epoch bigint NOT NULL CHECK (acl_epoch > 0),
    scope_id uuid NOT NULL,
    document_id uuid NOT NULL,
    warnings text[] NOT NULL CHECK (cardinality(warnings) <= 32),
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (project_id, scope_id, document_id)
        REFERENCES document (project_id, scope_id, id),
    UNIQUE (project_id, subject_id, acl_epoch, document_id)
);

CREATE TABLE import_candidate (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    import_id uuid NOT NULL REFERENCES api_import,
    ordinal integer NOT NULL CHECK (ordinal BETWEEN 0 AND 127),
    fact jsonb NOT NULL CHECK (jsonb_typeof(fact) = 'object'),
    evidence_id uuid NOT NULL UNIQUE DEFAULT gen_random_uuid(),
    crop_hash sha256_hex NOT NULL,
    UNIQUE (import_id, ordinal)
);

GRANT SELECT ON api_import, import_candidate TO archguard_api;
GRANT INSERT (project_id, subject_id, acl_epoch, scope_id, document_id, warnings)
    ON api_import TO archguard_api;
GRANT INSERT (import_id, ordinal, fact, crop_hash) ON import_candidate TO archguard_api;

-- A queued publication has its final UUID from the first HTTP response.
-- The API cannot choose the UUID, state, attempt count or active pointer.
ALTER TABLE snapshot
    ADD COLUMN publication_epoch bigint CHECK (publication_epoch > 0),
    ADD COLUMN publish_attempt smallint NOT NULL DEFAULT 0 CHECK (publish_attempt BETWEEN 0 AND 2),
    ADD CHECK (publication_epoch IS NULL OR batch_id IS NOT NULL);

CREATE UNIQUE INDEX one_queued_publication ON snapshot (project_id)
    WHERE status = 'BUILDING' AND publication_epoch IS NOT NULL;

GRANT INSERT (project_id, previous_id, manifest_hash, rule_hash, model_version,
              batch_id, confirmed_by, publication_epoch) ON snapshot TO archguard_api;
GRANT UPDATE (publish_attempt) ON snapshot TO archguard_ingest;
