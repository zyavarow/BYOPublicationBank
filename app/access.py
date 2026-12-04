"""Which kind of person may open which address. One table, checked for every request before any page code runs.

Levels:  public (no sign-in) · any (signed in) · super (the installation owner) · admin_any (an admin of some organization)
         creator (the owner, or an address on the beta allowlist: may create a new organization)
         member (member or admin of the organization in the address) · admin (admin of that organization)
         reviewer (admin of that organization, or a member the admin has allowed to approve new papers)
Anything not listed here needs the installation owner, so a forgotten new page is closed by default.
"""
import re

PUBLIC_PATHS = {"/login", "/login/link", "/logout", "/first-run", "/forgot", "/recover", "/healthz", "/start", "/start/request"}
ORG = re.compile(r"^/org/([^/]+)(/.*)?$")
MEMBER_PART = re.compile(r"^/(workspace(/.*)?|logo|bank/jobs/[^/]+)$")      # bank/jobs/<id>: progress of a question; the route refuses other kinds of job for members
REVIEW_PART = re.compile(r"^/(alerts/review|drafts|papers)(/.*)?$")      # approving new papers, drafting, and the Library list: administrators, and members allowed to review
ANY_PATHS = {"/", "/account", "/account/password", "/terms", "/terms/accept", "/feedback"}
ADMIN_ANY_PATHS = {"/logo-colors", "/guide-colors", "/pull-colors"}


def classify(path):
    """(level, organization folder or None)."""
    if path in PUBLIC_PATHS or path.startswith(("/static/", "/invite/", "/signin/", "/legal/", "/email-logo/")):     # email-logo: signed, unguessable addresses
        return "public", None
    m = ORG.match(path)
    if m:
        rest = m.group(2) or "/"
        return ("member" if MEMBER_PART.match(rest) else "reviewer" if REVIEW_PART.match(rest) else "admin"), m.group(1)
    if path in ANY_PATHS:
        return "any", None
    if path in ADMIN_ANY_PATHS:
        return "admin_any", None
    if path == "/orgs/new":
        return "creator", None          # the owner, or an address on the beta allowlist
    return "super", None
