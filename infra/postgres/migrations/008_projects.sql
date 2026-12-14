-- 001–007 are checksum-pinned. Their bootstrap rows have never been visible
-- outside this transaction on an empty installation. Never delete on upgrade.
\if :clean_install
SET CONSTRAINTS ALL IMMEDIATE;
DELETE FROM local_identity;
DELETE FROM membership;
DELETE FROM subject_revision;
DELETE FROM role_scope;
DELETE FROM app_role;
DELETE FROM scope;
DELETE FROM project;
\endif

CREATE TABLE operator_grant (
    project_id text NOT NULL,
    subject_id uuid NOT NULL REFERENCES local_identity(subject_id),
    role_id uuid NOT NULL,
    PRIMARY KEY (project_id,subject_id),
    FOREIGN KEY (project_id,role_id) REFERENCES app_role(project_id,id)
);
-- Also remember *suspended* assignments. An upgrade must not regrant them.
INSERT INTO operator_grant SELECT r.project_id,i.subject_id,i.role_id
FROM local_identity i JOIN app_role r ON r.id=i.role_id;
ALTER TABLE local_identity DROP COLUMN role_id,
    DROP CONSTRAINT local_identity_alias_check,
    ADD CHECK (alias ~ '^[A-Za-z][A-Za-z0-9_-]{0,47}$');

CREATE TABLE package (
    project_id text NOT NULL REFERENCES project,
    version sha256_hex NOT NULL,
    base_sha sha256_hex NOT NULL,
    rules_sha sha256_hex NOT NULL,
    body jsonb NOT NULL CHECK (jsonb_typeof(body)='object' AND
         body->'config'->>'project_id'=project_id),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id,version)
);
-- Binaries are separate. A review worker never reads raw document bytes.
CREATE TABLE package_file (
    project_id text NOT NULL,
    version sha256_hex NOT NULL,
    source_key resource_key NOT NULL,
    content bytea NOT NULL CHECK (octet_length(content) BETWEEN 1 AND 10485760),
    PRIMARY KEY(project_id,version,source_key),
    FOREIGN KEY(project_id,version) REFERENCES package
);
ALTER TABLE project ADD COLUMN draft_version sha256_hex,
    ADD FOREIGN KEY (id,draft_version) REFERENCES package(project_id,version);
ALTER TABLE snapshot ADD COLUMN package_version sha256_hex,
    ADD FOREIGN KEY (project_id,package_version) REFERENCES package;
ALTER TABLE scope ADD COLUMN collection_name resource_key UNIQUE;
-- Legacy physical collections are retained in place. New names are issued once.
UPDATE scope SET collection_name=project_id||'_'||lower(label)||'_v1';

GRANT SELECT ON package TO archguard_api,archguard_ingest,archguard_agent;
GRANT SELECT ON package_file TO archguard_api;
GRANT INSERT (package_version) ON snapshot TO archguard_api,archguard_ingest;
