"""Check the owner's emails about access requests and the calendar-invite allowlist, without touching the internet or sending real email.

  .venv/Scripts/python.exe scripts/check_allowlist_calendar.py

Part 1 reads a made-up calendar file. Part 2 uses the local database and the real web pages (through FastAPI's test client), with the
calendar feed and the email service replaced by stand-ins. Test addresses end in @zz-cal-check.test and are removed at the end.
Prints "ok" or "WRONG" for each check; exits 1 if anything is wrong.
"""
import os
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

os.environ.pop("PUBBANK_ENV", None)
for k in ("PUBBANK_ALLOWLIST_ICS_URL", "PUBBANK_ALLOWLIST_EVENT"):
    os.environ.pop(k, None)

from fastapi.testclient import TestClient  # noqa: E402

from app import signup_routes  # noqa: E402
from app.main import app  # noqa: E402
from pubbank import allowlist, auth, calendar_feed, mailer, migrations, terms  # noqa: E402
from pubbank.db import connect  # noqa: E402

bad = 0
D = "@zz-cal-check.test"

ICS = "\r\n".join([
    "BEGIN:VCALENDAR",
    "BEGIN:VEVENT",
    "SUMMARY:AI Working Group for Rare Disease Leaders",
    "ORGANIZER;CN=Owner:mailto:owner" + D,
    "ATTENDEE;CUTYPE=INDIVIDUAL;ROLE=REQ-PARTICIPANT;PARTSTAT=ACCEPTED;CN=Ann Guest;X-NUM-GUESTS=0:mailto:Ann" + D,
    "ATTENDEE;CUTYPE=INDIVIDUAL;ROLE=REQ-PARTICIPANT;PARTSTAT=NEEDS-ACTION;CN=A person with a very long name that wraps",
    " ;X-NUM-GUESTS=0:mailto:folded" + D,
    "ATTENDEE;CUTYPE=RESOURCE;CN=Room 4:mailto:c_123@resource.calendar.google.com",
    "ATTENDEE;CUTYPE=ROOM;CN=Big room:mailto:room" + D,
    "END:VEVENT",
    "BEGIN:VEVENT",
    "SUMMARY:ai working group (moved)",
    "ATTENDEE;CN=Late:MAILTO:late" + D,
    "END:VEVENT",
    "BEGIN:VEVENT",
    "SUMMARY:Dentist",
    "ATTENDEE;CN=Not me:mailto:dentist" + D,
    "END:VEVENT",
    "END:VCALENDAR", ""])
GUESTS = {"ann" + D, "folded" + D, "late" + D}


def check(label, cond):
    global bad
    bad += not cond
    print(("ok     " if cond else "WRONG  ") + label)


def part1():
    got = calendar_feed.parse(ICS, "AI Working Group")
    check("guests of matching events, folded lines joined, case ignored, rooms skipped, other events ignored", got == GUESTS)
    check("a phrase that matches nothing finds nobody", calendar_feed.parse(ICS, "Board meeting") == set())
    os.environ["PUBBANK_ALLOWLIST_ICS_URL"] = "https://calendar.example/secret-abc123/basic.ics"
    err = RuntimeError("could not open https://calendar.example/secret-abc123/basic.ics")
    check("error messages never show the secret calendar address", "secret-abc123" not in calendar_feed._safe(err))


def cleanup(conn):
    like = "%" + D + "%"
    conn.execute("DELETE FROM admin_allowlist WHERE email LIKE %s", (like,))
    conn.execute("DELETE FROM access_requests WHERE email LIKE %s", (like,))
    conn.execute("DELETE FROM audit_log WHERE detail LIKE %s", (like,))
    conn.execute("DELETE FROM allowlist_sync")
    for (uid,) in conn.execute("SELECT id FROM users WHERE email LIKE %s", (like,)).fetchall():
        for table in ("sessions", "audit_log", "terms_acceptances"):
            conn.execute(f"DELETE FROM {table} WHERE user_id = %s", (uid,))
        conn.execute("DELETE FROM users WHERE id = %s", (uid,))
    conn.commit()


def part2():
    sent = []
    mailer.configured = lambda: True
    mailer.send = lambda to, subject, text, html=None, sender_name=None: sent.append((to, subject, text))
    allowlist.threading = signup_routes.threading = SimpleNamespace(Thread=_NowThread)      # send emails at once, so the check can see them
    feed = {"text": ICS, "fail": False}

    def fake_fetch():
        if feed["fail"]:
            raise OSError("network down for https://calendar.example/secret-abc123/basic.ics")
        return feed["text"]
    calendar_feed._fetch = fake_fetch

    with connect() as conn:
        migrations.run(conn)
        cleanup(conn)
        auth.create_user(conn, "owner" + D, "Temporary owner", is_super=True)        # a temporary owner to sign in as (removed at the end)
        owner = conn.execute("SELECT id FROM users WHERE email = %s", ("owner" + D,)).fetchone()[0]
        terms.record(conn, {"id": owner, "email": "owner" + D}, "member_terms")
        owners = allowlist.owner_emails(conn)
        token = auth.new_session(conn, owner)
        conn.commit()

    c = TestClient(app)

    # ---- not set up: someone not on the list is turned away and the owner hears about it once
    os.environ.pop("PUBBANK_ALLOWLIST_ICS_URL", None)
    os.environ.pop("PUBBANK_ALLOWLIST_EVENT", None)
    r = c.post("/start", data={"email": "stranger" + D})
    check("a stranger is turned away", r.status_code == 200 and "stranger" + D in r.text)
    check("the owner gets one email about it, with a link to the Access page",
          len(sent) == len(owners) and "Turned away" in sent[0][1] and "/admin/allowlist" in sent[0][2] and "stranger" + D in sent[0][2])
    n = len(sent)
    c.post("/start", data={"email": "stranger" + D})
    check("a second try the same day sends no second email", len(sent) == n)

    r = c.post("/start/request", data={"email": "stranger" + D, "name": "Sam Stranger", "note": "I run the XYZ foundation."})
    check("a request for access emails the owner with the name and note",
          len(sent) == n + len(owners) and "Access request: Sam Stranger" in sent[-1][1] and "XYZ foundation" in sent[-1][2])
    n = len(sent)
    c.post("/start/request", data={"email": "stranger" + D, "name": "Sam Stranger", "note": "again"})
    check("asking again while the first request waits sends no second email", len(sent) == n)

    # ---- set up: a guest on the invite gets in straight away
    os.environ["PUBBANK_ALLOWLIST_ICS_URL"] = "https://calendar.example/secret-abc123/basic.ics"
    os.environ["PUBBANK_ALLOWLIST_EVENT"] = "AI Working Group"
    calendar_feed._cache.update(at=0.0, emails=None)
    r = c.post("/start", data={"email": "Ann" + D})
    with connect() as conn:
        row = conn.execute("SELECT source FROM admin_allowlist WHERE email = %s", ("ann" + D,)).fetchone()
    check("a guest on the invite is added to the list on the spot, labelled 'calendar invite'", row is not None and row[0] == "calendar invite")
    check("... and is sent the sign-up link, not turned away", sum(1 for s in sent if s[0] == "ann" + D and "Create your" in s[1]) == 1)
    check("... and the owner is not emailed about them", not any("ann" + D in s[2] for s in sent if s[0] in owners))

    # ---- the daily check (here: the button on the Access page)
    h = {"Cookie": f"{auth.COOKIE}={token}"}
    r = c.post("/admin/allowlist/sync", headers=h, follow_redirects=False)
    check("Check the calendar now: reports what it found", r.status_code == 303 and "3+guests" in r.headers.get("location", "") and "2+newly" in r.headers.get("location", ""))
    with connect() as conn:
        on_list = {e for (e,) in conn.execute("SELECT email FROM admin_allowlist WHERE source = 'calendar invite' AND email LIKE %s", ("%" + D,))}
    check("every guest is now on the list (rooms and the dentist are not)", on_list == GUESTS)
    page = c.get("/admin/allowlist", headers=h)
    check("the Access page shows the calendar section", page.status_code == 200 and "Calendar invite" in page.text and "3</strong> guests" in page.text)
    check("a visitor who is not signed in cannot press the button", c.post("/admin/allowlist/sync", follow_redirects=False).status_code in (303, 307, 401, 403))

    # ---- someone leaves the invite: listed, never removed
    feed["text"] = ICS.replace("late" + D, "someone-else" + D)
    with connect() as conn:
        s = calendar_feed.sync(conn)
        conn.commit()
        still = conn.execute("SELECT 1 FROM admin_allowlist WHERE email = %s", ("late" + D,)).fetchone()
    check("someone who left the invite stays on the list", still is not None)
    check("... and is shown under 'No longer on the invite'", "late" + D in s["gone"])
    page = c.get("/admin/allowlist", headers=h)
    check("the Access page lists them", "No longer on the invite" in page.text and "late" + D in page.text)

    # ---- the feed cannot be read
    feed["fail"] = True
    calendar_feed._cache.update(at=0.0, emails=None)
    r = c.post("/admin/allowlist/sync", headers=h, follow_redirects=False)
    loc = r.headers.get("location", "")
    check("a failed read is reported without the secret address", "err=" in loc and "secret-abc123" not in loc)
    n = len(sent)
    r = c.post("/start", data={"email": "nobody" + D})
    check("when the feed cannot be read, a stranger is still turned away (and the owner told)", len(sent) == n + len(owners) and "Turned away" in sent[-1][1])

    # ---- an organization's administrator (not the owner) invites another administrator
    folder = "dada2"
    with connect() as conn:
        auth.create_user(conn, "orgadmin" + D, "Org Admin", is_super=False)
        aid = conn.execute("SELECT id FROM users WHERE email = %s", ("orgadmin" + D,)).fetchone()[0]
        auth.add_member(conn, aid, folder, "admin")
        terms.record(conn, {"id": aid, "email": "orgadmin" + D}, "member_terms")
        if terms.org_agreement_due(conn, folder):        # recorded under the temporary admin, so the cleanup removes it again
            terms.record(conn, {"id": aid, "email": "orgadmin" + D}, "organization_agreement", org_folder=folder)
        atok = auth.new_session(conn, aid)
        conn.commit()
    ha = {"Cookie": f"{auth.COOKIE}={atok}"}
    n = len(sent)
    r = c.post(f"/org/{folder}/people/invite", headers=ha, data={"email": "notguest" + D, "role": "admin"})
    check("an administrator cannot invite an unapproved administrator", r.status_code == 403 and "not approved" in r.text)
    check("... and the owner is emailed, naming who tried", len(sent) == n + len(owners) and "Administrator invitation blocked" in sent[-1][1] and "orgadmin" + D in sent[-1][2])
    feed["fail"] = False
    feed["text"] = ICS.replace("late" + D, "newguest" + D)
    calendar_feed._cache.update(at=0.0, emails=None)
    r = c.post(f"/org/{folder}/people/invite", headers=ha, data={"email": "newguest" + D, "role": "admin"})
    check("an administrator CAN invite someone on the calendar invite as an administrator", r.status_code == 200 and "not approved" not in r.text)
    r = c.post(f"/org/{folder}/people/invite", headers=ha, data={"email": "member-only" + D, "role": "member"})
    check("inviting a member still needs no approval", r.status_code == 200 and "not approved" not in r.text)

    with connect() as conn:
        conn.execute("DELETE FROM memberships WHERE user_id = %s", (aid,))
        conn.execute("DELETE FROM invites WHERE email LIKE %s", ("%" + D,)) if _table(conn, "invites") else None
        auth.end_session(conn, token)
        cleanup(conn)


def _table(conn, name):
    return conn.execute("SELECT 1 FROM information_schema.tables WHERE table_name = %s", (name,)).fetchone() is not None


class _NowThread:
    def __init__(self, target=None, args=(), daemon=None):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)


if __name__ == "__main__":
    part1()
    part2()
    print("all good" if not bad else f"{bad} WRONG")
    sys.exit(1 if bad else 0)
