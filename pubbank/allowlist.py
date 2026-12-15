"""The beta allowlist: which email addresses may create a publication bank (and so become an administrator).

Exact addresses only, compared in lower case after trimming spaces. The installation owner always may. Members are not on this list:
they join only by invitation from an administrator of their organization.
"""
import re
import threading

from pubbank import auth, mailer

SPLIT = re.compile(r"[,;\s]+")


def parse(text):
    """(valid addresses without repeats, things that were not addresses) from pasted text: commas, semicolons, spaces or one per line."""
    good, bad = [], []
    for piece in SPLIT.split(text or ""):
        piece = piece.strip().strip("<>\"'")
        if not piece:
            continue
        e = auth.clean_email(piece)
        if e:
            if e not in good:
                good.append(e)
        else:
            bad.append(piece[:60])
    return good, bad


def is_allowed(conn, email):
    return conn.execute("SELECT 1 FROM admin_allowlist WHERE email = %s", (auth.clean_email(email),)).fetchone() is not None


def may_create_banks(conn, user):
    return bool(user) and (user["is_super"] or is_allowed(conn, user["email"]))


def add(conn, email, source="added by owner", by=None):
    """True when the address was new to the list."""
    return conn.execute("INSERT INTO admin_allowlist (email, source, added_by) VALUES (%s, %s, %s) ON CONFLICT (email) DO NOTHING RETURNING 1",
                        (auth.clean_email(email), source[:60], by)).fetchone() is not None


def close_requests(conn, email):
    """Mark any waiting request from this address approved (it is on the list now)."""
    conn.execute("UPDATE access_requests SET status = 'approved' WHERE email = %s AND status = 'new'", (auth.clean_email(email),))


def remove(conn, email):
    conn.execute("DELETE FROM admin_allowlist WHERE email = %s", (auth.clean_email(email),))


def rows(conn):
    return [{"email": r[0], "source": r[1], "added_at": r[2]} for r in conn.execute("SELECT email, source, added_at FROM admin_allowlist ORDER BY email")]


# ---------------------------------------------------------------------------------------------- requests for access
def add_request(conn, email, name, note):
    conn.execute("INSERT INTO access_requests (email, name, note) VALUES (%s, %s, %s)", (email, name.strip()[:120], note.strip()[:1000]))


def open_requests(conn):
    return [{"id": r[0], "email": r[1], "name": r[2], "note": r[3], "at": r[4]} for r in conn.execute(
        "SELECT id, email, name, note, requested_at FROM access_requests WHERE status = 'new' ORDER BY requested_at")]


def set_request(conn, request_id, status):
    conn.execute("UPDATE access_requests SET status = %s WHERE id = %s", (status, request_id))


# ---------------------------------------------------------------------------------------------- blocked attempts
BLOCKED = {"signup_blocked": "tried to create an account", "admin_invite_blocked": "invited as an administrator"}


def blocked(conn, limit=60):
    """The latest refused attempts: [{email, what, at}]. (The audit detail is 'where|address'; only the address is shown.)"""
    out = []
    for action, detail, at in conn.execute("SELECT action, detail, at FROM audit_log WHERE action = ANY(%s) ORDER BY at DESC LIMIT %s", (list(BLOCKED), limit)):
        out.append({"email": (detail or "").split("|", 1)[-1], "what": BLOCKED[action], "at": at})
    return out


# ---------------------------------------------------------------------------------------------- emails to the owner
# One email when someone asks for access or is turned away, so nothing waits unseen on the Access page.
# At most one email per address and kind of event per day, and at most ALERTS_PER_HOUR in all (the sign-up page is public).
ALERTS_PER_HOUR = 20
ALERT_SUBJECT = {"request": "Access request: {who}", "signup": "Turned away at sign-up: {who}", "admin_invite": "Administrator invitation blocked: {who}"}
ALERT_TEXT = {
    "request": "{who} asked for access to create a publication bank.\n\n{details}Approve or dismiss the request here:\n{url}\n",
    "signup": "{email} tried to create a publication bank account but is not on the approved list, so they were turned away.\n\n"
              "To let them in, add their address here (they can then try again from the Create a publication bank page):\n{url}\n",
    "admin_invite": "{details}tried to invite {email} as an administrator, but that address is not on the approved list, so the invitation was not sent.\n\n"
                    "To approve them, add their address here (the administrator can then invite them again):\n{url}\n",
}


def owner_emails(conn):
    return [r[0] for r in conn.execute("SELECT email FROM users WHERE is_super AND active ORDER BY id")]


def _one_line(text, n=120):
    return " ".join((text or "").split())[:n]


def alert_owner(conn, kind, email, base_url, name="", note="", details=""):
    """Email the owner(s) about an access request or a refused attempt. Call inside the request's open connection, before its commit;
    the email itself goes out on a background thread after the reply. Returns True when an email was queued."""
    if not mailer.configured() or kind not in ALERT_TEXT:
        return False
    key = f"{kind}|{email}"
    if conn.execute("SELECT 1 FROM audit_log WHERE action = 'owner_alerted' AND detail = %s AND at > now() - interval '1 day'", (key,)).fetchone():
        return False
    if conn.execute("SELECT count(*) FROM audit_log WHERE action = 'owner_alerted' AND at > now() - interval '1 hour'").fetchone()[0] >= ALERTS_PER_HOUR:
        print("[mail] owner alert skipped: hourly limit reached", flush=True)
        return False
    to = owner_emails(conn)
    if not to:
        return False
    auth.audit(conn, None, "owner_alerted", key[:300])
    who = f"{_one_line(name)} ({email})" if name.strip() else email
    if kind == "request":
        details = (f"Name: {_one_line(name)}\n" if name.strip() else "") + (f"Note: {note.strip()[:1000]}\n" if note.strip() else "")
        details = details + "\n" if details else ""
    url = base_url.rstrip("/") + "/admin/allowlist"
    subject = ALERT_SUBJECT[kind].format(who=_one_line(who, 100))
    text = ALERT_TEXT[kind].format(who=who, email=email, details=details, url=url)
    threading.Thread(target=_send_alert, args=(to, subject, text), daemon=True).start()
    return True


def _send_alert(to, subject, text):
    for addr in to:
        try:
            mailer.send(addr, subject, text)
        except Exception as e:      # noqa: BLE001
            print(f"[mail] could not send an owner alert: {type(e).__name__}: {e}", flush=True)
