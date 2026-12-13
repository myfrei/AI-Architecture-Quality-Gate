-- The visible projection and its approved references, not the global snapshot,
-- determine whether a result remains applicable to the caller.
ALTER TABLE review ADD COLUMN approval_hash sha256_hex;
GRANT INSERT (approval_hash) ON review TO archguard_api;

CREATE INDEX review_capacity ON review (project_id, subject_id)
    WHERE status IN ('QUEUED', 'RUNNING');

-- Keep the task and diff out of the report. Remove the payload at terminal transition.
CREATE TABLE review_input (
    review_id uuid PRIMARY KEY REFERENCES review,
    body jsonb NOT NULL CHECK (jsonb_typeof(body) = 'object')
);

CREATE TABLE review_output (
    review_id uuid PRIMARY KEY REFERENCES review,
    body jsonb NOT NULL CHECK (jsonb_typeof(body) = 'object'
        AND body ->> 'status' = 'DONE' AND body ->> 'review_id' = review_id::text)
);

-- A public crop URL belongs to one report, even when two users read the same chunk.
CREATE TABLE review_reference (
    id uuid PRIMARY KEY,
    review_id uuid NOT NULL,
    projection_id uuid NOT NULL,
    assertion_id uuid NOT NULL,
    chunk_id uuid NOT NULL,
    UNIQUE (review_id, chunk_id),
    FOREIGN KEY (projection_id, review_id) REFERENCES review (projection_id, id),
    FOREIGN KEY (projection_id, assertion_id) REFERENCES assertion (projection_id, id),
    FOREIGN KEY (assertion_id, chunk_id) REFERENCES evidence (assertion_id, chunk_id)
);

GRANT INSERT ON review_input TO archguard_api;
GRANT SELECT, DELETE ON review_input TO archguard_agent;
GRANT INSERT ON review_output, review_reference TO archguard_agent;
GRANT SELECT ON review_output, review_reference, active_evidence TO archguard_api;
