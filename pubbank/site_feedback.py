"""Feedback about the site, from the Feedback button on every signed-in page. The owner reads it in Owner console > Feedback;
`scripts/feedback_export.py` writes it to data/feedback/ (never committed) so Claude can read it while working on the code.

Each note records where it was sent from, so it is clear what it is about without asking: page address (no ?query part, which can hold
search words), page title, tab and sub-tab, organization and role, screen width, and any context the page offers (the question on Ask).
"""
import re
from datetime import datetime, timezone

from pubbank import version

TOPICS = {
    "broken": "Something is broken",
    "confusing": "Something is confusing",
    "answer": "A wrong or weak answer",
    "idea": "An idea or request",
    "other": "Something else",
}
MAX_MESSAGE = 4000
PER_HOUR = 20                     # notes one person can send in an hour (stops a stuck button or a script flooding the table)


def _short(v, n):
    v = re.sub(r"\s+", " ", str(v or "")).strip()
    return v[:n] or None


def save(conn, user, data, org_folder=None, role=None):
    """Store one note. `data` comes from the browser. Returns (id, error message)."""
    topic = data.get("topic") if data.get("topic") in TOPICS else ""
    message = str(data.get("message") or "").strip()[:MAX_MESSAGE]
    if not topic:
        return None, "Choose what it is about."
    if len(message) < 3:
        return None, "Write a few words."
    n = conn.execute("SELECT count(*) FROM site_feedback WHERE user_id = %s AND created_at > now() - interval '1 hour'", (user["id"],)).fetchone()[0]
    if n >= PER_HOUR:
        return None, "That's a lot of feedback in one hour: thank you! Please try again later."
    path = str(data.get("path") or "/").split("?")[0].split("#")[0][:300]
    try:
        width = int(data.get("width") or 0) or None
    except (TypeError, ValueError):
        width = None
    fid = conn.execute(
        """INSERT INTO site_feedback (user_id, org_folder, role, topic, message, page_path, page_title, tab, subtab, screen_width, context,
                                      app_version, code_id)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
        (user["id"], org_folder, role, topic, message, path, _short(data.get("title"), 200), _short(data.get("tab"), 60),
         _short(data.get("subtab"), 60), width if width and 0 < width < 10000 else None, _short(data.get("context"), 1500),
         version.VERSION, version.code_id() or None)).fetchone()[0]
    conn.commit()
    return fid, ""


COLS = "f.id, f.created_at, coalesce(nullif(u.name, ''), u.email), u.email, f.org_folder, f.role, f.topic, f.message, f.page_path, f.page_title, " \
       "f.tab, f.subtab, f.screen_width, f.context, f.status, f.owner_note, f.done_at, f.app_version, f.code_id"
KEYS = ["id", "created_at", "name", "email", "org", "role", "topic", "message", "page", "page_title", "tab", "subtab", "screen_width",
        "context", "status", "owner_note", "done_at", "app_version", "code_id"]


def listing(conn, status="new", limit=500):
    where = "" if status == "all" else "WHERE f.status = %s"
    args = () if status == "all" else (status if status in ("new", "done") else "new",)
    out = []
    for r in conn.execute(f"SELECT {COLS} FROM site_feedback f LEFT JOIN users u ON u.id = f.user_id {where} ORDER BY f.created_at DESC LIMIT {int(limit)}", args):
        d = dict(zip(KEYS, r))
        for k in ("created_at", "done_at"):                 # shown and exported in UTC, whatever the database's own time zone
            if d[k]:
                d[k] = d[k].astimezone(timezone.utc)
        d["topic_label"] = TOPICS.get(d["topic"], d["topic"])
        d["where"] = " > ".join(x for x in (d["tab"], d["subtab"]) if x) or d["page_title"] or d["page"]
        out.append(d)
    return out


def counts(conn):
    return dict(conn.execute("SELECT status, count(*) FROM site_feedback GROUP BY 1").fetchall())


def set_status(conn, fid, status, note=None):
    if status not in ("new", "done"):
        return
    conn.execute("UPDATE site_feedback SET status = %s, done_at = %s, owner_note = coalesce(%s, owner_note) WHERE id = %s",
                 (status, datetime.now(timezone.utc) if status == "done" else None, (note or "").strip()[:1000] or None, fid))
    conn.commit()


def as_json(rows):
    """JSON-ready copies (dates as text)."""
    return [{k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in d.items()} for d in rows]


def _version_text(d):
    """"v0.9.0 (code 1a2b3c4)"; notes sent before versions were recorded say so."""
    if not d.get("app_version"):
        return "not recorded (sent before v0.9.0)"
    return f"v{d['app_version']}" + (f" (code {d['code_id']})" if d.get("code_id") else "")


def as_markdown(rows):
    """A readable file: one section per note, with where it came from first."""
    lines = [f"# Site feedback ({len(rows)} notes)", ""]
    for d in rows:
        lines += [f"## #{d['id']} · {d['topic_label']} · {d['status']}",
                  f"- When: {d['created_at']:%Y-%m-%d %H:%M} UTC",
                  f"- Where: {d['where']} (`{d['page']}`){' · ' + d['org'] if d['org'] else ''}",
                  f"- Who: {d['name'] or '(deleted account)'}{' · ' + d['role'] if d['role'] else ''}",
                  f"- Screen width: {d['screen_width']} px" if d["screen_width"] else "- Screen width: not known",
                  f"- Version: {_version_text(d)}"]
        if d["context"]:
            lines.append(f"- Context: {d['context']}")
        if d["owner_note"]:
            lines.append(f"- Owner's note: {d['owner_note']}")
        lines += ["", d["message"], ""]
    return "\n".join(lines)
