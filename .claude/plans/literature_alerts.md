# Literature alerts (saved searches), author outreach, newsletter and social drafts

Status: PHASE A BUILT (Nov 22, 2026), tested on a scratch copy (not yet committed, not yet deployed). Phase B (skills, outreach, newsletter, social) not started: wait for the user's "go".
Files: pubbank/alerts.py, app/alerts_routes.py, app/templates/alerts*.html, migration 008, scripts/check_alerts.py (no internet/AI needed). Reviewer permission = memberships.can_review.

## Phase A: saved searches (admin side)
- Admin saves a search: name, query, frequency (daily / weekly / every 2 weeks / monthly), time of day (organization timezone), start date (default = date of library's latest addition; editable for backfill), "include preprints" checkbox, "email even if nothing new" checkbox, recipients.
- Sources: PubMed (Entrez) plus Europe PMC for bioRxiv/medRxiv preprints. Preprints identified by DOI (no PMID); labeled "preprint" through to answers; matched to the published version when it appears (no duplicates).
- On save: show "matches about N papers since the start date". Per-run queue cap (default 100). "Run now" button; "last checked / next due" shown.
- Review queue: skips papers already in the library, already queued, or previously rejected (rejections remembered). Reviewer ticks which to add.
- Recipients are existing people in the installation. New "reviewer" permission (approve papers only). Add to app/access.py and test in scripts/check_access.py.
- Approved papers use the existing PMID import path (sources.run_pmid_job), abstract-only when no free full text; admin is told which ones.
- Extraction after approval: org setting "wait for my approval" or "auto-extract up to $X per month". Cap hit: pause, email admin, resume next month or when raised. Show cost estimates.
- Scheduler: background thread like batch_run.watch_forever; "next due" lives in the database; checks hourly; catches up after restarts.
- Email via pubbank/mailer.py. Review page requires sign-in (magic link).
- Needs per-organization NCBI email/key (see memory: NCBI settings TODO).
- Test on the Test environment sample with a tiny search and 1-3 papers. No API spend beyond that without a cost estimate.

## Phase B: skills, outreach, newsletter, social (drafts only, humans send/post)
- Skills: org uploads a text/Markdown file of instructions and examples (built in normal Claude). Stored per organization, replaceable, size-limited, cannot override citation / "Not covered" rules. "Test this skill" draft from a real library paper.
- Author outreach on any paper: first check for a free legal full text (Unpaywall etc.). Then "reach out to the author" with a purpose dropdown (request full text, invite to speak, offer a conversation, share resources); purposes are org-customizable, each with its own skill. Output: subject, address (if found; often missing, admin looks it up), body, each with a copy button. Chat box under the draft for revisions.
- Newsletter and social post drafts from papers added in a period; plain-language, cited, admin reviews and edits. No auto-posting, no subscriber list sending (separate future feature).
- Drafting built both ways together: (1) in-app via the organization's API key with its own cost line (about a cent or two per draft, to be measured); (2) "use your own Claude" connector so their claude.ai subscription does the drafting with their own skills. Confirm which plan types support custom connectors first. Same skill file in both.
- Note: an app cannot use someone's claude.ai subscription login directly; verify against Anthropic's current terms before promising anything.
