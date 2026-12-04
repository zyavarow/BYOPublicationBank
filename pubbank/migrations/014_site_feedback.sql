-- Feedback about the site itself, sent from the Feedback button on every signed-in page (not the same as answer_feedback, the ratings of answers).
-- Each note keeps where the person was: the page address, its title, the tab and sub-tab, their role there, the screen width, and on
-- Ask the library the question on screen. Seen by the installation owner in Owner console > Feedback.
CREATE TABLE IF NOT EXISTS site_feedback (
    id serial PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now(),
    user_id int REFERENCES users(id) ON DELETE SET NULL,
    org_folder text,                                  -- the organization whose page it was sent from (empty outside an organization)
    role text,                                        -- Owner / Administrator / Reviewer / Member, as the header showed it
    topic text NOT NULL,
    message text NOT NULL,
    page_path text NOT NULL,                          -- the address without its ?query part
    page_title text,
    tab text,
    subtab text,
    screen_width int,
    context text,                                     -- extra detail from the page, e.g. the question on Ask the library
    status text NOT NULL DEFAULT 'new' CHECK (status IN ('new', 'done')),
    owner_note text,
    done_at timestamptz
);
CREATE INDEX IF NOT EXISTS site_feedback_new ON site_feedback (status, created_at DESC);
