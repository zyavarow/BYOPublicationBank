"""How an organization identifies itself to PubMed (NCBI), and which address and key its PubMed requests use.

NCBI asks every program that uses its service to give a contact email, and it may write to that address (or slow the requests down) if a
program makes too many. An organization can enter its own contact email and, optionally, its own free NCBI API key (which allows about three
times as many requests a second). The key is stored encrypted, like the Anthropic key, and is never shown again except its last four characters.

An organization MUST enter its own contact email before it can use PubMed (importing by PubMed ID or reference list, or saved searches). There is no
fallback to the installation owner's address: each organization is responsible for its own requests. The API key is optional: without one PubMed
allows about 3 requests a second, with one about 10, so large imports take about a third as long.
"""
import contextvars
import re

from Bio import Entrez

from pubbank import apikey, db

EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
KEY = re.compile(r"^[A-Za-z0-9]{20,64}$")
MISSING = ("Add your organization's PubMed contact email first (on the New papers page, or on setup step 2 under PubMed ID list). "
           "PubMed asks every organization to identify itself.")


class MissingContact(RuntimeError):
    """PubMed was about to be used by an organization that has not entered its contact email."""

_current = contextvars.ContextVar("ncbi", default=None)


def _org(conn, org_id):
    row = conn.execute("SELECT ncbi_email, ncbi_key_enc FROM organizations WHERE id = %s", (org_id,)).fetchone()
    email, token = (row[0] or "").strip(), (row[1] or "") if row else ("", "")
    key = ""
    f = apikey._fernet()
    if token and f:
        try:
            key = f.decrypt(token.encode("ascii")).decode("utf-8").strip()
        except Exception:                           # noqa: BLE001  (encryption secret changed: treated as no key)
            key = ""
    return email, key


def use_org(org_id):
    """Make every PubMed request made from this thread of work use this organization's address (call at the start of a background job)."""
    try:
        with db.connect() as conn:
            _current.set(_org(conn, org_id))
    except Exception:                               # noqa: BLE001
        _current.set(None)


def settings():
    """(email or None, api key or None) of the organization the current work is for."""
    own = _current.get()
    return ((own[0] or None, own[1] or None) if own else (None, None))


def has_contact(org_id):
    """True when the organization has entered its contact email."""
    try:
        with db.connect() as conn:
            row = conn.execute("SELECT ncbi_email FROM organizations WHERE id = %s", (org_id,)).fetchone()
        return bool(row and (row[0] or "").strip())
    except Exception:                               # noqa: BLE001
        return False


def kwargs():
    """Pass to every Entrez call: **ncbi.kwargs(). Set per call, so two organizations working at once never borrow each other's address.
    Raises MissingContact when the organization has not entered its email."""
    email, key = settings()
    if not email:
        raise MissingContact(MISSING)
    return {"email": email, "api_key": key}


def pause():
    """Seconds to wait between requests: NCBI allows 3 a second without a key and 10 with one."""
    return 0.11 if settings()[1] else 0.34


def status(conn, org_id):
    """What the page may show: whether the organization has its own email / key (only the key's last four characters)."""
    email, key = _org(conn, org_id)
    token = conn.execute("SELECT ncbi_key_enc FROM organizations WHERE id = %s", (org_id,)).fetchone()
    return {"email": email, "key_last4": key[-4:] if key else "", "key_unreadable": bool(token and token[0] and not key)}


def check(email, key):
    """(ok, message): a free test request to PubMed with this email and key."""
    try:
        h = Entrez.esearch(db="pubmed", term="rare disease", retmax=1, email=email, api_key=key or None)
        Entrez.read(h)
        h.close()
        return True, ""
    except Exception as e:                          # noqa: BLE001
        text = str(e)
        if key and ("api key" in text.lower() or "invalid" in text.lower() or "400" in text or "403" in text):
            return False, "NCBI did not accept that API key. Check that it was copied completely (create or view it in your NCBI account settings)."
        return True, ""                             # could not reach NCBI: nothing proves the key wrong, so keep it


def save(org_id, email, key, remove_key=False):
    """Store the organization's contact email and optional key. Returns (ok, message). A blank email clears both (PubMed cannot be used until one is entered)."""
    email, key = (email or "").strip(), (key or "").strip()
    if key and not email:
        return False, "Enter your contact email first, then save the key."
    with db.connect() as conn:
        if not email:
            conn.execute("UPDATE organizations SET ncbi_email = NULL, ncbi_key_enc = NULL WHERE id = %s", (org_id,))
            conn.commit()
            return True, "Removed. PubMed cannot be used by this organization until a contact email is entered."
        if not EMAIL.match(email) or len(email) > 200:
            return False, "That does not look like an email address."
        token = None
        if key:
            if not KEY.match(key):
                return False, "That does not look like an NCBI API key (letters and numbers only, no spaces)."
            f = apikey._fernet()
            if not f:
                return False, apikey.SECRET_MESSAGE
            ok, msg = check(email, key)
            if not ok:
                return False, msg
            token = f.encrypt(key.encode("utf-8")).decode("ascii")
        if token:
            conn.execute("UPDATE organizations SET ncbi_email = %s, ncbi_key_enc = %s WHERE id = %s", (email, token, org_id))
        elif remove_key:
            conn.execute("UPDATE organizations SET ncbi_email = %s, ncbi_key_enc = NULL WHERE id = %s", (email, org_id))
        else:
            conn.execute("UPDATE organizations SET ncbi_email = %s WHERE id = %s", (email, org_id))      # keeps a key saved earlier
        conn.commit()
    return True, "Saved. PubMed requests from this organization now use this address."
