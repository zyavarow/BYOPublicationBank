-- Papers > Library: the exact publication date, and supplementary material.
-- pub_date: the first time the paper was published (online or in print), from PubMed. pub_date_precision says how much of it is known:
-- 'day', 'month' or 'year' (a date known only to the month is stored as the 1st of that month, shown as "Mar 2024").
ALTER TABLE papers ADD COLUMN IF NOT EXISTS pub_date date;
ALTER TABLE papers ADD COLUMN IF NOT EXISTS pub_date_precision text;
ALTER TABLE papers ADD COLUMN IF NOT EXISTS pub_date_checked_at timestamptz;     -- PubMed was asked (so a paper without a date is not asked again)
ALTER TABLE papers ADD COLUMN IF NOT EXISTS supp_checked_at timestamptz;         -- PubMed Central was asked which supplementary files the paper has
ALTER TABLE papers ADD COLUMN IF NOT EXISTS supp_status text;                    -- 'listed' / 'none' (PMC shared the full article and it lists none) / 'unknown'

-- Supplementary material of a paper: files listed in PubMed Central (source 'pmc', with a link), or a supplement PDF that was uploaded with the
-- library and matched to its paper (source 'upload'; file_paper_id is that PDF's own row, which stays out of the bank).
CREATE TABLE IF NOT EXISTS paper_supplements (
    id serial PRIMARY KEY,
    org_id int NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    paper_id int NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
    source text NOT NULL CHECK (source IN ('pmc', 'upload')),
    label text NOT NULL,
    url text,
    file_paper_id int REFERENCES papers(id) ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (paper_id, source, label)
);
CREATE INDEX IF NOT EXISTS paper_supplements_org ON paper_supplements (org_id, paper_id);
