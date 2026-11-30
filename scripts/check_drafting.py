"""Check in-app drafting (skills, outreach, newsletters, social posts) without the internet or any AI cost.

  .venv/Scripts/python.exe scripts/check_drafting.py

The AI is replaced by a stand-in that returns a fixed draft and a fixed token count; the free-copy service by a stand-in too. Uses a throwaway
organization in the database, removed at the end. Prints "ok" or "WRONG" per check; exits 1 if anything is wrong.
"""
import io
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

from app import access  # noqa: E402
from pubbank import ask, auth, drafting, ncbi, sources  # noqa: E402
from pubbank.db import connect  # noqa: E402

bad = 0


def check(label, cond):
    global bad
    bad += not cond
    print(("ok     " if cond else "WRONG  ") + label)


class FakeClient:
    """Stands in for anthropic.Anthropic: records each request and returns a draft of the requested shape."""
    def __init__(self, posts_text="Short post https://example.org"):
        self.calls = []
        self.posts_text = posts_text
        self.messages = SimpleNamespace(parse=self.parse)

    def parse(self, **kw):
        self.calls.append(kw)
        cls = kw["output_format"]
        if cls is drafting.SocialPosts:
            plats = [line.split(":")[0].strip("- ") for line in kw["messages"][0]["content"].split("\n") if line.startswith("- ") and "characters" in line]
            out = cls(posts=[drafting.Post(platform=p, text=self.posts_text if p != "x" else "x" * 400) for p in plats], notes="")
        elif cls is drafting.Newsletter:
            out = cls(subject="New research this month", body="Item one https://pubmed.ncbi.nlm.nih.gov/1/", notes="")
        else:
            n = len(self.calls)
            out = cls(subject=f"About your paper (version {n})", body="Dear Dr Author,\n\n[Your name]", notes="Fill in your name.")
        return SimpleNamespace(stop_reason="end_turn", parsed_output=out, usage=SimpleNamespace(input_tokens=4000, output_tokens=600))


def part1():
    check("/drafts is open to reviewers", access.classify("/org/exd/drafts") == ("reviewer", "exd"))
    check("drafting addresses are open to reviewers", all(access.classify(f"/org/exd/drafts/{x}")[0] == "reviewer" for x in ("new", "papers", "prepare", "5", "5/revise")))
    check("/skills is administrators only", access.classify("/org/exd/skills") == ("admin", "exd") and access.classify("/org/exd/skills/upload")[0] == "admin")
    check("a similar-looking address is not opened by mistake", access.classify("/org/exd/draftsx")[0] == "admin")
    member = {"is_super": False, "orgs": {"exd": "member"}, "review": set()}
    check("a plain member cannot draft", not auth.allows(member, "exd", "reviewer"))

    t, e = drafting.read_skill_file("SKILL.md", b"# Our voice\nWarm and brief.")
    check("a SKILL.md file is read", t.startswith("# Our voice") and not e)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("our-skill/examples.md", "Example email")
        z.writestr("our-skill/SKILL.md", "Main instructions")
        z.writestr("our-skill/logo.png", b"\x89PNG")
    t, e = drafting.read_skill_file("our-skill.zip", buf.getvalue())
    check("a skill .zip is read, SKILL.md first, images ignored", not e and t.index("Main instructions") < t.index("Example email") and "PNG" not in t)
    check("other file types are refused", drafting.read_skill_file("skill.pdf", b"x")[1] != "")
    check("an empty file is refused", drafting.read_skill_file("SKILL.md", b"   ")[1] != "")
    check("a skill over the size limit is refused", drafting.read_skill_file("SKILL.md", b"a" * (drafting.SKILL_MAX_CHARS + 1))[1] != "")

    pm = b"""<PubmedArticleSet><PubmedArticle><MedlineCitation><Article><AuthorList>
      <Author><LastName>Smith</LastName><ForeName>Ann</ForeName><AffiliationInfo><Affiliation>Dept of Genetics, Uni X.</Affiliation></AffiliationInfo></Author>
      <Author><LastName>Lee</LastName><ForeName>Ben</ForeName><AffiliationInfo><Affiliation>Children's Hospital, City. Electronic address: ben.lee@hospital.org.</Affiliation></AffiliationInfo></Author>
      </AuthorList></Article></MedlineCitation></PubmedArticle></PubmedArticleSet>"""
    c = drafting.contacts_from_pubmed_xml(pm)
    check("the corresponding author's email is found in the PubMed record", c == [{"name": "Ben Lee", "email": "ben.lee@hospital.org", "affiliation": "Children's Hospital, City"}])
    pmc = b"""<article><front><article-meta><author-notes><corresp>Correspondence: <email>a.smith@uni.edu</email></corresp></author-notes>
      <contrib-group><contrib><name><surname>Smith</surname><given-names>Ann</given-names></name><email>a.smith@uni.edu</email></contrib></contrib-group></article-meta></front></article>"""
    check("an email in a PubMed Central article is found once, with the author's name", [(x["name"], x["email"]) for x in drafting.contacts_from_pmc_xml(pmc)] == [("Ann Smith", "a.smith@uni.edu")])
    pmc2 = b"<article><author-notes><corresp>Correspondence: <email>x.y@uni.edu</email></corresp></author-notes></article>"
    check("an address listed without a name is matched to the author whose surname it contains",
          drafting.name_for_email("mihaelaspirchez@gmail.com", ["Ana Popescu", "Mihaela Spîrchez", "Ion Lee"]) == "Mihaela Spîrchez"
          and drafting.name_for_email("info@lab.org", ["Ana Popescu"]) == ""
          and drafting.name_for_email("mihaelaspirchez@gmail.com", ["Mihaela Sparchez", "Laura Damian", "Zeno Sparchez"]) == "Mihaela Sparchez"
          and drafting.name_for_email("sparchez@uni.ro", ["Mihaela Sparchez", "Zeno Sparchez"]) == "")
    check("an email with no name still comes through", [(x["name"], x["email"]) for x in drafting.contacts_from_pmc_xml(pmc2)] == [("", "x.y@uni.edu")])

    org = {"name": "Test Foundation", "description": "Supports families with DADA2.", "website": "https://example.org"}
    sp = drafting.system_prompt(org, "outreach", "Invite them to speak", "speak", {"name": "voice", "content": "Sign as Dr Kay."})
    check("the instructions always include the fixed rules, the purpose and the organization's skill", drafting.RULES in sp and "Invite them to speak" in sp
          and "Sign as Dr Kay." in sp and "Test Foundation" in sp)
    check("without a skill, the built-in instructions are used", "organization_skill" not in drafting.system_prompt(org, "newsletter"))
    r = drafting.check_lengths({"posts": [{"platform": "x", "text": "a" * 281}, {"platform": "bluesky", "text": "ok"}]}, ["x", "bluesky"])
    check("posts over a platform's limit are flagged, not cut", r["posts"][0]["over"] and r["posts"][0]["chars"] == 281 and not r["posts"][1]["over"])
    check("Instagram is offered, with a caption limit", drafting.PLATFORMS["instagram"][1] == 2200)


def part2():
    conn = connect()
    slug, oid = "zz-drafting-check", None
    real_requests_get = drafting.requests.get
    try:
        conn.execute("DELETE FROM organizations WHERE slug = %s", (slug,))
        oid = conn.execute("INSERT INTO organizations (slug, name) VALUES (%s, 'Drafting check') RETURNING id", (slug,)).fetchone()[0]
        conn.commit()
        sources.save_paper(conn, oid, {"pmid": "900001", "doi": "10.9/abc", "title": "ADA2 activity in plasma of children with vasculitis", "authors": ["Ann Smith", "Ben Lee"],
                                       "journal": "J Test", "year": 2026, "abstract": "We measured ADA2 activity in plasma. " * 10, "pub_types": ["Journal Article"]}, "pubmed_id")
        sources.save_paper(conn, oid, {"pmid": None, "doi": "10.1101/2026.1", "title": "A preprint about monocytes in DADA2", "authors": ["C Doe"], "journal": "bioRxiv",
                                       "year": 2026, "abstract": "Monocytes were studied in detail. " * 10, "pub_types": ["Preprint"], "is_preprint": True}, "alert")
        pid = conn.execute("SELECT id FROM papers WHERE org_id = %s AND pmid = '900001'", (oid,)).fetchone()[0]

        check("default outreach purposes are offered", [p["key"] for p in drafting.purposes(conn, oid)] == ["full_text", "speak", "conversation", "resources"])
        check("purposes can be edited, keeping the key of an unchanged one", not drafting.save_purposes(conn, oid, "Invite them to speak\nAsk about a registry collaboration")
              and [p["key"] for p in drafting.purposes(conn, oid)] == ["speak", "ask_about_a_registry_collaboration"])
        check("an empty purpose list is refused", drafting.save_purposes(conn, oid, "\n  \n") != "")
        check("a skill for a purpose that does not exist is refused", drafting.save_skill(conn, oid, "outreach", "nope", "SKILL.md", "x", None) != "")
        check("a skill saves for a purpose", not drafting.save_skill(conn, oid, "outreach", "speak", "speaker-invite.md", "Mention our annual family conference.", None))
        check("uploading again replaces it", not drafting.save_skill(conn, oid, "outreach", "speak", "speaker-invite-v2.md", "Mention our June family conference.", None)
              and [s["name"] for s in drafting.list_skills(conn, oid)] == ["speaker-invite-v2"])

        p = drafting.get_paper(conn, oid, pid)
        check("free copy: abstract-only paper with a DOI but no contact email asks for the email", drafting.free_copy(conn, oid, p)["status"] == "unknown")
        ncbi.save(oid, "team@org.example", "")
        drafting.requests.get = lambda url, **kw: SimpleNamespace(status_code=200, raise_for_status=lambda: None,
                                                                   json=lambda: {"best_oa_location": {"url_for_pdf": "https://repo.example/paper.pdf", "host_type": "repository", "version": "acceptedVersion"}})
        f = drafting.free_copy(conn, oid, p)
        check("free copy: a legal free copy is found and linked", f["status"] == "found" and f["url"] == "https://repo.example/paper.pdf" and "accepted manuscript" in f["note"])
        drafting.requests.get = lambda url, **kw: SimpleNamespace(status_code=404, raise_for_status=lambda: None, json=lambda: {})
        check("free copy: none known", drafting.free_copy(conn, oid, p)["status"] == "none")

        org = {"name": "Drafting check", "description": "", "website": "", "daily_cap": "5"}
        client = FakeClient()
        spent0 = ask.spent_today(conn, oid)
        d = drafting.create(conn, client, org, oid, None, "outreach", {"paper_id": pid, "purpose": "speak", "author_name": "Ben Lee", "author_email": "ben.lee@hospital.org"})
        sent = client.calls[-1]
        check("an outreach draft is written with Sonnet 5.5, the purpose's skill and the paper", sent["model"] == "claude-sonnet-5-5"
              and "June family conference" in sent["system"] and "ADA2 activity in plasma" in sent["messages"][0]["content"] and "Write to: Ben Lee" in sent["messages"][0]["content"])
        check("the abstract-only label reaches the AI", "Only the ABSTRACT was available" in sent["messages"][0]["content"])
        check("the draft is saved with subject, body and notes", d["result"]["subject"] == "About your paper (version 1)" and d["result"]["notes"] and d["request"]["author_email"] == "ben.lee@hospital.org")
        cost1 = 4000 * 2 / 1e6 + 600 * 10 / 1e6
        check("the cost is recorded and counts toward the daily limit shared with questions", abs(ask.spent_today(conn, oid) - spent0 - cost1) < 1e-6 and abs(d["cost"] - cost1) < 1e-6)
        check("the saved draft does not expose the internal instructions", "system" not in d["request"])

        d2 = drafting.revise(conn, client, org, oid, None, d["id"], "Make it shorter")
        rev = client.calls[-1]
        check("a revision sends the whole conversation and the same instructions", rev["system"] == sent["system"] and len(rev["messages"]) == 3
              and "Make it shorter" in rev["messages"][2]["content"] and "just updated" not in rev["messages"][2]["content"])
        check("the revised draft replaces the old one and the change is listed", d2["result"]["subject"] == "About your paper (version 2)" and d2["revisions"] == ["Make it shorter"])
        check("the draft says which skill it was written with", d2["request"]["skill"] == "speaker-invite-v2")

        # a skill uploaded (or replaced) after a draft was started is used from the next revision on
        d0 = drafting.create(conn, client, org, oid, None, "outreach", {"paper_id": pid, "purpose": "ask_about_a_registry_collaboration"})
        check("a draft with no skill for its purpose says it used the built-in instructions", d0["request"]["skill"] == "")
        drafting.save_skill(conn, oid, "outreach", "ask_about_a_registry_collaboration", "registry.md", "REGISTRY-SKILL-MARKER: mention our registry.", None)
        d0b = drafting.revise(conn, client, org, oid, None, d0["id"], "Rewrite using our uploaded skill")
        last = client.calls[-1]
        check("a skill uploaded after the draft started reaches the AI on the next revision, and the AI is told it changed",
              "REGISTRY-SKILL-MARKER" in last["system"] and "just updated" in last["messages"][-1]["content"] and d0b["request"]["skill"] == "registry")
        check("the change note is not shown in the list of changes asked for", d0b["revisions"] == ["Rewrite using our uploaded skill"])
        drafting.revise(conn, client, org, oid, None, d0["id"], "Even shorter")
        check("...and later revisions keep using it without repeating the note", "REGISTRY-SKILL-MARKER" in client.calls[-1]["system"]
              and "just updated" not in client.calls[-1]["messages"][-1]["content"])
        try:
            drafting.revise(conn, client, org, oid, None, d["id"], "   ")
            check("an empty revision request is refused", False)
        except ValueError:
            check("an empty revision request is refused", True)

        n = drafting.create(conn, client, org, oid, None, "newsletter", {"from": "2000-01-01", "to": "2100-01-01"})
        nl = client.calls[-1]["messages"][0]["content"]
        check("a newsletter uses the papers added in the period, with the preprint flagged", "(2):" in nl and "PREPRINT" in nl and n["result"]["subject"])
        try:
            drafting.create(conn, client, org, oid, None, "newsletter", {"from": "1990-01-01", "to": "1990-02-01"})
            check("a period with no papers is refused before any cost", False)
        except ValueError:
            check("a period with no papers is refused before any cost", True)

        s = drafting.create(conn, client, org, oid, None, "social", {"paper_id": pid, "platforms": ["linkedin", "x", "instagram", "nonsense"]})
        check("social posts are written for the chosen platforms only", [x["platform"] for x in s["result"]["posts"]] == ["linkedin", "x", "instagram"])
        check("a too-long post is flagged", [x["over"] for x in s["result"]["posts"]] == [False, True, False])
        try:
            drafting.create(conn, client, org, oid, None, "social", {"paper_id": pid, "platforms": []})
            check("social posts need at least one platform", False)
        except ValueError:
            check("social posts need at least one platform", True)

        check("the daily limit stops drafting when it would be passed", drafting.limit_problem(conn, oid, 0.01) != "" and drafting.limit_problem(conn, oid, 100) == "")
        check("recent drafts are listed newest first", [r["kind"] for r in drafting.recent(conn, oid)][:2] == ["social", "newsletter"])
        check("another organization cannot open these drafts", drafting.get(conn, oid + 99999, d["id"]) is None)
    finally:
        drafting.requests.get = real_requests_get
        conn.rollback()
        if oid:
            for t in ("draft_usage", "drafts", "writing_skills", "drafting_settings", "chunks", "papers"):
                conn.execute(f"DELETE FROM {t} WHERE org_id = %s", (oid,))
            conn.execute("DELETE FROM organizations WHERE id = %s", (oid,))
        conn.commit()
        conn.close()


if __name__ == "__main__":
    part1()
    part2()
    print("all checks passed" if not bad else f"{bad} PROBLEM(S)")
    sys.exit(1 if bad else 0)
