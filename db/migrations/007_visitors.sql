-- 007_visitors.sql: visitor identity of ADR 0019. A public visitor is a random id from a signed
-- cookie (user_id 'v_<id>'); there is no email. Existing rows keep their email.
ALTER TABLE app.users ALTER COLUMN email DROP NOT NULL;

-- The link report counts questions and cost per link.
CREATE INDEX runs_link ON app.runs (link_id, quota_day) WHERE link_id IS NOT NULL;
