"""In-app drafting: author outreach emails, newsletters and social posts, written in each organization's own voice.

An organization's "skills" are instruction files (SKILL.md, .md or .txt, or a skill's .zip) that an administrator builds in Claude the usual way
and uploads here, one per kind of writing (and per outreach purpose). Drafting works without one, using built-in instructions.
Every draft is made by the server with the organization's Anthropic key (model: Sonnet 5.5), counts toward the same daily spending limit as
questions, and is saved so it can be reopened and revised. Nothing is ever sent or posted: people copy the text and send it themselves.

Rules that always apply, whatever a skill says: write only from the information given (no invented findings, numbers, quotes, names or
addresses), never give medical advice, and say when a paper is a preprint or only its abstract was available.
"""
import io
import json
import re
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, timedelta

import requests
from pydantic import BaseModel, Field

from pubbank import apikey, ncbi
from pubbank.db import Jsonb

MODEL = "claude-sonnet-5-5"
PRICE = (2.0, 10.0)                       # dollars per million input / output tokens
SKILL_MAX_CHARS = 40000
ROUGH_COST = 0.05                         # held against the daily limit before a call (a draft usually costs 1-3 cents)
KINDS = {"outreach": "Author outreach", "newsletter": "Newsletter", "social": "Social posts"}
DEFAULT_PURPOSES = [{"key": "full_text", "label": "Request the full text"}, {"key": "speak", "label": "Invite them to speak"},
                    {"key": "conversation", "label": "Offer a conversation"}, {"key": "resources", "label": "Share our resources"}]
PLATFORMS = {   # name, hard length limit (characters), how posts that do well on this platform are usually written
    "linkedin": ("LinkedIn", 3000,
                 "Keep it concise, usually about 80-150 words. The first one or two lines are all most people see before 'see more' (about 200 characters), so open "
                 "with the most interesting finding or why it matters, not with 'We are pleased to share'. Short paragraphs of 1-2 sentences separated "
                 "by blank lines; a short list is fine. Professional but human. End with a question or clear next step, then the link, then 3-5 "
                 "relevant hashtags. Tag researchers or institutions only as [@placeholders]."),
    "bluesky": ("Bluesky", 300,
                "Must fit in 300 characters INCLUDING the link. One clear, specific point in conversational language; no hashtag stuffing "
                "(0-2 at most). Put the link last."),
    "x": ("X", 280,
          "Must fit in 280 characters, counting the link as 23 characters. Lead with the finding in plain words; one idea only; 1-2 hashtags at "
          "most; link last."),
    "facebook": ("Facebook", 2000,
                 "Keep it short, usually about 40-100 words, warm community tone written for families as well as clinicians. Short paragraphs; end with an "
                 "invitation to comment or share, then the link. Hashtags are optional (0-2); one or two emojis at most if they fit the voice."),
    "instagram": ("Instagram", 2200,
                  "This is the CAPTION for an image or carousel post; keep it fairly short (usually about 50-125 words), since the image carries the message. Only the first line (about 125 characters) shows before 'more', so make it a "
                  "strong hook. Short lines with line breaks, plain and warm; a few emojis are acceptable if they fit the voice. Links are not "
                  "clickable in captions, so say 'Link in bio' instead of pasting the URL. End with 5-10 relevant hashtags written in CamelCase "
                  "(for example #RareDisease #DADA2) so screen readers can read them. Also fill in 'visual': Instagram needs an image."),
}


# ---------------------------------------------------------------------------------------------- skills and purposes
def purposes(conn, org_id):
    r = conn.execute("SELECT purposes FROM drafting_settings WHERE org_id = %s", (org_id,)).fetchone()
    return list(r[0]) if r and r[0] else [dict(p) for p in DEFAULT_PURPOSES]


def _key(label):
    return re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")[:40] or "purpose"


def save_purposes(conn, org_id, text):
    """One purpose per line. Returns an error message or ''. Keeps the key of a purpose whose label is unchanged, so its skill stays attached."""
    old = {p["label"]: p["key"] for p in purposes(conn, org_id)}
    out, seen = [], set()
    for line in (text or "").splitlines():
        label = line.strip()[:80]
        if not label:
            continue
        key = old.get(label) or _key(label)
        while key in seen:
            key += "_2"
        seen.add(key)
        out.append({"key": key, "label": label})
    if not out:
        return "Keep at least one purpose."
    if len(out) > 12:
        return "Up to 12 purposes."
    conn.execute("INSERT INTO drafting_settings (org_id, purposes) VALUES (%s, %s) ON CONFLICT (org_id) DO UPDATE SET purposes = EXCLUDED.purposes", (org_id, Jsonb(out)))
    conn.commit()
    return ""


def read_skill_file(filename, data):
    """The text of an uploaded skill. Accepts SKILL.md / .md / .txt, or a .zip of a skill folder (its SKILL.md first, then other text files).
    Returns (text, error)."""
    name = (filename or "").lower()
    if name.endswith(".zip"):
        try:
            z = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile:
            return "", "That .zip file could not be opened."
        texts = [n for n in z.namelist() if n.lower().endswith((".md", ".txt")) and not n.startswith("__MACOSX")]
        texts.sort(key=lambda n: (not n.lower().endswith("skill.md"), n))
        if not texts:
            return "", "The .zip has no SKILL.md or other .md/.txt file in it."
        parts = []
        for n in texts[:20]:
            info = z.getinfo(n)
            if info.file_size > SKILL_MAX_CHARS * 4:
                return "", f"{n} in the .zip is too large."
            parts.append(f"--- {n} ---\n" + z.read(n).decode("utf-8", errors="replace"))
        text = "\n\n".join(parts)
    elif name.endswith((".md", ".txt")):
        text = data.decode("utf-8-sig", errors="replace")
    else:
        return "", "Upload the skill's SKILL.md file (or a .md / .txt file, or the skill's .zip)."
    text = text.replace("\x00", "").strip()
    if not text:
        return "", "That file is empty."
    if len(text) > SKILL_MAX_CHARS:
        return "", f"That skill is {len(text):,} characters; the limit is {SKILL_MAX_CHARS:,}. Shorten it or keep only the instructions and a few examples."
    return text, ""


def save_skill(conn, org_id, kind, purpose, filename, text, user_id):
    if kind not in KINDS:
        return "Choose what the skill is for."
    purpose = purpose if kind == "outreach" else ""
    if kind == "outreach" and purpose not in {p["key"] for p in purposes(conn, org_id)}:
        return "Choose which outreach purpose the skill is for."
    name = re.sub(r"\.(md|txt|zip)$", "", filename or "skill", flags=re.I)[:80]
    conn.execute("""INSERT INTO writing_skills (org_id, kind, purpose, name, content, filename, uploaded_by) VALUES (%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (org_id, kind, purpose) DO UPDATE SET name = EXCLUDED.name, content = EXCLUDED.content, filename = EXCLUDED.filename,
                    uploaded_by = EXCLUDED.uploaded_by, updated_at = now()""", (org_id, kind, purpose, name, text, filename, user_id))
    conn.commit()
    return ""


def list_skills(conn, org_id):
    return [{"id": r[0], "kind": r[1], "purpose": r[2], "name": r[3], "content": r[4], "filename": r[5], "updated": r[6], "by": r[7]} for r in conn.execute(
        """SELECT s.id, s.kind, s.purpose, s.name, s.content, s.filename, s.updated_at, coalesce(nullif(u.name, ''), u.email)
           FROM writing_skills s LEFT JOIN users u ON u.id = s.uploaded_by WHERE s.org_id = %s ORDER BY s.kind, s.purpose""", (org_id,))]


def delete_skill(conn, org_id, skill_id):
    conn.execute("DELETE FROM writing_skills WHERE id = %s AND org_id = %s", (skill_id, org_id))
    conn.commit()


def skill_for(conn, org_id, kind, purpose=""):
    r = conn.execute("SELECT name, content FROM writing_skills WHERE org_id = %s AND kind = %s AND purpose = %s", (org_id, kind, purpose or "")).fetchone()
    return {"name": r[0], "content": r[1]} if r else None


# ---------------------------------------------------------------------------------------------- papers
def paper_url(p):
    if p.get("pmid"):
        return f"https://pubmed.ncbi.nlm.nih.gov/{p['pmid']}/"
    if p.get("doi"):
        return f"https://doi.org/{p['doi']}"
    return ""


def get_paper(conn, org_id, paper_id):
    r = conn.execute("""SELECT id, coalesce(title, extracted_title, filename), authors, journal, year, pmid, pmcid, doi, abstract,
                               coalesce(text_level, 'full_text'), is_preprint, created_at
                        FROM papers WHERE id = %s AND org_id = %s""", (paper_id, org_id)).fetchone()
    if not r:
        return None
    p = {"id": r[0], "title": re.sub(r"<[^>]+>", "", r[1] or ""), "authors": list(r[2] or []), "journal": r[3], "year": r[4], "pmid": r[5], "pmcid": r[6],
         "doi": (r[7] or "").lower() or None, "abstract": r[8] or "", "text_level": r[9], "is_preprint": bool(r[10]), "added": r[11]}
    p["url"] = paper_url(p)
    return p


def find_papers(conn, org_id, q, limit=15):
    q = (q or "").strip()
    if not q:
        rows = conn.execute("""SELECT id, coalesce(title, extracted_title, filename), year, pmid FROM papers WHERE org_id = %s AND in_bank
                               ORDER BY created_at DESC LIMIT %s""", (org_id, limit)).fetchall()
    elif re.fullmatch(r"\d{4,9}", q):
        rows = conn.execute("SELECT id, coalesce(title, extracted_title, filename), year, pmid FROM papers WHERE org_id = %s AND pmid = %s", (org_id, q)).fetchall()
    else:
        rows = conn.execute("""SELECT id, coalesce(title, extracted_title, filename), year, pmid FROM papers WHERE org_id = %s AND in_bank
                               AND coalesce(title, extracted_title, filename) ILIKE %s ORDER BY year DESC NULLS LAST LIMIT %s""", (org_id, f"%{q}%", limit)).fetchall()
    return [{"id": r[0], "title": re.sub(r"<[^>]+>", "", r[1] or ""), "year": r[2], "pmid": r[3]} for r in rows]


MAX_PAPERS = 12          # most papers one newsletter or set of posts may use (picked by hand or by period), to keep each draft to a few cents


def recently_added(conn, org_id, limit=5):
    """The newest papers in the library, for the Drafts page."""
    return [{"id": r[0], "title": re.sub(r"<[^>]+>", "", r[1] or ""), "year": r[2], "added": r[3]} for r in conn.execute(
        """SELECT id, coalesce(title, extracted_title, filename), year, created_at FROM papers WHERE org_id = %s AND in_bank
           ORDER BY created_at DESC, id DESC LIMIT %s""", (org_id, limit))]


def papers_added(conn, org_id, d0, d1, limit=MAX_PAPERS):
    ids = [r[0] for r in conn.execute("""SELECT id FROM papers WHERE org_id = %s AND in_bank AND created_at >= %s AND created_at < %s
                                          ORDER BY created_at DESC LIMIT %s""", (org_id, d0, d1 + timedelta(days=1), limit))]
    return [get_paper(conn, org_id, i) for i in ids]


def _extracted_lines(conn, org_id, ids):
    from pubbank import ask
    try:
        return ask._extracted(conn, org_id, ids)
    except Exception:                               # noqa: BLE001
        return {}


# ---------------------------------------------------------------------------------------------- free copy and author contacts
def free_copy(conn, org_id, p):
    """Is there a free, legal copy? {status, url, note}. status: 'in_library' | 'found' | 'none' | 'unknown'."""
    if p["text_level"] == "full_text":
        return {"status": "in_library", "url": "", "note": "The full text is already in the library."}
    if not p.get("doi"):
        return {"status": "unknown", "url": "", "note": "This paper has no DOI, so a free copy could not be looked up."}
    ncbi.use_org(org_id)
    email = ncbi.settings()[0]
    if not email:
        return {"status": "unknown", "url": "", "note": "Add your organization's PubMed contact email (Settings > Connections) so free copies can be looked up."}
    try:
        r = requests.get(f"https://api.unpaywall.org/v2/{p['doi']}", params={"email": email}, timeout=20, headers={"User-Agent": "byo-publication-bank/1.0"})
        if r.status_code == 404:
            return {"status": "none", "url": "", "note": "No free copy is known for this paper."}
        r.raise_for_status()
        loc = (r.json() or {}).get("best_oa_location") or {}
        url = loc.get("url_for_pdf") or loc.get("url") or ""
        if url:
            where = {"publisher": "the publisher's site", "repository": "a repository"}.get(loc.get("host_type"), "the web")
            version = {"publishedVersion": "the published version", "acceptedVersion": "the accepted manuscript", "submittedVersion": "a submitted version"}.get(loc.get("version"), "a version")
            return {"status": "found", "url": url, "note": f"A free, legal copy ({version}) is available from {where}. Download it and add the PDF to the library instead of writing."}
        return {"status": "none", "url": "", "note": "No free copy is known for this paper."}
    except Exception:                               # noqa: BLE001
        return {"status": "unknown", "url": "", "note": "The free-copy check could not be reached right now."}


EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")


def contacts_from_pubmed_xml(xml_bytes):
    """Authors with an email address in their PubMed affiliation (usually the corresponding author). [{name, email, affiliation}]"""
    out = []
    root = ET.fromstring(xml_bytes)
    for au in root.iter("Author"):
        last, fore = au.findtext("LastName") or "", au.findtext("ForeName") or au.findtext("Initials") or ""
        name = f"{fore} {last}".strip() or (au.findtext("CollectiveName") or "")
        for aff in au.iter("Affiliation"):
            text = "".join(aff.itertext())
            for em in EMAIL_RE.findall(text):
                em = em.rstrip(".")
                if not any(c["email"].lower() == em.lower() for c in out):
                    out.append({"name": name, "email": em, "affiliation": re.sub(r"\s*Electronic address:.*$", "", EMAIL_RE.sub("", text)).strip(" .;,")[:200]})
    return out


def contacts_from_pmc_xml(xml_bytes):
    """Emails from a PMC article's correspondence note and author entries."""
    out = []
    root = ET.fromstring(xml_bytes)
    for el in list(root.iter("contrib")) + list(root.iter("corresp")):      # author entries first: they carry the name
        name = ""
        n = el.find(".//name")
        if n is not None:
            name = f"{n.findtext('given-names') or ''} {n.findtext('surname') or ''}".strip()
        for e in el.iter("email"):
            em = ("".join(e.itertext())).strip()
            same = next((c for c in out if c["email"].lower() == em.lower()), None)
            if same and name and not same["name"]:
                same["name"] = name
            elif EMAIL_RE.fullmatch(em) and not same:
                out.append({"name": name, "email": em, "affiliation": ""})
    return out


def _fold(s):
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFKD", s or "") if not unicodedata.combining(c)).lower()


def name_for_email(email, authors):
    """For an address listed without a name: the paper's author it most likely belongs to, or ''. A surname inside the address counts;
    so does a first name inside it together with a near-match of the surname (spellings differ: Spirchez / Sparchez). Only a single clear match."""
    from rapidfuzz import fuzz
    local = re.sub(r"[^a-z]", "", _fold(email.split("@")[0]))
    exact, close = [], []
    for a in authors:
        parts = [re.sub(r"[^a-z]", "", _fold(x)) for x in a.split()]
        if not parts or len(parts[-1]) < 3:
            continue
        sur, first = parts[-1], parts[0] if len(parts) > 1 else ""
        if sur in local:
            exact.append(a)
        elif len(first) >= 3 and first in local and fuzz.partial_ratio(sur, local) >= 75:
            close.append(a)
    hits = exact or close
    return hits[0] if len(hits) == 1 else ""


def author_contacts(org_id, p):
    """({contacts}, note). Looks in PubMed (and PubMed Central for open-access papers); often finds nothing for older or abstract-only papers."""
    from Bio import Entrez
    ncbi.use_org(org_id)
    found = []
    try:
        if p.get("pmid"):
            h = Entrez.efetch(db="pubmed", id=p["pmid"], rettype="xml", retmode="xml", **ncbi.kwargs())
            found += contacts_from_pubmed_xml(h.read())
            h.close()
        if p.get("pmcid"):
            h = Entrez.efetch(db="pmc", id=re.sub(r"\D", "", p["pmcid"]), rettype="xml", retmode="xml", **ncbi.kwargs())
            for c in contacts_from_pmc_xml(h.read()):
                if not any(x["email"].lower() == c["email"].lower() for x in found):
                    found.append(c)
            h.close()
    except ncbi.MissingContact:
        return [], ncbi.MISSING
    except Exception:                               # noqa: BLE001
        return found, "PubMed could not be reached to look for the author's email. Enter it by hand."
    authors = p.get("authors") or []
    for c in found:
        if not c["name"]:
            c["name"] = name_for_email(c["email"], authors)
            if c["name"]:
                c["affiliation"] = "name matched to the author list from the email address: please check"
    if found:
        return found, "Found in the paper's PubMed or PubMed Central record. The author with an email is usually the corresponding author."
    last = authors[-1] if authors else ""
    return [], ("No email address is listed for this paper. " + (f"The last author, {last}, is often the senior or corresponding author; " if last else "")
                + "check the paper's journal page or the author's institution.")


# ---------------------------------------------------------------------------------------------- the AI call
class EmailDraft(BaseModel):
    subject: str = Field(description="Email subject line, under 80 characters.")
    body: str = Field(description="The email body, plain text with blank lines between paragraphs. Use [square-bracket placeholders] for anything not given, such as the sender's name.")
    notes: str = Field(description="Anything the person should check or fill in before sending, in one or two short sentences. Empty if nothing.")


class Newsletter(BaseModel):
    subject: str = Field(description="Newsletter or email subject line, under 80 characters.")
    body: str = Field(description="The newsletter text: a short opening, then one short plain-language item per paper (or grouped by theme), each ending with its link. Plain text; headings on their own lines.")
    notes: str = Field(description="Anything the person should check before sending. Empty if nothing.")


class Post(BaseModel):
    platform: str = Field(description="One of the platform keys requested.")
    text: str = Field(description="The post text, ready to paste, using line breaks the way people post on this platform.")
    visual: str = Field(default="", description="For Instagram (required) and optionally others: a short suggestion for the image, or the text of "
                                                "3-5 carousel slides, plus one line of alt text for screen readers. No medical images or patient photos. "
                                                "Empty if not needed.")


class SocialPosts(BaseModel):
    posts: list[Post] = Field(description="One post per requested platform, in the order requested.")
    notes: str = Field(description="Anything the person should check before posting (for example, an image is needed). Empty if nothing.")


SCHEMAS = {"outreach": EmailDraft, "newsletter": Newsletter, "social": SocialPosts}

RULES = ("Rules that always apply, even if the organization's instructions below say otherwise:\n"
         "- Use only the information given here. Never invent findings, numbers, quotes, names, titles, email addresses or links.\n"
         "- Never give medical advice or tell anyone what treatment to use.\n"
         "- If a paper is a preprint, say it has not yet been peer reviewed. If only the abstract was available, do not describe details beyond it.\n"
         "- Do not state facts about the organization (its events, programs, resources, numbers) unless they are given here or in its instructions.\n"
         "- Use [square-bracket placeholders] for anything you do not know (sender's name, dates, event details).\n")

KIND_INSTRUCTIONS = {
    "outreach": ("Write an email from the organization to the author of the paper below, for the purpose given. Keep it brief (about 120-200 words), "
                 "warm and professional, and specific to their paper: mention its title and one concrete point from it. Address the author by name if given."),
    "newsletter": ("Write a newsletter section about new research added to the organization's library. Explain each paper in plain language "
                   "(what was studied, the main finding, why it matters to the community), group related papers, and end each item with its link. "
                   "Lead with what matters most to patients and families."),
    "social": ("Write one social media post for each platform requested, about the research below. Each post should be written natively for its "
               "platform (follow the notes given for each one), not the same text cut to length. What makes these posts work: a specific, "
               "concrete finding in plain words; why it matters to people living with the condition; one clear call to action; and a human voice. "
               "Stay accurate: no hype, no 'breakthrough' or 'cure' language, and say 'early research' or 'in mice / in cells' when that is what "
               "the study was. Include the paper's link where the platform allows it. Be concise: the character limits are ceilings, not targets, so write the shortest post that does the job well, and never go over a platform's limit."),
}
PURPOSE_HINTS = {
    "full_text": "Ask, politely, whether they could share a copy of the paper for the organization's private research library, which is not shared publicly.",
    "speak": "Invite them to speak to the organization's community. Do not say what events the organization holds unless its instructions say so: put the format, date and length in [placeholders].",
    "conversation": "Introduce the organization and offer a short conversation about their research and the patient community.",
    "resources": "Introduce the organization and offer its resources that could help their research. Do not name specific resources (registry, biosamples, contacts) unless its instructions or the notes say it has them: use [placeholders].",
}


def _org_line(org):
    bits = [f"Organization: {org.get('name') or ''}"]
    if org.get("description"):
        bits.append(f"About the organization: {org['description']}")
    if org.get("website"):
        bits.append(f"Website: {org['website']}")
    return "\n".join(bits)


def system_prompt(org, kind, purpose_label="", purpose_key="", skill=None):
    s = [f"You draft writing for a patient advocacy organization for a rare disease.\n{_org_line(org)}\n", RULES, "Task: " + KIND_INSTRUCTIONS[kind]]
    if kind == "outreach":
        s.append(f"Purpose of this email: {purpose_label}. " + PURPOSE_HINTS.get(purpose_key, ""))
    if skill:
        s.append("The organization's own instructions for this kind of writing (its 'skill') follow. Follow them for voice, structure, length and "
                 "sign-off, within the rules above.\n<organization_skill name=\"" + skill["name"].replace('"', "'") + "\">\n" + skill["content"] + "\n</organization_skill>")
    return "\n\n".join(s)


def paper_block(p, extracted=None, n=None):
    head = f"[{n}] " if n else ""
    lines = [f"{head}Title: {p['title']}",
             f"Authors: {', '.join(p['authors'][:8])}{' et al.' if len(p['authors']) > 8 else ''}" if p["authors"] else "",
             f"Journal / source: {p['journal'] or ''} {p['year'] or ''}".strip(),
             f"Link: {p['url']}" if p["url"] else "",
             "This is a PREPRINT (not peer reviewed)." if p["is_preprint"] else "",
             "Only the ABSTRACT was available (no full text)." if p["text_level"] == "abstract_only" else "",
             f"Abstract: {p['abstract'][:3000]}" if p["abstract"] else "",
             ("What the organization's extraction found: " + " | ".join(extracted)) if extracted else ""]
    return "\n".join(x for x in lines if x)


def _cost(usage):
    return ((usage.input_tokens or 0) * PRICE[0] + (usage.output_tokens or 0) * PRICE[1]) / 1e6


def _call(client, system, messages, kind):
    resp = client.messages.parse(model=MODEL, max_tokens=8000 if kind != "outreach" else 4000, system=system, messages=messages,
                                 output_format=SCHEMAS[kind], output_config={"effort": "medium"})
    if resp.stop_reason == "refusal" or resp.parsed_output is None:
        raise RuntimeError("The AI could not write this draft. Try rewording the request.")
    return resp.parsed_output.model_dump(), resp.usage


def check_lengths(result, platforms):
    """Mark social posts that are over the platform's limit (they are shown, not cut)."""
    for post in result.get("posts", []):
        lim = PLATFORMS.get(post.get("platform"), ("", 100000, ""))[1]
        post["chars"] = len(post.get("text", ""))
        post["limit"] = lim
        post["over"] = post["chars"] > lim
        post["label"] = PLATFORMS.get(post.get("platform"), (post.get("platform", ""),))[0]
    return result


def limit_problem(conn, org_id, cap):
    from pubbank import ask
    if ask.spent_today(conn, org_id) + ROUGH_COST > cap:
        return f"The daily spending limit of ${cap:.2f} (shared by questions and drafts) has been reached. It resets tomorrow, or an administrator can raise it."
    return ""


def _record(conn, org_id, draft_id, user_id, usage):
    conn.execute("INSERT INTO draft_usage (org_id, draft_id, user_id, model, input_tokens, output_tokens, cost_usd) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                 (org_id, draft_id, user_id, MODEL, usage.input_tokens or 0, usage.output_tokens or 0, round(_cost(usage), 5)))


def create(conn, client, org, org_id, user_id, kind, request):
    """Make a new draft. `request` holds what was asked: paper_id / period / platforms / purpose / recipient / notes. Returns the draft dict."""
    skill, purpose_label = None, ""
    if kind == "outreach":
        plist = {p["key"]: p["label"] for p in purposes(conn, org_id)}
        if request.get("purpose") not in plist:
            raise ValueError("Choose a purpose for the email.")
        purpose_label = plist[request["purpose"]]
        skill = skill_for(conn, org_id, "outreach", request["purpose"])
    else:
        skill = skill_for(conn, org_id, kind)
    system = system_prompt(org, kind, purpose_label, request.get("purpose", ""), skill)

    user = []
    if kind in ("newsletter", "social") and request.get("paper_ids"):
        try:
            ids = list(dict.fromkeys(int(x) for x in request["paper_ids"]))
        except (TypeError, ValueError):
            raise ValueError("Choose the papers again.") from None
        if len(ids) > MAX_PAPERS:
            raise ValueError(f"Choose at most {MAX_PAPERS} papers.")
        papers = [p for p in (get_paper(conn, org_id, i) for i in ids) if p]
        if len(papers) != len(ids):
            raise ValueError("One of the chosen papers was not found. Choose the papers again.")
        ex = _extracted_lines(conn, org_id, ids)
        if len(papers) == 1:
            user.append("The paper:\n" + paper_block(papers[0], ex.get(papers[0]["id"])))
        else:
            user.append(f"The papers ({len(papers)}):\n\n" + "\n\n".join(paper_block(p, ex.get(p["id"]), i) for i, p in enumerate(papers, 1)))
        request["paper_ids"] = ids
        request["paper_count"] = len(papers)
        request["paper_titles"] = [p["title"][:120] for p in papers]
        if len(papers) == 1:
            request["paper_id"] = ids[0]
    elif kind in ("outreach", "social") and request.get("paper_id"):
        p = get_paper(conn, org_id, int(request["paper_id"]))
        if not p:
            raise ValueError("That paper was not found.")
        user.append("The paper:\n" + paper_block(p, _extracted_lines(conn, org_id, [p["id"]]).get(p["id"])))
        if kind == "outreach":
            if request.get("author_name"):
                user.append(f"Write to: {request['author_name']}")
    elif kind in ("newsletter", "social"):
        try:
            d0, d1 = date.fromisoformat(request.get("from", "")), date.fromisoformat(request.get("to", ""))
        except ValueError:
            raise ValueError("Choose the period (from and to dates).") from None
        papers = papers_added(conn, org_id, d0, d1)
        if not papers:
            raise ValueError("No papers were added to the library in that period.")
        ex = _extracted_lines(conn, org_id, [p["id"] for p in papers])
        user.append(f"Papers added to the library between {d0:%b %d, %Y} and {d1:%b %d, %Y} ({len(papers)}):\n\n" +
                    "\n\n".join(paper_block(p, ex.get(p["id"]), i) for i, p in enumerate(papers, 1)))
        request["paper_count"] = len(papers)
    else:
        raise ValueError("Choose a paper first.")
    if kind == "social":
        plats = [x for x in request.get("platforms", []) if x in PLATFORMS]
        if not plats:
            raise ValueError("Choose at least one platform.")
        request["platforms"] = plats
        user.append("Platforms (key, name, character limit, note):\n" + "\n".join(f"- {k}: {PLATFORMS[k][0]}, max {PLATFORMS[k][1]} characters. {PLATFORMS[k][2]}" for k in plats))
    if request.get("notes"):
        user.append("Extra notes from the person asking: " + request["notes"][:1500])
    messages = [{"role": "user", "content": "\n\n".join(user)}]
    result, usage = _call(client, system, messages, kind)
    if kind == "social":
        check_lengths(result, request["platforms"])
    stored_request = {**request, "system": system, "skill": skill["name"] if skill else "", "purpose_label": purpose_label}
    draft_id = conn.execute("""INSERT INTO drafts (org_id, kind, purpose, paper_id, request, result, messages, created_by)
                               VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                            (org_id, kind, request.get("purpose"), request.get("paper_id") and int(request["paper_id"]), Jsonb(stored_request), Jsonb(result),
                             Jsonb(messages + [{"role": "assistant", "content": json.dumps(result)}]), user_id)).fetchone()[0]
    _record(conn, org_id, draft_id, user_id, usage)
    conn.commit()
    return get(conn, org_id, draft_id)


def revise(conn, client, org, org_id, user_id, draft_id, instruction):
    """Revise a draft by chat. The instructions are rebuilt each time with the organization's CURRENT skill, so a skill uploaded or
    replaced after the draft was started is used from the next revision on (the AI is told its instructions changed)."""
    d = conn.execute("SELECT kind, request, messages FROM drafts WHERE id = %s AND org_id = %s", (draft_id, org_id)).fetchone()
    if not d:
        raise ValueError("That draft was not found.")
    kind, request, messages = d[0], dict(d[1] or {}), list(d[2] or [])
    instruction = (instruction or "").strip()[:1500]
    if not instruction:
        raise ValueError("Say what to change.")
    if sum(1 for m in messages if m["role"] == "user") >= 16:
        raise ValueError("This draft has been revised many times. Start a new draft to keep things clear.")
    skill = skill_for(conn, org_id, kind, request.get("purpose", "") if kind == "outreach" else "")
    system = system_prompt(org, kind, request.get("purpose_label", ""), request.get("purpose", ""), skill)
    changed = (skill["name"] if skill else "") != request.get("skill", "") or system != request.get("system")
    note = ("\n(The organization's instructions above were just updated" + (f" to its skill \"{skill['name']}\"" if skill else "") +
            ". Follow them now, for voice, structure, length and sign-off.)") if changed else ""
    messages.append({"role": "user", "content": "Revise the draft: " + instruction + note + "\nReturn the complete revised draft."})
    result, usage = _call(client, system, [{"role": m["role"], "content": m["content"]} for m in messages], kind)
    if kind == "social":
        check_lengths(result, request.get("platforms", []))
    messages.append({"role": "assistant", "content": json.dumps(result)})
    request.update(system=system, skill=skill["name"] if skill else "")
    conn.execute("UPDATE drafts SET result = %s, messages = %s, request = %s, updated_at = now() WHERE id = %s",
                 (Jsonb(result), Jsonb(messages), Jsonb(request), draft_id))
    _record(conn, org_id, draft_id, user_id, usage)
    conn.commit()
    return get(conn, org_id, draft_id)


def get(conn, org_id, draft_id):
    r = conn.execute("""SELECT d.id, d.kind, d.purpose, d.paper_id, d.request, d.result, d.messages, d.created_at, d.updated_at,
                               coalesce(nullif(u.name, ''), u.email), (SELECT coalesce(sum(cost_usd), 0) FROM draft_usage WHERE draft_id = d.id)
                        FROM drafts d LEFT JOIN users u ON u.id = d.created_by WHERE d.id = %s AND d.org_id = %s""", (draft_id, org_id)).fetchone()
    if not r:
        return None
    req = {k: v for k, v in (r[4] or {}).items() if k != "system"}
    revisions = [m["content"].replace("Revise the draft: ", "").split("\n")[0] for m in (r[6] or [])[2:] if m["role"] == "user"]
    return {"id": r[0], "kind": r[1], "purpose": r[2], "paper_id": r[3], "request": req, "result": r[5], "revisions": revisions,
            "created": r[7].isoformat(), "updated": r[8].isoformat(), "by": r[9], "cost": float(r[10])}


def recent(conn, org_id, limit=30):
    out = []
    for r in conn.execute("""SELECT d.id, d.kind, d.request, d.result, d.updated_at, coalesce(nullif(u.name, ''), u.email), p.title
                             FROM drafts d LEFT JOIN users u ON u.id = d.created_by LEFT JOIN papers p ON p.id = d.paper_id
                             WHERE d.org_id = %s ORDER BY d.updated_at DESC LIMIT %s""", (org_id, limit)):
        req, res = r[2] or {}, r[3] or {}
        n = len(req.get("paper_ids") or [])
        about = r[6] or (f"{n} chosen papers" if n > 1 else "") or (f"papers added {req.get('from')} to {req.get('to')}" if req.get("from") else "")
        label = res.get("subject") or ", ".join(p.get("label", "") for p in res.get("posts", [])) or KINDS[r[1]]
        out.append({"id": r[0], "kind": r[1], "kind_label": KINDS[r[1]], "label": label[:90], "about": re.sub(r"<[^>]+>", "", about or "")[:90],
                    "purpose": req.get("purpose_label", ""), "when": r[4], "by": r[5]})
    return out


def explain(e, folder):
    return apikey.explain(e, folder) or apikey.scrub(str(e))[:200] if not isinstance(e, ValueError) else str(e)
