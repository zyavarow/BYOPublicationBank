"""Literature alerts: saved searches that look for new papers on a schedule, queue them for a person to approve, and then add them to the library.

How it fits together
  saved_searches   what to look for (a PubMed search, optionally also bioRxiv / medRxiv preprints), how often, at what hour, and who is emailed
  search_hits      every paper a search has found: 'pending' (waiting for a reviewer), 'approved' -> 'importing' -> 'added' (or 'failed'),
                   or 'rejected'. A rejected paper is remembered, so it never comes back.
  alert_settings   per organization: timezone and the monthly spending limit for reading newly approved papers with the extraction already set up
Nothing here is added to the library without a person's approval. The only AI cost is that reading, and it never passes the limit (which starts at $0).
The schedule lives in the database (next_due_at), so a restart or redeploy never skips a run: anything overdue runs at the next check.
"""
import calendar
import logging
import math
import os
import re
import threading
import time
from datetime import date, datetime, timedelta, timezone
from datetime import time as dtime
from zoneinfo import ZoneInfo

import requests
from Bio import Entrez
from rapidfuzz import fuzz, process

from pubbank import apikey, mailer, ncbi, sources
from pubbank.db import Jsonb, connect

log = logging.getLogger("pubbank.alerts")

FREQUENCIES = {"daily": "Every day", "weekly": "Every week", "biweekly": "Every 2 weeks", "monthly": "Every month"}
PER_RUN_CAP = 100                  # most papers one run puts in the queue; a larger backlog is worked through in date order over several runs
EPMC_URL = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
EPMC_TEXT_URL = "https://www.ebi.ac.uk/europepmc/webservices/rest/PPR/{id}/fullTextXML"
DUP_SCORE = 85                     # title similarity (0-100) at which a new paper is flagged as possibly the same work as one already held (only a hint to the reviewer; unrelated titles score about 60-75)
ZONE_CHOICES = [   # (time zone name, what people see); daylight saving is handled automatically
    ("America/New_York", "US & Canada Eastern (EST / EDT)"), ("America/Chicago", "US & Canada Central (CST / CDT)"),
    ("America/Denver", "US & Canada Mountain (MST / MDT)"), ("America/Phoenix", "Arizona (MST, no daylight saving)"),
    ("America/Los_Angeles", "US & Canada Pacific (PST / PDT)"), ("America/Anchorage", "Alaska (AKST / AKDT)"), ("Pacific/Honolulu", "Hawaii (HST)"),
    ("America/Halifax", "Atlantic Canada (AST / ADT)"), ("America/Sao_Paulo", "Brazil, Sao Paulo"), ("Europe/London", "UK and Ireland (GMT / BST)"),
    ("Europe/Paris", "Central Europe (CET / CEST)"), ("Europe/Athens", "Eastern Europe (EET / EEST)"), ("Asia/Jerusalem", "Israel"),
    ("Asia/Dubai", "Gulf (GST)"), ("Asia/Kolkata", "India (IST)"), ("Asia/Singapore", "Singapore"), ("Asia/Tokyo", "Japan (JST)"),
    ("Australia/Sydney", "Australia Eastern (AEST / AEDT)"), ("Australia/Perth", "Australia Western (AWST)"), ("Pacific/Auckland", "New Zealand (NZST / NZDT)"),
    ("UTC", "UTC (no daylight saving)"),
]
TZ_ALIASES = {
    "est": "America/New_York", "edt": "America/New_York", "et": "America/New_York", "eastern": "America/New_York", "us eastern": "America/New_York",
    "cst": "America/Chicago", "cdt": "America/Chicago", "ct": "America/Chicago", "central": "America/Chicago",
    "mst": "America/Denver", "mdt": "America/Denver", "mt": "America/Denver", "mountain": "America/Denver",
    "pst": "America/Los_Angeles", "pdt": "America/Los_Angeles", "pt": "America/Los_Angeles", "pacific": "America/Los_Angeles",
    "akst": "America/Anchorage", "akdt": "America/Anchorage", "alaska": "America/Anchorage", "hst": "Pacific/Honolulu", "hawaii": "Pacific/Honolulu",
    "ast": "America/Halifax", "adt": "America/Halifax", "atlantic": "America/Halifax",
    "gmt": "Europe/London", "bst": "Europe/London", "uk": "Europe/London", "london": "Europe/London",
    "cet": "Europe/Paris", "cest": "Europe/Paris", "eet": "Europe/Athens", "eest": "Europe/Athens",
    "ist": "Asia/Kolkata", "india": "Asia/Kolkata", "jst": "Asia/Tokyo", "aest": "Australia/Sydney", "aedt": "Australia/Sydney",
    "awst": "Australia/Perth", "nzst": "Pacific/Auckland", "nzdt": "Pacific/Auckland", "utc": "UTC", "z": "UTC",
}


def resolve_tz(text):
    """A time zone name from what someone typed or chose: a full name like America/New_York (any capitalisation), or a common
    abbreviation or word like EST, Pacific, BST. None if not recognised."""
    t = (text or "").strip()
    if not t:
        return None
    if t.lower() in TZ_ALIASES:
        return TZ_ALIASES[t.lower()]
    for name, _label in ZONE_CHOICES:
        if name.lower() == t.lower():
            return name
    return t if (valid_tz(t) and "/" in t) or t == "UTC" else None


def zone_label(name):
    return next((label for n, label in ZONE_CHOICES if n == name), name)




# ---------------------------------------------------------------------------------------------- time
def valid_tz(name):
    try:
        ZoneInfo(name)
        return True
    except Exception:
        return False


def _tz(name):
    try:
        return ZoneInfo(name or "UTC")
    except Exception:
        return timezone.utc


def _add_month(d):
    y, m = d.year + d.month // 12, d.month % 12 + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def _ordinal(n):
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def day_label(frequency, day):
    """'on Mondays' / 'on the 1st', or '' when the search has no set day."""
    if day is None or frequency == "daily":
        return ""
    if frequency == "monthly":
        return f"on the {_ordinal(day)}" if 1 <= day <= 28 else ""
    return f"on {WEEKDAYS[day]}s" if 0 <= day <= 6 else ""


def _matches(frequency, day, d):
    return d.day == day if frequency == "monthly" else d.weekday() == day


def next_due(frequency, hour, tz_name, last_run=None, now=None, day=None):
    """When a search should next run. Without a last run: the next time the clock reads `hour` in the organization's timezone.
    With one: that run's date plus one day / 7 / 14 / one month, at `hour`. A time in the past just means 'overdue, run at the next check'.
    With a set `day` (weekday 0-6 for weekly / every 2 weeks, day of month 1-28 for monthly): the first such day after the last run
    (for every 2 weeks, at least 8 days after it, so a run on the day itself lands two weeks on), or the next such day if it never ran."""
    now = now or datetime.now(timezone.utc)
    tz = _tz(tz_name)
    if day is not None and frequency in ("weekly", "biweekly", "monthly") and (0 <= day <= 6 or (frequency == "monthly" and 1 <= day <= 28)):
        if last_run is None:
            d = now.astimezone(tz).date()
            while not (_matches(frequency, day, d) and datetime.combine(d, dtime(hour), tz) > now):
                d += timedelta(days=1)
        else:
            d = last_run.astimezone(tz).date() + timedelta(days=8 if frequency == "biweekly" else 1)
            while not _matches(frequency, day, d):
                d += timedelta(days=1)
        return datetime.combine(d, dtime(hour), tz)
    if last_run is None:
        d = now.astimezone(tz).date()
        due = datetime.combine(d, dtime(hour), tz)
        return due if due > now else datetime.combine(d + timedelta(days=1), dtime(hour), tz)
    base = last_run.astimezone(tz).date()
    d = {"daily": base + timedelta(days=1), "weekly": base + timedelta(days=7), "biweekly": base + timedelta(days=14)}.get(frequency) or _add_month(base)
    return datetime.combine(d, dtime(hour), tz)


def month_start(tz_name, now=None):
    tz = _tz(tz_name)
    n = (now or datetime.now(timezone.utc)).astimezone(tz)
    return datetime(n.year, n.month, 1, tzinfo=tz)


# ---------------------------------------------------------------------------------------------- searching
def _fmt(d):
    return d.strftime("%Y/%m/%d")


def pubmed_search(query, d0, d1, retmax=0):
    """(count, ids, raw reply) for papers added to PubMed between two dates (inclusive). retmax=0 only counts."""
    pause = sources._entrez()
    h = Entrez.esearch(db="pubmed", term=query, datetype="edat", mindate=_fmt(d0), maxdate=_fmt(d1), retmax=retmax, **ncbi.kwargs())
    r = Entrez.read(h)
    h.close()
    time.sleep(pause)
    return int(r.get("Count", 0)), [str(x) for x in r.get("IdList", [])], r


def _epmc_terms(query):
    """PubMed field tags such as [Title/Abstract] mean nothing to Europe PMC, so preprints are searched by the words and phrases only."""
    return re.sub(r"\s+", " ", re.sub(r"\[[^\]]*\]", "", query)).strip()


def _epmc_rec(x):
    doi = (x.get("doi") or "").lower() or None
    authors = [a.strip() for a in (x.get("authorString") or "").rstrip(".").split(",") if a.strip()]
    return {"pmid": None, "doi": doi, "title": sources._txt(x.get("title") or "").rstrip("."), "authors": authors,
            "journal": (x.get("bookOrReportDetails") or {}).get("publisher") or "Preprint",
            "year": sources._year(x.get("firstPublicationDate") or x.get("pubYear")), "abstract": sources._txt(x.get("abstractText") or ""),
            "pub_types": ["Preprint"], "is_preprint": True, "epmc_id": x.get("id")}


def _epmc_get(params):
    """One Europe PMC request, with one retry: the service is sometimes slow or returns an empty reply."""
    last = None
    for attempt in range(2):
        try:
            r = requests.get(EPMC_URL, params=params, timeout=60, headers={"User-Agent": "byo-publication-bank/1.0"})
            r.raise_for_status()
            return r.json()
        except Exception as e:                      # noqa: BLE001
            last = e
            time.sleep(3 + 5 * attempt)
    raise last


def epmc_search(query, d0, d1, retmax=0):
    """(count, records) of bioRxiv / medRxiv preprints first posted between two dates, from Europe PMC. Uses Europe PMC's quick listing
    (title, authors, date, DOI); its full records with abstracts take 20 seconds or more per batch, so abstracts come from bioRxiv /
    medRxiv instead, and only for preprints that actually join the review queue (fill_preprint_abstract)."""
    terms = _epmc_terms(query)
    if not terms:
        return 0, []
    q = (f'({terms}) AND SRC:PPR AND (PUBLISHER:"bioRxiv" OR PUBLISHER:"medRxiv") AND FIRST_PDATE:[{d0:%Y-%m-%d} TO {d1:%Y-%m-%d}]')
    d = _epmc_get({"query": q, "format": "json", "resultType": "lite", "pageSize": max(1, min(retmax or 1, 100))})
    n = int(d.get("hitCount", 0))
    recs = [_epmc_rec(x) for x in (d.get("resultList") or {}).get("result", [])] if retmax else []
    return n, recs[:retmax]


def fill_preprint_abstract(rec):
    """Add the abstract to a preprint record from bioRxiv / medRxiv's own service (about a second each). Leaves it empty if not reachable."""
    if rec.get("abstract") or not rec.get("doi"):
        return rec
    server = "medrxiv" if "medrxiv" in (rec.get("journal") or "").lower() else "biorxiv"
    try:
        r = requests.get(f"https://api.biorxiv.org/details/{server}/{rec['doi']}", timeout=20, headers={"User-Agent": "byo-publication-bank/1.0"})
        coll = (r.json() or {}).get("collection") or []
        if coll:
            rec["abstract"] = sources._txt(coll[-1].get("abstract") or "")      # the latest version
    except Exception:                               # noqa: BLE001
        pass
    return rec


def hit_key(rec):
    if rec.get("pmid"):
        return f"pmid:{rec['pmid']}"
    if rec.get("doi"):
        return f"doi:{rec['doi']}"
    return f"epmc:{rec.get('epmc_id')}"


def preview(query, start, include_preprints, org_id=None):
    """What a search would find from `start` until today, without saving anything: counts, how PubMed read the search, and any warnings."""
    out = {"pubmed": None, "preprints": None, "translation": "", "warnings": [], "error": ""}
    if org_id:
        ncbi.use_org(org_id)
    today = datetime.now(timezone.utc).date()
    try:
        n, _ids, raw = pubmed_search(query, start, today)
        out["pubmed"] = n
        out["translation"] = str(raw.get("QueryTranslation") or "")
        if raw.get("ERROR"):
            out["error"] = f"PubMed could not read this search: {raw['ERROR']}"
        for k in ("WarningList", "ErrorList"):
            for vals in (raw.get(k) or {}).values():
                out["warnings"] += [f"Not found in PubMed: {v}" for v in vals]
    except Exception as e:
        out["error"] = apikey.scrub(f"Could not reach PubMed ({type(e).__name__}). Try again in a minute.")
        return out
    if include_preprints:
        try:
            out["preprints"] = epmc_search(query, start, today)[0]
        except Exception as e:
            out["warnings"].append(apikey.scrub(f"Could not check preprints right now ({type(e).__name__})."))
    return out


def choose_window(count_fn, start, today, cap):
    """The latest end date such that start..end holds at most `cap` papers (a long backlog is taken in date order over several runs).
    A single day is never split, so one very busy day can hold more than `cap`; the caller truncates and says so."""
    end = today
    n = count_fn(start, end)
    while n > cap and end > start:
        end = start + timedelta(days=(end - start).days // 2)
        n = count_fn(start, end)
    return end, n


# ---------------------------------------------------------------------------------------------- settings and people
def get_settings(conn, org_id):
    conn.execute("INSERT INTO alert_settings (org_id) VALUES (%s) ON CONFLICT DO NOTHING", (org_id,))
    conn.commit()
    r = conn.execute("SELECT monthly_cap, timezone, cap_notice_month, digest_hour, last_digest_at, last_digest_status FROM alert_settings WHERE org_id = %s",
                     (org_id,)).fetchone()
    return {"monthly_cap": float(r[0]), "timezone": r[1], "cap_notice_month": r[2], "digest_hour": r[3], "last_digest_at": r[4], "last_digest_status": r[5]}


def save_timezone(conn, org_id, text):
    """Set the organization's time zone (moves every saved search's schedule and the digest with it). Returns an error message or ''."""
    tz = resolve_tz(text)
    if not tz:
        return "That time zone was not recognised. Choose one from the list, or type a name like America/New_York or an abbreviation like EST."
    st = get_settings(conn, org_id)
    conn.execute("UPDATE alert_settings SET timezone = %s, next_digest_at = %s, updated_at = now() WHERE org_id = %s", (tz, next_due("daily", st["digest_hour"], tz), org_id))
    for sid, freq, hour, last, day in conn.execute("SELECT id, frequency, run_hour, last_run_at, run_day FROM saved_searches WHERE org_id = %s AND active", (org_id,)).fetchall():
        conn.execute("UPDATE saved_searches SET next_due_at = %s WHERE id = %s", (next_due(freq, hour, tz, last, day=day), sid))
    conn.commit()
    return ""


def save_settings(conn, org_id, cap, tz=None):
    """The monthly limit (US dollars) for reading new papers (and, if given, the time zone). Returns an error message, or '' when saved."""
    if tz is None:
        tz = get_settings(conn, org_id)["timezone"]
    try:
        cap = round(float(cap), 2)
    except (TypeError, ValueError):
        return "Enter the monthly limit as a number of dollars."
    if not 0 <= cap <= 10000:
        return "The monthly limit must be between $0 and $10,000."
    tz = resolve_tz(tz)
    if not tz:
        return "That time zone was not recognised. Use a name like America/New_York or an abbreviation like EST."
    get_settings(conn, org_id)
    hour = get_settings(conn, org_id)["digest_hour"]
    conn.execute("UPDATE alert_settings SET monthly_cap = %s, timezone = %s, next_digest_at = %s, updated_at = now() WHERE org_id = %s",
                 (cap, tz, next_due("daily", hour, tz), org_id))
    for sid, freq, hour, last, day in conn.execute("SELECT id, frequency, run_hour, last_run_at, run_day FROM saved_searches WHERE org_id = %s AND active", (org_id,)).fetchall():
        conn.execute("UPDATE saved_searches SET next_due_at = %s WHERE id = %s", (next_due(freq, hour, tz, last, day=day), sid))
    conn.commit()
    return ""


def folder_of(conn, org_id):
    from pubbank import orgs
    row = conn.execute("SELECT slug FROM organizations WHERE id = %s", (org_id,)).fetchone()
    for cfg in orgs.list_orgs():
        if row and cfg["db_slug"] == row[0]:
            return cfg["folder"]
    raise RuntimeError("The organization's folder was not found.")


def eligible_people(conn, folder):
    """People who can be chosen to receive alerts: administrators, and members who are allowed to review new papers."""
    return [{"id": r[0], "name": r[1] or r[2], "email": r[2], "role": r[3]} for r in conn.execute(
        """SELECT u.id, u.name, u.email, m.role FROM memberships m JOIN users u ON u.id = m.user_id
           WHERE m.org_folder = %s AND u.active AND (m.role = 'admin' OR m.can_review) ORDER BY lower(u.email)""", (folder,))]


# ---------------------------------------------------------------------------------------------- saved searches
COLS = ("id, org_id, name, query, frequency, run_hour, start_date, searched_through, include_preprints, email_if_empty, recipients, active, "
        "next_due_at, last_run_at, last_status, last_mail_error, remind_unreviewed, last_reminded_at, last_found, run_day")
KEYS = [c.strip() for c in COLS.split(",")]


def _row(r):
    d = dict(zip(KEYS, r))
    d["recipients"] = list(d["recipients"] or [])
    return d


def get_search(conn, sid, org_id=None):
    r = conn.execute(f"SELECT {COLS} FROM saved_searches WHERE id = %s" + (" AND org_id = %s" if org_id else ""), (sid, org_id) if org_id else (sid,)).fetchone()
    return _row(r) if r else None


def list_searches(conn, org_id):
    pending = {r[0]: r[1] for r in conn.execute("SELECT search_id, count(*) FROM search_hits WHERE org_id = %s AND status = 'pending' GROUP BY 1", (org_id,))}
    out = []
    for r in conn.execute(f"SELECT {COLS} FROM saved_searches WHERE org_id = %s ORDER BY lower(name), id", (org_id,)):
        d = _row(r)
        d["pending"] = pending.get(d["id"], 0)
        d["day_label"] = day_label(d["frequency"], d["run_day"])
        out.append(d)
    return out


def save_search(conn, org_id, folder, user_id, sid, f):
    """Create (sid None) or edit a search from form values `f`. Returns (id, error message)."""
    name, query = (f.get("name") or "").strip()[:80], (f.get("query") or "").strip()
    freq = f.get("frequency")
    if not name or not query:
        return None, "Give the search a name and a PubMed search."
    if len(query) > 1000:
        return None, "That search is longer than 1,000 characters."
    if freq not in FREQUENCIES:
        return None, "Choose how often the search should run."
    try:
        hour = int(f.get("run_hour"))
        assert 0 <= hour <= 23
    except Exception:
        return None, "Choose an hour of the day (0-23)."
    day = None
    if freq != "daily" and str(f.get("run_day") or "").strip() != "":
        try:
            day = int(f.get("run_day"))
            assert (1 <= day <= 28) if freq == "monthly" else (0 <= day <= 6)
        except Exception:
            return None, "Choose a day of the month (1-28)." if freq == "monthly" else "Choose a day of the week."
    st = get_settings(conn, org_id)
    today = datetime.now(_tz(st["timezone"])).date()
    try:
        start = date.fromisoformat((f.get("start_date") or "")[:10])
    except ValueError:
        return None, "Choose a start date."
    start = min(start, today)
    people = {p["id"] for p in eligible_people(conn, folder)}
    recips = [i for i in dict.fromkeys(int(x) for x in (f.get("recipients") or []) if str(x).isdigit()) if i in people] or ([user_id] if user_id else [])
    inc, empty, remind = bool(f.get("include_preprints")), bool(f.get("email_if_empty")), bool(f.get("remind_unreviewed"))
    if sid:
        old = get_search(conn, sid, org_id)
        if not old:
            return None, "That search no longer exists."
        through = start if start != old["start_date"] else old["searched_through"]
        same = (freq, hour, day) == (old["frequency"], old["run_hour"], old["run_day"])
        due = old["next_due_at"] if same else next_due(freq, hour, st["timezone"], old["last_run_at"], day=day)
        conn.execute("""UPDATE saved_searches SET name=%s, query=%s, frequency=%s, run_hour=%s, start_date=%s, searched_through=%s, include_preprints=%s,
                        email_if_empty=%s, recipients=%s, next_due_at=%s, remind_unreviewed=%s, run_day=%s WHERE id=%s AND org_id=%s""",
                     (name, query, freq, hour, start, through, inc, empty, Jsonb(recips), due, remind, day, sid, org_id))
    else:
        sid = conn.execute("""INSERT INTO saved_searches (org_id, name, query, frequency, run_hour, start_date, searched_through, include_preprints,
                              email_if_empty, recipients, next_due_at, created_by, remind_unreviewed, run_day) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                           (org_id, name, query, freq, hour, start, start, inc, empty, Jsonb(recips), next_due(freq, hour, st["timezone"], day=day), user_id, remind,
                            day)).fetchone()[0]
    conn.commit()
    return sid, ""


def delete_search(conn, org_id, sid):
    """Removes the search. Its papers stay in the queue and rejected ones stay remembered, so nothing already decided comes back."""
    conn.execute("DELETE FROM saved_searches WHERE id = %s AND org_id = %s", (sid, org_id))
    conn.commit()


def set_active(conn, org_id, sid, active):
    st = get_settings(conn, org_id)
    s = get_search(conn, sid, org_id)
    if s:
        conn.execute("UPDATE saved_searches SET active = %s, next_due_at = %s WHERE id = %s",
                     (active, next_due(s["frequency"], s["run_hour"], st["timezone"], s["last_run_at"], day=s["run_day"]) if active else s["next_due_at"], sid))
        conn.commit()


# ---------------------------------------------------------------------------------------------- running a search
def _norm_title(t):
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", (t or "").lower()).split())


def _title_pool(conn, org_id):
    """Titles already in the library or the queue, so a preprint and its later journal version (or the reverse) are flagged, not silently doubled."""
    labels, norm = [], []
    for title, kind in conn.execute("SELECT title, 'paper' FROM papers WHERE org_id = %s AND title IS NOT NULL "
                                    "UNION ALL SELECT title, 'queue' FROM search_hits WHERE org_id = %s AND title IS NOT NULL AND status <> 'rejected'", (org_id, org_id)):
        n = _norm_title(title)
        if len(n) >= 20:
            labels.append((title, kind))
            norm.append(n)
    return labels, norm


def _dup_note(title, pool):
    labels, norm = pool
    n = _norm_title(title)
    if len(n) < 20 or not norm:
        return None
    m = process.extractOne(n, norm, scorer=fuzz.token_sort_ratio, score_cutoff=DUP_SCORE)
    if not m:
        return None
    t, kind = labels[m[2]]
    return f"Very similar to a paper {'already in the library' if kind == 'paper' else 'already in the review queue'}: \"{t[:120]}\". It may be the preprint or journal version of the same work."


def run_search(sid):
    """Look for new papers for one saved search, queue them, and email the recipients. Never raises: problems are written to last_status."""
    conn = connect()
    try:
        s = get_search(conn, sid)
        if not s:
            return
        st = get_settings(conn, s["org_id"])
        now = datetime.now(timezone.utc)
        ncbi.use_org(s["org_id"])
        if not ncbi.has_contact(s["org_id"]):
            conn.execute("UPDATE saved_searches SET last_status = %s, last_run_at = %s, next_due_at = %s WHERE id = %s",
                         (ncbi.MISSING + " This search will try again once it is added.", now, now + timedelta(hours=6), sid))
            conn.commit()
            return
        try:
            today = now.astimezone(_tz(st["timezone"])).date()
            start = min(s["searched_through"], today)
            inc = s["include_preprints"]

            preprint_problem = []                   # the preprint service failing never loses the PubMed results

            def count(a, b):
                n = pubmed_search(s["query"], a, b)[0]
                if inc and not preprint_problem:
                    try:
                        n += epmc_search(s["query"], a, b)[0]
                    except Exception as e:          # noqa: BLE001
                        preprint_problem.append(type(e).__name__)
                return n

            end, total = choose_window(count, start, today, PER_RUN_CAP)
            _n, ids, _raw = pubmed_search(s["query"], start, end, retmax=PER_RUN_CAP)
            found = sources.fetch_pubmed(ids) if ids else {}
            recs = [found[i] for i in ids if i in found]
            if inc and not preprint_problem:
                try:
                    recs += epmc_search(s["query"], start, end, retmax=PER_RUN_CAP)[1]
                except Exception as e:              # noqa: BLE001
                    preprint_problem.append(type(e).__name__)
            added, already, skipped = _queue(conn, s, recs)
            if preprint_problem:                    # keep the PubMed papers, but look at the same dates again soon so no preprint is missed
                conn.execute("UPDATE saved_searches SET last_run_at = %s, last_found = %s, last_status = %s, next_due_at = %s WHERE id = %s",
                             (now, added, (f"{added} new paper{'' if added == 1 else 's'} from PubMed for review. The preprint service (Europe PMC) did not "
                                          f"respond, so preprints will be checked again in an hour."), now + timedelta(hours=1), sid))
                conn.commit()
                return
            behind = end < today
            parts = [f"{added} new paper{'' if added == 1 else 's'} for review" if added else "Nothing new"]
            if already:
                parts.append(f"{already} already in the library, the queue or rejected before")
            if skipped:
                parts.append(f"{skipped} editorials, comments or similar left out")
            if total > PER_RUN_CAP and not behind:
                parts.append(f"one day had more than {PER_RUN_CAP} matches and only the first {PER_RUN_CAP} were queued: narrow the search")
            if behind:
                parts.append(f"working through older papers (checked up to {end:%b %d, %Y})")
            conn.execute("""UPDATE saved_searches SET searched_through = %s, last_run_at = %s, last_status = %s, next_due_at = %s, last_found = %s WHERE id = %s""",
                         (end, now, ". ".join(parts) + ".", now + timedelta(minutes=2) if behind else next_due(s["frequency"], s["run_hour"], st["timezone"], now, day=s["run_day"]), added, sid))
            conn.commit()
        except Exception as e:                      # noqa: BLE001
            conn.rollback()
            msg = apikey.scrub(f"{type(e).__name__}: {e}")[:300]
            log.warning("saved search %s failed: %s", sid, msg)
            conn.execute("UPDATE saved_searches SET last_status = %s, last_run_at = %s, next_due_at = %s WHERE id = %s",
                         (f"Could not finish this check ({msg}). It will try again in an hour.", now, now + timedelta(hours=1), sid))
            conn.commit()
    finally:
        conn.close()


def _queue(conn, s, recs):
    """Put new papers in the review queue. Returns (queued, already known, left out as not a research paper)."""
    org_id = s["org_id"]
    have_pm, have_doi, _rel = sources.existing_keys(conn, org_id)
    seen = {r[0] for r in conn.execute("SELECT hit_key FROM search_hits WHERE org_id = %s", (org_id,))}
    pool = _title_pool(conn, org_id)
    queued = already = skipped = 0
    for rec in recs:
        if any(t in sources.NON_PAPER_TYPES for t in (rec.get("pub_types") or [])):
            skipped += 1
            continue
        key = hit_key(rec)
        if key in seen or (rec.get("pmid") and str(rec["pmid"]) in have_pm) or (rec.get("doi") and rec["doi"] in have_doi):
            already += 1
            continue
        seen.add(key)
        if rec.get("is_preprint"):
            fill_preprint_abstract(rec)
        hint = "preprint" if rec.get("is_preprint") else ("pmc" if rec.get("pmcid") else "abstract")
        note = _dup_note(rec.get("title"), pool)
        queued += conn.execute("""INSERT INTO search_hits (org_id, search_id, hit_key, title, is_preprint, text_hint, possible_dup, rec)
                                  VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (org_id, hit_key) DO NOTHING""",
                               (org_id, s["id"], key, (rec.get("title") or key)[:400], bool(rec.get("is_preprint")), hint, note, Jsonb(rec))).rowcount
    conn.commit()
    return queued, already, skipped


# ---------------------------------------------------------------------------------------------- email
def _base():
    return os.environ.get("PUBBANK_BASE_URL", "").rstrip("/")


def notify_admins(conn, org_id, subject, body):
    folder = folder_of(conn, org_id)
    sent = 0
    for (em,) in conn.execute("SELECT u.email FROM memberships m JOIN users u ON u.id = m.user_id WHERE m.org_folder = %s AND m.role = 'admin' AND u.active", (folder,)).fetchall():
        try:
            mailer.send(em, subject, body)
            sent += 1
        except Exception as e:                      # noqa: BLE001
            log.warning("could not email an administrator: %s", apikey.scrub(str(e))[:120])
    return sent


# ---------------------------------------------------------------------------------------------- review and adding to the library
def pending_hits(conn, org_id):
    return [{"id": r[0], "title": r[1], "rec": r[2], "hint": r[3], "dup": r[4], "search": r[5] or "(search removed)", "found": r[6]} for r in conn.execute(
        """SELECT h.id, h.title, h.rec, h.text_hint, h.possible_dup, s.name, h.found_at FROM search_hits h LEFT JOIN saved_searches s ON s.id = h.search_id
           WHERE h.org_id = %s AND h.status = 'pending' ORDER BY s.name, h.id""", (org_id,))]


def pending_count(conn, org_id):
    return conn.execute("SELECT count(*) FROM search_hits WHERE org_id = %s AND status = 'pending'", (org_id,)).fetchone()[0]


def decide(conn, org_id, ids, action, user_id):
    """Approve or reject queued papers. Only papers still pending are touched, so two reviewers cannot decide the same paper twice. Returns how many."""
    new = "approved" if action == "approve" else "rejected"
    n = conn.execute("UPDATE search_hits SET status = %s, decided_at = now(), decided_by = %s WHERE org_id = %s AND id = ANY(%s) AND status = 'pending'",
                     (new, user_id, org_id, list(ids))).rowcount
    conn.commit()
    return n


def retry_failed(conn, org_id):
    n = conn.execute("UPDATE search_hits SET status = 'approved', error = NULL WHERE org_id = %s AND status = 'failed'", (org_id,)).rowcount
    conn.commit()
    return n


def process_approved(org_id):
    """Add approved papers to the library (the same path as a pasted list of PubMed IDs), then let the AI reading step follow. Returns True if it ran."""
    if sources.busy(org_id):
        return False                                # another import is running; the next check tries again
    ncbi.use_org(org_id)
    conn = connect()
    try:
        rows = conn.execute("""UPDATE search_hits SET status = 'importing', claimed_at = now() WHERE org_id = %s AND status = 'approved'
                               RETURNING id, hit_key, rec""", (org_id,)).fetchall()
        conn.commit()
        if not rows:
            return False
        by_pmid, preprints = {}, []
        for _id, _key, rec in rows:
            if rec.get("pmid"):
                by_pmid[str(rec["pmid"])] = rec
            else:
                preprints.append(fill_preprint_abstract(rec))     # a preprint without its abstract would be kept only as a citation
        jid = sources.new_job("alerts", f"{len(rows)} approved papers", org_id)
        sources._ingest(jid, org_id, by_pmid, preprints, "alert")
        job = sources.get_job(jid)
        for hid, _key, rec in rows:
            paper = conn.execute("SELECT id FROM papers WHERE org_id = %s AND (pmid = %s OR (doi IS NOT NULL AND doi = %s) OR relpath = %s) LIMIT 1",
                                 (org_id, rec.get("pmid"), rec.get("doi"), f"pmid:{rec['pmid']}" if rec.get("pmid") else sources._ref_key(rec))).fetchone()
            if paper:
                conn.execute("UPDATE search_hits SET status = 'added', paper_id = %s, error = NULL WHERE id = %s", (paper[0], hid))
            else:
                conn.execute("UPDATE search_hits SET status = 'failed', error = %s WHERE id = %s", ((job.get("error") or "The paper could not be added.")[:300], hid))
        conn.commit()
        return True
    finally:
        conn.close()


def recent_added(conn, org_id, days=30):
    return [{"title": r[0], "preprint": r[1], "when": r[2], "level": r[3], "paper_id": r[4]} for r in conn.execute(
        """SELECT h.title, h.is_preprint, h.decided_at, p.text_level, p.id FROM search_hits h LEFT JOIN papers p ON p.id = h.paper_id
           WHERE h.org_id = %s AND h.status = 'added' AND h.decided_at > now() - make_interval(days => %s) ORDER BY h.decided_at DESC LIMIT 100""", (org_id, days))]


def failed_hits(conn, org_id):
    return [{"id": r[0], "title": r[1], "error": r[2]} for r in conn.execute(
        "SELECT id, title, error FROM search_hits WHERE org_id = %s AND status = 'failed' ORDER BY id DESC LIMIT 50", (org_id,))]


def in_progress(conn, org_id):
    return conn.execute("SELECT count(*) FROM search_hits WHERE org_id = %s AND status IN ('approved', 'importing')", (org_id,)).fetchone()[0]


# ---------------------------------------------------------------------------------------------- reading new papers (the AI cost), held to a monthly limit
def backlog_ids(conn, org_id):
    """Papers added through alerts that have never been read by the AI (a failed read counts as tried, so a failure is never repeated at cost)."""
    return [r[0] for r in conn.execute(
        """SELECT p.id FROM papers p WHERE p.org_id = %s AND p.source = 'alert' AND p.in_bank AND p.parse_status = 'ok'
              AND p.text_level IN ('full_text', 'abstract_only') AND NOT EXISTS (SELECT 1 FROM extractions e WHERE e.paper_id = p.id)
           ORDER BY p.id""", (org_id,))]


def month_spent(conn, org_id, tz_name):
    """Dollars committed this month to reading alert papers: the real cost once a run has finished, the estimate while it is in flight."""
    from pubbank import batch_run
    batch_run.ensure_table(conn)                    # the runs table is created on first use, so make sure it exists before joining it
    return float(conn.execute(
        """SELECT COALESCE(SUM(COALESCE(NULLIF(er.cost_usd, 0), a.est_usd)), 0) FROM alert_extractions a LEFT JOIN extraction_runs er ON er.id = a.run_id
           WHERE a.org_id = %s AND a.created_at >= %s""", (org_id, month_start(tz_name))).fetchone()[0])


def extraction_problem(folder):
    """Why AI reading cannot start for this organization right now ('' when it can)."""
    from pubbank import orgs, samples, schema_edit
    if not samples.template_path(folder):
        return "The extraction schema has not been set up yet."
    if orgs.load(folder)["schema_approved"] != schema_edit.view(folder)["version"]:
        return "The extraction schema is not approved, or was changed since it was approved."
    if not apikey.has_key(folder):
        return "No Anthropic API key is set."
    return ""


def plan_extraction(conn, folder, org_id, budget=None):
    """Which waiting papers to read and what it would cost: {ids, est, limit, blocked}. With a budget, only as many papers as fit."""
    from pubbank import batch_run
    ids = backlog_ids(conn, org_id)
    if not ids:
        return {"ids": [], "est": None, "limit": 0, "blocked": ""}
    est = batch_run.estimate(conn, folder, ids)
    if budget is not None and est["high"] > budget:
        per = est["high"] / len(ids)
        k = int(budget // per) if per > 0 and budget > 0 else 0
        if k < 1:
            return {"ids": [], "est": est, "limit": 0, "blocked": "cap"}
        ids = ids[:k]
        est = batch_run.estimate(conn, folder, ids)
        if est["expected"] > budget:
            return {"ids": [], "est": est, "limit": 0, "blocked": "cap"}
    top = est["high"] if budget is None else min(budget, est["high"])
    return {"ids": ids, "est": est, "limit": max(math.ceil(top * 100) / 100, math.ceil(est["expected"] * 100) / 100), "blocked": ""}


def start_extraction(conn, folder, org_id, plan):
    from pubbank import batch_run
    run_id = batch_run.create(conn, org_id, folder, plan["ids"], plan["limit"])
    conn.execute("INSERT INTO alert_extractions (org_id, run_id, est_usd) VALUES (%s, %s, %s)", (org_id, run_id, plan["est"]["expected"]))
    conn.commit()
    threading.Thread(target=batch_run.start, args=(folder, run_id), daemon=True).start()
    return run_id


_last_auto = {}


def auto_extract(org_id, force=False):
    """Read newly added papers with the extraction already set up, as far as the monthly limit allows. A limit of $0 (the starting value) reads nothing."""
    if not force and time.time() - _last_auto.get(org_id, 0) < 600:
        return
    _last_auto[org_id] = time.time()
    from pubbank import batch_run
    conn = connect()
    try:
        st = get_settings(conn, org_id)
        if st["monthly_cap"] <= 0:
            return
        folder = folder_of(conn, org_id)
        if extraction_problem(folder) or batch_run.active(conn, org_id) or not backlog_ids(conn, org_id):
            return
        remaining = round(st["monthly_cap"] - month_spent(conn, org_id, st["timezone"]), 2)
        plan = plan_extraction(conn, folder, org_id, max(remaining, 0))
        if plan["ids"]:
            start_extraction(conn, folder, org_id, plan)
        elif plan["blocked"] == "cap":
            month = month_start(st["timezone"]).strftime("%Y-%m")
            if st["cap_notice_month"] != month:
                n = len(backlog_ids(conn, org_id))
                notify_admins(conn, org_id, "New papers are waiting: the monthly reading limit has been reached",
                              f"{n} paper{'' if n == 1 else 's'} added from saved searches {'is' if n == 1 else 'are'} waiting to be read by the AI. The monthly limit of "
                              f"${st['monthly_cap']:.2f} would be exceeded, so reading is paused. It resumes automatically next month. To read them sooner, raise the limit "
                              f"or read them now:\n{_base()}/org/{folder}/alerts\n")
                conn.execute("UPDATE alert_settings SET cap_notice_month = %s WHERE org_id = %s", (month, org_id))
                conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------------------------------------- the background check
def _claim(conn, sid):
    got = conn.execute("UPDATE saved_searches SET next_due_at = now() + interval '30 minutes' WHERE id = %s AND active AND next_due_at <= now() RETURNING 1", (sid,)).fetchone()
    conn.commit()
    return bool(got)


def tick():
    conn = connect()
    try:
        conn.execute("UPDATE search_hits SET status = 'approved' WHERE status = 'importing' AND claimed_at < now() - interval '30 minutes'")
        conn.commit()
        due = [r[0] for r in conn.execute("SELECT id FROM saved_searches WHERE active AND next_due_at <= now() ORDER BY next_due_at")]
        approved = [r[0] for r in conn.execute("SELECT DISTINCT org_id FROM search_hits WHERE status = 'approved'")]
        auto = [r[0] for r in conn.execute("SELECT org_id FROM alert_settings WHERE monthly_cap > 0")]
        claimed = [sid for sid in due if _claim(conn, sid)]
    finally:
        conn.close()
    for sid in claimed:
        run_search(sid)
    from pubbank import digest                      # one combined email per person, at each organization's digest time
    conn = connect()
    try:
        digests = digest.due_orgs(conn)
    finally:
        conn.close()
    for oid in digests:
        digest.send_digest(oid)
    for oid in approved:
        process_approved(oid)
    for oid in auto:
        auto_extract(oid)


def watch_forever(interval=60):
    """Background thread started with the app. Set PUBBANK_ALERTS_OFF=1 to switch scheduled checks off (for example on a laptop used for development)."""
    if os.environ.get("PUBBANK_ALERTS_OFF") == "1":
        return
    time.sleep(30)                                  # let start-up (migrations) finish first
    while True:
        try:
            tick()
        except Exception as e:                      # noqa: BLE001
            log.warning("alerts check failed: %s", apikey.scrub(f"{type(e).__name__}: {e}")[:200])
        time.sleep(interval)
