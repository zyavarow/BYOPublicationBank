"""The new-papers email: one combined message per person, at one time of day the organization chooses.

Each saved search runs on its own schedule and puts new papers in the review queue. Once a day, at the organization's digest hour, every person
who receives at least one search gets ONE email listing the new papers from the searches they receive (titles only, each linked to its PubMed or
preprint page), plus, where a search asks for it, a reminder about papers that have waited more than a week, and a "checked, nothing new" line.
No email is sent when there is nothing to say. Each email has a styled (HTML) version and a plain-text version; mail programs show whichever they can.
"""
import hashlib
import hmac
import html
import io
import logging
import os
import re
from datetime import datetime, timedelta, timezone

from pubbank import alerts, apikey, mailer
from pubbank.db import connect

log = logging.getLogger("pubbank.digest")
PER_SEARCH = 25                        # titles listed per search; the rest are "and N more" (all are on the review page)
REMIND_AFTER = timedelta(days=7)


def _base():
    return os.environ.get("PUBBANK_BASE_URL", "").rstrip("/")


# ---------------------------------------------------------------------------------------------- the organization's logo in emails
# Email programs fetch images without signing in, and most (Gmail, Outlook) do not show SVG at all. So emails use a PNG copy of the logo
# (orgs/<folder>/email-logo.png, made in the browser from an SVG logo, or uploaded), or the logo itself when it is already a PNG, served
# at a public address that cannot be guessed: /email-logo/<folder>-<signature>.png.
EMAIL_LOGO_MAX = 1024 * 1024
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _secret():
    return (os.environ.get("PUBBANK_KEY_SECRET") or os.environ.get("DATABASE_URL") or "").encode("utf-8")


def logo_signature(folder):
    return hmac.new(_secret(), b"email-logo:" + folder.encode("utf-8"), hashlib.sha256).hexdigest()[:20]


def email_logo_file(folder):
    """The PNG an email should show for this organization, or None."""
    from pubbank import orgs
    d = orgs.ORGS_DIR / folder
    if (d / "email-logo.png").exists():
        return d / "email-logo.png"
    if orgs.load(folder).get("logo") == "logo.png" and (d / "logo.png").exists():
        return d / "logo.png"
    return None


def email_logo_url(folder):
    return f"{_base()}/email-logo/{folder}-{logo_signature(folder)}.png" if _base() and email_logo_file(folder) else ""


def resolve_logo_request(name):
    """The file for a public /email-logo/<name>.png request, or None (unknown organization, wrong signature, no logo)."""
    from pubbank import orgs
    m = re.fullmatch(r"([a-z0-9][a-z0-9-]{0,40})-([0-9a-f]{20})", name or "")
    if not m or not orgs.valid_folder(m.group(1)) or not hmac.compare_digest(m.group(2), logo_signature(m.group(1))):
        return None
    return email_logo_file(m.group(1))


def save_email_logo(folder, data):
    """Store a PNG for emails (shrunk to at most 600 x 200 pixels). Returns an error message or ''."""
    from pubbank import orgs
    if len(data) > EMAIL_LOGO_MAX:
        return "That image is larger than 1 MB."
    if not data.startswith(PNG_MAGIC):
        return "Use a PNG image."
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data))
        im.load()
        im.thumbnail((600, 200))
        out = io.BytesIO()
        im.save(out, format="PNG", optimize=True)
        data = out.getvalue()
    except Exception:                               # noqa: BLE001
        return "That PNG could not be read."
    (orgs.ORGS_DIR / folder / "email-logo.png").write_bytes(data)
    return ""


def remove_email_logo(folder):
    from pubbank import orgs
    (orgs.ORGS_DIR / folder / "email-logo.png").unlink(missing_ok=True)


def paper_url(rec):
    if rec.get("pmid"):
        return f"https://pubmed.ncbi.nlm.nih.gov/{rec['pmid']}/"
    if rec.get("doi"):
        return f"https://doi.org/{rec['doi']}"
    return ""


def _plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


# ---------------------------------------------------------------------------------------------- composing one email
def compose(org_name, folder, color, sections, reminders, quiet, test=False, logo_url=""):
    """(subject, plain text, html). sections: [(search name, [{title, url, preprint}], number not listed)];
    reminders: [(search name, number waiting)]; quiet: [search name]."""
    n_new = sum(len(items) + more for _name, items, more in sections)
    review = f"{_base()}/org/{folder}/alerts/review" if _base() else ""
    if n_new:
        subject = f"{org_name}: {_plural(n_new, 'new paper')} to review"
    elif reminders:
        subject = f"{org_name}: papers still waiting for review"
    else:
        subject = f"{org_name}: saved searches checked, nothing new"
    if test:
        subject = "[Test] " + subject
    esc = html.escape
    color = color if color and color.startswith("#") and len(color) == 7 else "#2B6E5E"

    # plain text
    t = []
    if test:
        t.append("This is a test email showing what your new-papers digest looks like.\n")
    if n_new:
        t.append(f"{_plural(n_new, 'new paper')} for the {org_name} library.\n")
    for name, items, more in sections:
        t.append(name)
        for it in items:
            t.append(f"  - {it['title']}{' (preprint)' if it['preprint'] else ''}" + (f"\n    {it['url']}" if it["url"] else ""))
        if more:
            t.append(f"  ...and {more} more")
        t.append("")
    for name, waiting in reminders:
        t.append(f"Still waiting: {_plural(waiting, 'paper')} from \"{name}\" {'has' if waiting == 1 else 'have'} waited more than a week for review.")
    if quiet:
        t.append("Checked, nothing new: " + ", ".join(quiet) + ".")
    t.append("")
    t.append(f"Review and choose which to add:\n{review}" if review else "Open the publication bank and go to Papers > Review queue.")
    t.append("\nNothing is added to the library until someone approves it. You receive this because an administrator chose you as a recipient for these searches.")
    text = "\n".join(t) + "\n"

    # styled
    h = ['<div style="font-family:Georgia,serif;color:#1E1C18;max-width:600px;margin:0 auto;padding:24px;background:#F7F4EC">',
         (f'<div><img src="{esc(logo_url)}" alt="{esc(org_name)}" height="48" style="height:48px;width:auto;max-width:240px;display:block;border:0"></div>' if logo_url else
          f'<div style="font-family:Arial,sans-serif;font-size:12px;letter-spacing:.08em;text-transform:uppercase;color:{color}">{esc(org_name)}</div>')]
    if test:
        h.append('<p style="font-family:Arial,sans-serif;font-size:13px;background:#fff3cd;padding:8px 12px">This is a test email showing what your new-papers digest looks like.</p>')
    if n_new:
        h.append(f'<h1 style="font-weight:normal;font-size:26px;margin:8px 0 16px">{_plural(n_new, "new paper")} to review</h1>')
    elif reminders:
        h.append('<h1 style="font-weight:normal;font-size:26px;margin:8px 0 16px">Papers still waiting for review</h1>')
    else:
        h.append('<h1 style="font-weight:normal;font-size:26px;margin:8px 0 16px">Nothing new this time</h1>')
    for name, items, more in sections:
        h.append(f'<h2 style="font-family:Arial,sans-serif;font-size:13px;letter-spacing:.06em;text-transform:uppercase;color:#6b6457;margin:24px 0 8px">{esc(name)}</h2><ul style="padding-left:18px;margin:0">')
        for it in items:
            title = esc(it["title"])
            link = f'<a href="{esc(it["url"])}" style="color:{color}">{title}</a>' if it["url"] else title
            tag = ' <span style="font-family:Arial,sans-serif;font-size:11px;color:#8a5a00;border:1px solid #d9b26b;padding:0 4px">Preprint</span>' if it["preprint"] else ""
            h.append(f'<li style="margin:0 0 10px;line-height:1.4">{link}{tag}</li>')
        if more:
            h.append(f'<li style="margin:0 0 10px;color:#6b6457">and {more} more</li>')
        h.append("</ul>")
    for name, waiting in reminders:
        h.append(f'<p style="margin:18px 0 0">Still waiting: <strong>{_plural(waiting, "paper")}</strong> from &ldquo;{esc(name)}&rdquo; {"has" if waiting == 1 else "have"} waited more than a week for review.</p>')
    if quiet:
        h.append(f'<p style="margin:18px 0 0;color:#6b6457">Checked, nothing new: {esc(", ".join(quiet))}.</p>')
    if review:
        h.append(f'<p style="margin:28px 0"><a href="{esc(review)}" style="font-family:Arial,sans-serif;font-size:13px;letter-spacing:.06em;text-transform:uppercase;'
                 f'background:{color};color:#ffffff;text-decoration:none;padding:12px 20px;display:inline-block">Open the review queue</a></p>')
    else:
        h.append('<p style="margin:28px 0">Open the publication bank and go to Papers > Review queue.</p>')
    h.append('<p style="font-family:Arial,sans-serif;font-size:12px;color:#6b6457">Nothing is added to the library until someone approves it. '
             'You receive this because an administrator chose you as a recipient for these searches.</p></div>')
    return subject, text, "".join(h)


# ---------------------------------------------------------------------------------------------- gathering what each person should hear about
def _eligible(conn, folder, ids):
    """{user id: email} for those of `ids` who may still receive alerts (active, and an administrator or allowed reviewer)."""
    if not ids:
        return {}
    return {r[0]: r[1] for r in conn.execute(
        """SELECT u.id, u.email FROM users u WHERE u.id = ANY(%s) AND u.active AND (u.is_super OR EXISTS
               (SELECT 1 FROM memberships m WHERE m.user_id = u.id AND m.org_folder = %s AND (m.role = 'admin' OR m.can_review)))""", (list(ids), folder))}


def gather(conn, org_id, folder, since, now):
    """Everything due in this digest: {user id: {"email", "sections", "reminders", "quiet"}}, plus the hit ids and reminded search ids involved."""
    searches = {s["id"]: s for s in alerts.list_searches(conn, org_id)}
    people = _eligible(conn, folder, {u for s in searches.values() for u in s["recipients"]})
    new = {}
    for hid, sid, title, rec, pre in conn.execute(
            """SELECT id, search_id, title, rec, is_preprint FROM search_hits WHERE org_id = %s AND status = 'pending' AND notified_at IS NULL
               ORDER BY id""", (org_id,)):
        new.setdefault(sid, []).append({"id": hid, "title": title, "url": paper_url(rec), "preprint": pre})
    old = {r[0]: r[1] for r in conn.execute(
        """SELECT search_id, count(*) FROM search_hits WHERE org_id = %s AND status = 'pending' AND found_at < %s GROUP BY 1""", (org_id, now - REMIND_AFTER))}
    remind = {sid for sid, s in searches.items() if s["remind_unreviewed"] and old.get(sid)
              and (s["last_reminded_at"] is None or s["last_reminded_at"] < now - REMIND_AFTER + timedelta(hours=1))}
    quiet = {sid for sid, s in searches.items() if s["email_if_empty"] and s["last_run_at"] and (since is None or s["last_run_at"] > since)
             and not (s["last_found"] or 0) and not new.get(sid)}
    out = {}
    for sid, s in sorted(searches.items(), key=lambda kv: kv[1]["name"].lower()):
        for uid in s["recipients"]:
            if uid not in people:
                continue
            d = out.setdefault(uid, {"email": people[uid], "sections": [], "reminders": [], "quiet": [], "hit_ids": [], "searches": set()})
            items = new.get(sid, [])
            if items:
                d["sections"].append((s["name"], items[:PER_SEARCH], max(len(items) - PER_SEARCH, 0)))
                d["hit_ids"] += [i["id"] for i in items]
            if sid in remind:
                d["reminders"].append((s["name"], old[sid]))
                d["searches"].add(sid)
            if sid in quiet:
                d["quiet"].append(s["name"])
    orphan_hits = [i["id"] for sid, items in new.items() if sid not in searches or not any(u in people for u in searches[sid]["recipients"]) for i in items]
    return {u: d for u, d in out.items() if d["sections"] or d["reminders"] or d["quiet"]}, orphan_hits


def _org_look(folder):
    from pubbank import orgs
    cfg = orgs.load(folder)
    return cfg["name"], cfg.get("primary") or ""


# ---------------------------------------------------------------------------------------------- sending
def send_digest(org_id, now=None):
    """Send today's digest for one organization. Returns a short status line (also stored for the admin page). Never raises."""
    now = now or datetime.now(timezone.utc)
    conn = connect()
    try:
        st = alerts.get_settings(conn, org_id)
        folder = alerts.folder_of(conn, org_id)
        org_name, color = _org_look(folder)
        plan, orphans = gather(conn, org_id, folder, st["last_digest_at"], now)
        sent, errors, told, reminded = 0, [], set(), set()
        for d in plan.values():
            subject, text, body = compose(org_name, folder, color, d["sections"], d["reminders"], d["quiet"], logo_url=email_logo_url(folder))
            try:
                mailer.send(d["email"], subject, text, html=body)
                sent += 1
                told.update(d["hit_ids"])
                reminded |= d["searches"]
            except Exception as e:                  # noqa: BLE001
                errors.append(apikey.scrub(str(e))[:160])
        done = list(told | set(orphans))            # papers nobody can be told about stay in the queue but are not retried by email
        if done:
            conn.execute("UPDATE search_hits SET notified_at = %s WHERE id = ANY(%s)", (now, done))
        if reminded:
            conn.execute("UPDATE saved_searches SET last_reminded_at = %s WHERE id = ANY(%s)", (now, list(reminded)))
        status = (f"Sent to {_plural(sent, 'person')}." if sent else "Nothing to send.") if not errors else \
            f"Sent to {_plural(sent, 'person')}; {len(errors)} could not be sent: " + "; ".join(dict.fromkeys(errors))
        conn.execute("UPDATE alert_settings SET last_digest_at = %s, last_digest_status = %s WHERE org_id = %s", (now, status[:400], org_id))
        conn.commit()
        return status
    except Exception as e:                          # noqa: BLE001
        conn.rollback()
        msg = apikey.scrub(f"{type(e).__name__}: {e}")[:300]
        log.warning("digest for organization %s failed: %s", org_id, msg)
        conn.execute("UPDATE alert_settings SET last_digest_status = %s WHERE org_id = %s", (f"Could not send the digest ({msg}).", org_id))
        conn.commit()
        return msg
    finally:
        conn.close()


def send_test(conn, org_id, folder, email):
    """Send the person a sample digest built from papers now waiting in the queue (or made-up examples if it is empty). Changes nothing.
    Returns (ok, message)."""
    org_name, color = _org_look(folder)
    searches = {s["id"]: s["name"] for s in alerts.list_searches(conn, org_id)}
    rows = conn.execute("SELECT search_id, title, rec, is_preprint FROM search_hits WHERE org_id = %s AND status = 'pending' ORDER BY id DESC LIMIT 8",
                        (org_id,)).fetchall()
    sections = {}
    for sid, title, rec, pre in rows:
        sections.setdefault(searches.get(sid, "Saved search"), []).append({"title": title, "url": paper_url(rec), "preprint": pre})
    if not sections:
        sections = {"Example search": [{"title": "An example paper title from PubMed", "url": "https://pubmed.ncbi.nlm.nih.gov/", "preprint": False},
                                       {"title": "An example preprint title from bioRxiv", "url": "https://www.biorxiv.org/", "preprint": True}]}
    subject, text, body = compose(org_name, folder, color, [(n, items, 0) for n, items in sections.items()], [("Example search", 3)], [], test=True,
                                  logo_url=email_logo_url(folder))
    try:
        mailer.send(email, subject, text, html=body)
        return True, f"Test email sent to {email}. If it has not arrived within a few minutes, check the spam folder."
    except Exception as e:                          # noqa: BLE001
        return False, "The test email could not be sent: " + apikey.scrub(str(e))[:200]


# ---------------------------------------------------------------------------------------------- schedule
def due_orgs(conn):
    """Organizations whose digest time has come (claimed, so only one copy of the app sends it). Sets the first time for new ones."""
    out = []
    for oid, hour, tz, nxt in conn.execute("""SELECT a.org_id, a.digest_hour, a.timezone, a.next_digest_at FROM alert_settings a
                                              WHERE EXISTS (SELECT 1 FROM saved_searches s WHERE s.org_id = a.org_id)""").fetchall():
        nxt_new = alerts.next_due("daily", hour, tz)
        if nxt is None:
            conn.execute("UPDATE alert_settings SET next_digest_at = %s WHERE org_id = %s", (nxt_new, oid))
        elif conn.execute("UPDATE alert_settings SET next_digest_at = %s WHERE org_id = %s AND next_digest_at <= now() RETURNING 1", (nxt_new, oid)).fetchone():
            out.append(oid)
        conn.commit()
    return out


def save_time(conn, org_id, hour):
    try:
        hour = int(hour)
        assert 0 <= hour <= 23
    except Exception:
        return "Choose an hour of the day."
    st = alerts.get_settings(conn, org_id)
    conn.execute("UPDATE alert_settings SET digest_hour = %s, next_digest_at = %s WHERE org_id = %s", (hour, alerts.next_due("daily", hour, st["timezone"]), org_id))
    conn.commit()
    return ""
