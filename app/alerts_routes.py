"""Literature alerts: the administrators' page for saved searches, and the review page where new papers are approved.

Addresses (see access.py): /org/<folder>/alerts and everything under it needs an administrator, except /alerts/review, which an administrator
or a member who has been allowed to review new papers may open.
"""
import threading
from datetime import date

from fastapi import Form, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response

from pubbank import alerts, digest, mailer, ncbi
from pubbank.db import connect


def register(app, page, org_or_404, org_id):
    def _back(folder, msg="", err=""):
        from urllib.parse import quote_plus
        q = ("?msg=" + quote_plus(msg)) if msg else ("?err=" + quote_plus(err)) if err else ""
        return RedirectResponse(f"/org/{folder}/alerts{q}", status_code=303)

    def _back_review(folder, msg="", err=""):
        from urllib.parse import quote_plus
        q = ("?msg=" + quote_plus(msg)) if msg else ("?err=" + quote_plus(err)) if err else ""
        return RedirectResponse(f"/org/{folder}/alerts/review{q}", status_code=303)

    # ------------------------------------------------------------------------------------------ administrators
    @app.get("/org/{folder}/alerts", response_class=HTMLResponse)
    def alerts_page(request: Request, folder: str, msg: str = "", err: str = ""):
        org = org_or_404(folder)
        if org is None:
            return HTMLResponse("Unknown organization", status_code=404)
        with connect() as conn:
            oid = org_id(conn, org)
            st = alerts.get_settings(conn, oid)
            last = conn.execute("SELECT max(created_at) FROM papers WHERE org_id = %s", (oid,)).fetchone()[0]
            default_start = (last.astimezone(alerts._tz(st["timezone"])).date() if last else date.today()).isoformat()
            backlog = alerts.backlog_ids(conn, oid)
            problem = alerts.extraction_problem(folder)
            est = None
            if backlog and not problem:
                try:
                    est = alerts.plan_extraction(conn, folder, oid)["est"]
                except Exception:                                   # noqa: BLE001
                    est = None
            spent = alerts.month_spent(conn, oid, st["timezone"])
            tz = alerts._tz(st["timezone"])
            searches = alerts.list_searches(conn, oid)
            stamp = lambda d: d.astimezone(tz).strftime("%b %d, %I:%M %p").replace(" 0", " ") if d else ""
            for s in searches:
                s["due_label"], s["last_label"] = (stamp(s["next_due_at"]) if s["active"] else ""), stamp(s["last_run_at"])
            ctx = dict(org=org, msg=msg, err=err, st=st, searches=searches, people=alerts.eligible_people(conn, folder),
                       freqs=alerts.FREQUENCIES, weekdays=alerts.WEEKDAYS, zones=alerts.ZONE_CHOICES, zone_label=alerts.zone_label(st["timezone"]), default_start=default_start, pending=alerts.pending_count(conn, oid),
                       recent=alerts.recent_added(conn, oid), failed=alerts.failed_hits(conn, oid), in_progress=alerts.in_progress(conn, oid),
                       backlog=len(backlog), problem=problem, est=est, spent=spent, remaining=max(st["monthly_cap"] - spent, 0),
                       mail_ok=mailer.configured(), per_run=alerts.PER_RUN_CAP, ncbi=ncbi.status(conn, oid),
                       digest_last=stamp(st["last_digest_at"]), email_logo=digest.email_logo_url(folder),
                       has_email_logo_file=digest.email_logo_file(folder) is not None, logo_is_svg=org.get("logo") == "logo.svg")
        return page(request, "alerts.html", **ctx)

    @app.post("/org/{folder}/alerts/preview")
    def alerts_preview(folder: str, query: str = Form(""), start_date: str = Form(""), include_preprints: str = Form("")):
        """How many papers a search would find (nothing is saved and nothing costs money): so a too-broad search is caught before it is saved."""
        if org_or_404(folder) is None:
            return JSONResponse({"error": "Unknown organization"}, status_code=404)
        query = query.strip()
        if not query or len(query) > 1000:
            return JSONResponse({"error": "Enter a PubMed search first."}, status_code=400)
        try:
            start = date.fromisoformat(start_date[:10])
        except ValueError:
            return JSONResponse({"error": "Choose a start date first."}, status_code=400)
        org = org_or_404(folder)
        with connect() as conn:
            oid = org_id(conn, org)
        if not ncbi.has_contact(oid):
            return JSONResponse({"error": ncbi.MISSING}, status_code=400)
        return alerts.preview(query, min(start, date.today()), include_preprints == "yes", oid)

    @app.post("/org/{folder}/alerts/save")
    async def alerts_save(request: Request, folder: str):
        org = org_or_404(folder)
        if org is None:
            return HTMLResponse("Unknown organization", status_code=404)
        form = await request.form()
        f = {k: form.get(k) for k in ("name", "query", "frequency", "run_hour", "run_day", "start_date")}
        f["include_preprints"] = form.get("include_preprints") == "yes"
        f["email_if_empty"] = form.get("email_if_empty") == "yes"
        f["remind_unreviewed"] = form.get("remind_unreviewed") == "yes"
        f["recipients"] = form.getlist("recipients")
        sid = form.get("id")
        with connect() as conn:
            oid = org_id(conn, org)
            _sid, error = alerts.save_search(conn, oid, folder, request.state.user["id"], int(sid) if sid and sid.isdigit() else None, f)
        return _back(folder, err=error) if error else _back(folder, msg="Saved. The first check runs at the time you chose; use Run now to check straight away.")

    def _owned(conn, org, sid):
        return alerts.get_search(conn, sid, org_id(conn, org))

    @app.post("/org/{folder}/alerts/{sid}/run")
    def alerts_run(folder: str, sid: int):
        org = org_or_404(folder)
        if org is None:
            return HTMLResponse("Unknown organization", status_code=404)
        with connect() as conn:
            if not _owned(conn, org, sid):
                return _back(folder, err="That search no longer exists.")
            if not ncbi.has_contact(org_id(conn, org)):
                return _back(folder, err=ncbi.MISSING)
            conn.execute("UPDATE saved_searches SET next_due_at = now() + interval '30 minutes' WHERE id = %s", (sid,))     # keeps the scheduler from starting it too
            conn.commit()
        threading.Thread(target=alerts.run_search, args=(sid,), daemon=True).start()
        return _back(folder, msg="Checking now. Refresh this page in a minute to see what it found.")

    @app.post("/org/{folder}/alerts/{sid}/toggle")
    def alerts_toggle(folder: str, sid: int, active: str = Form("")):
        org = org_or_404(folder)
        if org is None:
            return HTMLResponse("Unknown organization", status_code=404)
        with connect() as conn:
            alerts.set_active(conn, org_id(conn, org), sid, active == "yes")
        return _back(folder, msg="Search resumed." if active == "yes" else "Search paused.")

    @app.post("/org/{folder}/alerts/{sid}/delete")
    def alerts_delete(folder: str, sid: int):
        org = org_or_404(folder)
        if org is None:
            return HTMLResponse("Unknown organization", status_code=404)
        with connect() as conn:
            alerts.delete_search(conn, org_id(conn, org), sid)
        return _back(folder, msg="Search removed. Papers it already found stay in the queue, and rejected papers stay remembered.")

    @app.post("/org/{folder}/alerts/settings")
    def alerts_settings(folder: str, monthly_cap: str = Form("0")):
        org = org_or_404(folder)
        if org is None:
            return HTMLResponse("Unknown organization", status_code=404)
        with connect() as conn:
            error = alerts.save_settings(conn, org_id(conn, org), monthly_cap)
        return _back(folder, err=error) if error else _back(folder, msg="Settings saved.")

    @app.post("/org/{folder}/alerts/digest")
    def alerts_digest_time(folder: str, digest_hour: str = Form("8"), timezone: str = Form(""), timezone_other: str = Form("")):
        """The time zone (for every schedule and for the month) and the hour the daily email goes out."""
        org = org_or_404(folder)
        if org is None:
            return HTMLResponse("Unknown organization", status_code=404)
        with connect() as conn:
            oid = org_id(conn, org)
            tz_text = timezone_other.strip() if timezone == "other" else timezone
            error = alerts.save_timezone(conn, oid, tz_text) if tz_text else ""
            error = error or digest.save_time(conn, oid, digest_hour)
        return _back(folder, err=error) if error else _back(folder, msg="Time zone and digest time saved.")

    @app.post("/org/{folder}/alerts/test-email")
    def alerts_test_email(request: Request, folder: str):
        """Send the signed-in administrator a sample digest, so they can see it arrive and what it looks like. Changes nothing."""
        org = org_or_404(folder)
        if org is None:
            return HTMLResponse("Unknown organization", status_code=404)
        if not mailer.configured():
            return _back(folder, err="Email is not set up on this installation yet, so a test cannot be sent.")
        with connect() as conn:
            ok, msg = digest.send_test(conn, org_id(conn, org), folder, request.state.user["email"])
        return _back(folder, msg=msg) if ok else _back(folder, err=msg)

    @app.get("/email-logo/{name}.png")
    def email_logo_public(name: str):
        """The organization's logo for emails. Public (email programs do not sign in) but only at a signed address that cannot be guessed."""
        path = digest.resolve_logo_request(name)
        if path is None:
            return Response("Not found", status_code=404)
        return FileResponse(path, media_type="image/png", headers={"Cache-Control": "public, max-age=86400", "X-Content-Type-Options": "nosniff"})

    @app.post("/org/{folder}/alerts/email-logo")
    def alerts_email_logo(folder: str, file: UploadFile = None):
        org = org_or_404(folder)
        if org is None:
            return HTMLResponse("Unknown organization", status_code=404)
        if file is None or not file.filename:
            return _back(folder, err="Choose a PNG image first.")
        error = digest.save_email_logo(folder, file.file.read(digest.EMAIL_LOGO_MAX + 1))
        return _back(folder, err=error) if error else _back(folder, msg="Logo for emails saved. Send a test email to see it.")

    @app.post("/org/{folder}/alerts/email-logo/remove")
    def alerts_email_logo_remove(folder: str):
        org = org_or_404(folder)
        if org is None:
            return HTMLResponse("Unknown organization", status_code=404)
        digest.remove_email_logo(folder)
        return _back(folder, msg="Logo for emails removed; emails show the organization's name instead.")

    @app.post("/org/{folder}/alerts/retry")
    def alerts_retry(folder: str):
        org = org_or_404(folder)
        if org is None:
            return HTMLResponse("Unknown organization", status_code=404)
        with connect() as conn:
            n = alerts.retry_failed(conn, org_id(conn, org))
        return _back(folder, msg=f"Trying again for {n} paper{'' if n == 1 else 's'}.")

    @app.post("/org/{folder}/ncbi")
    def ncbi_save(request: Request, folder: str, email: str = Form(""), key: str = Form(""), remove_key: str = Form(""), back: str = Form("alerts")):
        """The organization's own contact email (and optional API key) for PubMed requests. Shown on Settings > Connections.
        The page saves this in place (no reload, so other boxes keep what was typed) and gets JSON back; a plain form post still redirects."""
        org = org_or_404(folder)
        if org is None:
            return HTMLResponse("Unknown organization", status_code=404)
        with connect() as conn:
            oid = org_id(conn, org)
        ok, msg = ncbi.save(oid, email, key, remove_key == "yes")
        if request.headers.get("x-requested-with") == "fetch":
            with connect() as conn:
                st = ncbi.status(conn, oid)
            return JSONResponse({"ok": ok, "message": msg, "email": st["email"] or "", "key_last4": st["key_last4"]},
                                status_code=200 if ok else 400)
        dest = {"step2": f"/org/{folder}/step/2", "connections": f"/org/{folder}/settings/connections"}.get(back, f"/org/{folder}/alerts")
        from urllib.parse import quote_plus
        return RedirectResponse(f"{dest}?{'msg' if ok else 'err'}={quote_plus(msg)}", status_code=303)

    # ------------------------------------------------------------------------------------------ reviewers (administrators, and members allowed to review)
    @app.get("/org/{folder}/alerts/review", response_class=HTMLResponse)
    def review_page(request: Request, folder: str, msg: str = "", err: str = ""):
        org = org_or_404(folder)
        if org is None:
            return HTMLResponse("Unknown organization", status_code=404)
        with connect() as conn:
            oid = org_id(conn, org)
            hits = alerts.pending_hits(conn, oid)
            busy = alerts.in_progress(conn, oid)
        groups = {}
        for h in hits:
            groups.setdefault(h["search"], []).append(h)
        return page(request, "alerts_review.html", org=org, msg=msg, err=err, groups=groups, total=len(hits), busy=busy)

    @app.post("/org/{folder}/alerts/review/decide")
    async def review_decide(request: Request, folder: str):
        org = org_or_404(folder)
        if org is None:
            return HTMLResponse("Unknown organization", status_code=404)
        form = await request.form()
        ids = [int(x) for x in form.getlist("ids") if str(x).isdigit()]
        action = form.get("action")
        if action not in ("approve", "reject") or not ids:
            return _back_review(folder, err="Tick at least one paper first.")
        with connect() as conn:
            oid = org_id(conn, org)
            n = alerts.decide(conn, oid, ids, action, request.state.user["id"])
        if action == "approve" and n:
            threading.Thread(target=alerts.process_approved, args=(oid,), daemon=True).start()
        if not n:
            return _back_review(folder, err="Those papers were already decided by someone else.")
        return _back_review(folder, msg=(f"Approved {n}. They are being added to the library now." if action == "approve"
                                         else f"Marked {n} as not relevant. They will not come back."))
