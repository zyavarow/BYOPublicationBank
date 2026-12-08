"""Read side of the publication bank: the list shown on setup screen 2 and its counts."""

import html as _html
import os as _os
import re as _re

# The largest library a bank is built for (search, the Library list and imports are tested to this size). Not a hard stop: imports beyond it still
# work, but the Add papers page warns. One installation can raise it with the PUBBANK_MAX_PAPERS setting.
MAX_PAPERS = int(_os.environ.get("PUBBANK_MAX_PAPERS") or 5000)

# A file name that says "supplement": Supplement 1, Suppl Fig 2, Supplementary Data, _appendix, mmc1, ESM, SI (but not "Suppression of...").
SUPP_FILENAME = _re.compile(r"(?i)(?<![a-z])(supp(l|lement|lemental|lementary)?|appendix|mmc\d+|esm\d*|si)(?![a-z])")


def looks_like_supplement(filename):
    return bool(SUPP_FILENAME.search(_re.sub(r"\.pdf$", "", filename or "", flags=_re.I)))


def fix_supplement_keepers(conn, org_id):
    """When a paper and its supplement share a PubMed ID or DOI, the copy kept must be the paper. Older imports kept the longest
    file, which could be the supplement (an NEJM appendix is longer than the letter it belongs to), leaving the paper itself out of
    the bank as a 'duplicate'. Swaps such pairs. Returns how many papers were restored."""
    rows = conn.execute("""SELECT k.id, k.filename, d.id, d.filename, coalesce(d.char_count, 0) FROM papers k
                           JOIN papers d ON d.duplicate_of = k.id AND d.parse_status = 'ok'
                           WHERE k.org_id = %s AND k.duplicate_of IS NULL""", (org_id,)).fetchall()
    best = {}
    for kid, kname, did, dname, chars in rows:
        if looks_like_supplement(kname) and not looks_like_supplement(dname) and chars > best.get(kid, (None, None, -1))[2]:
            best[kid] = (did, dname, chars)
    for kid, (did, dname, _chars) in best.items():
        conn.execute("UPDATE papers SET duplicate_of = %s, duplicate_reason = %s WHERE duplicate_of = %s AND id <> %s",
                     (did, f"same paper as '{dname}'", kid, did))
        conn.execute("UPDATE papers SET duplicate_of = %s, duplicate_reason = %s WHERE id = %s", (did, f"supplement of '{dname}'", kid))
        conn.execute("UPDATE papers SET duplicate_of = NULL, duplicate_reason = NULL WHERE id = %s", (did,))
    return len(best)


def repair_supplement_keepers_once(conn):
    """Run fix_supplement_keepers for every organization once per database (recorded like a migration), then recompute the bank."""
    marker = "015_supplement_keepers_py"
    if conn.execute("SELECT 1 FROM schema_migrations WHERE version = %s", (marker,)).fetchone():
        return 0
    n = 0
    for (oid,) in conn.execute("SELECT DISTINCT org_id FROM papers").fetchall():
        fixed = fix_supplement_keepers(conn, oid)
        if fixed:
            apply_rules(conn, oid)
            n += fixed
    conn.execute("INSERT INTO schema_migrations (version) VALUES (%s) ON CONFLICT DO NOTHING", (marker,))
    conn.commit()
    return n


# Preprints, however the paper entered the bank. PubMed lists medRxiv/bioRxiv/Research Square preprints with the publication type
# "Preprint"; papers without that are recognized by the preprint server's name or DOI. 10.1101/ is shared with Cold Spring Harbor journals
# (Genes Dev 10.1101/gad..., Genome Res 10.1101/gr...), whose DOIs carry letters, so only the dated or plain-number bioRxiv/medRxiv forms count.
PREPRINT_JOURNAL = _re.compile(r"(?i)(?<![a-z])(biorxiv|medrxiv|chemrxiv|arxiv|research square|ssrn|preprints\.org)(?![a-z])")
PREPRINT_DOI = _re.compile(r"(?i)^10\.1101/(\d{4}\.\d{2}\.\d{2}\.\d+|\d{5,})(v\d+)?$"
                           r"|^10\.21203/rs\.|^10\.48550/arxiv\.|^10\.2139/ssrn\.|^10\.20944/preprints|^10\.26434/chemrxiv")


def looks_like_preprint(rec):
    """True for a preprint: PubMed type 'Preprint', a preprint server as the journal, or a preprint server's DOI."""
    types = rec.get("pub_types") or []
    return bool("Preprint" in types or PREPRINT_JOURNAL.search(rec.get("journal") or "")
                or PREPRINT_DOI.search((rec.get("doi") or "").strip()))


def flag_preprints(conn, org_id):
    """Label as preprints this organization's papers that look like one (never removes a label). Returns how many were newly labelled."""
    rows = conn.execute("SELECT id, journal, doi, pub_types FROM papers WHERE org_id = %s AND NOT is_preprint", (org_id,)).fetchall()
    ids = [pid for pid, journal, doi, types in rows if looks_like_preprint({"journal": journal, "doi": doi, "pub_types": types})]
    if ids:
        conn.execute("UPDATE papers SET is_preprint = true WHERE id = ANY(%s)", (ids,))
        conn.commit()
    return len(ids)


def flag_preprints_everywhere(conn):
    """Run flag_preprints for every organization (at start-up: papers added before preprints were recognized this way). Cheap; safe to repeat."""
    return sum(flag_preprints(conn, oid) for (oid,) in conn.execute("SELECT DISTINCT org_id FROM papers").fetchall())


def clean_title(t):
    """Titles from PubMed sometimes carry markup such as <sup>6</sup> or &lt;; show them as plain text."""
    return _re.sub(r"\s+", " ", _html.unescape(_re.sub(r"<[^>]+>", "", _html.unescape(t or "")))).strip()


STATUS_SQL = """
CASE
  WHEN duplicate_of IS NOT NULL OR parse_status = 'duplicate_skipped' THEN 'duplicate'
  WHEN needs_ocr OR parse_status = 'skipped_ocr' THEN 'ocr'
  WHEN parse_status = 'pending' THEN 'processing'
  WHEN parse_status <> 'ok' THEN 'failed'
  WHEN in_bank AND text_level = 'abstract_only' THEN 'abstract'
  WHEN in_bank THEN 'inbank'
  ELSE 'setaside'
END"""

STATUS_LABELS = {
    "inbank": ("In bank", "ok"), "abstract": ("Abstract only", "warn"), "processing": ("Processing", "warn"),
    "ocr": ("Needs OCR", "gray"), "duplicate": ("Duplicate", "gray"), "setaside": ("Set aside", "gray"), "failed": ("Failed", "bad"),
}
SOURCE_LABELS = {"pdf": "PDF upload", "pubmed_id": "PubMed ID", "reference_list": "Reference manager"}
PER_PAGE = 40


def counts(conn, org_id):
    """{status: n} for every paper of the organization, plus 'total'."""
    rows = conn.execute(f"SELECT {STATUS_SQL} AS st, count(*) FROM papers WHERE org_id = %s GROUP BY 1", (org_id,)).fetchall()
    out = {k: 0 for k in STATUS_LABELS}
    out.update({st: n for st, n in rows})
    out["total"] = sum(n for _st, n in rows)
    sources = conn.execute("SELECT coalesce(source, 'pdf'), count(*) FROM papers WHERE org_id = %s GROUP BY 1", (org_id,)).fetchall()
    out["sources"] = {s: n for s, n in sources}
    return out


def page(conn, org_id, q="", status="", pageno=1):
    """One page of the list. Returns (rows, total matching, number of pages)."""
    where, args = ["org_id = %s"], [org_id]
    if q:
        where.append("(coalesce(title, extracted_title, filename) ILIKE %s OR filename ILIKE %s OR pmid = %s OR doi ILIKE %s)")
        like = f"%{q}%"
        args += [like, like, q.strip(), like]
    if status in STATUS_LABELS:
        where.append(f"({STATUS_SQL}) = %s")
        args.append(status)
    w = " AND ".join(where)
    total = conn.execute(f"SELECT count(*) FROM papers WHERE {w}", args).fetchone()[0]
    pages = max(1, -(-total // PER_PAGE))
    pageno = min(max(1, pageno), pages)
    rows = conn.execute(
        f"""SELECT id, coalesce(title, extracted_title, filename), filename, pmid, journal, year, page_count,
                   coalesce(source, 'pdf'), text_level, bank_reason, ({STATUS_SQL})
            FROM papers WHERE {w}
            ORDER BY (CASE WHEN in_bank THEN 0 ELSE 1 END), coalesce(title, extracted_title, filename)
            LIMIT %s OFFSET %s""", args + [PER_PAGE, (pageno - 1) * PER_PAGE]).fetchall()
    items = []
    for pid, title, filename, pmid, journal, year, pages_n, source, level, reason, st in rows:
        label, tone = STATUS_LABELS[st]
        bits = []
        if source == "pdf" and pages_n:
            bits.append(f"{pages_n} pages")
        if source == "pubmed_id" or (source == "reference_list" and pmid):
            bits.append(f"PMID {pmid}")
        if journal or year:
            bits.append(" ".join(str(x) for x in (journal, year) if x))
        items.append({"id": pid, "title": clean_title(title or filename), "meta": " · ".join(bits), "source": SOURCE_LABELS.get(source, source),
                      "label": label, "tone": tone, "note": reason if st == "setaside" else
                      ("Full text was not available; answers will say 'abstract only'." if st == "abstract" else "")})
    return items, total, pages, pageno


APPLY_RULES = """
UPDATE papers SET
  in_bank = CASE
    WHEN bank_decision = 'Exclude' THEN false
    WHEN duplicate_of IS NOT NULL OR coalesce(needs_ocr, false) OR parse_status <> 'ok' THEN false
    WHEN text_level = 'citation_only' THEN false
    WHEN bank_decision = 'Keep' THEN true
    WHEN coalesce(excluded, false) OR coalesce(possible_non_paper, false) THEN false
    WHEN topic_status = 'off_topic' THEN false
    ELSE true END,
  bank_reason = CASE
    WHEN bank_decision = 'Exclude' THEN 'excluded by reviewer'
    WHEN duplicate_of IS NOT NULL THEN 'duplicate copy'
    WHEN coalesce(needs_ocr, false) OR parse_status <> 'ok' THEN 'scanned / no usable text'
    WHEN text_level = 'citation_only' THEN 'no abstract or full text available'
    WHEN bank_decision = 'Keep' THEN 'kept by reviewer'
    WHEN coalesce(excluded, false) THEN 'about EXD software, not the disease'
    WHEN coalesce(possible_non_paper, false) AND non_paper_reason ILIKE 'retract%%' THEN 'retracted'
    WHEN coalesce(possible_non_paper, false) THEN 'possible non-paper'
    WHEN topic_status = 'off_topic' THEN 'may be off-topic'
    ELSE 'in bank' END
WHERE org_id = %s
"""


def apply_rules(conn, org_id):
    """Recompute papers.in_bank / bank_reason for one organization (respects the reviewer's Keep / Exclude decisions)."""
    fix_supplement_keepers(conn, org_id)
    flag_preprints(conn, org_id)
    conn.execute("UPDATE papers SET source = 'pdf' WHERE org_id = %s AND source IS NULL", (org_id,))
    conn.execute("UPDATE papers SET text_level = 'full_text' WHERE org_id = %s AND source = 'pdf' AND text_level IS NULL AND parse_status = 'ok'",
                 (org_id,))
    conn.execute(APPLY_RULES, (org_id,))
    conn.commit()
