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

## Update Nov 28, 2026
- Email digest BUILT (uncommitted): pubbank/digest.py, migration 010. One styled + plain-text email per person per day at the organization's digest hour; titles linked to PubMed/preprint pages; optional per-search weekly reminder (papers waiting > 7 days) and "checked, nothing new" line; "Send me a test email" button. Real sending still waits on the user's Resend domain verification and Railway variables.
- Connector: SKIPPED for now (user decision): little benefit vs losing the question log and checked answers. Maybe later.
- Next: skill upload + in-app drafting (author outreach, then newsletter and social), paid by the organization's API key and logged.
- Drafting BUILT (uncommitted, Nov 28): pubbank/drafting.py, app/drafting_routes.py, templates drafts.html + skills.html, static/js/drafts.js, migration 011, scripts/check_drafting.py. Admins + reviewers draft; admins manage skills (/skills). Sonnet 5.5; costs recorded in draft_usage and shared with the questions' daily limit. Outreach: Unpaywall free-copy check (uses the org's PubMed contact email), author emails from PubMed/PMC (name matched from author list when missing), editable purpose list, per-purpose skills. Newsletter: papers added in a period (max 30). Social: LinkedIn, Bluesky, X, Facebook, Instagram with length flags. A real AI draft was NOT tested: the local .env Anthropic key was rejected (revoked/replaced?).
