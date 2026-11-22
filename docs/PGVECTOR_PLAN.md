# Plan: moving search vectors into the database (pgvector)

Status: **code written (approved Nov 2026), not yet tested against a real pgvector database.** The laptop cannot run pgvector, so the database-side path
has not been exercised yet; the fallback (the old in-memory search) was re-tested and is unchanged. Next step: run it on the Railway Test environment (see "Testing on Railway Test").

## As built (differences from the first draft below)

- **No numbered .sql migration.** `pubbank/pgvec.py` `ensure_schema()` runs at every start-up (called from `app/main.py`): it creates the extension and the
  `chunks.embedding_v halfvec(384)` column only where the database offers pgvector 0.7+. A migration file would have been recorded as "done" on installs without pgvector and never run again after a move.
- **Stored as halfvec** (half the size of the old arrays). The old `embedding real[]` column stays as the fallback and the backup; new vectors are written to both.
- **Each large organization gets its own HNSW index** (a "partial index", `chunks_hnsw_org<id>`, only that organization's rows), built without blocking writes, once it has
  50,000 passages with vectors (about 1,500 papers; change with `PUBBANK_HNSW_MIN`). Smaller organizations are searched exactly, no index. Queries always filter on `org_id`.
- **A chosen set of papers** (the paper filter) is compared exactly over just those passages, so filters never lose results to the approximate index.
- **Catch-up in the background:** at start-up, older vectors are copied into the new column and large libraries indexed in a background thread. Until an organization's copy is complete, its searches keep using the in-memory path.
- **Safety:** any database-side error falls back to the in-memory search for a minute. `PUBBANK_VECTOR=python` forces the old path (the rollback switch).
- **Files:** `pubbank/pgvec.py` (new), `pubbank/search.py` (`vector_search`), `pubbank/index.py` (dual write, post-build step), `app/main.py` (start-up), `scripts/pgvector_setup.py` (run/inspect by hand).

## Testing on Railway Test

1. Use a Postgres service with pgvector (0.7 or newer; 0.8 preferred) and load the Test data. Deploy this code.
2. `.venv/Scripts/python.exe scripts/pgvector_setup.py` (with the Test `DATABASE_URL` in your terminal): expect "vectors copied", then a table with `copied` = `with vector`.
3. Compare results old vs new on the gold questions (`scripts/eval_retrieval.py`) and run `scripts/check_org_isolation.py --per-org 10`.
4. For the large library: run `scripts/pgvector_setup.py` and watch the index build (it needs database memory; the 0.5 GB database service is too small; set `PUBBANK_HNSW_MEM` only if the server has that memory to spare). Then check a question's search time and the web service memory.
5. Rollback if anything looks wrong: set `PUBBANK_VECTOR=python` and redeploy.

## The original draft follows

## Why

Today each question loads every passage vector of the organization into the web server's memory (`pubbank/search.py`, `_vectors`) and compares them in Python.
That is fine up to a few thousand papers, but for an organization with about 10,000 papers (about 335,000 passages) it means:
- about 500 MB of extra memory in the web service, so a 2 GB service instead of 1 GB;
- a slow reload of all vectors after every restart, deploy, or import (the cache is rebuilt when the passage count changes);
- no real room to grow beyond roughly 20,000–30,000 papers.

With pgvector the database finds the closest passages itself. The web service keeps no vectors, nothing reloads, and search stays fast at millions of passages.
Dollar savings are small; the point is reliability and headroom.

## What changes (plain language)

1. **A new database service with pgvector** on Railway (Railway offers a Postgres template that includes it). Check its pgvector version first (we want 0.8 or newer for filtered searches).
2. **A new numbered migration** that, only if pgvector is available, adds a `vector(384)` column to `chunks`, copies the existing arrays into it, and builds an index.
   Installations without pgvector (this laptop) keep working: the migration skips itself and search falls back to today's Python method.
3. **`pubbank/search.py`:** `vector_search` asks the database for the closest passages of this organization (`WHERE org_id = ...`, optional paper filter, `ORDER BY` distance, `LIMIT`) instead of using the in-memory table. The old Python path stays as the fallback.
4. **`pubbank/index.py`:** writes each new vector into both columns until the switch is proven, then only the new one.
5. **Organization isolation:** the new query keeps the `org_id` filter. `scripts/check_org_isolation.py` (already written) is run before and after.

## Design choices to confirm

- **Index type.** Libraries up to a few tens of thousands of passages can be searched exactly (no approximate index), which is fast enough and gives exactly today's results.
  For the 10,000-paper library an approximate index (HNSW) is needed. With many organizations in one table, a filtered approximate search can return too few results unless the database is told to keep looking
  (pgvector's `hnsw.iterative_scan`, version 0.8+). Plan: HNSW with iterative scan, and compare its results against the exact search on the gold questions before trusting it.
- **Memory while building the index.** Building an HNSW index on 335,000 vectors needs about 1–2 GB of database memory for a while; the 0.5 GB database service is too small for that step only.
- **Storage.** The index adds roughly the size of the vectors again (about 0.5–1 GB for the large library): still well under a dollar a month at Railway's volume price (check current prices).

## Steps and time (about 1.5–2 working days of work)

| # | Step | Time |
|---|---|---|
| 1 | Confirm Railway's pgvector template and version; create the extension on the Test environment | 1 hour |
| 2 | Migration + fallback detection + `search.py` + `index.py` changes | about 1 day |
| 3 | Test on Railway Test (laptop cannot run pgvector): same results as the old path on the gold questions, isolation test, speed and memory measurements | about half a day |
| 4 | Production: new database service, load backup, run migration, switch, watch | 1–2 hours |

Separate from the work above: creating the vectors for 10,000 papers takes hours of computing (one time, runs in the background; I have not measured the speed with your embedding code). pgvector does not change that.

## How we know it worked

- Same top passages as the old method on the 20–30 gold questions (small differences allowed only with the approximate index; any large difference blocks the switch).
- `scripts/check_org_isolation.py` reports no leaks.
- Web service memory stays around 300–400 MB with the large library loaded; first question after a restart is as fast as any other.

## Rollback

The old `real[]` column stays until the new path has run cleanly for a while. Switching back is one setting plus a redeploy.

## Not in this plan

Moving the owner-run installs to the Docker deployment; any change to Claude API use or costs.
