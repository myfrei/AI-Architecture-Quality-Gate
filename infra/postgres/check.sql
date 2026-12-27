BEGIN;
SET LOCAL search_path = archguard, pg_catalog;
SET CONSTRAINTS ALL IMMEDIATE;

DO $check$
DECLARE
    p text := gen_random_uuid()::text;
    other_p text := gen_random_uuid()::text;
    actor uuid := gen_random_uuid();
    role_a uuid;
    team uuid;
    full_scope uuid;
    other_scope uuid;
    doc uuid;
    closed_doc uuid;
    other_doc uuid;
    snap uuid;
    newer uuid;
    team_rev uuid;
    full_rev uuid;
    source_chunk uuid;
    fact uuid;
    hidden_fact uuid;
    session_key uuid;
    job uuid;
    issue uuid;
    parent text := '00-' || repeat('1', 32) || '-' || repeat('2', 16) || '-03';
    bad_parent text;
    digest text := repeat('a', 64);
    head text := repeat('b', 64);
    login text;
BEGIN
    FOREACH login IN ARRAY ARRAY['archguard_api', 'archguard_ingest', 'archguard_agent'] LOOP
        IF NOT EXISTS (
            SELECT 1 FROM pg_roles r
            WHERE r.rolname = login AND r.rolcanlogin AND NOT (
                r.rolsuper OR r.rolcreatedb OR r.rolcreaterole OR r.rolreplication OR r.rolbypassrls
            ) AND NOT EXISTS (SELECT FROM pg_auth_members m WHERE m.member = r.oid)
        )
            OR has_database_privilege(login, current_database(), 'CREATE,TEMPORARY')
            OR has_schema_privilege(login, 'archguard', 'CREATE')
            OR has_any_column_privilege(login, 'schema_migration', 'SELECT,INSERT,UPDATE')
            OR has_table_privilege(login, 'schema_migration', 'DELETE,TRUNCATE')
            OR (login <> 'archguard_ingest' AND (
                has_table_privilege(login, 'collectible_projection', 'SELECT')
                OR has_table_privilege(login, 'object_root', 'SELECT')
                OR has_table_privilege(login, 'index_stage', 'SELECT,INSERT,UPDATE,DELETE')
                OR has_table_privilege(login, 'index_eviction', 'SELECT,INSERT,UPDATE,DELETE')
            ))
            OR has_any_column_privilege(login, 'membership', 'INSERT,UPDATE')
            OR has_any_column_privilege(login, 'subject_revision', 'INSERT,UPDATE')
            OR has_table_privilege(login, 'subject_revision', 'DELETE,TRUNCATE')
            OR has_any_column_privilege(login, 'local_identity', 'INSERT,UPDATE')
            OR has_table_privilege(login, 'local_identity', 'DELETE,TRUNCATE')
            OR (login <> 'archguard_api' AND has_any_column_privilege(login, 'local_identity', 'SELECT'))
            OR (login <> 'archguard_api' AND has_any_column_privilege(login, 'import_candidate', 'SELECT'))
            OR (login <> 'archguard_agent' AND has_any_column_privilege(login, 'review_input', 'SELECT'))
            OR (login <> 'archguard_api' AND has_any_column_privilege(login, 'review_input', 'INSERT'))
            OR has_any_column_privilege(login, 'review_input', 'UPDATE')
            OR (login <> 'archguard_agent' AND has_any_column_privilege(login, 'review_output', 'INSERT,UPDATE'))
            OR has_any_column_privilege(login, 'ingest_batch', 'UPDATE')
            OR has_table_privilege(login, 'ingest_batch', 'DELETE,TRUNCATE')
            OR (login <> 'archguard_api' AND has_any_column_privilege(login, 'ingest_batch', 'INSERT'))
            OR (login = 'archguard_agent' AND has_any_column_privilege(login, 'ingest_batch', 'SELECT'))
            OR has_table_privilege(login, 'membership', 'DELETE')
            OR has_table_privilege(login, 'audit_event', 'UPDATE,DELETE,TRUNCATE')
            OR has_any_column_privilege(login, 'audit_event', 'SELECT,UPDATE')
        THEN
            RAISE EXCEPTION 'Excessive privileges for %', login;
        END IF;
    END LOOP;

    INSERT INTO project (id) VALUES (p), (other_p);
    INSERT INTO scope (project_id, label) VALUES (p, 'TEAM') RETURNING id INTO team;
    INSERT INTO scope (project_id, label) VALUES (p, 'FULL') RETURNING id INTO full_scope;
    INSERT INTO scope (project_id, label) VALUES (other_p, 'TEAM') RETURNING id INTO other_scope;
    INSERT INTO app_role (project_id, name) VALUES (p, 'architect') RETURNING id INTO role_a;
    INSERT INTO membership VALUES (p, actor, role_a);
    INSERT INTO role_scope VALUES (p, role_a, team), (p, role_a, full_scope);
    UPDATE app_role SET capabilities = ARRAY['review'] WHERE id = role_a;
    IF (SELECT version FROM subject_revision WHERE project_id=p AND subject_id=actor)
        IS DISTINCT FROM 4 THEN
        RAISE EXCEPTION 'Permission changes did not invalidate prior grants';
    END IF;

    BEGIN
        INSERT INTO role_scope VALUES (p, role_a, other_scope);
        RAISE EXCEPTION 'Cross-project access grant accepted';
    EXCEPTION WHEN foreign_key_violation THEN NULL;
    END;

    SET LOCAL ROLE archguard_api;
    INSERT INTO ingest_batch (project_id, id, manifest) VALUES (p, digest, '{}'::jsonb);
    INSERT INTO document (project_id, scope_id, doc_key, revision, sha256, object_key)
        VALUES (p, team, 'adr-cdc', 1, digest, 'check/adr-cdc') RETURNING id INTO doc;
    INSERT INTO document (project_id, scope_id, doc_key, revision, sha256, object_key)
        VALUES (p, full_scope, 'flow', 1, head, 'check/flow') RETURNING id INTO closed_doc;
    INSERT INTO document (project_id, scope_id, doc_key, revision, sha256, object_key)
        VALUES (other_p, other_scope, 'adr-cdc', 1, digest, 'check/other') RETURNING id INTO other_doc;
    INSERT INTO review_session (project_id, subject_id, scope_id, expires_at)
        VALUES (p, actor, team, now() + interval '1 minute') RETURNING id INTO session_key;

    SET LOCAL ROLE archguard_ingest;
    IF NOT EXISTS (SELECT FROM ingest_batch WHERE project_id=p AND id=digest) THEN
        RAISE EXCEPTION 'Missing import manifest';
    END IF;
    UPDATE document SET status = 'PENDING' WHERE id = doc;
    INSERT INTO snapshot (project_id, manifest_hash, rule_hash, model_version)
        VALUES (p, digest, digest, 'test') RETURNING id INTO snap;
    BEGIN
        UPDATE project SET active_snapshot_id = snap WHERE id = p;
        RAISE EXCEPTION 'Unpublished snapshot selected';
    EXCEPTION WHEN foreign_key_violation THEN NULL;
    END;
    INSERT INTO projection (project_id, scope_id, revision, manifest_hash)
        VALUES (p, team, 'team-v1', digest) RETURNING id INTO team_rev;
    INSERT INTO projection (project_id, scope_id, revision, manifest_hash)
        VALUES (p, full_scope, 'full-v1', head) RETURNING id INTO full_rev;
    INSERT INTO snapshot_projection VALUES (p, snap, team, team_rev), (p, snap, full_scope, full_rev);
    INSERT INTO chunk (project_id, scope_id, projection_id, document_id, page, bbox, text_hash)
        VALUES (p, team, team_rev, doc, 1, ARRAY[0, 0, 1, 1], digest)
        RETURNING id INTO source_chunk;
    INSERT INTO chunk (project_id, scope_id, projection_id, document_id, page, bbox, text_hash)
        VALUES (p, full_scope, full_rev, doc, 1, ARRAY[0, 0, 1, 1], digest),
               (p, full_scope, full_rev, closed_doc, 1, ARRAY[0, 0, 1, 1], head);
    BEGIN
        INSERT INTO chunk (project_id, scope_id, projection_id, document_id, document_scope_id,
                           page, bbox, text_hash)
            VALUES (p, team, team_rev, closed_doc, team, 1, ARRAY[0, 0, 1, 1], head);
        RAISE EXCEPTION 'FULL document exposed in TEAM';
    EXCEPTION WHEN foreign_key_violation THEN NULL;
    END;
    BEGIN
        INSERT INTO chunk (project_id, scope_id, projection_id, document_id, page, bbox, text_hash)
            VALUES (p, full_scope, full_rev, other_doc, 1, ARRAY[0, 0, 1, 1], digest);
        RAISE EXCEPTION 'Cross-project document accepted in FULL';
    EXCEPTION WHEN foreign_key_violation THEN NULL;
    END;
    BEGIN
        INSERT INTO chunk (project_id, scope_id, projection_id, document_id, page, bbox, text_hash)
            VALUES (p, team, team_rev, doc, 1, ARRAY[0, 0, 0, 1], digest);
        RAISE EXCEPTION 'Empty bounding box accepted';
    EXCEPTION WHEN check_violation THEN NULL;
    END;
    INSERT INTO assertion (projection_id, subject, predicate, object, state, confirmed_by)
        VALUES (team_rev, 'CDC-01', 'APPLIES_TO', 'status', 'APPROVED', actor)
        RETURNING id INTO fact;
    INSERT INTO assertion (projection_id, subject, predicate, object)
        VALUES (full_rev, 'worker', 'WRITES', 'delivery') RETURNING id INTO hidden_fact;
    INSERT INTO evidence VALUES (team_rev, fact, source_chunk);
    BEGIN
        INSERT INTO evidence VALUES (team_rev, hidden_fact, source_chunk);
        RAISE EXCEPTION 'Cross-projection evidence accepted';
    EXCEPTION WHEN foreign_key_violation THEN NULL;
    END;
    UPDATE snapshot SET status = 'ACTIVE' WHERE id = snap;
    UPDATE project SET active_snapshot_id = snap WHERE id = p;

    SET LOCAL ROLE archguard_api;
    INSERT INTO review (project_id, subject_id, session_id, scope_id, snapshot_id,
                        projection_id, acl_epoch, idempotency_key, request_hash, base_sha, head_sha)
        VALUES (p, actor, session_key, team, snap, team_rev, 1, 'test-key', digest, digest, head)
        RETURNING id INTO job;
    BEGIN
        INSERT INTO review (project_id, subject_id, session_id, scope_id, snapshot_id,
                            projection_id, acl_epoch, idempotency_key, request_hash, base_sha, head_sha)
            VALUES (p, actor, session_key, team, snap, team_rev, 1, 'test-key', head, digest, head);
        RAISE EXCEPTION 'Idempotency key reused';
    EXCEPTION WHEN unique_violation THEN NULL;
    END;
    FOREACH bad_parent IN ARRAY ARRAY[
        'invalid', replace(parent, repeat('1', 32), repeat('0', 32)),
        replace(parent, repeat('2', 16), repeat('0', 16)), parent || '-extra',
        replace(parent, '-03', '-ff')
    ] LOOP
        BEGIN
            INSERT INTO review_input (review_id, body, traceparent) VALUES (job, '{}', bad_parent);
            RAISE EXCEPTION 'Invalid trace context accepted';
        EXCEPTION WHEN check_violation THEN NULL;
        END;
    END LOOP;
    INSERT INTO review_input (review_id, body, traceparent) VALUES (job, '{}', parent);
    BEGIN
        UPDATE review SET status = 'DONE', verdict = 'PASS', explanation_mode = 'MODEL'
            WHERE id = job;
        RAISE EXCEPTION 'API was allowed to issue a verdict';
    EXCEPTION WHEN insufficient_privilege THEN NULL;
    END;

    SET LOCAL ROLE archguard_agent;
    IF (SELECT traceparent FROM review_input WHERE review_id = job) IS DISTINCT FROM parent THEN
        RAISE EXCEPTION 'Trace context lost between API and worker';
    END IF;
    DELETE FROM review_input WHERE review_id = job;
    PERFORM assertion_id, chunk_id, expected_count FROM active_evidence LIMIT 0;
    IF has_any_column_privilege(current_user, 'document', 'SELECT')
       OR has_any_column_privilege(current_user, 'active_evidence', 'INSERT,UPDATE')
       OR has_table_privilege(current_user, 'active_evidence', 'DELETE') THEN
        RAISE EXCEPTION 'Excessive privileges for retrieval';
    END IF;
    BEGIN
        UPDATE assertion SET state = 'REJECTED' WHERE id = fact;
        RAISE EXCEPTION 'Agent was allowed to change a fact';
    EXCEPTION WHEN insufficient_privilege THEN NULL;
    END;
    BEGIN
        UPDATE review SET status = 'DONE' WHERE id = job;
        RAISE EXCEPTION 'Review completed without a verdict';
    EXCEPTION WHEN check_violation THEN NULL;
    END;
    UPDATE review SET status = 'RUNNING', attempt = 1, lease_until = now() + interval '30 seconds'
        WHERE id = job AND status = 'QUEUED';
    INSERT INTO step (review_id, ordinal, state) VALUES (job, 1, 'verify');
    INSERT INTO finding (projection_id, review_id, rule_id, file, line, outcome, reason)
        VALUES (team_rev, job, 'CDC-01', 'cdc/status.json', 1, 'VIOLATION', 'test')
        RETURNING id INTO issue;
    INSERT INTO finding_fact VALUES (team_rev, issue, fact);
    BEGIN
        INSERT INTO finding_fact VALUES (team_rev, issue, hidden_fact);
        RAISE EXCEPTION 'Cross-projection finding accepted';
    EXCEPTION WHEN foreign_key_violation THEN NULL;
    END;
    UPDATE review SET status = 'DONE', lease_until = NULL, verdict = 'BLOCK', explanation_mode = 'TEMPLATE'
        WHERE id = job AND status = 'RUNNING' AND attempt = 1;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Agent could not finish its review';
    END IF;
    INSERT INTO audit_event (project_id, review_id, actor_ref, action)
        VALUES (p, job, actor, 'review.completed');

    SET LOCAL ROLE archguard_ingest;
    BEGIN
        PERFORM verdict FROM review WHERE id = job;
        RAISE EXCEPTION 'Ingest was allowed to read reviews';
    EXCEPTION WHEN insufficient_privilege THEN NULL;
    END;

    IF EXISTS (SELECT FROM collectible_projection WHERE project_id=p)
       OR NOT EXISTS (SELECT FROM object_root WHERE key='check/other') THEN
        RAISE EXCEPTION 'Active projection or shared object at risk';
    END IF;
    UPDATE project SET active_snapshot_id=NULL WHERE id=p;
    UPDATE snapshot SET status='RETIRED', retired_at=now() WHERE id=snap;
    IF EXISTS (SELECT FROM collectible_projection WHERE projection_id=team_rev)
       OR NOT EXISTS (SELECT FROM collectible_projection WHERE projection_id=full_rev) THEN
        RAISE EXCEPTION 'An unexpired review must pin its projection';
    END IF;
    RESET ROLE;
    UPDATE review_session SET created_at=now()-interval '2 days', expires_at=now()-interval '1 day'
        WHERE id=session_key;
    IF NOT EXISTS (SELECT FROM collectible_projection WHERE projection_id=team_rev) THEN
        RAISE EXCEPTION 'Expired review still pins retired projection';
    END IF;
    UPDATE review SET status='QUEUED', verdict=NULL, explanation_mode=NULL WHERE id=job;
    IF EXISTS (SELECT FROM collectible_projection WHERE projection_id=team_rev) THEN
        RAISE EXCEPTION 'Queued review lost its projection';
    END IF;
    UPDATE review SET status='STALE' WHERE id=job;
    INSERT INTO snapshot (project_id, manifest_hash, rule_hash, model_version, status)
        VALUES (p, digest, digest, 'test', 'ACTIVE') RETURNING id INTO newer;
    INSERT INTO snapshot_projection VALUES (p, newer, team, team_rev);
    UPDATE project SET active_snapshot_id=newer WHERE id=p;
    IF EXISTS (SELECT FROM collectible_projection WHERE projection_id=team_rev) THEN
        RAISE EXCEPTION 'Reused TEAM projection considered disposable';
    END IF;
END
$check$;

ROLLBACK;
