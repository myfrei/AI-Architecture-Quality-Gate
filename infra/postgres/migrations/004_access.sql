-- Opaque credentials are provisioned by the operator. HTTP clients cannot assign roles.
UPDATE app_role SET capabilities = ARRAY['review','import','publish']
 WHERE project_id='quiz' AND name='local_curator';

WITH developer AS (
    INSERT INTO app_role (project_id,name,capabilities)
    VALUES ('quiz','developer',ARRAY['review']) RETURNING id
), member AS (
    INSERT INTO membership (project_id,subject_id,role_id)
    SELECT 'quiz',gen_random_uuid(),id FROM developer RETURNING role_id
)
INSERT INTO role_scope (project_id,role_id,scope_id)
    SELECT 'quiz',m.role_id,s.id FROM member m JOIN scope s
    ON s.project_id='quiz' AND s.label='TEAM';

CREATE TABLE local_identity (
    alias text PRIMARY KEY CHECK (alias IN ('A','B')),
    subject_id uuid UNIQUE NOT NULL,
    role_id uuid NOT NULL REFERENCES app_role,
    token_hash sha256_hex UNIQUE,
    valid_until timestamptz,
    CHECK ((token_hash IS NULL) = (valid_until IS NULL))
);
INSERT INTO local_identity (alias,subject_id,role_id)
SELECT CASE r.name WHEN 'local_curator' THEN 'A' ELSE 'B' END,m.subject_id,m.role_id
FROM membership m JOIN app_role r ON r.id=m.role_id
WHERE m.project_id='quiz' AND r.name IN ('local_curator','developer');

-- A role revoked and granted again must not restore old tickets or evidence links.
-- Keep revisions per subject so a change to A cannot invalidate B's TEAM results.
CREATE TABLE subject_revision (
    project_id text NOT NULL REFERENCES project,
    subject_id uuid NOT NULL,
    version bigint NOT NULL CHECK (version > 0),
    PRIMARY KEY (project_id,subject_id)
);
CREATE FUNCTION bump_permissions() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog,pg_temp AS $$
DECLARE
    before_row jsonb := to_jsonb(OLD);
    after_row jsonb := to_jsonb(NEW);
BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended('archguard.access',0));
    IF TG_TABLE_NAME='membership' THEN
        INSERT INTO archguard.subject_revision AS v(project_id,subject_id,version)
        SELECT DISTINCT x->>'project_id',(x->>'subject_id')::uuid,1
        FROM unnest(ARRAY[before_row,after_row]) AS x WHERE x IS NOT NULL
        ON CONFLICT (project_id,subject_id) DO UPDATE SET version=v.version+1;
    ELSIF TG_TABLE_NAME IN ('app_role','role_scope') THEN
        INSERT INTO archguard.subject_revision AS v(project_id,subject_id,version)
        SELECT DISTINCT m.project_id,m.subject_id,1 FROM archguard.membership m
        WHERE m.role_id IN (coalesce(before_row->>'role_id',before_row->>'id')::uuid,
                            coalesce(after_row->>'role_id',after_row->>'id')::uuid)
        ON CONFLICT (project_id,subject_id) DO UPDATE SET version=v.version+1;
    END IF;
    RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION bump_permissions() FROM PUBLIC;
CREATE TRIGGER membership_changed AFTER INSERT OR UPDATE OR DELETE ON membership
    FOR EACH ROW EXECUTE FUNCTION bump_permissions();
CREATE TRIGGER role_scope_changed AFTER INSERT OR UPDATE OR DELETE ON role_scope
    FOR EACH ROW EXECUTE FUNCTION bump_permissions();
CREATE TRIGGER role_changed AFTER UPDATE OF capabilities ON app_role
    FOR EACH ROW EXECUTE FUNCTION bump_permissions();
CREATE TRIGGER credential_changed AFTER INSERT OR UPDATE OR DELETE ON local_identity
    FOR EACH ROW EXECUTE FUNCTION bump_permissions();
CREATE TRIGGER project_acl_changed AFTER UPDATE OF acl_epoch ON project
    FOR EACH ROW EXECUTE FUNCTION bump_permissions();

GRANT SELECT (subject_id,token_hash,valid_until) ON local_identity TO archguard_api;
GRANT SELECT ON subject_revision TO archguard_api,archguard_agent,archguard_ingest;
