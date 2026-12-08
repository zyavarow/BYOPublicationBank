"""Papers > Library: every paper in the bank, with how much of it we have, its dates, authors, supplements and extracted values,
searchable by any extracted value and filterable by every extraction category.

Also fills in the details the list needs that ingestion did not always store (all free: PubMed and PubMed Central, no AI):
  - the exact publication date (PubMed),
  - supplementary files listed in PubMed Central (open-access articles only),
  - supplement PDFs uploaded with the library, matched back to their paper.
`refresh(org_id)` does all three for papers not yet checked; it runs after every import and from the button on the Library page.
"""
import logging
import re
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timezone
from pathlib import Path

from Bio import Entrez

from pubbank import ncbi, schema_edit, sources
from pubbank.db import connect

log = logging.getLogger(__name__)

PER_PAGE = 50
PUBMED_BATCH = 200
PMC_BATCH = 20
XLINK = "{http://www.w3.org/1999/xlink}href"
from pubbank.bank import SUPP_FILENAME  # noqa: E402,F401  (one definition of a supplement-like file name)
SORTS = {"added": "Date added (newest first)", "published": "Date published (newest first)", "title": "Title (A-Z)", "author": "First author (A-Z)"}
TEXT_KINDS = {"pdf": "PDF", "fulltext": "Full text (PubMed Central or Europe PMC)", "abstract": "Abstract only"}


# ---------------------------------------------------------------------------------------------- filling in details
def _now():
    return datetime.now(timezone.utc)


def fill_pub_dates(conn, org_id, on_progress=None):
    """Exact publication dates from PubMed for papers that have a PubMed ID and were never asked. Returns how many got a date."""
    rows = conn.execute("""SELECT id, pmid FROM papers WHERE org_id = %s AND pmid IS NOT NULL AND pub_date_checked_at IS NULL
                           AND (in_bank OR duplicate_of IS NULL) ORDER BY id""", (org_id,)).fetchall()
    found = 0
    pause = ncbi.pause()
    for i in range(0, len(rows), PUBMED_BATCH):
        batch = rows[i:i + PUBMED_BATCH]
        h = Entrez.efetch(db="pubmed", id=",".join(r[1] for r in batch), rettype="xml", retmode="xml", **ncbi.kwargs())
        data = Entrez.read(h)
        h.close()
        dates = {}
        for art in data.get("PubmedArticle", []):
            d, prec = sources.pub_date(art["MedlineCitation"]["Article"])
            if d:
                dates[str(art["MedlineCitation"]["PMID"])] = (d, prec)
        for pid, pmid in batch:
            d, prec = dates.get(pmid, (None, None))
            found += bool(d)
            conn.execute("UPDATE papers SET pub_date = coalesce(%s, pub_date), pub_date_precision = coalesce(%s, pub_date_precision), "
                         "pub_date_checked_at = %s WHERE id = %s", (d, prec, _now(), pid))
        conn.commit()
        if on_progress:
            on_progress(min(i + PUBMED_BATCH, len(rows)), len(rows))
        time.sleep(pause)
    return found


def _text(el):
    return re.sub(r"\s+", " ", "".join(el.itertext())).strip() if el is not None else ""


def supplements_in_jats(article):
    """[(label, href)] for each supplementary file an article (JATS XML element) lists, and whether the article body was shared."""
    out = []
    for sm in article.iter("supplementary-material"):
        href = sm.get(XLINK) or next((m.get(XLINK) for m in sm.iter("media") if m.get(XLINK)), None)
        if not href:
            continue
        label = " ".join(x for x in (_text(sm.find("label")), _text(sm.find("caption/title"))) if x) or Path(href).name
        out.append((label[:200], href))
    return out, article.find(".//body") is not None


def _pmc_url(pmcid, href):
    """The file's own address at PubMed Central (the form its article pages link to)."""
    if re.match(r"(?i)https?://", href):
        return href
    return f"https://pmc.ncbi.nlm.nih.gov/articles/instance/{re.sub(r'[^0-9]', '', pmcid)}/bin/{href.lstrip('/')}"


def fill_pmc_supplements(conn, org_id, on_progress=None):
    """Supplementary files listed in PubMed Central, for papers with a PMC ID not yet checked. PMC shares the full article (and so its
    file list) only for open-access papers; for others the answer stays 'unknown'. Returns how many papers have files listed."""
    rows = conn.execute("""SELECT id, pmcid FROM papers WHERE org_id = %s AND in_bank AND pmcid IS NOT NULL AND supp_checked_at IS NULL
                           ORDER BY id""", (org_id,)).fetchall()
    listed = 0
    pause = ncbi.pause()
    for i in range(0, len(rows), PMC_BATCH):
        batch = rows[i:i + PMC_BATCH]
        by_num = {re.sub(r"\D", "", pmcid): (pid, "PMC" + re.sub(r"\D", "", pmcid)) for pid, pmcid in batch}
        h = Entrez.efetch(db="pmc", id=",".join(by_num), rettype="xml", retmode="xml", **ncbi.kwargs())
        raw = h.read()
        h.close()
        seen = set()
        try:
            root = ET.fromstring(raw)
        except ET.ParseError:
            root = None
        for art in (root.iter("article") if root is not None else []):
            ids = {a.get("pub-id-type"): (a.text or "").strip() for a in art.iter("article-id")}
            num = re.sub(r"\D", "", ids.get("pmc") or ids.get("pmcid") or ids.get("pmcaid") or "")
            if num not in by_num or num in seen:
                continue
            seen.add(num)
            pid, pmcid = by_num[num]
            files, shared = supplements_in_jats(art)
            for label, href in files:
                conn.execute("""INSERT INTO paper_supplements (org_id, paper_id, source, label, url) VALUES (%s, %s, 'pmc', %s, %s)
                                ON CONFLICT (paper_id, source, label) DO UPDATE SET url = EXCLUDED.url""", (org_id, pid, label, _pmc_url(pmcid, href)))
            status = "listed" if files else ("none" if shared else "unknown")
            listed += bool(files)
            conn.execute("UPDATE papers SET supp_status = %s, supp_checked_at = %s WHERE id = %s", (status, _now(), pid))
        for num, (pid, _pmcid) in by_num.items():
            if num not in seen:
                conn.execute("UPDATE papers SET supp_status = coalesce(supp_status, 'unknown'), supp_checked_at = %s WHERE id = %s", (_now(), pid))
        conn.commit()
        if on_progress:
            on_progress(min(i + PMC_BATCH, len(rows)), len(rows))
        time.sleep(pause)
    return listed


def _surname_year(filename):
    """('bucciol', 2024) from 'Bucciol et al 2024 J Clin Immun Supplement 2.pdf' (first word of 3+ letters, first 4-digit year)."""
    base = Path(filename).stem.lower()
    word = next(iter(re.findall(r"[a-zà-ɏ]{3,}", base)), None)
    year = re.search(r"(?<!\d)(19|20)\d{2}(?!\d)", base)
    return word, (int(year.group(0)) if year else None)


def supplement_label(filename):
    stem = Path(filename).stem
    m = SUPP_FILENAME.search(stem)
    return (stem[m.start():] if m else stem).strip(" _-.")[:120] or stem[:120]


def link_uploaded_supplements(conn, org_id):
    """Match supplement PDFs (kept out of the bank as 'possible non-paper', 'duplicate' or unreadable) to their paper: by the paper they were
    found to duplicate, by a shared PubMed ID or DOI, or by author surname and year in the file name when exactly one paper fits.
    Returns how many were matched."""
    bank = conn.execute("""SELECT id, filename, pmid, doi, authors, year FROM papers WHERE org_id = %s AND in_bank""", (org_id,)).fetchall()
    in_bank = {r[0] for r in bank}
    by_pmid, by_doi = {}, {}
    for pid, pmid, doi, dup, ib in conn.execute("SELECT id, pmid, doi, duplicate_of, in_bank FROM papers WHERE org_id = %s", (org_id,)):
        home = pid if ib else dup if dup in in_bank else None          # a duplicate copy stands for the copy that is in the bank
        if home and pmid:
            by_pmid.setdefault(pmid, home)
        if home and doi:
            by_doi.setdefault(doi.lower(), home)
    rows = conn.execute("""SELECT p.id, p.filename, p.pmid, p.doi, p.duplicate_of FROM papers p WHERE p.org_id = %s AND NOT coalesce(p.in_bank, false)
                           AND coalesce(p.source, 'pdf') = 'pdf'
                           AND NOT EXISTS (SELECT 1 FROM paper_supplements s WHERE s.file_paper_id = p.id)""", (org_id,)).fetchall()
    matched = 0
    for fid, filename, pmid, doi, dup in rows:
        if not SUPP_FILENAME.search(Path(filename).stem):
            continue
        target = dup if dup in in_bank else by_pmid.get(pmid) or by_doi.get((doi or "").lower())
        if not target:
            word, year = _surname_year(filename)
            if word and year:
                fits = set()
                for pid, fname, _pm, _doi, authors, pyear in bank:
                    if SUPP_FILENAME.search(Path(fname).stem):
                        continue
                    fw, fy = _surname_year(fname)
                    first = (authors or [""])[0].split()[-1].lower() if authors else ""
                    if (fw == word and fy == year) or (first == word and pyear == year):
                        fits.add(pid)
                target = fits.pop() if len(fits) == 1 else None
        if target and target != fid:
            conn.execute("""INSERT INTO paper_supplements (org_id, paper_id, source, label, file_paper_id) VALUES (%s, %s, 'upload', %s, %s)
                            ON CONFLICT (paper_id, source, label) DO NOTHING""", (org_id, target, supplement_label(filename), fid))
            matched += 1
    conn.commit()
    return matched


def refresh(org_id, on_progress=None):
    """Fill in publication dates and supplements for papers not checked yet. Never raises: returns a short summary (or the problem)."""
    ncbi.use_org(org_id)
    parts = []
    with connect() as conn:
        try:
            parts.append(f"{link_uploaded_supplements(conn, org_id)} uploaded supplement files matched to their paper")
        except Exception as e:                     # noqa: BLE001
            conn.rollback()
            log.warning("supplement matching failed: %s", e)
        if not ncbi.has_contact(org_id):
            parts.append("publication dates and PubMed Central supplements need the PubMed contact email (Settings > Connections)")
            return "; ".join(parts) + "."
        for label, fn in (("publication dates found", fill_pub_dates), ("papers with supplementary files listed in PubMed Central", fill_pmc_supplements)):
            try:
                parts.append(f"{fn(conn, org_id, on_progress)} {label}")
            except Exception as e:                 # noqa: BLE001
                conn.rollback()
                parts.append(f"{label.split(' ')[0]} check stopped ({type(e).__name__}); it will try again")
                log.warning("library refresh step failed: %s", e)
    return "; ".join(parts) + "."


def pending(conn, org_id):
    """How many papers still need a date or supplement check (shown next to the button)."""
    return conn.execute("""SELECT count(*) FILTER (WHERE pmid IS NOT NULL AND pub_date_checked_at IS NULL),
                                  count(*) FILTER (WHERE pmcid IS NOT NULL AND supp_checked_at IS NULL)
                           FROM papers WHERE org_id = %s AND in_bank""", (org_id,)).fetchone()


# ---------------------------------------------------------------------------------------------- the list
def categories(folder):
    """Included extraction categories [{id, label, field (the one used for filter values), fields}]."""
    p = schema_edit.overlay_path(folder)
    if not p:
        return []
    from pubbank.template import load_template
    out = []
    for c in load_template(p)["categories"]:
        if not c["include"] or not c["fields"]:
            continue
        names = [f["name"] for f in c["fields"]]
        main = "variant" if "variant" in names else names[0]
        out.append({"id": c["id"], "label": c["label"], "field": main, "fields": names})
    return out


def _clean(v):
    return re.sub(r"\s+", " ", str(v)).strip()[:60]


def values_of(result, cat):
    """The distinct filter values of one category in one paper's extraction."""
    seen = []
    for e in (result.get(cat["id"]) or {}).get("entries", []) or []:
        v = e.get(cat["field"])
        if isinstance(v, str) and v.strip() and _clean(v) not in seen:
            seen.append(_clean(v))
    return seen


def all_text(result, cats):
    """Every extracted value of a paper (for the search box): variant names, catalog numbers, techniques..."""
    bits = []
    for c in cats:
        for e in (result.get(c["id"]) or {}).get("entries", []) or []:
            bits += [str(v) for k, v in e.items() if k != "evidence" and isinstance(v, (str, int, float)) and str(v).strip()]
    return " ".join(bits).lower()


def text_kind(source, level):
    if level == "abstract_only":
        return "abstract"
    return "pdf" if (source or "pdf") == "pdf" else "fulltext"


def fmt_date(d, prec):
    if not d:
        return ""
    return str(d.year) if prec == "year" else d.strftime("%b %Y") if prec == "month" else f"{d.strftime('%b')} {d.day}, {d.year}"


def _surname(name):
    parts = (name or "").replace(",", " ").split()
    return parts[-1] if parts else ""


_CACHE = {}               # org id -> (fingerprint, time built, papers, categories): the list is rebuilt only when something changed
CACHE_SECONDS = 600


def _fingerprint(conn, org_id, folder):
    """Changes whenever papers, extractions, supplements or the extraction schema change (title edits are caught by the 10-minute limit)."""
    r = conn.execute("""SELECT (SELECT count(*) || ':' || coalesce(max(id), 0) FROM extractions WHERE org_id = %s),
                               (SELECT count(*) || ':' || coalesce(max(id), 0) || ':' || count(*) FILTER (WHERE in_bank) || ':' || count(*) FILTER (WHERE is_preprint) || ':' ||
                                       coalesce(max(pub_date_checked_at)::text, '') || ':' || coalesce(max(supp_checked_at)::text, '') FROM papers WHERE org_id = %s),
                               (SELECT count(*) || ':' || coalesce(max(id), 0) FROM paper_supplements WHERE org_id = %s)""",
                     (org_id, org_id, org_id)).fetchone()
    p = schema_edit.overlay_path(folder)
    return tuple(r) + (p.stat().st_mtime if p else 0,)


def load(conn, org_id, folder):
    """Every paper in the bank with its details and extraction. Built once and kept in memory until something changes, so a library of
    5,000 papers (about 65 MB of extraction data) is read once, not on every page view."""
    fp = _fingerprint(conn, org_id, folder)
    hit = _CACHE.get(org_id)
    if hit and hit[0] == fp and time.time() - hit[1] < CACHE_SECONDS:
        return hit[2], hit[3]
    papers, cats = _build(conn, org_id, folder)
    _CACHE[org_id] = (fp, time.time(), papers, cats)
    return papers, cats


def _build(conn, org_id, folder):
    cats = categories(folder)
    results = {pid: res for pid, res in conn.execute(
        """SELECT DISTINCT ON (e.paper_id) e.paper_id, e.result FROM extractions e JOIN papers p ON p.id = e.paper_id
           WHERE e.org_id = %s AND e.status = 'ok' AND p.in_bank ORDER BY e.paper_id, e.created_at DESC""", (org_id,))}
    supps = {}
    for pid, sid, src, label, url in conn.execute(
            "SELECT paper_id, id, source, label, url FROM paper_supplements WHERE org_id = %s ORDER BY paper_id, source, label", (org_id,)):
        supps.setdefault(pid, []).append({"id": sid, "source": src, "label": label, "url": url})
    papers = []
    for r in conn.execute("""SELECT id, coalesce(title, extracted_title, filename), authors, journal, year, pub_date, pub_date_precision, created_at,
                                    coalesce(source, 'pdf'), text_level, pmid, pmcid, doi, is_preprint, supp_status
                             FROM papers WHERE org_id = %s AND in_bank""", (org_id,)):
        (pid, title, authors, journal, year, pdate, prec, added, source, level, pmid, pmcid, doi, preprint, supp_status) = r
        authors = list(authors or [])
        res = results.get(pid)
        p = {"id": pid, "title": re.sub(r"<[^>]+>", "", title or ""), "authors": authors, "first": authors[0] if authors else "",
             "last": authors[-1] if len(authors) > 1 else "", "journal": journal or "", "year": year, "pub_date": pdate or (date(year, 1, 1) if year else None),
             "published": fmt_date(pdate, prec) or (str(year) if year else ""), "added": added, "kind": text_kind(source, level),
             "pmid": pmid, "pmcid": pmcid, "doi": (doi or "").lower(), "preprint": bool(preprint), "supps": supps.get(pid, []),
             "supp_status": "listed" if supps.get(pid) else (supp_status or ""), "extracted": res is not None,
             "values": {c["id"]: values_of(res, c) for c in cats} if res else {}, "_text": all_text(res, cats) if res else ""}
        p["url"] = f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else (f"https://doi.org/{p['doi']}" if p["doi"] else "")
        p["study_type"] = ", ".join(p["values"].get("study_type", []))
        papers.append(p)
    return papers, cats


def facets(papers, cats):
    """For every category: [(value, number of papers)], most common first."""
    out = []
    for c in cats:
        counts = {}
        for p in papers:
            for v in p["values"].get(c["id"], []):
                counts[v] = counts.get(v, 0) + 1
        out.append({**c, "values": sorted(counts.items(), key=lambda x: (-x[1], x[0].lower()))})
    return out


def parse_filters(pairs, cats):
    """{category id: [values]} from 'cat:value' strings, ignoring unknown categories."""
    known = {c["id"] for c in cats}
    out = {}
    for s in pairs:
        cid, _, v = (s or "").partition(":")
        if cid in known and v.strip():
            out.setdefault(cid, [])
            if v.strip()[:60] not in out[cid]:
                out[cid].append(v.strip()[:60])
    return out


def select(papers, q="", filters=None, kind="", supp="", sort="added", pre=""):
    """Papers matching the search words (title, authors, journal, IDs or any extracted value), every chosen filter
    (values in one category: any of them; different categories: all of them), the kind of text and supplements."""
    words = [w for w in re.split(r"\s+", (q or "").lower().strip()) if w]
    out = []
    for p in papers:
        if words:
            hay = " ".join([p["title"], " ".join(p["authors"]), p["journal"], p["pmid"] or "", p["doi"], p["_text"]]).lower()
            if not all(w in hay for w in words):
                continue
        if filters and not all(set(vals) & set(p["values"].get(cid, [])) for cid, vals in filters.items()):
            continue
        if kind in TEXT_KINDS and p["kind"] != kind:
            continue
        if supp == "yes" and not p["supps"]:
            continue
        if (pre == "yes" and not p["preprint"]) or (pre == "no" and p["preprint"]):
            continue
        out.append(p)
    if sort == "published":
        out.sort(key=lambda p: (p["pub_date"] or date.min, p["id"]), reverse=True)
    elif sort == "title":
        out.sort(key=lambda p: p["title"].lower().lstrip("\"'[("))
    elif sort == "author":
        out.sort(key=lambda p: (_surname(p["first"]).lower() or "~", p["title"].lower()))
    else:
        out.sort(key=lambda p: (p["added"], p["id"]), reverse=True)
    return out


def supplement_file(conn, org_id, sid):
    """(path on disk, download name) of an uploaded supplement PDF, or None."""
    r = conn.execute("""SELECT p.relpath, p.filename, o.slug FROM paper_supplements s JOIN papers p ON p.id = s.file_paper_id
                        JOIN organizations o ON o.id = s.org_id WHERE s.id = %s AND s.org_id = %s AND s.source = 'upload'""", (sid, org_id)).fetchone()
    if not r:
        return None
    from pubbank import pdfs
    base = pdfs.raw_dir(r[2]).resolve()
    path = (base / r[0]).resolve()
    if base not in path.parents or not path.is_file():
        return None
    return path, r[1]
