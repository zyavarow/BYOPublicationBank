"""Site feedback: the Feedback button on every signed-in page, and Owner console > Feedback.

  POST /feedback                        anyone signed in: send one note (JSON), with where it was sent from
  GET  /admin/feedback                  owner: read notes (new / done / all)
  POST /admin/feedback/<id>             owner: mark done or new again, with an optional note
  GET  /admin/feedback.md | .json       owner: download (the .md file is what Claude reads, saved in data/feedback/)
"""
from datetime import datetime, timezone
import json

from fastapi import Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from pubbank import auth, orgs, site_feedback
from pubbank.db import connect


def register(app, page, role_label):
    @app.post("/feedback")
    async def feedback_send(request: Request):
        user = request.state.user
        try:
            data = await request.json()
            assert isinstance(data, dict)
        except Exception:                           # noqa: BLE001
            return JSONResponse({"error": "Bad request."}, status_code=400)
        path = str(data.get("path") or "")
        folder = None
        if path.startswith("/org/"):
            f = path.split("/")[2] if len(path.split("/")) > 2 else ""
            if orgs.valid_folder(f) and (user["is_super"] or auth.role_in(user, f)):     # only an organization the person belongs to is recorded
                folder = f
        role = role_label(user, folder) if folder else ("Owner" if user["is_super"] else None)
        with connect() as conn:
            fid, err = site_feedback.save(conn, user, data, folder, role)
        if err:
            return JSONResponse({"error": err}, status_code=400)
        return {"ok": True, "id": fid}

    @app.get("/admin/feedback", response_class=HTMLResponse)
    def feedback_admin(request: Request, status: str = "new", msg: str = ""):
        status = status if status in ("new", "done", "all") else "new"
        with connect() as conn:
            rows = site_feedback.listing(conn, status)
            counts = site_feedback.counts(conn)
        names = {o["folder"]: o["name"] for o in orgs.list_orgs()}
        return page(request, "admin_feedback.html", rows=rows, counts=counts, status=status, msg=msg, org_names=names, topics=site_feedback.TOPICS)

    @app.post("/admin/feedback/{fid:int}")
    def feedback_mark(fid: int, status: str = Form("done"), note: str = Form(""), back: str = Form("new")):
        with connect() as conn:
            site_feedback.set_status(conn, fid, status, note)
        back = back if back in ("new", "done", "all") else "new"
        return RedirectResponse(f"/admin/feedback?status={back}", status_code=303)

    def _download(status, fmt):
        status = status if status in ("new", "done", "all") else "all"
        with connect() as conn:
            rows = site_feedback.listing(conn, status, limit=5000)
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if fmt == "md":
            body, kind = site_feedback.as_markdown(rows), "text/markdown; charset=utf-8"
        else:
            body, kind = json.dumps(site_feedback.as_json(rows), indent=1, ensure_ascii=False), "application/json"
        return Response(body, media_type=kind, headers={"Content-Disposition": f'attachment; filename="feedback-{status}-{stamp}.{fmt}"',
                                                        "Cache-Control": "no-store"})

    @app.get("/admin/feedback.md")
    def feedback_md(status: str = "all"):
        return _download(status, "md")

    @app.get("/admin/feedback.json")
    def feedback_json(status: str = "all"):
        return _download(status, "json")
