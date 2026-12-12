CREATE DOMAIN sha256_hex AS text CHECK (VALUE ~ '^[0-9a-f]{64}$');
CREATE DOMAIN resource_key AS text CHECK (VALUE ~ '^[a-zA-Z0-9._-]{1,80}$');

CREATE TABLE project (
    id text PRIMARY KEY CHECK (id ~ '^[a-zA-Z0-9._-]{1,80}$'),
    acl_epoch bigint NOT NULL DEFAULT 1 CHECK (acl_epoch > 0),
    active_snapshot_id uuid
);

CREATE TABLE scope (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id text NOT NULL REFERENCES project,
    label text NOT NULL CHECK (label IN ('TEAM', 'FULL')),
    UNIQUE (project_id, label),
    UNIQUE (project_id, id)
);

CREATE TABLE app_role (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id text NOT NULL REFERENCES project,
    name resource_key NOT NULL,
    capabilities text[] NOT NULL DEFAULT '{}',
    UNIQUE (project_id, name),
    UNIQUE (project_id, id)
);

CREATE TABLE membership (
    project_id text NOT NULL,
    subject_id uuid NOT NULL,
    role_id uuid NOT NULL,
    PRIMARY KEY (project_id, subject_id, role_id),
    FOREIGN KEY (project_id, role_id) REFERENCES app_role (project_id, id)
);

CREATE TABLE role_scope (
    project_id text NOT NULL,
    role_id uuid NOT NULL,
    scope_id uuid NOT NULL,
    PRIMARY KEY (project_id, role_id, scope_id),
    FOREIGN KEY (project_id, role_id) REFERENCES app_role (project_id, id),
    FOREIGN KEY (project_id, scope_id) REFERENCES scope (project_id, id)
);

CREATE TABLE snapshot (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id text NOT NULL REFERENCES project,
    previous_id uuid,
    manifest_hash sha256_hex NOT NULL,
    rule_hash sha256_hex NOT NULL,
    model_version text NOT NULL CHECK (model_version <> ''),
    status text NOT NULL DEFAULT 'BUILDING'
        CHECK (status IN ('BUILDING', 'ACTIVE', 'RETIRED', 'FAILED')),
    active_id uuid GENERATED ALWAYS AS (CASE WHEN status = 'ACTIVE' THEN id END) STORED,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (project_id, id),
    UNIQUE (project_id, active_id),
    CHECK (previous_id IS DISTINCT FROM id),
    FOREIGN KEY (project_id, previous_id) REFERENCES snapshot (project_id, id)
);

CREATE UNIQUE INDEX one_active_snapshot ON snapshot (project_id) WHERE status = 'ACTIVE';

ALTER TABLE project ADD CONSTRAINT project_active_snapshot_fk
    FOREIGN KEY (id, active_snapshot_id) REFERENCES snapshot (project_id, active_id)
    DEFERRABLE INITIALLY DEFERRED;

-- A new FULL projection may reuse the previous TEAM revision without invalidating its reports.
CREATE TABLE projection (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id text NOT NULL,
    scope_id uuid NOT NULL,
    revision resource_key NOT NULL,
    manifest_hash sha256_hex NOT NULL,
    FOREIGN KEY (project_id, scope_id) REFERENCES scope (project_id, id),
    UNIQUE (project_id, scope_id, revision),
    UNIQUE (project_id, scope_id, id)
);

CREATE TABLE snapshot_projection (
    project_id text NOT NULL,
    snapshot_id uuid NOT NULL,
    scope_id uuid NOT NULL,
    projection_id uuid NOT NULL,
    PRIMARY KEY (snapshot_id, scope_id),
    UNIQUE (project_id, snapshot_id, scope_id, projection_id),
    FOREIGN KEY (project_id, snapshot_id) REFERENCES snapshot (project_id, id),
    FOREIGN KEY (project_id, scope_id, projection_id)
        REFERENCES projection (project_id, scope_id, id)
);

CREATE TABLE document (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id text NOT NULL,
    scope_id uuid NOT NULL,
    doc_key resource_key NOT NULL,
    revision integer NOT NULL CHECK (revision > 0),
    sha256 sha256_hex NOT NULL,
    object_key text NOT NULL CHECK (object_key <> ''),
    status text NOT NULL DEFAULT 'QUEUED'
        CHECK (status IN ('QUEUED', 'EXTRACTING', 'PENDING', 'FAILED')),
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (project_id, scope_id) REFERENCES scope (project_id, id),
    UNIQUE (project_id, scope_id, doc_key, revision),
    UNIQUE (project_id, scope_id, id)
);

CREATE INDEX document_queue ON document (created_at, id) WHERE status = 'QUEUED';

CREATE TABLE chunk (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id text NOT NULL,
    scope_id uuid NOT NULL,
    projection_id uuid NOT NULL,
    document_id uuid NOT NULL,
    document_scope_id uuid NOT NULL,
    page integer NOT NULL CHECK (page > 0),
    bbox double precision[] NOT NULL CHECK (
        array_ndims(bbox) = 1 AND array_lower(bbox, 1) = 1 AND cardinality(bbox) = 4
        AND array_position(bbox, NULL) IS NULL
        AND 0 <= bbox[1] AND bbox[1] < bbox[3] AND bbox[3] <= 1
        AND 0 <= bbox[2] AND bbox[2] < bbox[4] AND bbox[4] <= 1
    ),
    text_hash sha256_hex NOT NULL,
    FOREIGN KEY (project_id, scope_id, projection_id)
        REFERENCES projection (project_id, scope_id, id),
    FOREIGN KEY (project_id, document_scope_id, document_id)
        REFERENCES document (project_id, scope_id, id),
    UNIQUE (projection_id, id)
);

CREATE INDEX chunk_document ON chunk (document_id, page);

-- A TEAM document can contribute to both projections. Never trust a caller-supplied source scope.
CREATE FUNCTION check_chunk_scope() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    SELECT d.scope_id INTO NEW.document_scope_id
    FROM archguard.document d
    JOIN archguard.scope src ON src.id = d.scope_id
    JOIN archguard.scope dst ON dst.id = NEW.scope_id AND dst.project_id = d.project_id
    WHERE d.project_id = NEW.project_id AND d.id = NEW.document_id
      AND (src.id = dst.id OR (src.label = 'TEAM' AND dst.label = 'FULL'));
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Document not available in this projection' USING ERRCODE = '23503';
    END IF;
    RETURN NEW;
END
$$;

REVOKE ALL ON FUNCTION check_chunk_scope() FROM PUBLIC;
CREATE TRIGGER chunk_scope_guard BEFORE INSERT OR UPDATE ON chunk
    FOR EACH ROW EXECUTE FUNCTION check_chunk_scope();

CREATE TABLE assertion (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    projection_id uuid NOT NULL REFERENCES projection,
    subject text NOT NULL CHECK (subject <> ''),
    predicate text NOT NULL CHECK (predicate IN (
        'CAPTURED_BY', 'PUBLISHES', 'CONSUMED_BY', 'WRITES',
        'OWNS', 'EXPOSES', 'APPLIES_TO', 'SUPPORTED_BY'
    )),
    object text NOT NULL CHECK (object <> ''),
    state text NOT NULL DEFAULT 'PENDING' CHECK (state IN ('PENDING', 'APPROVED', 'REJECTED')),
    confirmed_by uuid,
    CHECK ((state = 'PENDING') = (confirmed_by IS NULL)),
    UNIQUE (projection_id, id)
);

CREATE INDEX assertion_lookup ON assertion (projection_id, subject, predicate)
    WHERE state = 'APPROVED';

CREATE TABLE evidence (
    projection_id uuid NOT NULL,
    assertion_id uuid NOT NULL,
    chunk_id uuid NOT NULL,
    PRIMARY KEY (assertion_id, chunk_id),
    FOREIGN KEY (projection_id, assertion_id) REFERENCES assertion (projection_id, id),
    FOREIGN KEY (projection_id, chunk_id) REFERENCES chunk (projection_id, id)
);

CREATE INDEX evidence_chunk ON evidence (chunk_id);

CREATE TABLE review_session (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id text NOT NULL,
    subject_id uuid NOT NULL,
    scope_id uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL CHECK (expires_at > created_at),
    FOREIGN KEY (project_id, scope_id) REFERENCES scope (project_id, id),
    UNIQUE (project_id, subject_id, scope_id, id)
);

CREATE TABLE review (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id uuid NOT NULL,
    project_id text NOT NULL,
    subject_id uuid NOT NULL,
    scope_id uuid NOT NULL,
    snapshot_id uuid NOT NULL,
    projection_id uuid NOT NULL,
    acl_epoch bigint NOT NULL CHECK (acl_epoch > 0),
    idempotency_key text NOT NULL CHECK (length(idempotency_key) BETWEEN 8 AND 128),
    request_hash sha256_hex NOT NULL,
    base_sha text NOT NULL CHECK (base_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'),
    head_sha text NOT NULL CHECK (head_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'),
    status text NOT NULL DEFAULT 'QUEUED'
        CHECK (status IN ('QUEUED', 'RUNNING', 'DONE', 'FAILED', 'STALE')),
    attempt integer NOT NULL DEFAULT 0 CHECK (attempt >= 0),
    lease_until timestamptz,
    verdict text CHECK (verdict IN ('PASS', 'BLOCK', 'REVIEW')),
    explanation_mode text CHECK (explanation_mode IN ('MODEL', 'TEMPLATE')),
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (base_sha <> head_sha AND length(base_sha) = length(head_sha)),
    CHECK ((status = 'RUNNING') = (lease_until IS NOT NULL)),
    CHECK (status <> 'RUNNING' OR attempt > 0),
    CHECK ((status = 'DONE') = (verdict IS NOT NULL)),
    CHECK ((status = 'DONE') = (explanation_mode IS NOT NULL)),
    FOREIGN KEY (project_id, subject_id, scope_id, session_id)
        REFERENCES review_session (project_id, subject_id, scope_id, id),
    FOREIGN KEY (project_id, snapshot_id, scope_id, projection_id)
        REFERENCES snapshot_projection (project_id, snapshot_id, scope_id, projection_id),
    UNIQUE (project_id, subject_id, scope_id, acl_epoch, idempotency_key),
    UNIQUE (projection_id, id),
    UNIQUE (project_id, id)
);

CREATE INDEX review_queue ON review (created_at, id) WHERE status = 'QUEUED';
CREATE INDEX review_expiry ON review (lease_until, id) WHERE status = 'RUNNING';
CREATE INDEX review_history ON review (session_id, created_at DESC);

CREATE TABLE step (
    review_id uuid NOT NULL REFERENCES review,
    ordinal integer NOT NULL CHECK (ordinal > 0),
    state resource_key NOT NULL,
    tool resource_key,
    reference_ids uuid[] NOT NULL DEFAULT '{}',
    PRIMARY KEY (review_id, ordinal)
);

CREATE TABLE finding (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    projection_id uuid NOT NULL,
    review_id uuid NOT NULL,
    rule_id resource_key,
    file text NOT NULL CHECK (length(file) BETWEEN 1 AND 256),
    line integer NOT NULL CHECK (line > 0),
    outcome text NOT NULL CHECK (outcome IN ('VIOLATION', 'UNCERTAIN')),
    reason text NOT NULL CHECK (length(reason) BETWEEN 1 AND 800),
    CHECK (outcome <> 'VIOLATION' OR rule_id IS NOT NULL),
    FOREIGN KEY (projection_id, review_id) REFERENCES review (projection_id, id),
    UNIQUE (projection_id, id)
);

CREATE INDEX finding_review ON finding (review_id);

CREATE TABLE finding_fact (
    projection_id uuid NOT NULL,
    finding_id uuid NOT NULL,
    assertion_id uuid NOT NULL,
    PRIMARY KEY (finding_id, assertion_id),
    FOREIGN KEY (projection_id, finding_id) REFERENCES finding (projection_id, id),
    FOREIGN KEY (projection_id, assertion_id) REFERENCES assertion (projection_id, id)
);

CREATE TABLE audit_event (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id text NOT NULL REFERENCES project,
    review_id uuid,
    actor_ref uuid NOT NULL,
    action resource_key NOT NULL,
    at timestamptz NOT NULL DEFAULT now(),
    trace_id text CHECK (trace_id ~ '^[0-9a-f]{32}$'),
    FOREIGN KEY (project_id, review_id) REFERENCES review (project_id, id)
);

CREATE INDEX audit_review ON audit_event (review_id, at);

GRANT USAGE ON SCHEMA archguard TO archguard_api, archguard_ingest, archguard_agent;
GRANT SELECT ON project, scope, app_role, membership, role_scope
    TO archguard_api, archguard_ingest, archguard_agent;
GRANT SELECT ON snapshot, projection, snapshot_projection, chunk, assertion, evidence
    TO archguard_api, archguard_ingest, archguard_agent;
GRANT SELECT ON document TO archguard_api, archguard_ingest;
GRANT SELECT ON review_session, review, step, finding, finding_fact TO archguard_api, archguard_agent;
GRANT INSERT (project_id, review_id, actor_ref, action, trace_id) ON audit_event
    TO archguard_api, archguard_ingest, archguard_agent;

GRANT INSERT (project_id, scope_id, doc_key, revision, sha256, object_key) ON document TO archguard_api;
GRANT INSERT (project_id, subject_id, scope_id, expires_at) ON review_session TO archguard_api;
GRANT INSERT (project_id, subject_id, scope_id, session_id, snapshot_id, projection_id, acl_epoch,
              idempotency_key, request_hash, base_sha, head_sha) ON review TO archguard_api;

GRANT INSERT ON snapshot, projection, snapshot_projection, chunk, assertion, evidence
    TO archguard_ingest;
GRANT UPDATE (active_snapshot_id) ON project TO archguard_ingest;
GRANT UPDATE (status) ON document, snapshot TO archguard_ingest;
GRANT UPDATE (state, confirmed_by) ON assertion TO archguard_ingest;

GRANT UPDATE (status, attempt, lease_until, verdict, explanation_mode) ON review TO archguard_agent;
GRANT INSERT ON step, finding, finding_fact TO archguard_agent;
