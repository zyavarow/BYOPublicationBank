"""Checks that one organization can never see another organization's papers. Read-only; spends no API money.

Part 1 (database; always runs): for every pair of organizations that have indexed passages, takes real passages from organization B, searches
organization A with them (meaning, word and combined search, and also with B's paper ids as a filter), and fails if any returned passage belongs to B.
As a control it also searches B with the same text and expects the passage itself to come back, so the test cannot pass just because search is broken.

Part 2 (web; only with --cookie): signed in as an ordinary member or administrator of --home (NOT the installation owner, who is allowed
to open everything), walks every address that contains an organization folder, points it at --other, and expects every one to be refused.

  .venv/Scripts/python.exe scripts/check_org_isolation.py
  .venv/Scripts/python.exe scripts/check_org_isolation.py --per-org 10
  .venv/Scripts/python.exe scripts/check_org_isolation.py --web http://127.0.0.1:8000 --home exd --other test --cookie <pb_session cookie>
Exit code 0 = no leaks found, 1 = a leak or a wrong answer, 2 = the test could not run properly.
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
load_dotenv(ROOT / ".env")      # the database address comes from .env (it is never printed here)


def database_part(per_org):
    from pubbank.db import connect
    from pubbank import search

    bad = unusable = 0
    with connect() as conn:
        orgs = [(i, s, n) for i, s, n in conn.execute(
            "SELECT o.id, o.slug, count(c.id) FROM organizations o LEFT JOIN chunks c ON c.org_id = o.id GROUP BY o.id, o.slug ORDER BY o.id")]
        live = [(i, s) for i, s, n in orgs if n]
        print("organizations with indexed passages: " + (", ".join(f"{s} ({n})" for i, s, n in orgs if n) or "none"))
        if len(live) < 2:
            print("Need at least two organizations with indexed passages to test this. Nothing checked.")
            return 0, 1
        for b_id, b_slug in live:
            samples = conn.execute("SELECT id, paper_id, text FROM chunks WHERE org_id = %s ORDER BY random() LIMIT %s", (b_id, per_org)).fetchall()
            b_papers = [r[0] for r in conn.execute("SELECT DISTINCT paper_id FROM chunks WHERE org_id = %s", (b_id,))]
            for chunk_id, _paper_id, text in samples:
                query = " ".join(text.split())[:400]
                control = search.search(conn, b_id, query, k=10)
                if chunk_id not in {h["chunk_id"] for h in control}:
                    unusable += 1
                    print(f"CONTROL FAILED  {b_slug} passage {chunk_id}: searching its own organization did not find it, so this sample proves nothing")
                    continue
                for a_id, a_slug in live:
                    if a_id == b_id:
                        continue
                    for label, kwargs in (("hybrid", {}), ("meaning", {"mode": "meaning"}), ("words", {"mode": "words"}),
                                          ("filtered by the other organization's papers", {"paper_ids": b_papers})):
                        hits = search.search(conn, a_id, query, k=50, **kwargs)
                        ids = [h["chunk_id"] for h in hits]
                        foreign = conn.execute("SELECT count(*) FROM chunks WHERE id = ANY(%s) AND org_id <> %s", (ids, a_id)).fetchone()[0] if ids else 0
                        shown = search.passages(conn, hits)
                        paper_ids = [h["paper_id"] for h in hits]
                        foreign_p = conn.execute("SELECT count(*) FROM papers WHERE id = ANY(%s) AND org_id <> %s", (paper_ids, a_id)).fetchone()[0] if paper_ids else 0
                        if foreign or foreign_p or (label.startswith("filtered") and hits):
                            bad += 1
                            print(f"LEAK  searching {a_slug} with text from {b_slug} ({label}): {foreign} foreign passages, {foreign_p} foreign papers, {len(shown)} shown")
            print(f"checked {len(samples)} passages from {b_slug} against {len(live) - 1} other organization(s)")
    print(f"database part: {bad} leaks, {unusable} unusable samples")
    return bad, unusable


def web_part(base, home, other, cookie):
    import re
    import requests
    from app.main import app

    seen = set()
    for r in app.routes:
        path = getattr(r, "path", "")
        for m in getattr(r, "methods", None) or []:
            if m in ("GET", "POST") and "{folder}" in path:
                seen.add((m, path))
    s = requests.Session()

    def call(method, path):
        h = {"Cookie": "pb_session=" + cookie}
        if method == "GET":
            h["Accept"] = "text/html"
        return s.request(method, base + path, headers=h, allow_redirects=False, timeout=30, data={} if method == "POST" else None)

    def fill(path, folder):
        return re.sub(r"\{[^}]+\}", "1", path.replace("{folder}", folder))

    r = call("GET", f"/org/{home}/workspace")
    if r.status_code != 200:
        print(f"The cookie cannot open its own organization ({home} workspace -> {r.status_code}); it is wrong or expired. Web part not run.")
        return 0, 1
    bad = 0
    for method, raw in sorted(seen):
        r = call(method, fill(raw, other))
        if r.status_code not in (401, 403):
            bad += 1
            print(f"OPEN?  {method} {raw} for organization {other} -> {r.status_code} {r.headers.get('location', '')}")
    print(f"web part: {len(seen)} organization addresses tried against {other}, {bad} not refused")
    return bad, 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--per-org", type=int, default=5, help="passages sampled from each organization (default 5)")
    ap.add_argument("--web")
    ap.add_argument("--home")
    ap.add_argument("--other")
    ap.add_argument("--cookie", default="")
    a = ap.parse_args()
    bad, unusable = database_part(a.per_org)
    if a.web:
        if not (a.home and a.other and a.cookie):
            print("--web needs --home, --other and --cookie")
            sys.exit(2)
        b, u = web_part(a.web, a.home, a.other, a.cookie)
        bad, unusable = bad + b, unusable + u
    if bad:
        print("RESULT: LEAK FOUND")
        sys.exit(1)
    if unusable:
        print("RESULT: could not be fully checked")
        sys.exit(2)
    print("RESULT: no leaks found")


if __name__ == "__main__":
    main()
