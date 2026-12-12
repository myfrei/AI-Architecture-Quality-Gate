CREATE CONSTRAINT ag_service IF NOT EXISTS FOR (n:Service)
REQUIRE (n.project_id, n.scope_id, n.snapshot_id, n.key) IS UNIQUE;

CREATE CONSTRAINT ag_resource IF NOT EXISTS FOR (n:Resource)
REQUIRE (n.project_id, n.scope_id, n.snapshot_id, n.key) IS UNIQUE;

CREATE CONSTRAINT ag_rule IF NOT EXISTS FOR (n:Rule)
REQUIRE (n.project_id, n.scope_id, n.snapshot_id, n.key) IS UNIQUE;

CREATE CONSTRAINT ag_chunk IF NOT EXISTS FOR (n:Chunk)
REQUIRE (n.project_id, n.scope_id, n.snapshot_id, n.key) IS UNIQUE;

CREATE CONSTRAINT ag_captured_by IF NOT EXISTS FOR ()-[r:CAPTURED_BY]-()
REQUIRE (r.project_id, r.scope_id, r.snapshot_id, r.assertion_id) IS UNIQUE;

CREATE CONSTRAINT ag_publishes IF NOT EXISTS FOR ()-[r:PUBLISHES]-()
REQUIRE (r.project_id, r.scope_id, r.snapshot_id, r.assertion_id) IS UNIQUE;

CREATE CONSTRAINT ag_consumed_by IF NOT EXISTS FOR ()-[r:CONSUMED_BY]-()
REQUIRE (r.project_id, r.scope_id, r.snapshot_id, r.assertion_id) IS UNIQUE;

CREATE CONSTRAINT ag_writes IF NOT EXISTS FOR ()-[r:WRITES]-()
REQUIRE (r.project_id, r.scope_id, r.snapshot_id, r.assertion_id) IS UNIQUE;

CREATE CONSTRAINT ag_owns IF NOT EXISTS FOR ()-[r:OWNS]-()
REQUIRE (r.project_id, r.scope_id, r.snapshot_id, r.assertion_id) IS UNIQUE;

CREATE CONSTRAINT ag_exposes IF NOT EXISTS FOR ()-[r:EXPOSES]-()
REQUIRE (r.project_id, r.scope_id, r.snapshot_id, r.assertion_id) IS UNIQUE;

CREATE CONSTRAINT ag_applies_to IF NOT EXISTS FOR ()-[r:APPLIES_TO]-()
REQUIRE (r.project_id, r.scope_id, r.snapshot_id, r.assertion_id) IS UNIQUE;

CREATE CONSTRAINT ag_supported_by IF NOT EXISTS FOR ()-[r:SUPPORTED_BY]-()
REQUIRE (r.project_id, r.scope_id, r.snapshot_id, r.assertion_id, r.chunk_id) IS UNIQUE;

CALL db.awaitIndexes(120);
