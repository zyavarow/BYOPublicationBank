"""Switch an installation to database-side (pgvector) search, or check where it stands. Safe to repeat; spends no API money.
  .venv/Scripts/python.exe scripts/pgvector_setup.py              # set up the column, copy vectors, index large libraries, print a report
  .venv/Scripts/python.exe scripts/pgvector_setup.py --status     # report only, change nothing
  .venv/Scripts/python.exe scripts/pgvector_setup.py --force-index 29   # build the HNSW index for organization id 29 whatever its size
The web app does the same steps by itself at start-up (in the background), so this is for running them on purpose and watching the result.
Needs DATABASE_URL (from .env) to point at a database that has pgvector 0.7 or newer; elsewhere it says so and changes nothing.
"""
import argparse
import sys
from pathlib import Path

try:                                    # must come before the first database import (see scripts/ingest.py)
    import docling_parse.pdf_parsers    # noqa: F401
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402
load_dotenv(ROOT / ".env")

from pubbank import pgvec  # noqa: E402
from pubbank.db import connect  # noqa: E402


def report(conn):
    print("pgvector available:", pgvec.available(conn))
    if not pgvec.available(conn):
        return
    print(f"{'org':>5} {'passages':>9} {'with vector':>12} {'copied':>9}  index")
    for oid, slug in conn.execute("SELECT id, slug FROM organizations ORDER BY id").fetchall():
        n, e, v = conn.execute("SELECT count(*), count(embedding), count(embedding_v) FROM chunks WHERE org_id = %s", (oid,)).fetchone()
        idx = conn.execute("SELECT i.indisvalid FROM pg_class c JOIN pg_index i ON i.indexrelid = c.oid WHERE c.relname = %s", (pgvec.index_name(oid),)).fetchone()
        print(f"{oid:>5} {n:>9} {e:>12} {v:>9}  {'valid' if idx and idx[0] else 'BROKEN (will be rebuilt)' if idx else 'none'}  {slug}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--force-index", type=int, action="append", default=[])
    a = ap.parse_args()
    with connect() as conn:
        if not a.status:
            if not pgvec.ensure_schema(conn):
                print("This database cannot use pgvector (extension missing, version below 0.7, or no permission). Nothing changed.")
                sys.exit(2)
            for oid, slug in conn.execute("SELECT DISTINCT c.org_id, o.slug FROM chunks c JOIN organizations o ON o.id = c.org_id WHERE c.embedding IS NOT NULL ORDER BY 1").fetchall():
                n = pgvec.backfill(conn, oid, on_progress=lambda t, s=slug: print(f"  {s}: copied {t} vectors", end="\r"))
                print(f"{slug}: {n} vectors copied" + " " * 20)
                print("  index:", pgvec.ensure_index(oid, force=oid in a.force_index))
        report(conn)


if __name__ == "__main__":
    main()
