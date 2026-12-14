#!/bin/sh
set -eu

cd /opt/sql
case "$1" in
    init|check) mode="$1" ;;
    *) exit 2 ;;
esac
PGPASSWORD=$(cat /run/secrets/pg_admin)
AG_API=$(cat /run/secrets/pg_api)
AG_INGEST=$(cat /run/secrets/pg_ingest)
AG_AGENT=$(cat /run/secrets/pg_agent)
export PGPASSWORD AG_API AG_INGEST AG_AGENT

# Build a psql control file containing only verified filenames and checksums.
plan=$(mktemp)
trap 'rm -f "$plan"' EXIT
cat > "$plan" <<'SQL'
SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '60s';
SET LOCAL client_min_messages = warning;
DO $$ BEGIN PERFORM pg_advisory_xact_lock(487301); END $$;
SQL
if [ "$mode" = init ]; then
    printf '%s\n' '\i /opt/sql/roles.sql' >> "$plan"
fi
echo 'SET LOCAL search_path = archguard, pg_catalog;' >> "$plan"
echo 'SELECT NOT EXISTS (SELECT FROM schema_migration) AS clean_install \gset' >> "$plan"
version=0
for file in migrations/*.sql; do
    version=$((version + 1))
    name=$(basename "$file")
    printf '%s\n' "$name" | grep -Eq "^$(printf '%03d' "$version")_[a-z0-9_]+\.sql$" || {
        echo "Expected consecutive NNN_name.sql migration files" >&2
        exit 1
    }
    checksum=$(sha256sum "$file")
    hash=${checksum%% *}
    cat >> "$plan" <<SQL
SELECT NOT EXISTS (SELECT FROM schema_migration WHERE version = $version) AS pending \\gset
\\if :pending
SQL
    if [ "$mode" = init ]; then
        cat >> "$plan" <<SQL
\\i /opt/sql/$file
INSERT INTO schema_migration (version, filename, sha256) VALUES ($version, '$name', '$hash');
SQL
    fi
    cat >> "$plan" <<SQL
\\endif
DO \$\$ BEGIN
    IF NOT EXISTS (SELECT FROM schema_migration
                   WHERE version = $version AND filename = '$name' AND sha256 = '$hash') THEN
        RAISE EXCEPTION 'Missing or modified migration: $name';
    END IF;
END \$\$;
SQL
done
cat >> "$plan" <<SQL
DO \$\$ BEGIN
    IF (SELECT count(*) FROM schema_migration) <> $version THEN
        RAISE EXCEPTION 'Unrecognized migrations in database';
    END IF;
END \$\$;
SQL
psql -Xq -v ON_ERROR_STOP=1 --single-transaction -f "$plan"
psql -Xq -v ON_ERROR_STOP=1 -f check.sql
for role in api agent ingest; do
    password=$(cat "/run/secrets/pg_$role")
    PGPASSWORD="$password" psql -Xq -v ON_ERROR_STOP=1 -U "archguard_$role" \
        -c 'SELECT id FROM archguard.project LIMIT 0' >/dev/null
done
echo 'PostgreSQL: OK'
