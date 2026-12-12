\getenv api_password AG_API
\getenv ingest_password AG_INGEST
\getenv agent_password AG_AGENT

REVOKE ALL ON DATABASE archguard FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
CREATE SCHEMA IF NOT EXISTS archguard;
REVOKE ALL ON SCHEMA archguard FROM PUBLIC;

SELECT NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'archguard_api') AS need_api,
       NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'archguard_ingest') AS need_ingest,
       NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'archguard_agent') AS need_agent \gset
\if :need_api
    CREATE ROLE archguard_api LOGIN PASSWORD :'api_password';
\endif
\if :need_ingest
    CREATE ROLE archguard_ingest LOGIN PASSWORD :'ingest_password';
\endif
\if :need_agent
    CREATE ROLE archguard_agent LOGIN PASSWORD :'agent_password';
\endif
GRANT CONNECT ON DATABASE archguard TO archguard_api, archguard_ingest, archguard_agent;

CREATE TABLE IF NOT EXISTS archguard.schema_migration (
    version integer PRIMARY KEY CHECK (version > 0),
    filename text UNIQUE NOT NULL,
    sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    applied_at timestamptz NOT NULL DEFAULT now()
);
