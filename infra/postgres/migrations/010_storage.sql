-- Age from retirement, not creation. Existing installations get the full grace period.
ALTER TABLE snapshot ADD COLUMN retired_at timestamptz;
UPDATE snapshot SET retired_at = clock_timestamp() WHERE status = 'RETIRED';
GRANT UPDATE (retired_at) ON snapshot TO archguard_ingest;

-- Register fresh IDs before the first remote write. Failure, cancellation or loss
-- of the publisher leaves a recoverable record, never an inferred graph ID.
CREATE TABLE index_stage (
    projection_id uuid PRIMARY KEY,
    project_id text NOT NULL,
    scope_id uuid NOT NULL,
    snapshot_id uuid NOT NULL,
    started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (project_id, scope_id) REFERENCES scope (project_id, id),
    FOREIGN KEY (project_id, snapshot_id) REFERENCES snapshot (project_id, id)
);

-- SQL evidence stays immutable. No marker means that both indexes are present.
CREATE TABLE index_eviction (
    projection_id uuid PRIMARY KEY REFERENCES projection,
    state text NOT NULL CHECK (state IN ('PURGING', 'COLD', 'RESTORING'))
);
GRANT SELECT, INSERT, DELETE ON index_stage, index_eviction TO archguard_ingest;
GRANT UPDATE (state) ON index_eviction TO archguard_ingest;

-- The publisher does not need access to individual reviews or API drafts.
CREATE VIEW collectible_projection WITH (security_barrier = true) AS
SELECT sp.project_id, sp.scope_id, sp.projection_id, max(s.retired_at) AS retired_at
FROM snapshot_projection sp JOIN snapshot s ON s.id = sp.snapshot_id
JOIN project p ON p.id = sp.project_id
WHERE NOT EXISTS (
    SELECT 1 FROM review r JOIN review_session rs ON r.session_id = rs.id
    WHERE r.projection_id = sp.projection_id
      AND (r.status IN ('QUEUED', 'RUNNING') OR rs.expires_at > statement_timestamp())
)
GROUP BY sp.project_id, sp.scope_id, sp.projection_id
HAVING bool_and(s.status = 'RETIRED' AND s.retired_at IS NOT NULL
                AND s.id IS DISTINCT FROM p.active_snapshot_id);

CREATE VIEW object_root WITH (security_barrier = true) AS
SELECT sha256::text AS key FROM document
UNION SELECT object_key FROM document
UNION SELECT crop_hash::text FROM chunk WHERE crop_hash IS NOT NULL
UNION SELECT crop_hash::text FROM import_candidate
UNION SELECT d.value->>'sha256'
    FROM ingest_batch b, LATERAL jsonb_each(b.manifest->'documents') d
UNION SELECT item.value->>'crop_hash'
    FROM ingest_batch b, LATERAL jsonb_each(b.manifest->'documents') d,
    LATERAL jsonb_array_elements(d.value->'rows') item;
GRANT SELECT ON collectible_projection, object_root TO archguard_ingest;
