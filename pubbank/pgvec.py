"""Meaning-based search inside the database (pgvector), with the in-memory Python search as the fallback.

Why: loading every passage vector into the web server's memory (search._vectors) works up to a few thousand papers but grows with the library
(about 500 MB for 10,000 papers) and reloads after every restart or import. With pgvector the database finds the closest passages itself.

How it works:
- Vectors are also stored in `chunks.embedding_v` (halfvec(384): half the size of float32, with almost no loss). The old `embedding real[]` column
  stays as the fallback and the backup until the new path has proven itself.
- A large organization (INDEX_MIN passages or more) gets its OWN approximate index (HNSW, a graph of nearby passages), limited to that
  organization's rows (a "partial index"), built without blocking other organizations. Small organizations are searched exactly, with no index.
- Every query filters on org_id, so one organization's search can never return another's passages.
- No pgvector (this laptop), or PUBBANK_VECTOR=python in the environment: everything works as before through the Python path.

Why this is set up from Python at start-up and not as a numbered .sql migration: a migration is recorded as done even where pgvector is missing and
would never run again after a move to a pgvector-capable database. ensure_schema() is safe to run every start-up.
"""
import os
import threading
import time

from pubbank.db import psycopg

DIM = 384
INDEX_MIN = int(os.environ.get("PUBBANK_HNSW_MIN", "50000"))    # passages with vectors at which an organization gets its own HNSW index (about 1,500 papers)
_lock = threading.Lock()
_avail = {"ok": None, "at": 0.0}
_ready = {}                                                     # org_id -> (bool, time)


def disabled():
    return os.environ.get("PUBBANK_VECTOR", "").strip().lower() in ("python", "off", "0")


def available(conn):
    """True when the pgvector extension and the embedding_v column exist (and the fallback is not forced)."""
    if disabled():
        return False
    with _lock:
        if _avail["ok"] or (_avail["ok"] is False and time.time() - _avail["at"] < 60):
            return bool(_avail["ok"])
    try:
        ok = bool(conn.execute(
            """SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector')
                  AND EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name = 'chunks' AND column_name = 'embedding_v')""").fetchone()[0])
        conn.commit()
    except psycopg.Error:
        conn.rollback()
        ok = False
    with _lock:
        _avail.update(ok=ok, at=time.time())
    return ok


def ensure_schema(conn):
    """Create the extension and the vector column when this database offers pgvector 0.7 or newer. Safe to repeat. Returns True when ready."""
    if disabled():
        return False
    try:
        row = conn.execute("SELECT default_version FROM pg_available_extensions WHERE name = 'vector'").fetchone()
        if not row:
            conn.commit()
            return False
        major, minor = (int(x) for x in (row[0].split(".") + ["0"])[:2])
        if (major, minor) < (0, 7):             # halfvec needs 0.7
            print(f"pgvector {row[0]} is too old (0.7 or newer needed); using the in-memory search.")
            conn.commit()
            return False
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        if conn.execute("SELECT 1 FROM information_schema.tables WHERE table_name = 'chunks'").fetchone():
            conn.execute(f"ALTER TABLE chunks ADD COLUMN IF NOT EXISTS embedding_v halfvec({DIM})")
        conn.commit()
    except psycopg.Error as e:
        conn.rollback()
        print("pgvector could not be set up; using the in-memory search:", str(e).splitlines()[0])
        return False
    with _lock:
        _avail.update(ok=None, at=0.0)
    return available(conn)


def literal(vec):
    """A vector as pgvector text, e.g. '[0.1,0.2]'."""
    return "[" + ",".join(f"{float(x):.7g}" for x in vec) + "]"


def backfill(conn, org_id, batch=5000, on_progress=None):
    """Copy existing real[] vectors into embedding_v, in batches (no long locks). Returns the number copied."""
    total = 0
    while True:
        n = conn.execute(
            """UPDATE chunks SET embedding_v = embedding::halfvec WHERE id IN
               (SELECT id FROM chunks WHERE org_id = %s AND embedding IS NOT NULL AND embedding_v IS NULL ORDER BY id LIMIT %s)""",
            (org_id, batch)).rowcount
        conn.commit()
        total += n
        if on_progress and n:
            on_progress(total)
        if n < batch:
            break
    with _lock:
        _ready.pop(org_id, None)
    return total


def ready(conn, org_id):
    """True when this organization's passages can be searched in the database: pgvector is there and every vector has been copied over."""
    if not available(conn):
        return False
    with _lock:
        hit = _ready.get(org_id)
        if hit and (hit[0] or time.time() - hit[1] < 30):
            return hit[0]
    behind = conn.execute("SELECT EXISTS (SELECT 1 FROM chunks WHERE org_id = %s AND embedding IS NOT NULL AND embedding_v IS NULL)", (int(org_id),)).fetchone()[0]
    conn.commit()
    with _lock:
        _ready[org_id] = (not behind, time.time())
    return not behind


def mark_failed():
    """After a database error: use the Python search for the next minute."""
    with _lock:
        _avail.update(ok=False, at=time.time())


def index_name(org_id):
    return f"chunks_hnsw_org{int(org_id)}"


def ensure_index(org_id, force=False):
    """Give a large organization its own HNSW index (built without blocking writes). Returns a short status text."""
    from pubbank.db import connect
    oid = int(org_id)
    name = index_name(oid)
    with connect(autocommit=True) as conn:
        if not available(conn):
            return "pgvector not available"
        n = conn.execute("SELECT count(embedding_v) FROM chunks WHERE org_id = %s", (oid,)).fetchone()[0]
        if n < INDEX_MIN and not force:
            return f"{n} passages: searched exactly, no index needed"
        row = conn.execute("SELECT i.indisvalid FROM pg_class c JOIN pg_index i ON i.indexrelid = c.oid WHERE c.relname = %s", (name,)).fetchone()
        if row and row[0]:
            return "index already exists"
        if row:                                              # a build that was interrupted leaves an unusable index behind
            conn.execute(f"DROP INDEX IF EXISTS {name}")
        mem = os.environ.get("PUBBANK_HNSW_MEM")             # e.g. 1GB; only if the database server has that much memory to spare
        if mem:
            conn.execute("SELECT set_config('maintenance_work_mem', %s, false)", (mem,))
        conn.execute(f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} ON chunks USING hnsw (embedding_v halfvec_cosine_ops) WHERE org_id = {oid}")
        return f"index built on {n} passages"


def nearest(conn, org_id, qvec, allowed=None, k=120):
    """[(chunk id, similarity)] for the passages closest to the query vector, best first; similarity above 0 only (as the Python path does)."""
    oid = int(org_id)                  # written into the text on purpose: the database can only use this organization's own index when it sees the number
    q = literal(qvec)
    conn.execute("SELECT set_config('hnsw.ef_search', %s, true)", (str(max(100, min(1000, k))),))
    if allowed is None:
        rows = conn.execute(
            f"SELECT id, embedding_v <=> %s::halfvec AS d FROM chunks WHERE org_id = {oid} AND embedding_v IS NOT NULL ORDER BY embedding_v <=> %s::halfvec LIMIT %s",
            (q, q, k)).fetchall()
    else:                              # a chosen set of papers: compare exactly over just those passages (the "+ 0" keeps the database from using the index)
        rows = conn.execute(
            f"SELECT id, d FROM (SELECT id, embedding_v <=> %s::halfvec AS d FROM chunks WHERE org_id = {oid} AND embedding_v IS NOT NULL AND id = ANY(%s)) s "
            "ORDER BY d + 0 LIMIT %s", (q, [int(x) for x in allowed], k)).fetchall()
    conn.commit()
    return [(int(i), 1.0 - float(d)) for i, d in rows if 1.0 - float(d) > 0]
