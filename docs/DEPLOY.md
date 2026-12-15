# Putting Publication Bank online on Railway (one installation per organization)

This is the plan for the EXD preview. The same steps are how any organization's own copy gets deployed later (on Render the idea is identical).
Railway's screens change from time to time: follow the idea, not the exact button names.

**What goes online:** the program, the database (papers' text, extractions, search passages), the organization's settings.
**What stays on your laptop:** the 1.1 GB of PDF files, your `.env`, the Postgres install. Nothing is uploaded that is not listed here.

## Before you start (once)

1. The foundation's OK to host their library on your account while testing: **done**.
2. A Railway account connected to GitHub: **done**.
3. **In the Anthropic Console, set a monthly spending limit** on the key you will use. This is your safety net.
4. **A private GitHub repository** holding the code (see step 1). The code contains no keys, papers, databases or organization settings (checked; `.gitignore` keeps them out).

## 1. Put the code on GitHub

1. On github.com choose **New repository**, name it (for example `publication-bank`), choose **Private**, and create it **empty** (no README, no .gitignore, no license).
2. Give Claude the repository address (like `https://github.com/yourname/publication-bank.git`). It will connect the project folder to it and upload (push) the code. The first push may open a browser window asking you to sign in to GitHub: that is normal.

## 2. Make the two files you will carry over

On the laptop, in the project folder:

```bash
.venv/Scripts/python.exe scripts/backup_db.py --for-host
```
Writes `data/backups/<name>_for_host.dump`: the database without this laptop's accounts.

Start the app locally, open Owner console > **Exports**, and under **Move an organization** press **Download EXD settings**. That is a zip of the organization's name, colors, logo and template. It never contains a key.

## 3. Create the database FIRST, and load it

The order matters: the app creates empty tables the moment it starts, and a backup cannot be loaded on top of them. So the database is created and loaded before the app exists.

1. In Railway: **New Project → Provision PostgreSQL** (empty project with only the database). If Railway lets you choose the version, choose the newest (17 or 18).
2. Open the database service → **Variables** → copy the value of **`DATABASE_PUBLIC_URL`** (the address that works from outside Railway). Treat it like a password.
3. From the laptop:
   ```bash
   .venv/Scripts/python.exe scripts/restore_db.py --dump data/backups/<name>_for_host.dump --url "<paste DATABASE_PUBLIC_URL>" --only "EXD Papers" --clear-questions
   ```
   - `--only` leaves out the GENE3 test papers; `--clear-questions` leaves out the laptop's test questions.
   - It refuses to run if the database already holds papers, and ends by printing counts. **Expect: papers 537, chunks 17942, passage vectors 17942.** If it says the data did not arrive completely, do not continue: delete the database service, create a new one, and try again.
   - A few "harmless version differences" messages are normal if Railway's Postgres is older than 18.

## 4. Add the app

1. In the same project: **New → GitHub Repo →** pick the private repository. Railway finds the `Dockerfile` (and `railway.json`) and builds it. The first build takes several minutes. (It has not been test-built on the laptop, because Docker is not installed there: if it fails, send me the build log.)
2. Open the app service → **Variables** and add:
   - `DATABASE_URL` = `${{Postgres.DATABASE_URL}}` (a reference to the database service; if your database service has a different name, use that name)
   - `ANTHROPIC_API_KEY` = the key
   - `PUBBANK_HOSTED` = `1`
   - `PUBBANK_SETUP_CODE` = any long random text you make up (needed once, to create the first account)
   - `PUBBANK_BLOCK` = `full_run` while extraction is on hold (switches off the full-library run; add `,topic_ai,sample_run,schema_ai` to switch off every paid setup step)
3. Attach a **volume** to the app service, mounted at `/data`. Organization settings live there.
4. **Settings → Networking → Generate Domain.** The site is https automatically.
5. When the deploy finishes, open the domain. The deploy log should include `Applied database migrations: 001_baseline, 002_accounts`.

## 5. Create the owner account and bring in the settings

1. Open the site. It asks for the first account: your name, email, a password (at least 10 characters) and the **setup code** from step 4.
2. In Owner console > **Exports**, under **Move an organization**, type the folder name `exd`, choose the settings zip, and press **Import settings**.
3. Open the EXD workspace and ask one Quick question to confirm everything works (about 1 cent).
4. Under **People**, invite the foundation's staff. You get a link to send them yourself; the link works once. Administrators set things up and can see questions; members only use the workspace.

## 6. Check that it is locked down

```bash
.venv/Scripts/python.exe scripts/check_access.py https://your-site-address
```
It tries every address the app has without signing in and reports anything that opens. The right answer is `0 problems`.

## How big a plan you need

Measured on the laptop with the EXD library (537 papers, 17,942 passages): the web app uses about 350 MB of memory once it has loaded
the search model and all passage vectors (about 150 MB for the program, 135 MB for the model, 30 MB for the vectors), with brief peaks to about 420 MB.
- **Importing and indexing use extra memory:** adding papers (PubMed IDs, reference lists, PDFs) also prepares them for search inside the web service. The search model works through passages in small batches that add about 70 MB at the peak (an earlier version added over 600 MB for full-length passages and ran a 0.5 to 1 GB service out of memory). Give the web service **1 GB** if you plan to import papers online; 0.5 GB only suits answering questions on a finished library.
- **Uploading PDFs needs more:** the PDF reader (Docling) runs in its own process while it reads. Measured on the Test site (Dec 2026): about **1.5 GB** in total while reading a batch of ten PDFs. Give the web service **at least 2 GB** if organizations upload PDFs on the website. Reading takes about a minute per paper.
- **Web service:** 0.5 GB of memory is enough for the demo but leaves little room; 1 GB is comfortable. Two CPUs is plenty (a question needs about one second of computing for the search step).
- **Database service:** 0.5 GB of memory is enough. The database is about 150 MB, so give its volume at least 1 GB (loading the backup temporarily needs extra room for building indexes).
- A much larger library grows this roughly in proportion to the number of passages (about 1.5 MB per 1,000 passages for the vectors).
- **Libraries above a few thousand papers: use a Postgres that includes pgvector** (version 0.7 or newer; Railway offers a pgvector Postgres template). The app then searches by meaning inside the database, so the web service does not need to hold the vectors (about 0.5 GB for 10,000 papers) and does not reload them after a restart. It sets this up by itself at start-up; `scripts/pgvector_setup.py` shows the state. Without pgvector everything still works, using the in-memory search described above. See `docs/PGVECTOR_PLAN.md`.

## Things to know

- **Who can see what:** an administrator of an organization can see every question its members ask; members are told so on the workspace page. You (the owner) can open every organization on the installation.
- **Spending:** questions are capped per organization per day (Review & Launch → daily limit). Paid setup steps can be switched off with `PUBBANK_BLOCK`. The Anthropic Console limit is the last line of defense.
- **PDFs:** libraries copied from the laptop (a database backup) have no PDFs on the server, so their "Open the PDF" links will not work online. PDFs uploaded through the website are read on the server (the image includes the PDF reader and its models) and kept on the `/data` volume, about 2 MB per paper (1 to 2 GB for a full library): check the volume's free space as organizations are added. The PDF folder import (copying from a folder on the server's own computer) is switched off on a hosted installation.
- **Background jobs** live in the running program's memory. If the site restarts during a job (a topic check, for instance), the job stops and can be run again. A full-library extraction survives restarts, because its state is in the database.
- **Handing over:** the foundation will later deploy its own fresh copy from the same code under *its* hosting account, enter its own Anthropic key, and run extraction itself. Delete this test installation when that is done.
- **Backups:** turn on backups for the database service if your plan offers them. The laptop's `scripts/backup_db.py` still works against the laptop copy.

## Email and sign-in links (Resend)

The app can email people a one-time sign-in link, so nobody needs a password. Email goes out through **Resend** over the web, which works on every Railway plan (including Hobby, where ordinary SMTP is blocked).

**1. Resend (once per sending domain).** Create a Resend account, add your domain under *Domains*, and copy the DNS records it shows into wherever the domain's DNS is managed. Resend recommends a **subdomain** (for example `mail.example.com`) rather than the main domain, so everyday email and these sign-in emails do not interfere. Wait until the domain shows as verified. Then create an **API key** (a "sending access" key limited to that domain is enough).

**2. Railway variables** (app service, Variables tab; type the key only there, never in chat or in code):

| Variable | Value |
|---|---|
| `RESEND_API_KEY` | the key from Resend (starts with `re_`) |
| `PUBBANK_MAIL_FROM` | the address people see, on the verified domain, for example `login@mail.example.com` |
| `PUBBANK_MAIL_FROM_NAME` | optional; the name shown next to it (default `BYO Publication Bank`) |
| `PUBBANK_BASE_URL` | the site's public address, for example `https://your-site.up.railway.app` (used inside emailed links) |
| `PUBBANK_SETUP_CODE` | already set for first run; also the owner's way in if email breaks (see below) |

**3. Turn magic links on and test them.** The setting is `PUBBANK_LOGIN`:

| Value | What people see |
|---|---|
| `password` (the default; also used when the variable is missing) | Email + password, exactly as before. |
| `both` | "Email me a sign-in link", with "Use a password instead" underneath. Start here. |
| `link` | Emailed link only; no passwords. |

Set `both` first. Passwords keep working in this mode, so you cannot lock yourself out while testing. Then sign out, press **Email me a sign-in link** with your own address, and click the link in the email (that also proves `PUBBANK_BASE_URL` is right). If nothing arrives within a minute, check your spam folder; if it is not there, open the Railway logs (app service, Deployments, View logs) and search for `[mail]`: a failed send is logged there with the reason Resend gave, for example "the domain is not verified". People never see that reason (the page gives the same answer for every address). Ask one other person to try it too, and move to `link` only when you are comfortable. Changing the variable redeploys the site (which stops any running import, so wait for imports to finish).

**How the link works.** The person enters their email; the reply is the same whether or not an account exists. The emailed link works once and expires in 15 minutes. Opening it shows a **Sign in** button (it never signs in by itself, because email systems pre-open links to scan them). Each address can request 10 links an hour and each visitor 30 (change them with the optional variables `PUBBANK_LINKS_PER_ADDRESS` and `PUBBANK_LINKS_PER_VISITOR`). Every request counts, including ones made while email was not yet working. When a request is skipped, the page still says "Check your email" (so it cannot reveal which addresses have accounts), and the Railway log says why, on a line starting `[signin]`. Invitations in `link` mode ask for a name only.

**If email stops working (read this before switching to `link`):**
- An **administrator** can make a sign-in link by hand on the People page (**Sign-in link**) and send it any way they like.
- The **owner** can use the page `/recover` on the site: enter the owner's email and the `PUBBANK_SETUP_CODE`. Every attempt is recorded, and only the owner account can sign in there.
- The **host script** `scripts/make_reset_link.py` (see *If you are locked out* below) still works for any account; in `link` mode its link signs the person in.
- Switching `PUBBANK_LOGIN` back to `both` or `password` restores passwords for accounts that have one (accounts created in `link` mode have none until they set one in `both` mode, on the Account page).

## Optional (older method): "Forgot your password?" by email

*This older method uses ordinary SMTP, which Railway's Hobby plan blocks. Prefer Resend above.*

**Railway note (checked October 2026):** Railway's Hobby plan blocks outgoing email over the standard ports (25, 465, 587), according to Railway staff replies in their support forum. On Hobby, do NOT set the variables below: the "Email me a reset link" button would appear but emails would silently fail (connections time out; only the logs show it). Pro reportedly allows it after a redeploy. A way to send through a web-based email service, which works on any plan, is planned. Until then, on Hobby, leave these unset and people ask an administrator for a reset link (People page).

Without email, people ask an administrator for a reset link (People page). To let people reset their own password, add these variables to the app service. Use any mail provider's standard (SMTP) details; the provider's help page usually calls them "SMTP settings". Enter them in the host's settings page, never in chat or in the code.

| Variable | What it is |
|---|---|
| `PUBBANK_SMTP_HOST` | The mail server's address (for example `smtp.example.com`). |
| `PUBBANK_SMTP_PORT` | Usually `587` (the default). `465` also works. |
| `PUBBANK_SMTP_USER`, `PUBBANK_SMTP_PASSWORD` | The mail account's login (many providers want an "app password"). |
| `PUBBANK_MAIL_FROM` | The address people see the email come from. |
| `PUBBANK_BASE_URL` | Optional: the site's public address (for example `https://yourname.up.railway.app`), used inside emailed links. |

Once `PUBBANK_SMTP_HOST` and `PUBBANK_MAIL_FROM` are set, the sign-in page shows "Email me a reset link". The reply is the same whether or not the address has an account, links work once and expire in 2 hours, and each address can request at most 3 per hour. If the settings are missing, the page keeps the old text.

## Encrypting organizations' API keys (required before real users)

Each organization's own Anthropic key is stored **encrypted** in the database. The lock's secret lives only in a Railway variable, so a copy of the database alone cannot reveal any key.

1. Make a long random text (for example, 40 or more random letters and numbers from a password manager). Do not paste it into chat.
2. In Railway, on the **app service** (not the database service), add the variable `PUBBANK_KEY_SECRET` with that text. Keep a copy somewhere safe: **if it is lost, the stored keys cannot be read and each organization must enter its key again.** Do not change it later unless you are happy to re-enter every key.
3. The change redeploys the site. The first time an old plain-text key is used, it is moved into the database encrypted and the old file is deleted from the volume automatically.
4. Without this variable, the site refuses to save a new key (it never falls back to plain text).
5. A database copied to another installation needs that installation's keys re-entered unless it uses the same secret.

## Optional: approve your meeting's guests automatically (calendar invite)

During the beta, only addresses on Owner console > Access may create a bank. If the people you want to let in are the guests of one of your own calendar events (for the pilot, the AI Working Group meeting), the site can keep the list in step with that invite.

1. In Google Calendar, open **Settings**, choose the calendar that holds the event, and scroll to **Integrate calendar**. Copy **Secret address in iCal format**. Anyone with this address can read that calendar, so do not paste it into chat or email.
2. In Railway, on the **app service**, add two variables:
   - `PUBBANK_ALLOWLIST_ICS_URL` = the secret address you copied
   - `PUBBANK_ALLOWLIST_EVENT` = a word or phrase from the event's title, for example `AI Working Group` (capital letters do not matter)
3. The change redeploys the site. Open Owner console > Access and press **Check the calendar now**. It should say how many guests it found.

After that, the site checks the invite once a day. Someone on the invite who tries to sign up before the next check is let in straight away. Nobody is removed automatically: people who were added from the invite and have since left it are listed on the Access page for you to decide.

If the secret address ever leaks, use **Reset** next to it in Google Calendar and put the new one in Railway.

Separately, whenever someone asks for access or is turned away, the owner account gets an email (if email is set up), at most one a day per address. On the Test site, the owner's address must be in `PUBBANK_TEST_EMAIL_ALLOW` to receive these.

## Optional: PubMed settings (for importing papers by PubMed ID)

Importing a list of PubMed IDs (or a reference-manager export) contacts NCBI's free public service. NCBI asks every user to identify themselves, so add these to the app service's variables:

| Variable | What it is |
|---|---|
| `NCBI_EMAIL` | Any real contact address for the organization. Without it the app uses a placeholder and NCBI may slow requests down. |
| `NCBI_API_KEY` | Optional and free (create it in your NCBI account settings). It makes large imports about three times faster. |

After an import, the new papers are cut into passages and prepared for search automatically, in the same step, using the search model that is part of the app image. If that step is ever interrupted, the Publication Bank page and the workspace show a "Not yet searchable" notice with a "Prepare for search" button.

## If you are locked out (forgotten password, including the owner's)

An administrator can make a reset link for a member on the People page, but nobody can reset an **owner** from the website, and emailed reset needs an email service. So the host operator has a script that works for any account:

1. In Railway open the **Postgres** service, then **Variables**, and copy `DATABASE_PUBLIC_URL` (the public address, not the internal one).
2. In your project folder run `.venv/Scripts/python.exe scripts/make_reset_link.py`. Paste the address at the prompt (add `--hide` to hide it as you paste), then type the account's email. Use `--list` first if you do not remember which email you used.
3. It prints a path like `/invite/...`. Put your site's address in front of it and open it in a browser. The link works once and expires after 1 hour (change that with `--hours`). Choose a new password and you are signed in.
4. For the copy on your own laptop, run it with `--local` instead (it uses `DATABASE_URL` from `.env`, so there is no address to paste).

The script never prints the database address, and nothing on the website changes, so nothing needs to be redeployed. If the page says "Too many attempts. Please wait 15 minutes", that counter is kept in the server's memory: waiting 15 minutes or redeploying the service clears it.

## New-paper alerts (saved PubMed searches)

Administrators schedule searches on the **New papers** page; nothing is added without a person's approval. For it to work on a hosted site:

- Email must be set up (Resend or SMTP, above) and `PUBBANK_BASE_URL` must be set, so the alert emails can carry a working link to the review page.
- Each organization can enter its own PubMed contact email (and optional free NCBI API key) on the New papers page or on Setup step 2; PubMed asks automated tools to identify themselves. An organization MUST enter its own contact email before PubMed can be used (PubMed ID or reference imports, saved searches): there is no fallback to the owner's address, and the host's `NCBI_EMAIL` / `NCBI_API_KEY` are no longer used by the web app. The API key is optional (about 3 requests a second without one, 10 with one). Storing an organization's key needs `PUBBANK_KEY_SECRET`, as for the Anthropic key. After deploying, each existing organization must enter its email once (including the Test site).
- Searches run from a background thread inside the web service, once a minute checks what is due. The schedule is stored in the database, so a redeploy or restart never skips a run: anything overdue runs at the next check. If you run more than one copy of the service, that is fine; each due search is claimed by exactly one of them.
- `PUBBANK_ALERTS_OFF=1` switches scheduled checks off (use it on a laptop or a preview site you do not want contacting PubMed).
- bioRxiv and medRxiv preprints come from Europe PMC (a free service, no key). Preprints are labelled everywhere they appear.
- The extraction of approved papers (with the schema already set up) is the only cost. Each organization sets a monthly limit on the same page; it starts at $0, so nothing is spent until an administrator chooses an amount.
