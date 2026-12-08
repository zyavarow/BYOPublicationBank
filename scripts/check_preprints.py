"""Check that preprints are recognized however they enter the bank (PubMed ID, PDF, reference list, saved search), not only from the
Europe PMC preprint listing. No internet, no AI, no real organization: a throwaway organization is created and removed.

  .venv/Scripts/python.exe scripts/check_preprints.py

Prints "ok" or "WRONG" for each check; exits 1 if anything is wrong.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

from pubbank.db import connect  # noqa: E402  (first: it sets up psycopg with the signed libpq.dll)
from pubbank import bank  # noqa: E402
from psycopg.types.json import Jsonb  # noqa: E402

bad = 0


def check(label, cond):
    global bad
    bad += not cond
    print(("ok     " if cond else "WRONG  ") + label)


# name, record, expected
CASES = [
    ("PubMed calls it a preprint (medRxiv, PMID 42006794)", {"journal": "medRxiv : the preprint server for health sciences",
                                                             "pub_types": ["Journal Article", "Preprint"], "doi": "10.1101/2026.03.30.26349724"}, True),
    ("PubMed type 'Preprint' alone", {"journal": "", "pub_types": ["Preprint"]}, True),
    ("bioRxiv by journal name only", {"journal": "bioRxiv : the preprint server for biology", "pub_types": []}, True),
    ("Research Square by journal name", {"journal": "Research square", "pub_types": ["Journal Article"]}, True),
    ("bioRxiv/medRxiv DOI, dated form", {"journal": None, "doi": "10.1101/2024.05.01.592011"}, True),
    ("bioRxiv DOI, old numbered form", {"journal": None, "doi": "10.1101/123456"}, True),
    ("Research Square DOI", {"doi": "10.21203/rs.3.rs-1234567/v1"}, True),
    ("arXiv DOI", {"doi": "10.48550/arXiv.2401.01234"}, True),
    ("SSRN DOI", {"doi": "10.2139/ssrn.4567890"}, True),
    ("Preprints.org DOI", {"doi": "10.20944/preprints202401.0001.v1"}, True),
    ("Genes & Development shares the 10.1101 prefix but is a journal", {"journal": "Genes & development", "doi": "10.1101/gad.123456.115"}, False),
    ("Genome Research (10.1101/gr...) is a journal", {"journal": "Genome research", "doi": "10.1101/gr.275777.121"}, False),
    ("an ordinary journal article", {"journal": "Neuron", "pub_types": ["Journal Article"], "doi": "10.1016/j.neuron.2025.10.001"}, False),
    ("nothing known", {}, False),
    ("a word that only contains 'arxiv' inside it", {"journal": "Journal of Narxivology"}, False),
]


def part1():
    for name, rec, want in CASES:
        check(f"{'preprint' if want else 'not a preprint'}: {name}", bank.looks_like_preprint(rec) is want)


def part2():
    conn = connect()
    slug = "zz-preprint-check"
    try:
        conn.execute("DELETE FROM papers WHERE org_id IN (SELECT id FROM organizations WHERE slug = %s)", (slug,))
        conn.execute("DELETE FROM organizations WHERE slug = %s", (slug,))
        oid = conn.execute("INSERT INTO organizations (slug, name) VALUES (%s, 'Preprint check') RETURNING id", (slug,)).fetchone()[0]
        for i, (name, rec, _want) in enumerate(CASES):
            conn.execute("""INSERT INTO papers (org_id, filename, relpath, parse_status, title, journal, doi, pub_types, is_preprint)
                            VALUES (%s, %s, %s, 'ok', %s, %s, %s, %s, false)""",
                         (oid, f"case{i}.pdf", f"case{i}.pdf", name, rec.get("journal"), rec.get("doi"), Jsonb(rec.get("pub_types") or [])))
        # a paper Europe PMC already labelled stays labelled, even with nothing else pointing to a preprint
        conn.execute("""INSERT INTO papers (org_id, filename, relpath, parse_status, title, is_preprint)
                        VALUES (%s, 'epmc.pdf', 'epmc.pdf', 'ok', 'From the Europe PMC preprint listing', true)""", (oid,))
        conn.commit()
        n = bank.flag_preprints(conn, oid)
        got = dict(conn.execute("SELECT title, is_preprint FROM papers WHERE org_id = %s", (oid,)).fetchall())
        for name, _rec, want in CASES:
            check(f"in the database, {'flagged' if want else 'left alone'}: {name}", got.get(name) is want)
        check("a preprint labelled earlier keeps its label", got.get("From the Europe PMC preprint listing") is True)
        check("the count returned is the number newly flagged", n == sum(w for _n, _r, w in CASES))
        check("running it again changes nothing", bank.flag_preprints(conn, oid) == 0)
        bank.apply_rules(conn, oid)
        check("the bank rules keep the labels", conn.execute("SELECT count(*) FROM papers WHERE org_id = %s AND is_preprint", (oid,)).fetchone()[0]
              == n + 1)
    finally:
        conn.rollback()
        conn.execute("DELETE FROM papers WHERE org_id IN (SELECT id FROM organizations WHERE slug = %s)", (slug,))
        conn.execute("DELETE FROM organizations WHERE slug = %s", (slug,))
        conn.commit()
        conn.close()


if __name__ == "__main__":
    part1()
    part2()
    print("\nAll checks passed." if not bad else f"\n{bad} check(s) WRONG.")
    sys.exit(1 if bad else 0)
