-- The last time the beta allowlist was checked against the owner's calendar invite (one row), and the addresses on that invite then,
-- so the Access page can show who has since left the invite. Nothing is ever removed from the allowlist automatically.
CREATE TABLE IF NOT EXISTS allowlist_sync (
    id int PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    last_run_at timestamptz,
    ok boolean NOT NULL DEFAULT false,
    message text NOT NULL DEFAULT '',
    found int NOT NULL DEFAULT 0,
    added int NOT NULL DEFAULT 0,
    invite_emails text[] NOT NULL DEFAULT '{}'
);
