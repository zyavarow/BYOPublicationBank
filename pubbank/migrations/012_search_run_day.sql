-- Which day a saved search runs: for weekly and every-2-weeks searches 0 = Monday ... 6 = Sunday; for monthly searches the day of the month (1-28).
-- Empty (the default, and every search saved before this) keeps the old rule: one period after the last run.
ALTER TABLE saved_searches ADD COLUMN IF NOT EXISTS run_day int CHECK (run_day BETWEEN 0 AND 28);
