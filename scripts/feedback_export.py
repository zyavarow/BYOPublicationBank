"""Save the site feedback to data/feedback/ so Claude can read it while working on the code (that folder is never committed).

    .venv/Scripts/python.exe scripts/feedback_export.py              # from this laptop's database (DATABASE_URL in .env)
    .venv/Scripts/python.exe scripts/feedback_export.py --status new # only notes not marked done

To read an online copy (Test or live), set FEEDBACK_DATABASE_URL in your own terminal to that database's public address first (Railway:
the database service > Variables > DATABASE_PUBLIC_URL). Treat it like a password: type it only in your terminal, never in chat.
The simplest alternative: Owner console > Feedback > "Download for Claude (.md)", saved into data/feedback/.

Writes data/feedback/feedback-<date>.md (readable) and .json, and copies the .md to data/feedback/latest.md.
"""
import argparse
import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

from pubbank import site_feedback  # noqa: E402
from pubbank.db import connect  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--status", choices=("new", "done", "all"), default="all")
    args = ap.parse_args()
    url = os.environ.get("FEEDBACK_DATABASE_URL") or None
    with connect(url) if url else connect() as conn:
        rows = site_feedback.listing(conn, args.status, limit=5000)
    out = ROOT / "data" / "feedback"
    out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    md, js = out / f"feedback-{args.status}-{stamp}.md", out / f"feedback-{args.status}-{stamp}.json"
    md.write_text(site_feedback.as_markdown(rows), encoding="utf-8")
    js.write_text(json.dumps(site_feedback.as_json(rows), indent=1, ensure_ascii=False), encoding="utf-8")
    shutil.copyfile(md, out / "latest.md")
    print(f"{len(rows)} notes ({'online database' if url else 'this laptop'}) saved to {md.relative_to(ROOT)} and data/feedback/latest.md")


if __name__ == "__main__":
    main()
