-- Which version of BYO Publication Bank a feedback note was sent from (pubbank/version.py), and the exact code (short commit id).
ALTER TABLE site_feedback ADD COLUMN IF NOT EXISTS app_version text;
ALTER TABLE site_feedback ADD COLUMN IF NOT EXISTS code_id text;
