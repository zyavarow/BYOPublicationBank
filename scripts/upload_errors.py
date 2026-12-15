"""Show WHY uploaded PDFs failed on an installation, and (optionally) why Anthropic refuses an API key. Read-only: changes nothing.

  .venv/Scripts/python.exe scripts/upload_errors.py --hide          # the live site: asks for the database's public address (hidden)
  .venv/Scripts/python.exe scripts/upload_errors.py --local         # the copy on this laptop
  .venv/Scripts/python.exe scripts/upload_errors.py --key           # only check an Anthropic key and print Anthropic's full reply (costs nothing)

For each organization it lists the failure messages stored for its papers, most common first, with an example file name.
The database address and the key are never printed; the output is safe to copy into chat.
"""
import argparse
import getpass
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
from make_reset_link import _SECRETS, connect, database_address, safe  # noqa: E402  (same address checks and scrubbing)


def check_key():
    import anthropic
    key = getpass.getpass("Paste the Anthropic key (nothing will show as you paste), then press Enter: ").strip().strip("\"'")
    _SECRETS.append(key)
    try:
        anthropic.Anthropic(api_key=key, max_retries=1, timeout=20).models.list(limit=1)
        print("The key works (Anthropic listed the models).")
    except anthropic.APIStatusError as e:
        print(safe(f"Anthropic said {e.status_code}: {e.message}"))
    except Exception as e:
        print(safe(f"{type(e).__name__}: {e}"))


def main():
    ap = argparse.ArgumentParser(description="Show why uploaded PDFs failed.")
    ap.add_argument("--url", default="", help=argparse.SUPPRESS)
    ap.add_argument("--hide", action="store_true", help="hide the address as it is pasted")
    ap.add_argument("--local", action="store_true", help="use the copy on this computer (DATABASE_URL from .env)")
    ap.add_argument("--key", action="store_true", help="only check an Anthropic key")
    a = ap.parse_args()
    if a.key:
        return check_key()
    url = database_address(a)
    try:
        conn = connect(url, connect_timeout=20)
    except Exception as e:
        sys.exit(safe(f"Could not connect to the database: {str(e).strip().splitlines()[0][:300] if str(e).strip() else type(e).__name__}"))
    with conn:
        rows = conn.execute(
            "SELECT o.slug, p.parse_status, left(coalesce(p.parse_error, ''), 300) AS err, count(*), min(p.filename), max(p.created_at) "
            "FROM papers p JOIN organizations o ON o.id = p.org_id "
            "WHERE p.parse_status NOT IN ('ok', 'skipped_ocr', 'duplicate_skipped', 'pending') "
            "GROUP BY 1, 2, 3 ORDER BY 1, 4 DESC").fetchall()
        if not rows:
            print("No failed papers on this installation.")
            return
        last = None
        for slug, status, err, n, example, newest in rows:
            if slug != last:
                print(f"\n=== {slug} ===")
                last = slug
            when = newest.strftime("%b %d %H:%M") if newest else "?"
            print(f"  {n:>5} x [{status}] latest {when}  e.g. {example[:60]}\n        {safe(err) or '(no message stored)'}")


if __name__ == "__main__":
    main()
