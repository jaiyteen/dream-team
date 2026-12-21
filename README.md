# Dream Team — Growth Plan (v1)

Daily formation for the core leaders. Reading, audio and a daily review —
with a shared board so everyone can see who's moving.

Stack: **Flask + Postgres**, deployed on **Vercel** with a **Neon** database.

---

## Run it locally

```bash
# 1. A Postgres database (any of these)
#    - Neon free tier (fastest): https://neon.tech
#    - local: createdb dreamteam
#
# 2. Configure
cp .env.example .env        # then edit DATABASE_URL and SECRET_KEY
export $(grep -v '^#' .env | xargs)

# 3. Install + run
pip install -r requirements.txt
python app.py               # http://localhost:5000
```

First boot creates all tables and seeds a demo plan. Set `SEED=0` to skip seeding.

**Demo logins.** Also reachable with one click from the landing page
(*Enter as Owner* / *Enter as Member*).

> **Seeding creates these demo accounts.** For production set `SEED=0`
> before first boot, then invite real people from the admin console.

| Role   | Email                  | Password   |
|--------|------------------------|------------|
| Owner  | admin@dreamteam.app    | dreamteam  |
| Member | grace@dreamteam.app    | dreamteam  |
| Member | samuel@dreamteam.app   | dreamteam  |
| Member | ruth@dreamteam.app     | dreamteam  |

---

## Deploy: GitHub → Vercel → Neon

Your existing GitHub + Vercel setup is the right one. The only thing that
changed is the database: **SQLite can't work on Vercel** (serverless functions
have a read-only filesystem; writes vanish when the function spins down), so
we use Postgres instead.

### One-time setup

1. **Push this folder to GitHub.**
   `growth.db` and `app_sqlite_backup.py` are gitignored — the old SQLite
   file is not part of the app any more.

2. **Import the repo into Vercel** (vercel.com → Add New → Project).
   Framework preset: **Other**. No build command needed.

3. **Add the database.** In the Vercel project → **Storage** → **Create**
   → **Neon** (Postgres). Pick the region closest to you — for Lagos,
   `eu-west` or `us-east` are the usual choices. Vercel injects
   `DATABASE_URL` into the project automatically.

4. **Set the environment variables** (Project → Settings → Environment
   Variables). At minimum:

   | Variable | Value | Why |
   |---|---|---|
   | `DATABASE_URL` | auto-injected by Neon | The database |
   | `SECRET_KEY` | long random string | Signs cookies + invite links |
   | `OWNER_EMAIL` | your email | The account you'll log in with |
   | `OWNER_PASSWORD` | a real password | Otherwise falls back to the demo password |
   | `SEED` | `0` | Don't ship demo data to production |

   Generate a secret key with:
   `python3 -c "import secrets;print(secrets.token_urlsafe(48))"`

5. **Redeploy**, then open `https://<your-app>.vercel.app/healthz`.
   You want `{"ok":true,"users":1,"plans":0,"demo_login":false}`.
   `users:1` is your owner account. If `ok` is false, the error is in the
   function logs and the message tells you which piece is missing.

6. **Log in with `OWNER_EMAIL` / `OWNER_PASSWORD`** and build your first plan
   in the admin console.

### How it's wired

- `api/index.py` — Vercel entrypoint. One Flask app = **one serverless
  function**, so we're nowhere near the Hobby plan's 12-function cap.
- `vercel.json` — routes every path to that function and bundles
  `templates/` and `static/` into the deployment (`includeFiles`).
- `requirements.txt` — Flask + psycopg. Vercel installs it during build.

### Why the first deploy usually fails, and what was done about it

Three things break a Flask-on-Vercel deploy in practice. All are handled:

1. **Several instances cold-start at once against an empty database.** Each
   tries to `CREATE TABLE`; one wins, the rest crash and the deploy looks
   broken. Fixed with a Postgres **advisory lock** — the DDL runs once, the
   others wait, then proceed.
2. **Neon is slow to wake on the very first connection.** Startup now retries
   three times with backoff instead of failing once.
3. **Startup errors were swallowed**, producing a deploy that "succeeded" and
   then 500'd on every page. Startup now prints `[startup] FATAL: ...` and
   fails loudly, so the cause is in the logs rather than a mystery.

Verified locally against an empty database with five simultaneous cold
starts: 9 tables created once, exactly one owner account, no errors.

### Production safety

- **`SEED=0` disables demo data** — no demo accounts, no fake history.
- **`/demo/<role>` returns 404** when `DEMO_LOGIN=0` (implied by `SEED=0`).
  That route signs in as the first admin with no password, so it must never
  be reachable in production.
- **Nobody can sign up without an invite.** Production starts with exactly
  one account; every other account is minted by you from the admin console.

### After deploying

- The demo accounts come from seeding. **Turn seeding off and create your
  real accounts before inviting leaders** (see "Before real use").
- Every push to `main` redeploys automatically.

---

## Access & security

### Invite-only signup
There is **no public registration**. To add a leader:

1. Admin console → **Invites** → enter their email → **Create invite link**
2. Copy the link and send it to them
3. They open it, choose a name and password, and land on the plan

Each link is **single-use**, locked to **one email address**, and can be
**revoked** at any time. Impossible invite links return a friendly 410 page
rather than an error.

### Signed identity tokens
Identity normally rides on a session cookie. Because preview iframes are
cross-site, browsers drop third-party cookies — which used to make login look
like a page reload every time. As a fallback, a **signed token** is accepted
via `?t=` in the URL and propagated through every link.

Tokens are signed with `SECRET_KEY` and bound to the user's password hash:

- Tampering breaks the signature → rejected
- Changing a password invalidates every token issued before it
- Tokens expire after 30 days
- A token resolves to exactly one account; it cannot be widened to another

> The old `?as=<id>` parameter is **gone**. Editing the URL can no longer
> show you another member's plan.

### Late joiners
A member who joins mid-season starts on the **current day**, never day 1.
Their strip, backlog and stats are all measured from their join date, so
they are never shown or judged on days that weren't theirs to complete.

### Admin insights
Admin console → **Insights** gives every member's numbers side by side:
tasks completed this week / this month / six months, days shown up, streak
and overall progress. Click any member for the detail view: window stats,
a 12-week trend, day-of-week habits and their recent reviews.

Each member detail opens with a **Momentum** line — this month's tasks vs last
month's, with the percentage change and active-day shift. The insights table
carries the same signal as a **Trend** column, so a leader who's fading shows
up without you having to open their page. Members who joined recently read
"new" rather than a misleading 0%.

### Still open
1. **Password reset.** No self-service recovery — an admin must reset manually.

---

## How data is separated

- `users` — one row per person, passwords **hashed** (never stored plain).
- `assignments` — binds a plan to a person; you control it from the admin console.
- `progress` — keyed `(user_id, item_id)` with a **UNIQUE constraint**, so a
  tick belongs to exactly one person.
- `reviews` — one per `(user, plan, day)`.
- `checkins` — legacy records only. Completion comes from activities and daily reviews.
- `direct_messages`, `updates`, `photos` — private threads, notification state and resized profile photos.

Every query filters by the acting user; admin routes are role-gated, and
`/toggle` re-verifies plan membership before writing.

---

## Pages

| Route | What it is |
|---|---|
| `/` | Landing + one-click demo entry |
| `/join/<token>` | Invite claim page (new leaders) |
| `/dashboard` | **Today** — today's reading, audio, activity, daily review |
| `/plan` | Full season, day by day |
| `/team` | Leaderboard — private rank, streaks and team totals |
| `/review` | Daily reviews, extra journal entries and feedback |
| `/messages` | Private owner and member conversations |
| `/settings` | Edit your own name and profile photo |
| `/admin` | Plan owner: create plans, add items, assign members |

## Daily growth plans

In **Admin → New plan**, choose a date range (seven days by default). Open each
day to add activities, links, durations in titles or instructions, and a review
question. Copy the previous day to keep recurring activities and change chapters.
A blank day is a rest day. Select members and click **Create plan** to save.
The new schedule stays in your browser until you create it. Reloading drops edits.

Manual plans support 1–366 days and up to 20 activities per day.

Run `python -m unittest test_planner` for schedule validation tests.

## Running the team

- **Admin → New plan** publishes on the selected start date at 00:00 UTC. Use
  **Duplicate** to edit a new copy. Pick new dates and recipients. No previous
  reviews, feedback, progress or assignments are copied. New registrations
  join the current active plan and upcoming active plans. Existing members
  must be assigned when creating the plan or through Manage.
- **Admin → Accountability centre** shows today's groups and the rolling
  seven-day report by plan. Click a name to read reflections and leave
  feedback. WhatsApp opens a draft for manual recipient selection and sending.
- **Today** counts each task and the three-part review as one step each.
  A scheduled day needs a task or custom question. Rest days do not interrupt
  an on-time streak. Late work counts toward progress. History begins on the
  member's assignment date. Use **Catch up & history** for earlier work.
  End dates stop new daily work. Archiving also closes catch-up.
- **Leaderboard** ranks by the percentage of scheduled days completed so far,
  using completed days to break ties. Members see only their own rank and
  team totals. The owner can see named results. Unticking a task removes
  credit for that day. Optional journal entries never count.
- **Video** accepts resource links. Direct HTTPS MP4 and WebM links also play
  on Today. Upload videos to a host accessible to your team.
- **Messages** connects each leader privately with the owner. Open pages
  check for new messages, updates and feedback every five seconds while visible.
  Alerts are in-app only. Choose **Settings** from the menu to update a display
  name or photo (JPEG, PNG or WebP up to 4 MB and 24 megapixels).
- **Journal** includes daily answers, weekly entries and private owner feedback.
  **Tools** includes private goals, announcements, HTTPS links to hosted
  resources and a 30/60-minute prayer timer. The timer stores its deadline
  locally on the device. It does not send notifications or check off tasks.
- On HTTPS, install from **Tools** on supported browsers or use Add to Home
  Screen. Open it online once on a trusted device so the service worker can
  save Today, Full Plan, History, Journal, Leaderboard, Tools and Messages.
  Look for **Saved for offline use** in the menu before disconnecting.
  Previously visited day and conversation links are available once saved.
  These private snapshots live in local browser storage. Signing out clears
  the saved pages. Avoid shared devices and private browsing.

### Offline work

Use the normal controls for activities, daily reviews, journal entries,
personal goals and private messages. Submit text before leaving the page.
Pending changes are held in IndexedDB and are listed at the top of the
page. Reconnecting syncs them automatically. Browsers with Background Sync
may also send them after closing. Otherwise reopen the app online. After a
session expires, sign back into the same account. Clearing browser data
before syncing destroys unsent edits.

The server records each operation ID with the write. Retries cannot create
duplicate messages or flip an activity twice. When two devices change a
review, compare both versions and choose whether to replace the server copy
or discard the local change. Streaks and reports use server receipt time.
Saved pages show the last online schedule. New days, admin publishing,
account changes, sign-in and external resources require a connection.

### Before inviting real members

Set DEMO_LOGIN=0 and SEED=0 in production, set a random SECRET_KEY, and
verify the owner can sign in with a unique password. Changing OWNER_PASSWORD
does not reset an existing account. Disable any existing demo accounts.
Keep hosted resource permissions appropriate for the audience. The application
adds its new PostgreSQL tables and columns on startup.

Run `python -m unittest` with TEST_DATABASE_URL pointing at a disposable local
PostgreSQL database for the full suite. The integration test creates and
removes its own schema. Without this variable the database test is skipped.

## Editing the site

Sign in as the owner and use the pencil at the bottom right of any page.
**Admin → Site wording** also opens the visual editor. Select a highlighted
phrase, type your revision and choose **Apply to preview**. Select **Save for
everyone** to publish the changes on that page. Other readers see them on
their next page load. Exit to return to normal navigation.

Use the page selector in the bottom bar for public pages or sample member
screens. These use the actual templates with fictional data, without signing
in as another user. Save before switching pages. Use **All phrases & messages**
for hidden states such as validation messages, page titles and confirmations.
Shared wording has a restore-default button. Keep placeholders such as
`{day}`, `{name}` and `{remaining}` when editing. The owner can also edit
individual plan titles, activities, questions and team posts in place. These
edits apply to the selected record wherever it appears.

Use **Admin → Manage → Edit plan wording and daily questions** for a specific
plan. Expand **Edit activity** to correct an activity without replacing the
item or its completion records. Changes to prompts also appear alongside
past answers. Edit announcements and resource links under **Tools**.
Member answers and private goals are separate from the wording editor.

The original copy catalogue lives in app.py. Additional labels and browser
messages live in wording.py. Keep database keys stable when updating defaults.

### Phone notifications

Deploy over HTTPS. Vercel runs `/cron/reminders` once daily at 06:00 UTC
(the invocation can fall anywhere in that hour on Hobby). Before deploying,
set `CRON_SECRET` in Vercel's Production environment to a random value
such as the output of `openssl rand -hex 32`. Keep it out of the repository.
Vercel sends the bearer token automatically. Without it the route returns
401 and only immediate message and announcement alerts work.

Each phone must opt in from Settings. On iOS/iPadOS 16.4 or newer, first
use Safari's Share → Add to Home Screen, then open the installed app.
Choose the alerts for this device. Logging out unlinks the phone.
A private message alerts its recipient. Publishing a new announcement
alerts subscribed active members. Reminders only go to members with a
pending scheduled day, once per device per UTC day. Notification previews
never contain private message bodies or review answers.

The app generates the VAPID key pair once in PostgreSQL. Protect the
push_identity and push_devices tables and backups as secrets. Delivery
uses the browser's push service. Expired subscriptions are removed on
404 or 410. Delivery is best effort and depends on phone settings.
