-- Bootstraps the metadata database on the first start of the Postgres container.
--
-- Runs once, as the superuser, through the image's docker-entrypoint-initdb.d hook.
-- Passwords are read from the container environment with psql's \getenv, so no
-- secret is stored in this file. Table-level grants are added by the Alembic
-- migrations that create the tables; this script only sets up the extension,
-- the roles, database-level access and the ShopFlow source schema.

\set ON_ERROR_STOP on

\getenv api_password DATAPULSE_DB_API_PASSWORD
\getenv agent_password DATAPULSE_DB_AGENT_PASSWORD
\getenv executor_password DATAPULSE_DB_EXECUTOR_PASSWORD
\getenv pipeline_password DATAPULSE_DB_PIPELINE_PASSWORD
\getenv simulator_password DATAPULSE_DB_SIMULATOR_PASSWORD

\if :{?api_password}
\else
  \warn 'DATAPULSE_DB_API_PASSWORD is not set'
  \quit 1
\endif
\if :{?agent_password}
\else
  \warn 'DATAPULSE_DB_AGENT_PASSWORD is not set'
  \quit 1
\endif
\if :{?executor_password}
\else
  \warn 'DATAPULSE_DB_EXECUTOR_PASSWORD is not set'
  \quit 1
\endif
\if :{?pipeline_password}
\else
  \warn 'DATAPULSE_DB_PIPELINE_PASSWORD is not set'
  \quit 1
\endif
\if :{?simulator_password}
\else
  \warn 'DATAPULSE_DB_SIMULATOR_PASSWORD is not set'
  \quit 1
\endif

-- Vector search for the knowledge base (embeddings live next to the metadata).
CREATE EXTENSION IF NOT EXISTS vector;

-- One login role per component, each with the minimum privileges it needs.
CREATE ROLE datapulse_api LOGIN PASSWORD :'api_password';
CREATE ROLE datapulse_agent LOGIN PASSWORD :'agent_password';
CREATE ROLE datapulse_executor LOGIN PASSWORD :'executor_password';
CREATE ROLE datapulse_pipeline LOGIN PASSWORD :'pipeline_password';
CREATE ROLE datapulse_simulator LOGIN PASSWORD :'simulator_password';

COMMENT ON ROLE datapulse_api IS 'API backend: CRUD on metadata, append-only on audit_log';
COMMENT ON ROLE datapulse_agent IS 'AI agents: read-only on the metadata their tools need';
COMMENT ON ROLE datapulse_executor IS 'Executor: applies approved remediation plans and writes audit_log';
COMMENT ON ROLE datapulse_pipeline IS 'Pipelines: writes runs, profiles, check results and lineage';
COMMENT ON ROLE datapulse_simulator IS 'Simulator: plays the ShopFlow application and owns its source schema';

-- Agents can never write, even if a grant is added by mistake, and their
-- queries are bounded in time.
ALTER ROLE datapulse_agent SET default_transaction_read_only = on;
ALTER ROLE datapulse_agent SET statement_timeout = '30s';

-- Only the application roles may connect, and nobody but the owner creates objects.
REVOKE ALL ON DATABASE datapulse FROM PUBLIC;
GRANT CONNECT ON DATABASE datapulse
  TO datapulse_api, datapulse_agent, datapulse_executor, datapulse_pipeline, datapulse_simulator;

REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public
  TO datapulse_api, datapulse_agent, datapulse_executor, datapulse_pipeline;

-- ShopFlow source system. The simulator owns the schema (fault scenarios alter its
-- tables), ingestion pipelines may only read it, and no other role can see it.
-- The simulator gets no access to the metadata tables in `public`.
CREATE SCHEMA shopflow_src AUTHORIZATION datapulse_simulator;
GRANT USAGE ON SCHEMA shopflow_src TO datapulse_pipeline;
ALTER DEFAULT PRIVILEGES FOR ROLE datapulse_simulator IN SCHEMA shopflow_src
  GRANT SELECT ON TABLES TO datapulse_pipeline;

-- Backing store of the simulated ShopFlow payments API. Only the simulator can see
-- it: pipelines must read payments through the REST API, like a third-party source.
CREATE SCHEMA shopflow_api AUTHORIZATION datapulse_simulator;
