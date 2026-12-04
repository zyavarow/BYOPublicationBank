"""Drafting pages: /org/<folder>/drafts (administrators and members allowed to review) and /org/<folder>/skills (administrators).

Drafts are written by the server with the organization's Anthropic key and count toward the daily spending limit shared with questions.
Nothing is sent or posted from here: people copy the text.
"""
from datetime import date, timedelta
from urllib.parse import quote_plus

from fastapi import Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from pubbank import apikey, drafting
from pubbank.db import connect

SKILL_UPLOAD_MAX = 2 * 1024 * 1024


def register(app, page, org_or_404, org_id):
    def _cap(org):
        return float(org.get("daily_cap") or 5)

    # ------------------------------------------------------------------------------------------ drafting (administrators and reviewers)
    @app.get("/org/{folder}/drafts", response_class=HTMLResponse)
    def drafts_page(request: Request, folder: str, paper: int = 0, kind: str = "outreach"):
        org = org_or_404(folder)
        if org is None:
            return HTMLResponse("Unknown organization", status_code=404)
        with connect() as conn:
            oid = org_id(conn, org)
            ctx = dict(org=org, purposes=drafting.purposes(conn, oid), platforms=drafting.PLATFORMS, recent=drafting.recent(conn, oid),
                       skills={(s["kind"], s["purpose"]): s["name"] for s in drafting.list_skills(conn, oid)}, cap=_cap(org),
                       start_paper=paper, newest=drafting.recently_added(conn, oid), max_papers=drafting.MAX_PAPERS, start_kind=kind if kind in drafting.KINDS else "outreach",
                       d_from=(date.today() - timedelta(days=30)).isoformat(), d_to=date.today().isoformat(), has_key=apikey.has_key(folder))
        return page(request, "drafts.html", **ctx)

    @app.get("/org/{folder}/drafts/papers")
    def drafts_papers(folder: str, q: str = ""):
        org = org_or_404(folder)
        if org is None:
            return JSONResponse({"error": "Unknown organization"}, status_code=404)
        with connect() as conn:
            return {"papers": drafting.find_papers(conn, org_id(conn, org), q[:200])}

    @app.post("/org/{folder}/drafts/prepare")
    def drafts_prepare(folder: str, paper_id: int = Form(...), outreach: str = Form("")):
        """The paper's details, and for outreach: is there a free copy, and who to write to. Free (no AI)."""
        org = org_or_404(folder)
        if org is None:
            return JSONResponse({"error": "Unknown organization"}, status_code=404)
        with connect() as conn:
            oid = org_id(conn, org)
            p = drafting.get_paper(conn, oid, paper_id)
            if not p:
                return JSONResponse({"error": "That paper was not found."}, status_code=404)
            out = {"paper": {k: p[k] for k in ("id", "title", "authors", "journal", "year", "url", "text_level", "is_preprint")}}
            if outreach == "yes":
                out["free_copy"] = drafting.free_copy(conn, oid, p)
        if outreach == "yes":
            out["contacts"], out["contact_note"] = drafting.author_contacts(oid, p)
        return out

    @app.post("/org/{folder}/drafts/new")
    async def drafts_new(request: Request, folder: str):
        org = org_or_404(folder)
        if org is None:
            return JSONResponse({"error": "Unknown organization"}, status_code=404)
        try:
            body = await request.json()
        except Exception:                           # noqa: BLE001
            return JSONResponse({"error": "Bad request."}, status_code=400)
        kind = body.get("kind")
        if kind not in drafting.KINDS:
            return JSONResponse({"error": "Choose what to draft."}, status_code=400)
        req = {k: body.get(k) for k in ("paper_id", "purpose", "author_name", "author_email", "notes", "from", "to", "platforms", "paper_ids") if body.get(k) not in (None, "", [])}
        user_id = request.state.user["id"]

        def work():
            with connect() as conn:
                oid = org_id(conn, org)
                problem = drafting.limit_problem(conn, oid, _cap(org))
                if problem:
                    return JSONResponse({"error": problem}, status_code=429)
                try:
                    client = apikey.client(folder)
                    return {"draft": drafting.create(conn, client, org, oid, user_id, kind, req)}
                except ValueError as e:
                    return JSONResponse({"error": str(e)}, status_code=400)
                except Exception as e:              # noqa: BLE001
                    conn.rollback()
                    return JSONResponse({"error": drafting.explain(e, folder)}, status_code=502)
        from starlette.concurrency import run_in_threadpool
        return await run_in_threadpool(work)

    @app.post("/org/{folder}/drafts/{draft_id:int}/revise")
    def drafts_revise(request: Request, folder: str, draft_id: int, instruction: str = Form("")):
        org = org_or_404(folder)
        if org is None:
            return JSONResponse({"error": "Unknown organization"}, status_code=404)
        with connect() as conn:
            oid = org_id(conn, org)
            problem = drafting.limit_problem(conn, oid, _cap(org))
            if problem:
                return JSONResponse({"error": problem}, status_code=429)
            try:
                return {"draft": drafting.revise(conn, apikey.client(folder), org, oid, request.state.user["id"], draft_id, instruction)}
            except ValueError as e:
                return JSONResponse({"error": str(e)}, status_code=400)
            except Exception as e:                  # noqa: BLE001
                conn.rollback()
                return JSONResponse({"error": drafting.explain(e, folder)}, status_code=502)

    @app.get("/org/{folder}/drafts/{draft_id:int}")
    def drafts_get(folder: str, draft_id: int):
        org = org_or_404(folder)
        if org is None:
            return JSONResponse({"error": "Unknown organization"}, status_code=404)
        with connect() as conn:
            d = drafting.get(conn, org_id(conn, org), draft_id)
        return {"draft": d} if d else JSONResponse({"error": "That draft was not found."}, status_code=404)

    # ------------------------------------------------------------------------------------------ writing skills (administrators)
    def _skills_back(folder, msg="", err=""):
        q = ("?msg=" + quote_plus(msg)) if msg else ("?err=" + quote_plus(err)) if err else ""
        return RedirectResponse(f"/org/{folder}/skills{q}", status_code=303)

    @app.get("/org/{folder}/skills", response_class=HTMLResponse)
    def skills_page(request: Request, folder: str, msg: str = "", err: str = ""):
        org = org_or_404(folder)
        if org is None:
            return HTMLResponse("Unknown organization", status_code=404)
        with connect() as conn:
            oid = org_id(conn, org)
            plist = drafting.purposes(conn, oid)
            skills = drafting.list_skills(conn, oid)
        labels = {p["key"]: p["label"] for p in plist}
        slots = [("outreach", p["key"], "Author outreach: " + p["label"]) for p in plist] + [("newsletter", "", "Newsletter"), ("social", "", "Social posts")]
        by_slot = {(s["kind"], s["purpose"]): s for s in skills}
        orphans = [s for s in skills if s["kind"] == "outreach" and s["purpose"] not in labels]
        return page(request, "skills.html", org=org, msg=msg, err=err, slots=slots, by_slot=by_slot, orphans=orphans, purposes=plist,
                    max_chars=drafting.SKILL_MAX_CHARS)

    @app.post("/org/{folder}/skills/upload")
    def skills_upload(request: Request, folder: str, slot: str = Form(""), file: UploadFile = None):
        org = org_or_404(folder)
        if org is None:
            return HTMLResponse("Unknown organization", status_code=404)
        if file is None or not file.filename:
            return _skills_back(folder, err="Choose a skill file to upload.")
        data = file.file.read(SKILL_UPLOAD_MAX + 1)
        if len(data) > SKILL_UPLOAD_MAX:
            return _skills_back(folder, err="That file is larger than 2 MB.")
        text, error = drafting.read_skill_file(file.filename, data)
        if error:
            return _skills_back(folder, err=error)
        kind, _, purpose = slot.partition(":")
        with connect() as conn:
            error = drafting.save_skill(conn, org_id(conn, org), kind, purpose, file.filename, text, request.state.user["id"])
        return _skills_back(folder, err=error) if error else _skills_back(folder, msg=f"Saved \"{file.filename}\". Try it on the Drafts page.")

    @app.post("/org/{folder}/skills/{skill_id:int}/delete")
    def skills_delete(folder: str, skill_id: int):
        org = org_or_404(folder)
        if org is None:
            return HTMLResponse("Unknown organization", status_code=404)
        with connect() as conn:
            drafting.delete_skill(conn, org_id(conn, org), skill_id)
        return _skills_back(folder, msg="Skill removed. Drafts of that kind now use the built-in instructions.")

    @app.post("/org/{folder}/skills/purposes")
    def skills_purposes(folder: str, purposes: str = Form("")):
        org = org_or_404(folder)
        if org is None:
            return HTMLResponse("Unknown organization", status_code=404)
        with connect() as conn:
            error = drafting.save_purposes(conn, org_id(conn, org), purposes)
        return _skills_back(folder, err=error) if error else _skills_back(folder, msg="Outreach purposes saved.")
