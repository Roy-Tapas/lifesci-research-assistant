-- 006_budgets.sql: G3 limits of ADR 0019. Two pools (public, links) with their own daily counts and
-- spend caps, per-subject counts (visitor, network, link), recruiter links, and the accounting
-- fields on runs. Existing data is kept: app.usage and app.usage_global stay where they are (no
-- longer written) and their rows are copied into the new tables.

-- Settings: one row, every limit changeable with an UPDATE and no deployment.
ALTER TABLE app.controls
    ADD COLUMN public_visitor_limit   integer       NOT NULL DEFAULT 5   CHECK (public_visitor_limit >= 0),
    ADD COLUMN public_network_limit   integer       NOT NULL DEFAULT 10  CHECK (public_network_limit >= 0),
    ADD COLUMN public_daily_limit     integer       NOT NULL DEFAULT 25  CHECK (public_daily_limit >= 0),
    ADD COLUMN public_cap_usd         numeric(10,4) NOT NULL DEFAULT 5   CHECK (public_cap_usd >= 0),
    ADD COLUMN links_daily_limit      integer       NOT NULL DEFAULT 30  CHECK (links_daily_limit >= 0),
    ADD COLUMN links_cap_usd          numeric(10,4) NOT NULL DEFAULT 5   CHECK (links_cap_usd >= 0),
    ADD COLUMN run_reserve_usd        numeric(10,4) NOT NULL DEFAULT 0.5 CHECK (run_reserve_usd >= 0),
    ADD COLUMN max_inflight_runs      integer       NOT NULL DEFAULT 3   CHECK (max_inflight_runs >= 0),
    ADD COLUMN max_inflight_public    integer       NOT NULL DEFAULT 2   CHECK (max_inflight_public >= 0),
    ADD COLUMN refund_blocked_max     integer       NOT NULL DEFAULT 2   CHECK (refund_blocked_max >= 0),
    ADD COLUMN abandon_after_seconds  integer       NOT NULL DEFAULT 600 CHECK (abandon_after_seconds > 0),
    ADD COLUMN retention_days         integer       NOT NULL DEFAULT 7   CHECK (retention_days > 0);

-- Recruiter links, one per company. The secret is stored as a hash only. Redemption comes later.
CREATE TABLE app.access_links (
    link_id        uuid          PRIMARY KEY,
    label          text          NOT NULL UNIQUE CHECK (char_length(label) BETWEEN 1 AND 100),
    secret_sha256  text          NOT NULL CHECK (secret_sha256 ~ '^[0-9a-f]{64}$'),
    daily_limit    integer       NOT NULL DEFAULT 10 CHECK (daily_limit >= 0),
    expires_at     timestamptz   NOT NULL,
    revoked        boolean       NOT NULL DEFAULT false,
    created_at     timestamptz   NOT NULL DEFAULT now()
);

-- Questions per pool per UTC day. The pool never borrows from the other.
CREATE TABLE app.pool_usage (
    pool       text    NOT NULL CHECK (pool IN ('public', 'links')),
    day        date    NOT NULL,
    questions  integer NOT NULL DEFAULT 0 CHECK (questions >= 0),
    PRIMARY KEY (pool, day)
);

-- Questions per visitor, network or link per UTC day, and the G6/G7 refunds given that day.
-- No foreign keys: a network is only a keyed hash, and rows are deleted by day.
CREATE TABLE app.subject_usage (
    kind             text    NOT NULL CHECK (kind IN ('visitor', 'network', 'link')),
    subject          text    NOT NULL CHECK (char_length(subject) BETWEEN 1 AND 255),
    day              date    NOT NULL,
    questions        integer NOT NULL DEFAULT 0 CHECK (questions >= 0),
    refunds_blocked  integer NOT NULL DEFAULT 0 CHECK (refunds_blocked >= 0),
    PRIMARY KEY (kind, subject, day)
);

-- Spend per pool per UTC day: the reserve of runs in flight and the cost of finished ones.
CREATE TABLE app.spend (
    pool          text          NOT NULL CHECK (pool IN ('public', 'links')),
    day           date          NOT NULL,
    reserved_usd  numeric(12,6) NOT NULL DEFAULT 0 CHECK (reserved_usd >= 0),
    spent_usd     numeric(12,6) NOT NULL DEFAULT 0 CHECK (spent_usd >= 0),
    PRIMARY KEY (pool, day)
);

-- Accounting on each run. Existing runs are treated as already settled (they reserved nothing).
ALTER TABLE app.runs
    ADD COLUMN pool          text          NOT NULL DEFAULT 'public' CHECK (pool IN ('public', 'links')),
    ADD COLUMN link_id       uuid          REFERENCES app.access_links (link_id),
    ADD COLUMN network_hash  text,
    ADD COLUMN quota_day     date,
    ADD COLUMN reserved_usd  numeric(12,6) NOT NULL DEFAULT 0 CHECK (reserved_usd >= 0),
    ADD COLUMN settled_at    timestamptz,
    ADD COLUMN refund_kind   text          CHECK (refund_kind IN ('system_error', 'blocked')),
    ADD CONSTRAINT runs_link_pool CHECK ((pool = 'links') = (link_id IS NOT NULL));

UPDATE app.runs
   SET quota_day  = (created_at AT TIME ZONE 'utc')::date,
       settled_at = coalesce(finished_at, created_at);

-- Keep the existing counts.
INSERT INTO app.pool_usage (pool, day, questions)
SELECT 'public', day, questions FROM app.usage_global;
INSERT INTO app.subject_usage (kind, subject, day, questions)
SELECT 'visitor', user_id, day, questions FROM app.usage;

-- The sweep looks for runs that are neither finished nor settled.
CREATE INDEX runs_unsettled ON app.runs (status, created_at) WHERE settled_at IS NULL;
