"""The version of BYO Publication Bank: the one place to change it.

Numbering: MAJOR.MINOR.PATCH. Below 1.0 = beta. A fix raises the last number (0.9.0 -> 0.9.1), a new feature the middle one
(0.9.1 -> 0.10.0); 1.0.0 is the end of the beta. When you change it, also tag the commit in git (`git tag v0.9.1`).

`code_id()` is the exact code running: Railway gives it to the app as RAILWAY_GIT_COMMIT_SHA; on a laptop it is read from git.
It tells the owner whether Test and production run the same code even when the version number is the same.
"""
import os
import subprocess
from functools import lru_cache
from pathlib import Path

VERSION = "0.9.0"


@lru_cache(maxsize=1)
def code_id():
    """Short commit id (7 characters) of the running code, or "" if it can't be found."""
    sha = os.environ.get("RAILWAY_GIT_COMMIT_SHA", "").strip()
    if not sha:
        try:
            sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=Path(__file__).resolve().parent, capture_output=True,
                                 text=True, timeout=5).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            sha = ""
    return sha[:7]
