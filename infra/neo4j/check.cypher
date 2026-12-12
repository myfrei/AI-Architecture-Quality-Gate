SHOW INDEXES YIELD name, state, type, entityType, labelsOrTypes, properties, owningConstraint
WHERE state = 'ONLINE' AND type = 'RANGE' AND owningConstraint = name
  AND size(labelsOrTypes) = 1 AND name = 'ag_' + toLower(labelsOrTypes[0])
  AND (
    (entityType = 'NODE'
      AND labelsOrTypes[0] IN ['Service', 'Resource', 'Rule', 'Chunk']
      AND properties = ['project_id', 'scope_id', 'snapshot_id', 'key'])
    OR (entityType = 'RELATIONSHIP'
      AND labelsOrTypes[0] IN [
        'CAPTURED_BY', 'PUBLISHES', 'CONSUMED_BY', 'WRITES', 'OWNS', 'EXPOSES', 'APPLIES_TO'
      ]
      AND properties = ['project_id', 'scope_id', 'snapshot_id', 'assertion_id'])
    OR (entityType = 'RELATIONSHIP'
      AND labelsOrTypes = ['SUPPORTED_BY']
      AND properties = ['project_id', 'scope_id', 'snapshot_id', 'assertion_id', 'chunk_id'])
  )
RETURN CASE WHEN count(*) = 12 THEN 'ARCHGUARD_OK' ELSE 'NOT_READY' END AS readiness;
