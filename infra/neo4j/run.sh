#!/bin/bash
set -euo pipefail

auth=$(cat /run/auth/neo4j)
export NEO4J_USERNAME=neo4j NEO4J_PASSWORD="${auth#neo4j/}"
shell=(cypher-shell --non-interactive --format plain -a bolt://127.0.0.1:7687 -d neo4j)
case "$1" in
    init) "${shell[@]}" -f /opt/schema/constraints.cypher ;;
    check) ;;
    *) exit 2 ;;
esac
"${shell[@]}" -f /opt/schema/check.cypher | grep -Eq '^"?ARCHGUARD_OK"?$'
echo "Neo4j: OK"
