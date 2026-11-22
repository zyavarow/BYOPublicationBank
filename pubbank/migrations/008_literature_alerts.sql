-- Literature alerts: saved PubMed / preprint searches that run on a schedule and queue new papers for a person to approve.
-- No foreign keys on purpose (same as the other tables): removing an organization or person is done by the owner's deletion step.

-- A member can be allowed to approve new papers without becoming an administrator.
ALTER TABLE memberships ADD COLUMN IF NOT EXISTS can_review boolean NOT NULL DEFAULT false;

-- bioRxiv / medRxiv papers are labelled as preprints (not peer reviewed) wherever the paper appears.
ALTER TABLE papers ADD COLUMN IF NOT EXISTS is_preprint boolean NOT NULL DEFAULT false;

-- One row per organization: how new papers are read, the monthly spending limit, and the timezone that "8:00 a.m." means.
CREATE TABLE IF NOT EXISTS alert_settings (
    org_id int PRIMARY KEY,
    extract_mode text NOT NULL DEFAULT 'wait' CHECK (extract_mode IN ('wait', 'auto')),
    monthly_cap numeric(10,2) NOT NULL DEFAULT 20,
    timezone text NOT NULL DEFAULT 'UTC',
    cap_notice_month text,
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS saved_searches (
    id serial PRIMARY KEY,
    org_id int NOT NULL,
    name text NOT NULL,
    query text NOT NULL,
    frequency text NOT NULL CHECK (frequency IN ('daily', 'weekly', 'biweekly', 'monthly')),
    run_hour int NOT NULL DEFAULT 8 CHECK (run_hour BETWEEN 0 AND 23),
    start_date date NOT NULL,
    searched_through date NOT NULL,          -- everything added to PubMed up to this day has been looked at
    include_preprints boolean NOT NULL DEFAULT false,
    email_if_empty boolean NOT NULL DEFAULT false,
    recipients jsonb NOT NULL DEFAULT '[]',  -- user ids of the people who are emailed
    active boolean NOT NULL DEFAULT true,
    next_due_at timestamptz,
    last_run_at timestamptz,
    last_status text,
    last_mail_error text,
    created_by int,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS saved_searches_due ON saved_searches (next_due_at) WHERE active;

-- Every paper a search has found. 'pending' waits for a reviewer; a rejected paper is remembered so it never comes back.
CREATE TABLE IF NOT EXISTS search_hits (
    id bigserial PRIMARY KEY,
    org_id int NOT NULL,
    search_id int NOT NULL,
    hit_key text NOT NULL,                   -- 'pmid:123' or 'doi:10.xxxx/...'
    title text,
    is_preprint boolean NOT NULL DEFAULT false,
    text_hint text,                          -- 'pmc' (PubMed Central may hold the full text), 'abstract' or 'preprint'
    possible_dup text,                       -- a note when the title closely matches a paper already in the library
    rec jsonb NOT NULL,                      -- the metadata and abstract, used to add the paper without asking PubMed again
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'importing', 'added', 'failed', 'rejected')),
    error text,
    paper_id int,
    found_at timestamptz NOT NULL DEFAULT now(),
    notified_at timestamptz,
    decided_at timestamptz,
    decided_by int,
    claimed_at timestamptz,
    UNIQUE (org_id, hit_key)
);
CREATE INDEX IF NOT EXISTS search_hits_org_status ON search_hits (org_id, status);

-- Reading runs started for alert papers, so the monthly spending limit can add them up.
CREATE TABLE IF NOT EXISTS alert_extractions (
    id serial PRIMARY KEY,
    org_id int NOT NULL,
    run_id int NOT NULL,
    est_usd numeric(10,4) NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS alert_extractions_org ON alert_extractions (org_id, created_at);
