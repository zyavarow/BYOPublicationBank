-- In-app drafting: author outreach emails, newsletters and social posts, written with each organization's own "skills" (instruction files).
-- Only administrators and allowed reviewers draft. Every AI call is recorded in draft_usage so it counts toward the daily spending limit.

CREATE TABLE IF NOT EXISTS writing_skills (
    id serial PRIMARY KEY,
    org_id int NOT NULL,
    kind text NOT NULL CHECK (kind IN ('outreach', 'newsletter', 'social')),
    purpose text NOT NULL DEFAULT '',          -- for outreach: which purpose (see drafting_settings); '' otherwise
    name text NOT NULL,
    content text NOT NULL,
    filename text,
    uploaded_by int,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (org_id, kind, purpose)
);

CREATE TABLE IF NOT EXISTS drafting_settings (
    org_id int PRIMARY KEY,
    purposes jsonb NOT NULL                    -- [{key, label}] for the outreach purpose list
);

CREATE TABLE IF NOT EXISTS drafts (
    id serial PRIMARY KEY,
    org_id int NOT NULL,
    kind text NOT NULL CHECK (kind IN ('outreach', 'newsletter', 'social')),
    purpose text,
    paper_id int,
    request jsonb NOT NULL DEFAULT '{}',       -- what was asked for, and the instructions used (kept so revisions follow the same ones)
    result jsonb,                              -- the latest draft
    messages jsonb NOT NULL DEFAULT '[]',      -- the conversation with the AI, for revisions
    created_by int,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS drafts_org ON drafts (org_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS draft_usage (
    id serial PRIMARY KEY,
    org_id int NOT NULL,
    draft_id int,
    user_id int,
    model text,
    input_tokens int,
    output_tokens int,
    cost_usd numeric(10,5) NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS draft_usage_org ON draft_usage (org_id, created_at);
