-- Each organization can identify itself to PubMed with its own contact email (and, optionally, its own free NCBI API key, stored encrypted).
ALTER TABLE organizations ADD COLUMN IF NOT EXISTS ncbi_email text;
ALTER TABLE organizations ADD COLUMN IF NOT EXISTS ncbi_key_enc text;

-- New papers are always read automatically by the extraction already set up, up to a monthly limit the organization sets.
-- The limit starts at $0, so nothing is spent until an administrator chooses an amount.
ALTER TABLE alert_settings ALTER COLUMN monthly_cap SET DEFAULT 0;
ALTER TABLE alert_settings ALTER COLUMN extract_mode SET DEFAULT 'auto';
UPDATE alert_settings SET extract_mode = 'auto', monthly_cap = 0 WHERE monthly_cap = 20;
UPDATE alert_settings SET extract_mode = 'auto' WHERE extract_mode <> 'auto';
