-- 009_app_roles.sql: two limited login roles, so no running service uses the owner login.
--
--   lifesci_api     the API service and its operator and maintenance jobs. Reads and writes the
--                   app schema (the audit table is append-only) and only READS knowledge. It owns
--                   nothing, cannot create or change a table, cannot truncate, and cannot edit
--                   papers or passages.
--   lifesci_ingest  the ingestion job. Reads and writes knowledge only (papers, passages,
--                   synonyms, rejections). It has no access to app at all and no DDL.
--
-- The owner login is used only by the migration job (ADR 0009, ADR 0020). No password is set here:
-- `python -m retrieval.provision --secret-manager` sets one inside the migration job and stores
-- the connection URL in Secret Manager. Roles belong to the whole server and tests run this file
-- in many throwaway databases, so everything below can be repeated.

DO $$
DECLARE
    r text;
BEGIN
    FOREACH r IN ARRAY ARRAY['lifesci_api', 'lifesci_ingest'] LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
            EXECUTE format(
                'CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION', r);
        END IF;
        EXECUTE format('GRANT CONNECT ON DATABASE %I TO %I', current_database(), r);
    END LOOP;
END
$$;

-- No role below may create objects anywhere.
REVOKE CREATE ON SCHEMA public, app, knowledge FROM lifesci_api, lifesci_ingest;
GRANT USAGE ON SCHEMA public TO lifesci_api, lifesci_ingest;  -- the vector and bm25 operators

-- ---------------------------------------------------------------- lifesci_api
REVOKE ALL ON ALL TABLES IN SCHEMA app FROM lifesci_api;
REVOKE ALL ON ALL TABLES IN SCHEMA knowledge FROM lifesci_api;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA knowledge FROM lifesci_api;

GRANT USAGE ON SCHEMA app, knowledge TO lifesci_api;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA app TO lifesci_api;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA app TO lifesci_api;
-- The audit trail is append-only for the application.
REVOKE UPDATE, DELETE ON app.audit FROM lifesci_api;
-- Passages, documents and synonyms: read only.
GRANT SELECT ON ALL TABLES IN SCHEMA knowledge TO lifesci_api;

-- Tables a later migration adds (it runs as the owner) get the same treatment. A later table that
-- must be append-only needs its own REVOKE in the migration that creates it.
ALTER DEFAULT PRIVILEGES IN SCHEMA app GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO lifesci_api;
ALTER DEFAULT PRIVILEGES IN SCHEMA app GRANT USAGE, SELECT ON SEQUENCES TO lifesci_api;
ALTER DEFAULT PRIVILEGES IN SCHEMA knowledge GRANT SELECT ON TABLES TO lifesci_api;

-- ---------------------------------------------------------------- lifesci_ingest
REVOKE ALL ON SCHEMA app FROM lifesci_ingest;
REVOKE ALL ON ALL TABLES IN SCHEMA app FROM lifesci_ingest;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA app FROM lifesci_ingest;

GRANT USAGE ON SCHEMA knowledge TO lifesci_ingest;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA knowledge TO lifesci_ingest;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA knowledge TO lifesci_ingest;
ALTER DEFAULT PRIVILEGES IN SCHEMA knowledge GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO lifesci_ingest;
ALTER DEFAULT PRIVILEGES IN SCHEMA knowledge GRANT USAGE, SELECT ON SEQUENCES TO lifesci_ingest;
