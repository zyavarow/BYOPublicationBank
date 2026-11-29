-- One combined email ("digest") per person, at one time of day the organization chooses, instead of one email per saved search.
ALTER TABLE alert_settings ADD COLUMN IF NOT EXISTS digest_hour int NOT NULL DEFAULT 8 CHECK (digest_hour BETWEEN 0 AND 23);
ALTER TABLE alert_settings ADD COLUMN IF NOT EXISTS next_digest_at timestamptz;
ALTER TABLE alert_settings ADD COLUMN IF NOT EXISTS last_digest_at timestamptz;
ALTER TABLE alert_settings ADD COLUMN IF NOT EXISTS last_digest_status text;

-- Optional weekly reminder about papers that have waited more than a week without review; and what the last check found (for "nothing new" lines).
ALTER TABLE saved_searches ADD COLUMN IF NOT EXISTS remind_unreviewed boolean NOT NULL DEFAULT false;
ALTER TABLE saved_searches ADD COLUMN IF NOT EXISTS last_reminded_at timestamptz;
ALTER TABLE saved_searches ADD COLUMN IF NOT EXISTS last_found int;
