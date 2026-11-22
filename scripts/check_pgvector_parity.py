"""Checks that database-side (pgvector) search finds the same passages as the in-memory exact search. Read-only except --with-index; no API money.

For random passages of one organization it compares the database's top results with an exact in-memory comparison (the old method), with and without
a chosen set of papers, and reports how much they agree and how long each takes. It can also build the organization's HNSW index (--with-index)
and check that the database really uses it.
  .venv/Scripts/python.exe scripts/check_pgvector_parity.py                      # largest organization, 20 queries
  .venv/Scripts/python.exe scripts/check_pgvector_parity.py --with-index         # also builds this organization's HNSW index, then compares
  .venv/Scripts/python.exe scripts/check_pgvector_parity.py --org 3 --queries 40
  .venv/Scripts/python.exe scripts/check_pgvector_parity.py --drop-index         # removes the HNSW index of the organization afterwards
Uses DATABASE_URL (environment first, then .env). Exit code 0 = agreement good, 1 = results differ too much, 2 = could not run.
"""
import argparse
import statistics
import sys
import time
from pathlib import Path

try:                                    # must come before the first database import (see scripts/ingest.py)
    import docling_parse.pdf_parsers    # noqa: F401
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402
load_dotenv(ROOT / ".env")

import numpy as np  # noqa: E402
from pubbank import embeddings, pgvec, search  # noqa: E402
from pubbank.db import connect  # noqa: E402


def exact(ids, mat, q, allowed, k):
    sims = mat @ q
    if allowed is not None:
        sims = np.where(np.isin(ids, allowed), sims, -1.0)
    top = np.argsort(-sims)[:k]
    return [int(ids[i]) for i in top if sims[i] > 0]


def agree(a, b, n):
    a, b = a[:n], b[:n]
    return len(set(a) & set(b)) / max(1, min(n, len(a)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--org", default="", help="organization id (default: the one with the most passages)")
    ap.add_argument("--queries", type=int, default=20)
    ap.add_argument("--with-index", action="store_true")
    ap.add_argument("--drop-index", action="store_true")
    a = ap.parse_args()
    k = search.POOL
    with connect() as conn:
        if not pgvec.available(conn):
            print("pgvector is not available in this database (or PUBBANK_VECTOR=python is set). Nothing checked.")
            sys.exit(2)
        if a.org:
            oid = int(a.org)
        else:
            oid = conn.execute("SELECT org_id FROM chunks GROUP BY org_id ORDER BY count(*) DESC LIMIT 1").fetchone()[0]
        n_chunks = conn.execute("SELECT count(*) FROM chunks WHERE org_id = %s", (oid,)).fetchone()[0]
        print(f"organization {oid}: {n_chunks} passages")
        if not pgvec.ready(conn, oid):
            print("Not every vector has been copied to the database's vector column yet: run scripts/pgvector_setup.py first.")
            sys.exit(2)
        if a.with_index:
            print("index:", pgvec.ensure_index(oid, force=True))
        ids, mat = search._vectors(conn, oid)
        rows = conn.execute("SELECT text, paper_id FROM chunks WHERE org_id = %s ORDER BY random() LIMIT %s", (oid, a.queries)).fetchall()
        o10, o120, top1, t_sql, t_py, f120 = [], [], [], [], [], []
        for text, paper_id in rows:
            q = embeddings.embed([" ".join(text.split())[:400]], query=True)[0]
            t = time.perf_counter()
            want = exact(ids, mat, q, None, k)
            t_py.append((time.perf_counter() - t) * 1000)
            t = time.perf_counter()
            got = [i for i, _ in pgvec.nearest(conn, oid, q, None, k)]
            t_sql.append((time.perf_counter() - t) * 1000)
            o10.append(agree(got, want, 10))
            o120.append(agree(got, want, k))
            top1.append(1.0 if got and want and got[0] == want[0] else 0.0)
            papers = [r[0] for r in conn.execute("SELECT paper_id FROM (SELECT DISTINCT paper_id FROM chunks WHERE org_id = %s) s ORDER BY random() LIMIT 5", (oid,))]
            allowed = [r[0] for r in conn.execute("SELECT id FROM chunks WHERE org_id = %s AND paper_id = ANY(%s)", (oid, papers))]
            f120.append(agree([i for i, _ in pgvec.nearest(conn, oid, q, allowed, k)], exact(ids, mat, q, allowed, k), k))
        print(f"{len(rows)} queries")
        print(f"  same best passage:            {statistics.mean(top1):.0%}")
        print(f"  top 10 in common:             {statistics.mean(o10):.0%}")
        print(f"  top {k} in common:            {statistics.mean(o120):.0%}")
        print(f"  limited to 5 papers, top {k}: {statistics.mean(f120):.0%}")
        print(f"  time per search, database:    {statistics.median(t_sql):.1f} ms (median, includes the network round trip)")
        print(f"  time per search, in memory:   {statistics.median(t_py):.1f} ms (median, the comparison only)")
        literal = pgvec.literal(mat[0])
        plan = "\n".join(r[0] for r in conn.execute(
            f"EXPLAIN (ANALYZE) SELECT id FROM chunks WHERE org_id = {int(oid)} AND embedding_v IS NOT NULL ORDER BY embedding_v <=> %s::halfvec LIMIT {k}", (literal,)))
        conn.rollback()
        print("  time inside the database (no network):", next((x.strip() for x in plan.splitlines() if "Execution Time" in x), "?"))
        has_index = bool(conn.execute("SELECT 1 FROM pg_class WHERE relname = %s", (pgvec.index_name(oid),)).fetchone())
        print("  HNSW index for this organization:", "present" if has_index else "none (searched exactly)")
        if has_index:
            conn.execute("SET LOCAL enable_seqscan = off")        # on a small table the database may prefer a plain scan; this only proves the index CAN be used
            plan = "\n".join(r[0] for r in conn.execute(
                f"EXPLAIN (ANALYZE) SELECT id FROM chunks WHERE org_id = {int(oid)} AND embedding_v IS NOT NULL ORDER BY embedding_v <=> %s::halfvec LIMIT {k}", (literal,)))
            conn.rollback()
            print("  the database can use the index:", "yes" if pgvec.index_name(oid) in plan else "NO (it did not appear in the plan)")
            print("  time inside the database with the index:", next((x.strip() for x in plan.splitlines() if "Execution Time" in x), "?"))
        if a.drop_index:
            with connect(autocommit=True) as c2:
                c2.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {pgvec.index_name(oid)}")
            print("index dropped")
        good = statistics.mean(o10) >= 0.95 and statistics.mean(f120) >= 0.99
        print("RESULT:", "agreement good" if good else "results differ more than expected: do not rely on it yet")
        sys.exit(0 if good else 1)


if __name__ == "__main__":
    main()
