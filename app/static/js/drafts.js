// Drafts page: pick a paper (outreach), or several papers or a period (newsletter, social posts), ask the server for a draft, show it with copy buttons, and revise it by chat.
(function () {
  const root = document.getElementById("draftRoot");
  if (!root) return;
  const folder = root.dataset.folder;
  const $ = (id) => document.getElementById(id);
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
  let current = null;           // the draft on screen
  let kind = root.dataset.kind || "outreach";
  const chosen = { o: null };                   // author outreach: one paper
  const many = { n: [], s: [] };                // newsletter and social posts: several papers ({id, title, year})
  const MAX = parseInt(root.dataset.max || "12", 10);

  const showErr = (msg) => { const b = $("dErr"); b.textContent = msg || ""; b.hidden = !msg; if (msg) b.scrollIntoView({ behavior: "smooth", block: "center" }); };
  const busy = (on) => { $("working").hidden = !on; for (const b of document.querySelectorAll("#o-go,#n-go,#s-go,#r-go")) b.disabled = on; };

  // ---- tabs
  const setTab = (k) => {
    kind = k;
    for (const t of document.querySelectorAll(".dtab")) { const on = t.dataset.k === k; t.classList.toggle("line", !on); t.setAttribute("aria-selected", on); }
    for (const p of document.querySelectorAll(".dpanel")) p.hidden = p.id !== "p-" + k;
  };
  for (const t of document.querySelectorAll(".dtab")) t.addEventListener("click", () => setTab(t.dataset.k));
  setTab(kind);

  // ---- paper pickers
  async function choose(prefix, id) {
    showErr("");
    const body = new URLSearchParams({ paper_id: id, outreach: prefix === "o" ? "yes" : "" });
    $(prefix + "-chosen").textContent = "Loading…";
    let d;
    try { d = await (await fetch(`/org/${folder}/drafts/prepare`, { method: "POST", body })).json(); } catch (e) { d = { error: "Could not load that paper." }; }
    if (d.error) { $(prefix + "-chosen").textContent = ""; showErr(d.error); return; }
    const p = d.paper;
    chosen[prefix] = p;
    $(prefix + "-list").innerHTML = "";
    const c = $(prefix + "-chosen");
    c.textContent = "";
    c.appendChild(el("strong", null, p.title));
    c.appendChild(document.createTextNode(` · ${[p.journal, p.year].filter(Boolean).join(" ")}` + (p.is_preprint ? " · preprint" : "") + (p.text_level === "abstract_only" ? " · abstract only" : "")));
    if (prefix === "o") outreachPrep(d);
  }

  // several papers (newsletter, social posts): a list with Remove buttons
  function renderMany(prefix) {
    const ul = $(prefix + "-chosen"), list = many[prefix];
    ul.textContent = "";
    list.forEach((p, i) => {
      const li = el("li"), rm = el("button", "linkbtn", "Remove");
      rm.type = "button";
      rm.setAttribute("aria-label", "Remove " + p.title);
      rm.addEventListener("click", () => { list.splice(i, 1); renderMany(prefix); });
      li.appendChild(el("span", null, p.title + (p.year ? ` (${p.year})` : "")));
      li.appendChild(rm);
      ul.appendChild(li);
    });
    $(prefix + "-count").textContent = list.length ? `Chosen: ${list.length} of up to ${MAX}` : "Chosen: none yet";
  }
  function addPaper(prefix, p) {
    showErr("");
    const list = many[prefix];
    if (list.some((x) => String(x.id) === String(p.id))) return;
    if (list.length >= MAX) return showErr(`You can choose up to ${MAX} papers.`);
    list.push({ id: p.id, title: p.title, year: p.year });
    renderMany(prefix);
    const src = document.querySelector(`input[name=${prefix}-src][value=paper]`);   // picking a paper means "papers I choose"
    if (src && !src.checked) { src.checked = true; src.dispatchEvent(new Event("change")); }
  }
  async function addById(prefix, id) {
    let d;
    try { d = await (await fetch(`/org/${folder}/drafts/prepare`, { method: "POST", body: new URLSearchParams({ paper_id: id }) })).json(); } catch (e) { d = { error: "Could not load that paper." }; }
    if (d.error) return showErr(d.error);
    addPaper(prefix, d.paper);
  }

  function picker(prefix) {
    const q = $(prefix + "-q"), list = $(prefix + "-list");
    let t = null;
    const run = async () => {
      let d;
      try { d = await (await fetch(`/org/${folder}/drafts/papers?q=${encodeURIComponent(q.value)}`)).json(); } catch (e) { return; }
      list.innerHTML = "";
      for (const p of d.papers || []) {
        const li = el("li"), b = el("button", "linkbtn", p.title + (p.year ? ` (${p.year})` : ""));
        b.type = "button";
        b.addEventListener("click", () => (prefix === "o" ? choose(prefix, p.id) : addPaper(prefix, p)));
        li.appendChild(b); list.appendChild(li);
      }
      if (!(d.papers || []).length) list.appendChild(el("li", "hint", "No papers match."));
    };
    q.addEventListener("input", () => { clearTimeout(t); t = setTimeout(run, 300); });
    q.addEventListener("focus", () => { if (!list.children.length) run(); });
  }
  picker("o"); picker("n"); picker("s");

  // "Recently added to the library": use the paper in whichever draft is open
  for (const b of document.querySelectorAll(".newestPick")) b.addEventListener("click", () => {
    const p = { id: b.dataset.id, title: b.dataset.title, year: b.dataset.year };
    if (kind === "outreach") choose("o", p.id); else addPaper(kind === "newsletter" ? "n" : "s", p);
    const panel = $("p-" + kind);
    if (panel) panel.scrollIntoView({ behavior: "smooth", block: "start" });
  });

  function outreachPrep(d) {
    $("o-prep").hidden = false;
    const f = d.free_copy || {}, box = $("o-free");
    box.textContent = "";
    box.appendChild(el("strong", null, f.status === "found" ? "A free copy exists. " : f.status === "in_library" ? "Already in full text. " : "Free copy check: "));
    box.appendChild(document.createTextNode(f.note || ""));
    if (f.url) { const a = el("a", null, " Open the free copy"); a.href = f.url; a.target = "_blank"; a.rel = "noopener"; box.appendChild(a); }
    const list = $("o-contacts");
    list.textContent = "";
    $("o-name").value = ""; $("o-email").value = "";
    (d.contacts || []).forEach((c, i) => {
      const lab = el("label", "check"), r = el("input");
      r.type = "radio"; r.name = "o-contact";
      r.addEventListener("change", () => { $("o-name").value = c.name || ""; $("o-email").value = c.email || ""; });
      lab.appendChild(r);
      lab.appendChild(document.createTextNode(` ${c.name || "(name not given)"}, ${c.email}` + (c.affiliation ? ` · ${c.affiliation}` : "")));
      list.appendChild(lab);
      if (i === 0) { r.checked = true; $("o-name").value = c.name || ""; $("o-email").value = c.email || ""; }
    });
    $("o-cnote").textContent = d.contact_note || "";
    if (!(d.contacts || []).length && d.paper.authors.length) $("o-name").value = d.paper.authors[d.paper.authors.length - 1];
  }

  // ---- show a draft
  async function copy(text, btn) {
    try { await navigator.clipboard.writeText(text); btn.textContent = "Copied"; setTimeout(() => (btn.textContent = "Copy"), 1500); } catch (e) { btn.textContent = "Select and copy"; }
  }
  function block(label, text, opts = {}) {
    const wrap = el("div", "mt-s"), head = el("div", "web-row center");
    head.appendChild(el("span", "lab", label));
    if (opts.extra) head.appendChild(opts.extra);
    const b = el("button", "linkbtn", "Copy"); b.type = "button"; b.addEventListener("click", () => copy(text, b));
    head.appendChild(b);
    wrap.appendChild(head);
    const pre = el("div", "plain", text);
    pre.style.whiteSpace = "pre-wrap"; pre.style.overflowWrap = "anywhere";
    pre.style.border = "1px solid var(--rule, #ccc)"; pre.style.padding = ".75rem 1rem"; pre.style.background = "var(--paper, #fff)";
    wrap.appendChild(pre);
    return wrap;
  }
  function show(d) {
    current = d;
    const r = d.result || {}, body = $("r-body");
    body.textContent = "";
    $("result").hidden = false;
    $("r-title").textContent = { outreach: "Email draft", newsletter: "Newsletter draft", social: "Social posts" }[d.kind];
    const used = d.request.skill ? `written with your skill "${d.request.skill}"` : "built-in instructions (no skill uploaded for this)";
    $("r-meta").textContent = `${used} · ${d.by ? d.by + " · " : ""}cost so far ${d.cost < 0.01 ? "under 1 cent" : "$" + d.cost.toFixed(2)}`;
    if (d.kind === "outreach" && d.request.author_email) body.appendChild(block("To", d.request.author_name ? `${d.request.author_name} <${d.request.author_email}>` : d.request.author_email));
    if (r.subject) body.appendChild(block("Subject", r.subject));
    if (r.body) body.appendChild(block(d.kind === "outreach" ? "Email" : "Text", r.body));
    for (const p of r.posts || []) {
      const count = el("span", p.over ? "hint warn-text" : "hint", `${p.chars} / ${p.limit} characters${p.over ? " (too long: ask for a shorter version)" : ""}`);
      body.appendChild(block(p.label || p.platform, p.text, { extra: count }));
      if (p.visual) body.appendChild(block(`Image idea for ${p.label || p.platform}`, p.visual));
    }
    $("r-notes").textContent = r.notes ? "Check before sending: " + r.notes : "";
    $("r-revs").textContent = d.revisions.length ? "Changes asked for so far: " + d.revisions.join(" · ") : "";
    $("r-ask").value = "";
    $("result").scrollIntoView({ behavior: "smooth" });
  }

  async function send(url, opts) {
    showErr(""); busy(true);
    try {
      const res = await fetch(url, opts);
      const d = await res.json();
      if (d.error) showErr(d.error); else show(d.draft);
    } catch (e) { showErr("The draft could not be written. Try again in a moment."); }
    busy(false);
  }
  const newDraft = (payload) => send(`/org/${folder}/drafts/new`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });

  $("o-go").addEventListener("click", () => {
    if (!chosen.o) return showErr("Choose a paper first.");
    newDraft({ kind: "outreach", paper_id: chosen.o.id, purpose: $("o-purpose").value, author_name: $("o-name").value.trim(), author_email: $("o-email").value.trim(), notes: $("o-notes").value.trim() });
  });
  const byHand = (prefix) => document.querySelector(`input[name=${prefix}-src]:checked`).value === "paper";
  for (const prefix of ["n", "s"]) {
    for (const r of document.querySelectorAll(`input[name=${prefix}-src]`)) r.addEventListener("change", () => {
      $(prefix + "-paperbox").hidden = !byHand(prefix); $(prefix + "-periodbox").hidden = byHand(prefix);
    });
  }
  const source = (prefix) => (byHand(prefix) ? { paper_ids: many[prefix].map((p) => p.id) } : { from: $(prefix + "-from").value, to: $(prefix + "-to").value });
  $("n-go").addEventListener("click", () => {
    if (byHand("n") && !many.n.length) return showErr("Choose at least one paper first.");
    newDraft(Object.assign({ kind: "newsletter", notes: $("n-notes").value.trim() }, source("n")));
  });
  $("s-go").addEventListener("click", () => {
    const platforms = [...document.querySelectorAll(".s-plat:checked")].map((c) => c.value);
    if (byHand("s") && !many.s.length) return showErr("Choose at least one paper first.");
    newDraft(Object.assign({ kind: "social", platforms, notes: $("s-notes").value.trim() }, source("s")));
  });
  $("r-go").addEventListener("click", () => {
    if (!current) return;
    if (!$("r-ask").value.trim()) return showErr("Say what should change.");
    send(`/org/${folder}/drafts/${current.id}/revise`, { method: "POST", body: new URLSearchParams({ instruction: $("r-ask").value.trim() }) });
  });
  $("r-ask").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); $("r-go").click(); } });

  for (const b of document.querySelectorAll(".openDraft")) b.addEventListener("click", async () => {
    showErr("");
    try { const d = await (await fetch(`/org/${folder}/drafts/${b.dataset.id}`)).json(); if (d.error) showErr(d.error); else { setTab(d.draft.kind); show(d.draft); } } catch (e) { showErr("Could not open that draft."); }
  });

  // opened from a paper link (for example "Draft outreach" in Papers > Saved searches)
  if (root.dataset.paper && root.dataset.paper !== "0") {
    if (kind === "outreach") choose("o", root.dataset.paper); else addById(kind === "newsletter" ? "n" : "s", root.dataset.paper);
  }
})();
