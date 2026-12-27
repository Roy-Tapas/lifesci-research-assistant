-- 008_retention.sql: how long the application keeps a network hash (ADR 0019: 2 days). A setting,
-- like every other number, so it changes with an UPDATE and no deployment.
ALTER TABLE app.controls
    ADD COLUMN network_hash_days integer NOT NULL DEFAULT 2 CHECK (network_hash_days > 0);
