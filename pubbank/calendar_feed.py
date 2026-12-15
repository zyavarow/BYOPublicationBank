"""Keeping the beta allowlist in step with the owner's calendar invite (for the pilot: the AI Working Group meeting).

The owner copies the calendar's "Secret address in iCal format" from Google Calendar settings and sets, on the host (never in code or chat):
    PUBBANK_ALLOWLIST_ICS_URL   that secret address (anyone holding it can read the calendar, so it lives only in the host's variables)
    PUBBANK_ALLOWLIST_EVENT     a word or phrase from the event's title, e.g. AI Working Group (not case sensitive)

Guests of every matching event (all repeats included) are added to the allowlist, labelled "calendar invite":
  - once a day, by a background thread (and from the "Check the calendar now" button on Owner console > Access);
  - on the spot when someone who is not on the list tries to sign up or is invited as an administrator.
Only additions: nobody is ever removed automatically. People who were added from the invite but are no longer on it are listed on the
Access page for the owner to decide.

The feed is plain text (iCalendar), read with a few lines of code here: no extra library.
"""
import os
import re
import threading
import time
import urllib.request

from pubbank import allowlist, auth

URL_VAR = "PUBBANK_ALLOWLIST_ICS_URL"
EVENT_VAR = "PUBBANK_ALLOWLIST_EVENT"
SOURCE = "calendar invite"
EVERY_HOURS = 24
CACHE_SECONDS = 10 * 60        # the on-the-spot check reuses a recent read
TIMEOUT = 8
MAILTO = re.compile(r"mailto:([^\s;:,\"<>]+)", re.I)
SKIP_TYPES = ("CUTYPE=RESOURCE", "CUTYPE=ROOM")

_cache = {"at": 0.0, "emails": None}
_lock = threading.Lock()


def _url():
    return os.environ.get(URL_VAR, "").strip()


def _event():
    return os.environ.get(EVENT_VAR, "").strip()


def configured():
    return bool(_url() and _event())


def _unfold(text):
    """iCalendar wraps long lines: a line starting with a space or tab continues the one before."""
    out = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line[:1] in (" ", "\t") and out:
            out[-1] += line[1:]
        else:
            out.append(line)
    return out


def parse(text, phrase):
    """Guest addresses (lower case) of every event whose title contains the phrase, case ignored."""
    phrase = phrase.strip().lower()
    found, in_event, summary, guests = set(), False, "", []
    for line in _unfold(text):
        upper = line.upper()
        if upper.startswith("BEGIN:VEVENT"):
            in_event, summary, guests = True, "", []
        elif upper.startswith("END:VEVENT"):
            if in_event and phrase and phrase in summary.lower():
                found.update(guests)
            in_event = False
        elif in_event and (upper.startswith("SUMMARY:") or upper.startswith("SUMMARY;")):
            summary = line.split(":", 1)[1].replace("\\,", ",").replace("\\;", ";").replace("\\n", " ")
        elif in_event and upper.startswith("ATTENDEE"):
            head = upper.split(":MAILTO:", 1)[0]
            if any(t in head for t in SKIP_TYPES):
                continue
            m = MAILTO.search(line)
            e = auth.clean_email(m.group(1)) if m else ""
            if e and not e.endswith("calendar.google.com"):       # rooms and resources have addresses there
                guests.append(e)
    return found


def _fetch():
    req = urllib.request.Request(_url(), headers={"User-Agent": "BYO-Publication-Bank"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:          # noqa: S310 (the owner's own https address)
        return r.read(20_000_000).decode("utf-8", "replace")


def _safe(err):
    """An error message without the secret address in it."""
    msg = f"{type(err).__name__}: {err}"
    u = _url()
    return (msg.replace(u, "[calendar address]") if u else msg)[:300]


def invite_emails(fresh=False):
    """The guests on the invite now (a set). Raises if the feed cannot be read."""
    with _lock:
        if not fresh and _cache["emails"] is not None and time.time() - _cache["at"] < CACHE_SECONDS:
            return set(_cache["emails"])
        emails = parse(_fetch(), _event())
        _cache.update(at=time.time(), emails=set(emails))
        return emails


def admit(conn, email, by=None):
    """When someone not on the list tries to get in: True (and added to the list) if they are on the calendar invite.
    Never raises; if the feed cannot be read they are simply not admitted."""
    e = auth.clean_email(email)
    if not e or not configured():
        return False
    try:
        if e not in invite_emails():
            return False
    except Exception as err:      # noqa: BLE001
        print(f"[calendar] could not read the invite: {_safe(err)}", flush=True)
        return False
    if allowlist.add(conn, e, SOURCE, by):
        auth.audit(conn, by, "allowlist_added", f"{e} (calendar invite)")
    allowlist.close_requests(conn, e)
    return True


def sync(conn, by=None):
    """Add every guest on the invite who is not on the list yet, and record the result. Returns the recorded state."""
    try:
        emails = invite_emails(fresh=True)
    except Exception as err:      # noqa: BLE001
        msg = "Could not read the calendar: " + _safe(err)
        conn.execute("""INSERT INTO allowlist_sync (id, last_run_at, ok, message) VALUES (1, now(), false, %s)
                        ON CONFLICT (id) DO UPDATE SET last_run_at = now(), ok = false, message = EXCLUDED.message""", (msg,))
        return state(conn)
    added = 0
    for e in sorted(emails):
        if allowlist.add(conn, e, SOURCE, by):
            added += 1
            auth.audit(conn, by, "allowlist_added", f"{e} (calendar invite)")
        allowlist.close_requests(conn, e)
    msg = "" if emails else f"No guests found on events titled with “{_event()}”. Check the event name setting."
    conn.execute("""INSERT INTO allowlist_sync (id, last_run_at, ok, message, found, added, invite_emails) VALUES (1, now(), true, %s, %s, %s, %s)
                    ON CONFLICT (id) DO UPDATE SET last_run_at = now(), ok = true, message = EXCLUDED.message, found = EXCLUDED.found,
                    added = EXCLUDED.added, invite_emails = EXCLUDED.invite_emails""", (msg, len(emails), added, sorted(emails)))
    return state(conn)


def state(conn):
    """{configured, event, last_run_at, ok, message, found, added, gone}; gone = added from the invite but no longer on it."""
    out = {"configured": configured(), "event": _event(), "last_run_at": None, "ok": False, "message": "", "found": 0, "added": 0, "gone": []}
    r = conn.execute("SELECT last_run_at, ok, message, found, added, invite_emails FROM allowlist_sync WHERE id = 1").fetchone()
    if r:
        out.update(last_run_at=r[0], ok=r[1], message=r[2], found=r[3], added=r[4])
        if r[1]:
            on_invite = set(r[5] or [])
            out["gone"] = [e for (e,) in conn.execute("SELECT email FROM admin_allowlist WHERE source = %s ORDER BY email", (SOURCE,)) if e not in on_invite]
    return out


def watch_forever(interval=3600):
    """Background thread started with the app: once a day, if the calendar is set up."""
    from pubbank.db import connect
    time.sleep(45)                                  # let start-up (migrations) finish first
    while True:
        try:
            if configured():
                with connect() as conn:
                    last = conn.execute("SELECT last_run_at FROM allowlist_sync WHERE id = 1 AND last_run_at > now() - make_interval(hours => %s)",
                                        (EVERY_HOURS,)).fetchone()
                    if not last:
                        s = sync(conn)
                        conn.commit()
                        print(f"[calendar] invite checked: {s['found']} guests, {s['added']} added" + (f" ({s['message']})" if s["message"] else ""), flush=True)
        except Exception as err:      # noqa: BLE001
            print(f"[calendar] daily check failed: {_safe(err)}", flush=True)
        time.sleep(interval)
