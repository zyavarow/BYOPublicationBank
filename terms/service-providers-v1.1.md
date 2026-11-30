<!-- changes: Added Europe PMC, bioRxiv/medRxiv and Unpaywall, used by saved searches and author outreach. Updated what Anthropic, Resend and PubMed receive now that the bank can draft emails and posts, send new-paper emails, and run saved searches. -->
These are the outside services Zaris Advising uses to run the version of BYO Publication Bank that Zaris hosts. Each one receives only what it needs for its job. We'll update this page when the list changes.

## Railway (hosting)

- **What it does:** hosts the website, the database, uploaded files and backups.
- **What it holds:** everything stored in BYO Publication Bank, including accounts, sign-in records, questions and answers, feedback, uploads, extracted information, saved searches and review decisions, writing skills and drafts.

## Anthropic (AI)

- **What it does:** reads papers to pull out the extraction fields, reads onboarding transcripts and notes to propose those fields, writes cited answers to questions, and writes drafts of author emails, newsletters and social media posts.
- **What it receives:** the text of papers being read, onboarding transcripts and notes when an admin uses them, and each question with the passages relevant to it. For drafts, it receives the paper's details and abstract, the Organization's name, description and website, the Organization's writing skills, any notes added to the request, the name of the author being written to, and the changes asked for. It doesn't receive your name or email address, or the email address of an author being written to.
- **Which account:** each publication bank uses either the Organization's own Anthropic API key or, during the beta, a shared key held by Zaris.
- **How Anthropic handles it:** Anthropic's API is covered by its commercial terms. Under them, Anthropic doesn't use what's sent through the API to train its models, and deletes it from its systems within 30 days. Anthropic may keep data longer when the law requires it, or to enforce its usage policy. Interactions its safety systems flag can be kept for up to 2 years.

## Resend (email)

- **What it does:** sends sign-in links, invitations and password reset emails, and the daily email about new papers found by saved searches, including reminders.
- **What it receives:** your email address and the content of those emails, such as the link, or the titles of new papers and the names of the saved searches that found them.

## PubMed, PubMed Central and Crossref (paper details and saved searches)

- **What they do:** supply titles, authors, journal details and open-access text when papers are added, and find new papers for saved searches. PubMed and PubMed Central can also show a paper's corresponding author, for author outreach. PubMed and PubMed Central are run by the US National Library of Medicine, and Crossref is a nonprofit registry of scholarly publications.
- **What they receive:** paper identifiers, such as PubMed IDs and DOIs, and the words of each saved search with the dates being checked. PubMed and PubMed Central also receive the contact email your Organization enters for PubMed, and its PubMed (NCBI) API key if it adds one, because they ask every organization using their service to identify itself. They never receive questions or anything about members.

## Europe PMC (preprints for saved searches)

- **What it does:** finds new bioRxiv and medRxiv preprints for saved searches that include preprints. Europe PMC is run by the European Bioinformatics Institute (EMBL-EBI).
- **What it receives:** the words of the saved search and the dates being checked. It never receives questions, contact emails or anything about members.

## bioRxiv and medRxiv (preprint abstracts)

- **What they do:** supply the abstract of each preprint a saved search finds.
- **What they receive:** the preprint's DOI. Nothing else.

## Unpaywall (free copies of papers)

- **What it does:** checks whether a free, legal copy of a paper exists before an admin or reviewer writes to its author.
- **What it receives:** the paper's DOI and the contact email your Organization entered for PubMed, which Unpaywall asks every user of its service to include. It never receives questions or anything about members.

## GitHub (code)

- **What it does:** stores the BYO Publication Bank software code.
- **What it holds:** no papers, questions, accounts or other data from the site.

## Done on our own server

The search model that turns passages into numbers for search runs on our own server, so papers aren't sent to another provider for that step. Feedback is stored only in our own database and isn't sent to any provider. Nothing is posted to social media or sent to authors by BYO Publication Bank: drafts stay in the site until a person copies them.
