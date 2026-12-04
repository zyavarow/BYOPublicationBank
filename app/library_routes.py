"""Papers > Library: /org/<folder>/papers (administrators and members allowed to review, like the rest of Papers).

  GET  /org/<folder>/papers                       the list, with search, filters on every extraction category, sorting and pages
  GET  /org/<folder>/papers/export.csv            the same selection as a spreadsheet
  GET  /org/<folder>/papers/supplement/<id>       an uploaded supplement PDF
  POST /org/<folder>/papers-refresh               administrators: look up missing publication dates and supplements now (free, no AI)
"""
import csv
import io
from urllib.parse import quote_plus, urlencode

from fastapi import Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response

from pubbank import library, sources
from pubbank.db import connect


def register(app, page, org_or_404, org_id):
    def _selection(request, conn, org):
        qp = request.query_params
        q = (qp.get("q") or "").strip()[:200]
        papers, cats = library.load(conn, org_id(conn, org), org["folder"])
        filters = library.parse_filters(qp.getlist("f"), cats)
        kind = qp.get("kind") if qp.get("kind") in library.TEXT_KINDS else ""
        supp = "yes" if qp.get("supp") == "yes" else ""
        pre = qp.get("pre") if qp.get("pre") in ("yes", "no") else ""
        sort = qp.get("sort") if qp.get("sort") in library.SORTS else "added"
        chosen = library.select(papers, q, filters, kind, supp, sort, pre)
        return papers, cats, chosen, dict(q=q, filters=filters, kind=kind, supp=supp, sort=sort, pre=pre)

    def _query(state, **change):
        """The address of this list with some settings changed (used by pages and by removing one filter)."""
        s = {**state, **change}
        pairs = [("q", s["q"])] if s["q"] else []
        pairs += [("f", f"{cid}:{v}") for cid, vals in s["filters"].items() for v in vals]
        pairs += [(k, s[k]) for k in ("kind", "supp", "pre") if s[k]]
        if s["sort"] != "added":
            pairs.append(("sort", s["sort"]))
        if s.get("page", 1) > 1:
            pairs.append(("page", s["page"]))
        return "?" + urlencode(pairs) if pairs else "?"

    @app.get("/org/{folder}/papers", response_class=HTMLResponse)
    def library_page(request: Request, folder: str, msg: str = ""):
        org = org_or_404(folder)
        if org is None:
            return HTMLResponse("Unknown organization", status_code=404)
        with connect() as conn:
            oid = org_id(conn, org)
            papers, cats, chosen, state = _selection(request, conn, org)
            to_check = library.pending(conn, oid)
        try:
            pageno = max(1, int(request.query_params.get("page") or 1))
        except ValueError:
            pageno = 1
        pages = max(1, -(-len(chosen) // library.PER_PAGE))
        pageno = min(pageno, pages)
        shown = chosen[(pageno - 1) * library.PER_PAGE: pageno * library.PER_PAGE]
        labels = {c["id"]: c["label"] for c in cats}
        active = [(labels[cid], v, _query({**state, "filters": {k: [x for x in vs if not (k == cid and x == v)] for k, vs in state["filters"].items()}}))
                  for cid, vals in state["filters"].items() for v in vals]
        return page(request, "library.html", org=org, papers=shown, total=len(papers), matching=len(chosen), cats=cats,
                    facets=library.facets(papers, cats), state=state, active=active, sorts=library.SORTS, kinds=library.TEXT_KINDS,
                    pageno=pageno, pages=pages, prev_q=_query(state, page=pageno - 1), next_q=_query(state, page=pageno + 1),
                    export_q=_query(state), extracted=sum(p["extracted"] for p in papers), to_check=to_check, msg=msg,
                    checking=bool(sources.running_job(oid, "library")))

    @app.get("/org/{folder}/papers/export.csv")
    def library_export(request: Request, folder: str):
        org = org_or_404(folder)
        if org is None:
            return HTMLResponse("Unknown organization", status_code=404)
        with connect() as conn:
            _papers, cats, chosen, _state = _selection(request, conn, org)
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["Title", "Text", "Preprint (not peer reviewed)", "Published", "Added to the bank", "First author", "Last author", "All authors", "Journal", "PubMed ID", "DOI",
                    "Supplements"] + [c["label"] for c in cats])
        for p in chosen:
            w.writerow([p["title"], library.TEXT_KINDS[p["kind"]], "yes" if p["preprint"] else "no", p["published"], p["added"].date().isoformat(),
                        p["first"], p["last"], "; ".join(p["authors"]), p["journal"], p["pmid"] or "", p["doi"],
                        "; ".join(s["label"] + (f" <{s['url']}>" if s["url"] else " (uploaded file)") for s in p["supps"])]
                       + ["; ".join(p["values"].get(c["id"], [])) for c in cats])
        name = f"{folder}-library.csv"
        return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.get("/org/{folder}/papers/supplement/{sid:int}")
    def library_supplement(folder: str, sid: int):
        org = org_or_404(folder)
        if org is None:
            return HTMLResponse("Unknown organization", status_code=404)
        with connect() as conn:
            found = library.supplement_file(conn, org_id(conn, org), sid)
        if not found:
            return HTMLResponse("That file is not on this server.", status_code=404)
        path, name = found
        return FileResponse(path, media_type="application/pdf", filename=name, content_disposition_type="inline")

    @app.post("/org/{folder}/papers-refresh")
    def library_refresh(folder: str):
        org = org_or_404(folder)
        if org is None:
            return HTMLResponse("Unknown organization", status_code=404)
        with connect() as conn:
            oid = org_id(conn, org)
        if not sources.running_job(oid, "library"):
            jid = sources.new_job("library", "publication dates and supplements", oid)

            def run():
                try:
                    note = library.refresh(oid, lambda d, t: sources._set(jid, done=d, total=t))
                    sources._set(jid, finished=True, stage="Done", result={"note": note})
                except Exception as e:                  # noqa: BLE001
                    sources._set(jid, finished=True, stage="Failed", error=type(e).__name__)
            sources.start(run)
        return RedirectResponse(f"/org/{folder}/papers?msg=" + quote_plus("Looking up publication dates and supplements. This takes about a minute; "
                                                                           "refresh the page to see them."), status_code=303)
