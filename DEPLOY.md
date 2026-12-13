# Deploying Dream Team

Two parts: **you** do the GitHub/Vercel/Neon clicks (I can't reach those
accounts), and the code is already prepared for them — including the
production-only failure modes that normally break a first deploy.

Total time: about 15 minutes, most of it waiting.

---

## Step 0 — What you need

- The `inner-circle/` folder on GitHub.
- A Vercel account (Hobby/free is fine).
- A password you'll actually use for your own owner account.

---

## Step 1 — Get the files onto GitHub

**The app is one folder: `inner-circle/`.** You upload the *contents* of that
folder, not the folder above it. Anything you see sitting next to it in the
workspace (`shots/`, `colourways.html`, `icon_options.html`) is design
scratch — it does not belong in the repo.

There are 20 files:

```
app.py                  the whole backend
requirements.txt        Flask + psycopg
vercel.json             routing + bundling
.env.example            template for your env vars
.gitignore              keeps .env and *.db out
README.md               how it works
DEPLOY.md               this file
api/index.py            Vercel entrypoint
templates/*.html        (11 pages)
static/mark.svg         logo
static/hero.jpg         background
```

### Option A — GitHub website, no command line (easiest)

1. github.com → **New repository** → name it `dream-team` → **Private** →
   *don't* tick "Add a README" → **Create**.
2. On the empty repo page click **uploading an existing file**.
3. Open the `inner-circle` folder on your computer, select **everything
   inside it** (Ctrl/Cmd-A) and drag it into the browser window.
4. GitHub keeps subfolders, so `templates/` and `static/` upload correctly.
5. Type a message, click **Commit changes**.
6. **Check:** your repo root must show `app.py` directly. If you instead see
   a single folder called `inner-circle`, you dragged the folder itself —
   either re-upload the contents, or set **Root Directory = `inner-circle`**
   in Vercel (step 2). Both work; the file layout just has to match.

### Option B — Git on the command line

From **inside** the `inner-circle` folder:

```bash
cd inner-circle          # you must be IN the folder, not above it
git init
git add .
git commit -m "Dream Team growth plan"
git branch -M main
git remote add origin https://github.com/<you>/dream-team.git
git push -u origin main
```

If git says `nothing to commit` you're in the wrong directory — run `pwd`
and make sure it ends in `/inner-circle`.

### Option C — GitHub Desktop

**File → Add local repository** → point it at the `inner-circle` folder →
**Publish repository** → untick "Keep this code private" only if you want it
public (keep it private).

## Step 2 — Import to Vercel

1. vercel.com → **Add New → Project** → pick the repo.
2. Framework preset: **Other**. Leave build/output settings empty.
   **Root Directory** stays blank if `app.py` is at the top of the repo.
   If your repo has `inner-circle/app.py` inside a folder, set
   Root Directory to `inner-circle`.
3. Don't deploy yet if it asks — add the environment first (next step).
   If it deploys immediately, that's fine; you'll redeploy in step 4.

---

## Step 3 — Add Neon Postgres

Project → **Storage** → **Create Database** → **Neon**.

- Region: pick the one nearest Lagos (`eu-west-1` or `us-east-1`).
  Keep it the **same region as the function**, or every query pays
  a cross-continent round trip.
- Plan: **Free** (0.5 GB — this app will use a few MB).
- Connect it to the project. Vercel injects `DATABASE_URL` automatically.

> Vercel Postgres no longer exists as its own product — it was folded into
> the Marketplace, and Neon is the integration to use.

---

## Step 4 — Environment variables

Project → **Settings → Environment Variables**. Add these:

| Name | Value | Notes |
|---|---|---|
| `SECRET_KEY` | `python3 -c "import secrets;print(secrets.token_urlsafe(48))"` | Signs cookies and invite links. Changing it logs everyone out and kills live invites. |
| `OWNER_EMAIL` | your email | The account you'll log in with. |
| `OWNER_PASSWORD` | a real password | **Set this.** If omitted, the app uses the demo password and warns in the logs. |
| `OWNER_NAME` | your name | Shown on the board. |
| `SEED` | `0` | Turns off demo accounts and fake history. |

`DATABASE_URL` is already there from step 3.

Then **Deployments → ⋯ → Redeploy** so the variables take effect.

---

## Step 5 — Verify (30 seconds)

Open `https://<your-app>.vercel.app/healthz`.

You want exactly this shape:

```json
{"ok": true, "users": 1, "plans": 0, "demo_login": false}
```

- `ok: true` → database reachable, schema created.
- `users: 1` → your owner account exists.
- `plans: 0` → no leftover demo plan.
- `demo_login: false` → the no-password demo login is **off**.

If `ok` is false, open Vercel → Deployments → Functions → Logs and look for
a line starting `[startup]`. It names the actual problem (bad `DATABASE_URL`,
Neon still waking, etc.) instead of a generic 500.

---

## Step 6 — Make it yours

1. Go to `/` → **Log in** with `OWNER_EMAIL` / `OWNER_PASSWORD`.
2. You land on **Today** — empty, because you haven't built a plan.
3. **Admin → New plan.** Set a title and **a start date of today**
   (this is what makes "today" mean day 1 for your team).
4. Open the plan → add the day's three items: one **Reading**,
   one **Audio**, one **Activity**.
5. **Admin → Invites** → enter a leader's email → send them the link
   yourself (there's no email sending yet — copy the link).
6. When they join they start on **the current day**, not day 1.

---

## What was hardened for production

These are the things that usually make a Flask app "deploy fine and then
break". All handled:

**Concurrent cold starts.** Vercel can start several function instances at
once against an empty database; each tries to create tables, one wins and
the rest error. A Postgres **advisory lock** serialises the schema creation.
Tested with five simultaneous cold starts: 9 tables, one owner, no errors.

**Neon wakes slowly.** The first connection to a sleeping Neon database can
time out. Startup retries 3× with backoff.

**Silent startup failure.** Startup used to swallow errors, producing a
deploy that served 500s on every page. It now logs `[startup] FATAL: …` and
fails visibly.

**No admin on a fresh database.** With `SEED=0` there were zero accounts —
nobody could log in, and the admin console (the only place invites are
minted) needs an admin. `OWNER_EMAIL`/`OWNER_PASSWORD` now guarantee a way in.

**Open demo login.** `/demo/admin` signed you in as the first admin with no
password. It now returns 404 when `SEED=0`.

**Insights crash on a brand-new plan.** A plan without a `start_date`
crashed the analytics page. Fixed — this was caught in production-mode
testing, not in the demo data.

---

## Troubleshooting

### `500 FUNCTION_INVOCATION_FAILED`

The function crashed **while starting**, before any page ran. Two causes, in
order of likelihood:

1. **No database attached.** `DATABASE_URL` is unset, so the app has nowhere
   to store anything. → Vercel → project → **Storage → Create Database →
   Neon**, connect it, redeploy.
2. **The old build.** Earlier versions killed the function outright on a
   startup error, which produces this exact opaque message. The current
   version never does that — it boots and explains the problem instead.

**How to tell them apart in 10 seconds:** open `/healthz`.

- `database_url: "MISSING"` → cause 1, attach Neon.
- `ok: true` → it's healthy; you were looking at a cached page.
- Anything else → the `error` field names it.

### It deployed but every page says "could not start"

Expected when the database is unreachable. The page prints the actual error
under the heading. Fix the cause, redeploy.

### I only see a folder called `inner-circle` in my repo

You uploaded the folder instead of its contents. Either re-upload the
contents, or set Vercel → Settings → **Root Directory** to `inner-circle`.

### Changes aren't showing

Vercel caches the previous build. **Deployments → ⋯ → Redeploy**, and make
sure you're on the latest commit, not a preview URL from an old deploy.

## Costs and limits

- **Vercel Hobby**: free. This app is **1 serverless function** (limit 12).
- **Neon free**: 0.5 GB storage, ~1s cold wake after idling.
- Functions on Hobby are archived after ~2 weeks of no traffic; the first
  request afterwards takes a second or two longer, then it's normal speed.

---

## Before real use

- [ ] `SEED=0` and `demo_login:false` confirmed via `/healthz`
- [ ] `OWNER_PASSWORD` is not the demo password
- [ ] `SECRET_KEY` is a real random value, not `dev-key-...`
- [ ] Plan created with **today** as the start date
- [ ] First invite sent manually (there's no email delivery yet)
- [ ] Everyone knows there's **no password reset** — you reset manually
