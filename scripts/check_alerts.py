"""Check the literature-alerts feature without touching the internet, the AI, or any real organization.

  .venv/Scripts/python.exe scripts/check_alerts.py

Part 1 is pure logic (schedules, date windows, who may open which page). Part 2 uses a throwaway organization in the database (removed at the end),
with PubMed, Europe PMC, email and the search index replaced by stand-ins, and walks one search through: queue, de-duplicate, review, remember
a rejection, add to the library, and the monthly spending limit. Prints "ok" or "WRONG" for each check; exits 1 if anything is wrong.
"""
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

from zoneinfo import ZoneInfo  # noqa: E402

from app import access  # noqa: E402
from pubbank import alerts, auth, digest, mailer, ncbi, sources  # noqa: E402
from pubbank.db import connect  # noqa: E402

bad = 0


def check(label, cond):
    global bad
    bad += not cond
    print(("ok     " if cond else "WRONG  ") + label)


def part1():
    ny = ZoneInfo("America/New_York")
    now = datetime(2026, 11, 22, 15, 0, tzinfo=ny).astimezone(timezone.utc)          # Sunday 3 pm in New York
    d = alerts.next_due("daily", 8, "America/New_York", None, now)
    check("first run is the next 8 a.m. (tomorrow, since 8 a.m. has passed)", d == datetime(2026, 11, 23, 8, tzinfo=ny))
    d = alerts.next_due("daily", 18, "America/New_York", None, now)
    check("first run is today when the hour is still ahead", d == datetime(2026, 11, 22, 18, tzinfo=ny))
    last = datetime(2026, 11, 22, 8, tzinfo=ny)
    check("daily: next day at the hour", alerts.next_due("daily", 8, "America/New_York", last, now) == datetime(2026, 11, 23, 8, tzinfo=ny))
    check("weekly: seven days later", alerts.next_due("weekly", 8, "America/New_York", last, now) == datetime(2026, 11, 29, 8, tzinfo=ny))
    check("every 2 weeks: fourteen days later", alerts.next_due("biweekly", 8, "America/New_York", last, now) == datetime(2026, 12, 6, 8, tzinfo=ny))
    check("monthly: same day next month", alerts.next_due("monthly", 8, "America/New_York", last, now) == datetime(2026, 12, 22, 8, tzinfo=ny))
    check("monthly clamps the day (Jan 31 -> Feb 28)", alerts.next_due("monthly", 8, "UTC", datetime(2027, 1, 31, 9, tzinfo=timezone.utc), now).date() == date(2027, 2, 28))
    check("a bad timezone name does not crash", alerts.next_due("daily", 8, "Not/AZone", None, now) is not None and not alerts.valid_tz("Not/AZone"))
    check("a run that is long overdue is due now, not skipped", alerts.next_due("weekly", 8, "UTC", datetime(2026, 1, 1, tzinfo=timezone.utc), now) < now)
    # a set day of the week / month (Nov 22, 2026 is a Sunday; Wednesday = 2)
    nd = lambda f, last, day: alerts.next_due(f, 8, "America/New_York", last, now, day=day)     # noqa: E731
    check("weekly on Wednesdays, never run: the coming Wednesday", nd("weekly", None, 2) == datetime(2026, 11, 25, 8, tzinfo=ny))
    check("weekly on Sundays, never run, 8 a.m. passed: next Sunday", nd("weekly", None, 6) == datetime(2026, 11, 29, 8, tzinfo=ny))
    check("weekly on Wednesdays after a Wednesday run: a week later", nd("weekly", datetime(2026, 11, 25, 8, tzinfo=ny), 2) == datetime(2026, 12, 2, 8, tzinfo=ny))
    check("weekly: day changed to Wednesday after a Sunday run: that Wednesday", nd("weekly", last, 2) == datetime(2026, 11, 25, 8, tzinfo=ny))
    check("every 2 weeks on Wednesdays after a Wednesday run: two weeks later", nd("biweekly", datetime(2026, 11, 25, 8, tzinfo=ny), 2) == datetime(2026, 12, 9, 8, tzinfo=ny))
    check("every 2 weeks: day changed, never sooner than 8 days", nd("biweekly", last, 2) == datetime(2026, 12, 2, 8, tzinfo=ny))
    check("monthly on the 1st, never run: Dec 1", nd("monthly", None, 1) == datetime(2026, 12, 1, 8, tzinfo=ny))
    check("monthly on the 1st after a Dec 1 run: Jan 1", nd("monthly", datetime(2026, 12, 1, 8, tzinfo=ny), 1) == datetime(2027, 1, 1, 8, tzinfo=ny))
    check("monthly on the 28th works in February", nd("monthly", datetime(2027, 1, 28, 8, tzinfo=ny), 28) == datetime(2027, 2, 28, 8, tzinfo=ny))
    check("daily ignores a day", nd("daily", last, 3) == datetime(2026, 11, 23, 8, tzinfo=ny))
    check("no day set keeps the old rule", nd("weekly", last, None) == datetime(2026, 11, 29, 8, tzinfo=ny))
    check("day labels", (alerts.day_label("weekly", 0), alerts.day_label("monthly", 22), alerts.day_label("daily", 3), alerts.day_label("monthly", None))
          == ("on Mondays", "on the 22nd", "", ""))

    counts = {}
    start, today = date(2026, 1, 1), date(2026, 11, 22)

    def count(a, b):
        counts["calls"] = counts.get("calls", 0) + 1
        return (b - a).days + 1                      # one paper a day
    end, n = alerts.choose_window(count, start, today, 100)
    check("a long backlog is taken in a window of at most the cap", n <= 100 and start <= end < today)
    end, n = alerts.choose_window(lambda a, b: 3, start, today, 100)
    check("a small result takes everything up to today", end == today and n == 3)
    end, n = alerts.choose_window(lambda a, b: 500, start, today, 100)
    check("one very busy day is not split further (ends, and reports the real count)", end == start and n == 500)

    check("preprint searches drop PubMed field tags", alerts._epmc_terms('DADA2[Title/Abstract] OR "ADA2 deficiency"[tiab]') == 'DADA2 OR "ADA2 deficiency"')
    check("title similarity flags a near-identical title", alerts._dup_note("Deficiency of adenosine deaminase 2: a systematic review of cases",
          ([("Deficiency of Adenosine Deaminase 2 - a systematic review of cases.", "paper")], [alerts._norm_title("Deficiency of Adenosine Deaminase 2 - a systematic review of cases.")])) is not None)
    check("different titles are not flagged", alerts._dup_note("Zebrafish model of vascular inflammation and neutrophil recruitment", ([("Mouse model of arthritis in older animals", "paper")], [alerts._norm_title("Mouse model of arthritis in older animals")])) is None)

    check("/alerts/review is a reviewer page", access.classify("/org/exd/alerts/review") == ("reviewer", "exd"))
    check("/alerts/review/decide is a reviewer page", access.classify("/org/exd/alerts/review/decide") == ("reviewer", "exd"))
    check("/alerts is administrators only", access.classify("/org/exd/alerts") == ("admin", "exd"))
    check("saving, running and settings are administrators only", all(access.classify(f"/org/exd/alerts/{x}")[0] == "admin" for x in ("save", "settings", "1/run", "preview", "retry")))
    member = {"is_super": False, "orgs": {"exd": "member"}, "review": set()}
    rev = {"is_super": False, "orgs": {"exd": "member"}, "review": {"exd"}}
    admin = {"is_super": False, "orgs": {"exd": "admin"}, "review": set()}
    check("a plain member cannot review", not auth.allows(member, "exd", "reviewer"))
    check("a member allowed to review can, but cannot administer", auth.allows(rev, "exd", "reviewer") and not auth.allows(rev, "exd", "admin") and auth.allows(rev, "exd", "member"))
    check("an administrator can review", auth.allows(admin, "exd", "reviewer"))
    check("review permission in one organization does not carry to another", not auth.allows(rev, "other", "reviewer"))

    # the organization's logo in emails: a PNG at a signed public address (uses a throwaway organization folder, removed at the end)
    import io
    import shutil
    from PIL import Image
    from pubbank import digest, orgs
    tmp = orgs.ORGS_DIR / "zz-logo-check"
    tmp.mkdir(exist_ok=True)
    try:
        os.environ["PUBBANK_BASE_URL"] = "https://example.test"
        check("access: the email-logo address is public (email programs don't sign in)", access.classify("/email-logo/x-y.png")[0] == "public")
        check("without a PNG logo, emails show the name", digest.email_logo_url("zz-logo-check") == "")
        check("an image that is not a PNG is refused", digest.save_email_logo("zz-logo-check", b"<svg></svg>") != "")
        buf = io.BytesIO()
        Image.new("RGB", (1800, 300), "red").save(buf, format="PNG")
        check("a PNG is saved, shrunk to fit 600 x 200", not digest.save_email_logo("zz-logo-check", buf.getvalue())
              and Image.open(tmp / "email-logo.png").size == (600, 100))
        url = digest.email_logo_url("zz-logo-check")
        name = url.rsplit("/", 1)[-1][:-4]
        check("the email links to a signed address that serves the PNG", url.startswith("https://example.test/email-logo/zz-logo-check-")
              and digest.resolve_logo_request(name) == tmp / "email-logo.png")
        check("a wrong or guessed signature serves nothing", digest.resolve_logo_request("zz-logo-check-" + "0" * 20) is None
              and digest.resolve_logo_request("dada2-" + name.rsplit("-", 1)[-1]) is None and digest.resolve_logo_request("../x") is None)
        _s, _t, body = digest.compose("Logo Org", "zz-logo-check", "#2B6E5E", [("S", [{"title": "T", "url": "", "preprint": False}], 0)], [], [], logo_url=url)
        check("the email shows the logo, with the organization's name as its alternative text", f'src="{url}"' in body and 'alt="Logo Org"' in body)
        digest.remove_email_logo("zz-logo-check")
        check("removing it goes back to the name", digest.email_logo_url("zz-logo-check") == "")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def rec(pmid, title, **kw):
    return {"pmid": pmid, "doi": kw.pop("doi", f"10.1/{pmid}"), "title": title, "authors": ["Ada Lovelace"], "journal": "J Test", "year": 2026,
            "abstract": "A long enough abstract about the topic. " * 8, "pub_types": kw.pop("pub_types", ["Journal Article"]), "pmcid": kw.pop("pmcid", None), **kw}


def part2():
    conn = connect()
    slug = "zz-alerts-check"
    sent = []
    oid = None
    real = (alerts.pubmed_search, alerts.epmc_search, sources.fetch_pubmed, alerts.folder_of, mailer.send, mailer.configured, sources.prepare_search,
            sources.fetch_pmc_sections, sources.fetch_epmc_sections)
    try:
        conn.execute("DELETE FROM organizations WHERE slug = %s", (slug,))
        oid = conn.execute("INSERT INTO organizations (slug, name) VALUES (%s, 'Alerts check') RETURNING id", (slug,)).fetchone()[0]
        conn.execute("DELETE FROM users WHERE email = 'zz-alerts@example.org'")
        auth.create_user(conn, "zz-alerts@example.org", "Rev One")
        uid = conn.execute("SELECT id FROM users WHERE email = 'zz-alerts@example.org'").fetchone()[0]
        conn.execute("INSERT INTO memberships (user_id, org_folder, role, can_review) VALUES (%s, 'zz-alerts-check', 'member', true) ON CONFLICT (user_id, org_folder) DO UPDATE SET can_review = true", (uid,))
        conn.commit()
        # an existing library paper, so we can check de-duplication
        sources.save_paper(conn, oid, rec("100", "Existing paper about adenosine deaminase deficiency", doi="10.1/100"), "pubmed_id")

        pubmed = {"ids": ["100", "101", "102", "103"]}
        pm_recs = {"100": rec("100", "Existing paper about adenosine deaminase deficiency", doi="10.1/100"),
                   "101": rec("101", "A new study of adenosine deaminase two in patients", pmcid="PMC1"),
                   "102": rec("102", "Editorial on adenosine biology", pub_types=["Editorial"]),
                   "103": rec("103", "Existing paper about adenosine deaminase deficiency (journal version)", doi="10.1/103")}
        pre = [{**rec(None, "A preprint on DADA2 inflammation in mice and men", doi="10.1101/2026.1", is_preprint=True, epmc_id="PPR9", pub_types=["Preprint"]), "journal": "bioRxiv"}]
        alerts.pubmed_search = lambda q, a, b, retmax=0: (len(pubmed["ids"]), pubmed["ids"][:retmax], {})
        alerts.epmc_search = lambda q, a, b, retmax=0: (len(pre), pre[:retmax])
        sources.fetch_pubmed = lambda ids, on_progress=None: {i: pm_recs[i] for i in ids}
        alerts.folder_of = lambda c, o: "zz-alerts-check"
        mailer.configured = lambda: True
        mailer.send = lambda to, subject, text, html=None, sender_name=None: sent.append((to, subject, text, html))
        sources.prepare_search = lambda jid, org: (True, "")
        sources.fetch_pmc_sections = lambda pmcid: None
        sources.fetch_epmc_sections = lambda eid: None

        os.environ["PUBBANK_BASE_URL"] = "https://example.test"
        st = alerts.get_settings(conn, oid)
        check("default settings: monthly limit $0 (nothing is spent until one is chosen), UTC", st["monthly_cap"] == 0 and st["timezone"] == "UTC")
        check("settings are validated", alerts.save_settings(conn, oid, "abc", "UTC") and alerts.save_settings(conn, oid, "5", "Nope/Zone") and not alerts.save_settings(conn, oid, "12.5", "America/New_York"))
        alerts.save_settings(conn, oid, "0", "UTC")
        alerts._last_auto.clear()
        check("with a $0 limit nothing is read and nothing is estimated", alerts.auto_extract(oid, force=True) is None)

        # ---- the organization's own PubMed contact address
        os.environ["NCBI_EMAIL"], os.environ["NCBI_API_KEY"] = "host@example.org", "hostkey" + "x" * 20
        ncbi._current.set(None)
        check("an organization with no email of its own never falls back to the host's address or key", ncbi.settings() == (None, None) and not ncbi.has_contact(oid))
        try:
            ncbi.kwargs()
            check("a PubMed request without a contact email is refused", False)
        except ncbi.MissingContact:
            check("a PubMed request without a contact email is refused", True)
        check("a bad email is refused", not ncbi.save(oid, "not-an-email", "")[0])
        check("a bad key is refused", not ncbi.save(oid, "team@org.example", "has spaces!")[0])
        check("a key without an email is refused (and does not wipe anything)", not ncbi.save(oid, "", "abcdefghij0123456789KEY1")[0])
        check("saving an email works", ncbi.save(oid, "team@org.example", "")[0])
        ncbi.use_org(oid)
        check("the organization's own email is used, and never paired with the host's key", ncbi.settings() == ("team@org.example", None) and ncbi.pause() == 0.34)
        check("the address is passed on every request", ncbi.kwargs() == {"email": "team@org.example", "api_key": None})
        os.environ["PUBBANK_KEY_SECRET"] = "a-test-secret"
        real_check = ncbi.check
        ncbi.check = lambda e, k: (True, "")
        try:
            check("an API key is stored encrypted and only its last four characters are shown", ncbi.save(oid, "team@org.example", "abcdefghij0123456789KEY1")[0]
                  and "abcdefghij" not in str(conn.execute("SELECT ncbi_key_enc FROM organizations WHERE id = %s", (oid,)).fetchone()[0])
                  and ncbi.status(conn, oid)["key_last4"] == "KEY1")
            ncbi.use_org(oid)
            check("the saved key is used with the organization's email", ncbi.settings() == ("team@org.example", "abcdefghij0123456789KEY1") and ncbi.pause() == 0.11)
            ncbi.save(oid, "other@org.example", "")
            check("changing only the email keeps the saved key", ncbi.status(conn, oid)["key_last4"] == "KEY1" and ncbi.status(conn, oid)["email"] == "other@org.example")
            ncbi.save(oid, "other@org.example", "", remove_key=True)
            check("the key can be removed", ncbi.status(conn, oid)["key_last4"] == "")
        finally:
            ncbi.check = real_check
            os.environ.pop("PUBBANK_KEY_SECRET", None)
        ncbi.save(oid, "", "")
        ncbi.use_org(oid)
        check("clearing the email removes the contact (and the key): PubMed cannot be used again until one is entered", ncbi.settings()[0] is None and not ncbi.has_contact(oid))
        os.environ.pop("NCBI_EMAIL"); os.environ.pop("NCBI_API_KEY")

        form = {"name": "Test search", "query": "adenosine deaminase 2", "frequency": "weekly", "run_hour": "7", "start_date": "2026-01-01", "include_preprints": True, "recipients": [str(uid), "999999"]}
        sid, err = alerts.save_search(conn, oid, "zz-alerts-check", None, None, form)
        check("a search saves", sid and not err)
        s = alerts.get_search(conn, sid)
        check("only people who may review are kept as recipients", s["recipients"] == [uid])
        check("a bad search is refused with a message", alerts.save_search(conn, oid, "zz-alerts-check", None, None, {**form, "name": ""})[1] != "")

        alerts.run_search(sid)
        check("a search will not run until the organization has entered a PubMed contact email", conn.execute("SELECT count(*) FROM search_hits WHERE org_id = %s", (oid,)).fetchone()[0] == 0
              and "contact email" in (alerts.get_search(conn, sid)["last_status"] or ""))
        ncbi.save(oid, "team@org.example", "")
        alerts.run_search(sid)
        hits = conn.execute("SELECT hit_key, status, text_hint, possible_dup IS NOT NULL FROM search_hits WHERE org_id = %s ORDER BY hit_key", (oid,)).fetchall()
        keys = {h[0]: h for h in hits}
        check("new papers are queued (one journal paper, one near-duplicate, one preprint)", set(keys) == {"pmid:101", "pmid:103", "doi:10.1101/2026.1"})
        check("the paper already in the library and the editorial are not queued", "pmid:100" not in keys and "pmid:102" not in keys)
        check("full-text hint, preprint hint", keys["pmid:101"][2] == "pmc" and keys["doi:10.1101/2026.1"][2] == "preprint")
        check("a near-identical title is flagged", keys["pmid:103"][3] and not keys["pmid:101"][3])
        check("a search does not email by itself: everything waits for the daily digest", len(sent) == 0)
        digest.send_digest(oid)
        check("the digest emails the recipient once, with a link to the review page", len(sent) == 1 and sent[0][0] == "zz-alerts@example.org"
              and "example.test/org/zz-alerts-check/alerts/review" in sent[0][2] and "3 new papers" in sent[0][1])
        check("the digest has a styled version with each title linked to its PubMed page, and preprints labelled", bool(sent[0][3])
              and "https://pubmed.ncbi.nlm.nih.gov/101/" in sent[0][3] and "Preprint" in sent[0][3])
        digest.send_digest(oid)
        check("a digest with nothing new sends nothing", len(sent) == 1)
        s = alerts.get_search(conn, sid)
        check("the schedule moved forward and the status was recorded", s["next_due_at"] > datetime.now(timezone.utc) and "3 new papers" in s["last_status"])

        alerts.run_search(sid)
        check("running again queues nothing twice and sends no second email", conn.execute("SELECT count(*) FROM search_hits WHERE org_id = %s", (oid,)).fetchone()[0] == 3 and len(sent) == 1)

        # two searches, one person: one email
        all_ids = pubmed["ids"]
        pm_recs["105"] = rec("105", "First search finds an enzyme replacement trial in adults")
        pm_recs["104"] = rec("104", "Second search finds a vasculitis treatment study in children")
        pubmed["ids"] = ["105"]
        alerts.run_search(sid)
        sid2, _e = alerts.save_search(conn, oid, "zz-alerts-check", None, None, {**form, "name": "Second search", "include_preprints": False})
        pubmed["ids"] = ["104"]
        alerts.run_search(sid2)
        digest.send_digest(oid)
        check("papers from two searches arrive in ONE email for the person who receives both", len(sent) == 2 and "Second search" in sent[1][2]
              and "Test search" in sent[1][2] and "2 new papers" in sent[1][1])

        # reminder about papers waiting more than a week (only when the search asks for it)
        conn.execute("UPDATE search_hits SET found_at = now() - interval '8 days' WHERE org_id = %s AND hit_key = 'pmid:101'", (oid,))
        conn.commit()
        digest.send_digest(oid)
        check("no reminder unless the search asks for one", len(sent) == 2)
        conn.execute("UPDATE saved_searches SET remind_unreviewed = true WHERE id = %s", (sid,))
        conn.commit()
        digest.send_digest(oid)
        check("a reminder is sent about papers waiting more than a week", len(sent) == 3 and "Still waiting" in sent[2][2] and "still waiting" in sent[2][1])
        digest.send_digest(oid)
        check("the reminder is not repeated within the week", len(sent) == 3)

        # a quiet check is mentioned when the search asks for it
        conn.execute("UPDATE saved_searches SET email_if_empty = true WHERE id = %s", (sid2,))
        conn.commit()
        pubmed["ids"] = []
        alerts.run_search(sid2)
        digest.send_digest(oid)
        check("a check that found nothing is mentioned when the search asks for it", len(sent) == 4 and "nothing new" in sent[3][2].lower() and "Second search" in sent[3][2])
        digest.send_digest(oid)
        check("...and only once", len(sent) == 4)
        pubmed["ids"] = all_ids

        ok, _m = digest.send_test(conn, oid, "zz-alerts-check", "zz-alerts@example.org")
        check("the test email goes to the administrator, is marked as a test, and changes nothing", ok and len(sent) == 5 and sent[4][1].startswith("[Test]")
              and conn.execute("SELECT count(*) FROM search_hits WHERE org_id = %s AND status = 'pending' AND notified_at IS NULL", (oid,)).fetchone()[0] == 0)

        conn.execute("UPDATE alert_settings SET next_digest_at = NULL WHERE org_id = %s", (oid,))
        conn.commit()
        first = digest.due_orgs(conn)
        conn.execute("UPDATE alert_settings SET next_digest_at = now() - interval '1 minute' WHERE org_id = %s", (oid,))
        conn.commit()
        second, third = digest.due_orgs(conn), digest.due_orgs(conn)
        nxt = conn.execute("SELECT next_digest_at FROM alert_settings WHERE org_id = %s", (oid,)).fetchone()[0]
        check("the digest is scheduled, claimed exactly once when due, then moved to the next day", oid not in first and oid in second and oid not in third
              and nxt > datetime.now(timezone.utc))

        ids = {k: h for k, h in zip(keys, [conn.execute("SELECT id FROM search_hits WHERE org_id = %s AND hit_key = %s", (oid, k)).fetchone()[0] for k in keys])}
        check("rejecting works once", alerts.decide(conn, oid, [ids["pmid:103"]], "reject", uid) == 1 and alerts.decide(conn, oid, [ids["pmid:103"]], "approve", uid) == 0)
        alerts.run_search(sid)
        check("a rejected paper never comes back", conn.execute("SELECT status FROM search_hits WHERE hit_key = 'pmid:103' AND org_id = %s", (oid,)).fetchone()[0] == "rejected")
        check("another organization's papers cannot be decided", alerts.decide(conn, oid + 99999, [ids["pmid:101"]], "approve", uid) == 0)

        check("two approvals count both", alerts.decide(conn, oid, [ids["pmid:101"], ids["doi:10.1101/2026.1"]], "approve", uid) == 2)
        alerts.process_approved(oid)
        added = conn.execute("SELECT hit_key, status, paper_id FROM search_hits WHERE org_id = %s AND status = 'added' ORDER BY hit_key", (oid,)).fetchall()
        check("approved papers are added to the library", len(added) == 2 and all(a[2] for a in added))
        p = {r[0]: r for r in conn.execute("SELECT pmid, text_level, is_preprint, source FROM papers WHERE org_id = %s AND (pmid = '101' OR is_preprint)", (oid,))}
        check("the preprint is labelled and abstract-only; both came from alerts", any(r[2] for r in p.values()) and all(r[1] == "abstract_only" and r[3] == "alert" for r in p.values()))
        check("the added papers wait to be read by the AI", len(alerts.backlog_ids(conn, oid)) == 2)

        conn.execute("INSERT INTO alert_extractions (org_id, run_id, est_usd) VALUES (%s, 0, 7.50)", (oid,))
        conn.commit()
        check("the month's spending adds up estimates for runs in flight", abs(alerts.month_spent(conn, oid, "UTC") - 7.5) < 1e-6)

        # the preprint service being slow or down must not lose the PubMed papers, nor skip any preprint dates
        real_epmc = alerts.epmc_search

        def slow(*a, **k):
            raise TimeoutError("read timed out")
        alerts.epmc_search = slow
        pm_recs["106"] = rec("106", "A PubMed paper found while the preprint service is down")
        pubmed["ids"] = ["106"]
        before = alerts.get_search(conn, sid)["searched_through"]
        alerts.run_search(sid)
        s = alerts.get_search(conn, sid)
        check("if the preprint service fails, PubMed papers are still queued and the same dates are checked again within the hour",
              conn.execute("SELECT count(*) FROM search_hits WHERE org_id = %s AND hit_key = 'pmid:106'", (oid,)).fetchone()[0] == 1
              and "did not respond" in s["last_status"] and s["searched_through"] == before
              and s["next_due_at"] <= datetime.now(timezone.utc) + timedelta(hours=1, minutes=1))
        alerts.epmc_search = real_epmc
        pubmed["ids"] = all_ids

        real_get = alerts.requests.get
        alerts.requests.get = lambda url, **kw: type("R", (), {"json": lambda self: {"collection": [{"abstract": "Old version."}, {"abstract": "Latest version of the abstract."}]}})()
        r = alerts.fill_preprint_abstract({"doi": "10.1101/x", "journal": "bioRxiv", "abstract": ""})
        alerts.requests.get = real_get
        check("a preprint's abstract is filled in from bioRxiv (latest version)", r["abstract"] == "Latest version of the abstract.")

        check("time zones accept abbreviations and everyday words", alerts.resolve_tz("EST") == "America/New_York" and alerts.resolve_tz("pacific") == "America/Los_Angeles"
              and alerts.resolve_tz("bst") == "Europe/London" and alerts.resolve_tz("america/new_york") == "America/New_York"
              and alerts.resolve_tz("Europe/Madrid") == "Europe/Madrid" and alerts.resolve_tz("Nowhere") is None)
        check("an unknown time zone is refused with a helpful message", "abbreviation" in alerts.save_timezone(conn, oid, "Narnia"))
        check("saving a time zone by abbreviation stores the full name", not alerts.save_timezone(conn, oid, "PST") and alerts.get_settings(conn, oid)["timezone"] == "America/Los_Angeles")

        alerts.set_active(conn, oid, sid, False)
        check("a paused search is not picked up", conn.execute("SELECT count(*) FROM saved_searches WHERE id = %s AND active AND next_due_at <= now() + interval '10 years'", (sid,)).fetchone()[0] == 0)
    finally:
        (alerts.pubmed_search, alerts.epmc_search, sources.fetch_pubmed, alerts.folder_of, mailer.send, mailer.configured, sources.prepare_search,
         sources.fetch_pmc_sections, sources.fetch_epmc_sections) = real
        conn.rollback()
        if oid:
            for t in ("alert_extractions", "search_hits", "saved_searches", "alert_settings", "chunks", "extractions", "papers"):
                conn.execute(f"DELETE FROM {t} WHERE org_id = %s", (oid,))
            conn.execute("DELETE FROM organizations WHERE id = %s", (oid,))
        conn.execute("DELETE FROM memberships WHERE org_folder = 'zz-alerts-check'")
        conn.execute("DELETE FROM users WHERE email = 'zz-alerts@example.org'")
        conn.commit()
        conn.close()


if __name__ == "__main__":
    part1()
    part2()
    print("all checks passed" if not bad else f"{bad} PROBLEM(S)")
    sys.exit(1 if bad else 0)
