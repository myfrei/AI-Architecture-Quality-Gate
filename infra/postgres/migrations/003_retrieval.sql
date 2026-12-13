-- Retrieval may inspect individual approved references, never the draft or object store.
CREATE VIEW active_evidence WITH (security_barrier = true) AS
SELECT p.id AS project_id, sc.label AS scope, sc.id AS scope_id, sp.projection_id,
       d.id AS document_id, d.doc_key, d.revision AS document_revision,
       c.id AS chunk_id, c.page, c.bbox, c.text_hash, c.extracted_text, c.crop_hash,
       a.id AS assertion_id, a.subject, a.predicate, a.object, a.qualifier,
       jsonb_array_length(b.manifest -> 'documents' -> d.doc_key -> 'rows') AS expected_count,
       (b.manifest -> 'documents' -> d.doc_key -> 'complete') = 'true'::jsonb AS exhaustive
FROM project p
JOIN snapshot s ON s.id = p.active_snapshot_id AND s.status = 'ACTIVE'
JOIN ingest_batch b ON b.project_id = p.id AND b.id = s.batch_id
JOIN snapshot_projection sp ON sp.snapshot_id = s.id
JOIN scope sc ON sc.id = sp.scope_id
JOIN chunk c ON c.projection_id = sp.projection_id
JOIN document d ON d.id = c.document_id
JOIN scope src ON src.id = d.scope_id
JOIN evidence e ON e.chunk_id = c.id AND e.projection_id = sp.projection_id
JOIN assertion a ON a.id = e.assertion_id AND a.state = 'APPROVED'
WHERE (sc.id = src.id OR (sc.label = 'FULL' AND src.label = 'TEAM'))
  AND b.manifest -> 'documents' -> d.doc_key ->> 'scope' = src.label
  AND b.manifest -> 'documents' -> d.doc_key ->> 'sha256' = d.sha256
  AND b.manifest -> 'documents' -> d.doc_key ->> 'revision' = d.revision::text;

REVOKE ALL ON active_evidence FROM PUBLIC;
GRANT SELECT ON active_evidence TO archguard_agent;
