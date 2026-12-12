CREATE TABLE ingest_batch (
    project_id text NOT NULL REFERENCES project,
    id sha256_hex NOT NULL,
    manifest jsonb NOT NULL CHECK (jsonb_typeof(manifest) = 'object'),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, id)
);

ALTER TABLE snapshot
    ADD COLUMN batch_id sha256_hex,
    ADD COLUMN confirmed_by uuid,
    ADD FOREIGN KEY (project_id, batch_id) REFERENCES ingest_batch (project_id, id),
    ADD CHECK ((batch_id IS NULL) = (confirmed_by IS NULL));

ALTER TABLE chunk
    ADD COLUMN crop_hash sha256_hex,
    ADD COLUMN extracted_text text CHECK (length(extracted_text) BETWEEN 1 AND 1024),
    ADD COLUMN cell_boxes jsonb CHECK (jsonb_typeof(cell_boxes) = 'array'),
    ADD CHECK (num_nonnulls(crop_hash, extracted_text, cell_boxes) IN (0, 3));

ALTER TABLE assertion ADD COLUMN qualifier text CHECK (length(qualifier) BETWEEN 1 AND 128);

GRANT INSERT (status) ON document TO archguard_api;
GRANT INSERT (project_id, id, manifest) ON ingest_batch TO archguard_api;
GRANT SELECT ON ingest_batch TO archguard_api, archguard_ingest;

INSERT INTO project (id) VALUES ('quiz') ON CONFLICT DO NOTHING;
INSERT INTO scope (project_id, label) VALUES ('quiz', 'TEAM'), ('quiz', 'FULL')
    ON CONFLICT DO NOTHING;

-- One machine principal for the local operator. The caller cannot select a subject.
WITH curator AS (
    INSERT INTO app_role (project_id, name, capabilities)
    VALUES ('quiz', 'local_curator', ARRAY['publish']) RETURNING id
), local_operator AS (
    INSERT INTO membership (project_id, subject_id, role_id)
    SELECT 'quiz', gen_random_uuid(), id FROM curator RETURNING role_id
)
INSERT INTO role_scope (project_id, role_id, scope_id)
    SELECT 'quiz', role_id, s.id FROM local_operator CROSS JOIN scope s
    WHERE s.project_id = 'quiz';
