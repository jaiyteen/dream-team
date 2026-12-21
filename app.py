"""
Dream Team — Growth Plan Platform
v1: Build · Use · Test · Retweak · Repeat

Data-isolation model:
  - Every account is a row in `users`.
  - `assignments` binds a plan to a specific user.
  - `progress` is keyed (user_id, item_id) with a UNIQUE constraint.
  - Every query in this file is scoped by session['user_id'] — a member can
    only ever read/write their own rows. Admin routes are role-gated.
"""

import json
import phone_push
import os
import re
import secrets
from datetime import date, datetime, timedelta
from functools import wraps

from flask import (Flask, abort, flash, g, jsonify, redirect, render_template,
                   request, session, url_for)
import psycopg
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from psycopg.rows import dict_row
from werkzeug.security import check_password_hash, generate_password_hash

import growth
from visual_editor import (PageWords, PREVIEWS, sample_page, CONTENT_FIELDS,
                           content_target, update_content)
from wording import PAGES, BROWSER
from planner import KIND_META, validate_days
from flask import url_for as _original_url_for

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# Postgres everywhere. Vercel injects DATABASE_URL when you install Neon
# from the Marketplace, so nothing here changes between local and deployed.
_ON_VERCEL = bool(os.environ.get("VERCEL"))

DATABASE_URL = (os.environ.get("DATABASE_URL")
                or os.environ.get("POSTGRES_URL")
                # Local dev convenience only. On Vercel there is no local
                # Postgres, and falling back would replace the real error
                # ("no database attached") with a confusing connection timeout.
                or (None if _ON_VERCEL
                    else "postgresql://postgres@127.0.0.1:5433/dreamteam"))

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "dev-key-change-in-production")
signer = URLSafeTimedSerializer(app.secret_key, salt="dream-team-identity")
TOKEN_PROBE_SALT = "dream-team-identity"
TOKEN_MAX_AGE = 60 * 60 * 24 * 30          # 30 days


# --------------------------------------------------------------- identity
def _identity_salt(user):
    """Tokens are bound to the password hash, so a password change kills
    every previously issued link."""
    return (user["password_hash"] if user else "none")[:24]


def issue_token(user):
    """Signed, portable identity token for cookie-less previews."""
    from itsdangerous import URLSafeTimedSerializer as _S
    s = _S(app.secret_key, salt=_identity_salt(user))
    return s.dumps({"uid": user["id"]})


def read_token(token):
    """Return the user dict for a valid token, else None. Never raises.

    Signature and expiry are checked by verifying against the *specific*
    user's salt (derived from their password hash), so a token can only ever
    resolve to the one account that issued it.
    """
    if not token:
        return None
    # First pass: read the payload WITHOUT verifying, purely to learn which
    # user's salt to verify against. loads_unsafe never raises on bad
    # signatures — the real verification happens below.
    try:
        # loads_unsafe returns (signature_is_valid, payload); we only need the
        # payload here to pick a salt. Never trust this flag — we re-verify below.
        _sig_ok, payload = signer.loads_unsafe(token)
    except Exception:
        return None

    uid = payload.get("uid") if isinstance(payload, dict) else None
    if not uid:
        return None

    user = get_db().execute("SELECT * FROM users WHERE id=%s", (uid,)).fetchone()
    if not user or not user.get("active", 1):
        return None

    try:
        verified = signer.loads(token, salt=_identity_salt(user), max_age=TOKEN_MAX_AGE)
    except (BadSignature, SignatureExpired):
        return None
    except Exception:
        return None
    return user if verified.get("uid") == user["id"] else None


def _url_for_carrying_identity(endpoint, **values):
    """Every link carries the %sas= identity so cookie-less previews stay logged in."""
    try:
        tok = request.args.get("t")
        if tok and "t" not in values and endpoint != "static":
            values["t"] = tok
    except RuntimeError:
        pass
    return _original_url_for(endpoint, **values)


app.jinja_env.globals["url_for"] = _url_for_carrying_identity


# ---------------------------------------------------------------- db plumbing
def get_db():
    if "db" not in g:
        g.db = psycopg.connect(DATABASE_URL, row_factory=dict_row)
        # Neon/local clusters can report SQL_ASCII, which makes psycopg hand
        # back bytes instead of str. Pin the client encoding explicitly.
        g.db.execute("SET client_encoding = 'UTF8'")
    return g.db


def as_text(value):
    """Normalise a DB value that may arrive as bytes (SQL_ASCII clusters)."""
    if isinstance(value, (bytes, bytearray)):
        return value.decode("utf-8", "replace")
    return value


def fetch_one(sql, params=()):
    cur = get_db().execute(sql, params)
    return cur.fetchone()


def fetch_all(sql, params=()):
    cur = get_db().execute(sql, params)
    return cur.fetchall()


def insert_returning_id(sql, params=(), db=None):
    """Postgres' answer to sqlite's lastrowid. Works inside or outside app context."""
    sql = sql.rstrip().rstrip(";")
    if "RETURNING" not in sql.upper():
        sql += " RETURNING id"
    conn = db if db is not None else get_db()
    cur = conn.execute(sql, params)
    return cur.fetchone()["id"]


@app.before_request
def _block_on_boot_failure():
    """If the database never came up, every page explains that instead of
    pretending to work and failing at the first query."""
    if BOOT_ERROR is None:
        return None
    if request.path in ("/healthz", "/sw.js") or request.path.startswith("/static/"):
        return None
    from flask import make_response
    html = (
        "<html><body style=\"font-family:system-ui;background:#0a0e16;color:#eef3fa;"
        "padding:48px;line-height:1.6;max-width:720px;margin:0 auto\">"
        "<h1 style=\"color:#c8442c\">Dream Team could not start</h1>"
        "<p>The app deployed, but it could not reach its database — so there is "
        "nothing to show yet.</p>"
        "<p style=\"background:#1a2438;padding:16px;border-radius:10px;"
        "font-family:ui-monospace,monospace;font-size:13px\">"
        f"{type(BOOT_ERROR).__name__}: {BOOT_ERROR}</p>"
        "<p><b>Fix:</b> Vercel → your project → <b>Storage</b> → <b>Create "
        "Database</b> → <b>Neon</b>, connect it, then redeploy.</p>"
        "<p>Status: <a style=\"color:#f0a08c\" href=\"/healthz\">/healthz</a></p>"
        "</body></html>")
    return make_response(html, 500)


@app.errorhandler(500)
def _boot_failure_page(exc):
    """If the database never came up, say so in words rather than a stack trace."""
    from flask import make_response
    if BOOT_ERROR is not None:
        html = (
            "<html><body style=\"font-family:system-ui;background:#0a0e16;color:#eef3fa;"
            "padding:48px;line-height:1.6\">"
            "<h1 style=\"color:#c8442c\">Dream Team could not start</h1>"
            "<p>The app deployed, but it could not reach its database, so there is "
            "nothing to show yet.</p>"
            "<p style=\"background:#1a2438;padding:16px;border-radius:10px;"
            "font-family:ui-monospace,monospace;font-size:13px\">"
            f"{type(BOOT_ERROR).__name__}: {BOOT_ERROR}</p>"
            "<p><b>Usual cause:</b> <code>DATABASE_URL</code> is not set. Create a "
            "Neon database in Vercel &rarr; Storage and redeploy.</p>"
            "<p>Full status: <a style=\"color:#f0a08c\" href=\"/healthz\">/healthz</a></p>"
            "</body></html>")
        return make_response(html, 500)
    return exc


@app.teardown_appcontext
def close_db(exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    name          TEXT NOT NULL,
    email         TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL DEFAULT 'member',
    created_at    TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS plans (
    id           INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    title        TEXT NOT NULL,
    subtitle     TEXT,
    description  TEXT,
    season_label TEXT,
    start_date   TEXT,
    end_date     TEXT,
    status       TEXT DEFAULT 'active',
    created_at   TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS daily_questions (
    plan_id INTEGER NOT NULL REFERENCES plans(id) ON DELETE CASCADE,
    day INTEGER NOT NULL,
    question TEXT NOT NULL,
    PRIMARY KEY (plan_id, day)
);

CREATE TABLE IF NOT EXISTS items (
    id       INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    plan_id  INTEGER NOT NULL REFERENCES plans(id) ON DELETE CASCADE,
    kind     TEXT NOT NULL,
    title    TEXT NOT NULL,
    source   TEXT,
    url      TEXT,
    note     TEXT,
    week     INTEGER DEFAULT 1,
    day      INTEGER,
    position INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS assignments (
    id          INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    plan_id     INTEGER NOT NULL REFERENCES plans(id) ON DELETE CASCADE,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    assigned_at   TEXT DEFAULT CURRENT_TIMESTAMP,
    leaderboard_opt_in INTEGER DEFAULT 1,
    UNIQUE(plan_id, user_id)
);

CREATE TABLE IF NOT EXISTS progress (
    id           INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    user_id      INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    item_id      INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    done         INTEGER DEFAULT 0,
    completed_at TEXT,
    UNIQUE(user_id, item_id)
);

CREATE TABLE IF NOT EXISTS invites (
    id          INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    email       TEXT NOT NULL,
    token       TEXT UNIQUE NOT NULL,
    created_by  INTEGER REFERENCES users(id) ON DELETE SET NULL,
    used_at     TEXT,
    revoked     INTEGER DEFAULT 0,
    created_at  TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS checkins (
    id         INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    day        TEXT NOT NULL,
    note       TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(user_id, day)
);

CREATE TABLE IF NOT EXISTS daily_touches (
    id         INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    item_id    INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    day        TEXT NOT NULL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(user_id, item_id, day)
);

CREATE TABLE IF NOT EXISTS reviews (
    id         INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    plan_id    INTEGER NOT NULL REFERENCES plans(id) ON DELETE CASCADE,
    week       INTEGER,
    day        INTEGER,
    wins       TEXT,
    challenges TEXT,
    rating     INTEGER,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

ALTER TABLE reviews ADD COLUMN IF NOT EXISTS application TEXT;
ALTER TABLE reviews ADD COLUMN IF NOT EXISTS feedback TEXT;
ALTER TABLE reviews ADD COLUMN IF NOT EXISTS revision INTEGER NOT NULL DEFAULT 1;
CREATE TABLE IF NOT EXISTS sync_receipts (
    user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
    operation UUID NOT NULL,
    PRIMARY KEY(user_id,operation)
);
CREATE TABLE IF NOT EXISTS goals (
    id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    done BOOLEAN DEFAULT FALSE
);
CREATE TABLE IF NOT EXISTS team_posts (
    id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    kind TEXT NOT NULL,
    body TEXT NOT NULL,
    url TEXT,
    posted DATE DEFAULT CURRENT_DATE
);
CREATE TABLE IF NOT EXISTS photos (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    image BYTEA NOT NULL
);
CREATE TABLE IF NOT EXISTS direct_messages (
    id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    sender INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    recipient INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    body TEXT NOT NULL,
    sent TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    seen BOOLEAN NOT NULL DEFAULT false
);
CREATE INDEX IF NOT EXISTS inbox_index ON direct_messages(recipient,sender,id);
CREATE TABLE IF NOT EXISTS updates (
    user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
    topic TEXT NOT NULL,
    revision BIGINT NOT NULL DEFAULT 1,
    unread BOOLEAN NOT NULL DEFAULT true,
    PRIMARY KEY(user_id,topic)
);
CREATE TABLE IF NOT EXISTS resets (
    id         INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token      TEXT UNIQUE NOT NULL,
    expires_at TEXT NOT NULL,
    used_at    TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""


SCHEMA += phone_push.SCHEMA

def _columns(db, table):
    rows = db.execute(
        """SELECT column_name FROM information_schema.columns
           WHERE table_schema = current_schema() AND table_name = %s""", (table,)).fetchall()
    return {r["column_name"] for r in rows}


def _split_sql(script):
    """psycopg has no executescript; split on semicolons at statement boundaries."""
    out, buf = [], ""
    for line in script.splitlines():
        stripped = line.strip()
        if stripped.startswith("--") or not stripped:
            continue
        buf += line + "\n"
        if stripped.endswith(";"):
            out.append(buf.strip())
            buf = ""
    if buf.strip():
        out.append(buf.strip())
    return out


def migrate(db):
    """Additive migrations. CREATE TABLE IF NOT EXISTS already handles new tables."""
    cols = _columns(db, "assignments")
    if "leaderboard_opt_in" not in cols:
        db.execute("ALTER TABLE assignments ADD COLUMN IF NOT EXISTS leaderboard_opt_in INTEGER DEFAULT 1")
        db.commit()

    icols = _columns(db, "items")
    if "day" not in icols:
        db.execute("ALTER TABLE items ADD COLUMN IF NOT EXISTS day INTEGER")
        db.execute("UPDATE items SET day = week")
        db.commit()

    rcols = _columns(db, "reviews")
    if "day" not in rcols:
        db.execute("ALTER TABLE reviews ADD COLUMN IF NOT EXISTS day INTEGER")
        db.commit()

    ucols = _columns(db, "users")
    if "active" not in ucols:
        db.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS active INTEGER DEFAULT 1")
        db.commit()

    db.execute("""CREATE TABLE IF NOT EXISTS copy (
        key        TEXT PRIMARY KEY,
        value      TEXT NOT NULL,
        updated_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""")
    db.commit()


def init_db(seed=True):
    db = psycopg.connect(DATABASE_URL, row_factory=dict_row)
    for stmt in _split_sql(SCHEMA):
        db.execute(stmt)
    db.commit()
    migrate(db)
    if seed and db.execute("SELECT COUNT(*) c FROM users").fetchone()["c"] == 0:
        seed_demo(db)
    db.commit()
    db.close()


def seed_demo(db):
    """Gives a first-run explorer something real to click on."""
    admin = insert_returning_id("INSERT INTO users (name,email,password_hash,role) VALUES (%s,%s,%s,'admin')",
        ("Daniel (Lead)", "admin@dreamteam.app", generate_password_hash("dreamteam")), db=db)

    members = []
    for name, email in [
        ("Grace Adeyemi", "grace@dreamteam.app"),
        ("Samuel Okoro", "samuel@dreamteam.app"),
        ("Ruth Balogun", "ruth@dreamteam.app"),
    ]:
        members.append(insert_returning_id("INSERT INTO users (name,email,password_hash,role) VALUES (%s,%s,%s,'member')",
            (name, email, generate_password_hash("dreamteam")), db=db))

    plan = insert_returning_id("""INSERT INTO plans (title,subtitle,description,season_label,start_date,end_date,status)
           VALUES (%s,%s,%s,%s,%s,%s,%s)""", ("Foundations of Leadership",
         "Growth Plan One · The Dream Team",
         "Twelve weeks of reading, listening and doing. Not information — formation. "
         "Work through it at your pace, but finish what you start.",
         "Growth Plan One", "2026-01-05", "2026-03-29", "active"), db=db)

    items = [
        ("book", "Spiritual Leadership", "J. Oswald Sanders", "", "Read one chapter per week and journal a single sentence that confronted you.", 1),
        ("audio", "The Leader's Inner Life", "Pastoral message · 48 min", "", "Listen once in the morning, once before bed. Note what shifted the second time.", 1),
        ("activity", "Write your leadership conviction", "Journal prompt", "", "One page. Why are you leading? Keep it somewhere you will see it.", 1),
        ("book", "Humility", "Andrew Murray", "", "Short chapters. Do not rush this one.", 2),
        ("audio", "Guarding the Flame", "Leadership talk · 62 min", "", "Listen with a notepad, not a phone in hand.", 2),
        ("activity", "Serve one person invisibly", "Field assignment", "", "Do something for someone who cannot repay you. Tell no one.", 2),
        ("book", "The Making of a Leader", "J. Robert Clinton", "", "Pay attention to the process language — it is the whole point.", 3),
        ("audio", "Prayer That Sustains Leadership", "Prayer session · 40 min", "", "Turn it into your own prayer by the end of the week.", 3),
        ("activity", "Lead a 20-minute debrief", "Team exercise", "", "Pick a recent decision, walk your group through what happened and why.", 3),
        ("book", "Celebration of Discipline", "Richard Foster", "", "Choose one discipline and practise it for seven straight days.", 4),
        ("audio", "Finishing Well", "Closing session · 55 min", "", "Write down the one habit that will outlive this plan.", 4),
        ("activity", "Plan review", "Reflection", "", "Open the Review tab and answer honestly. This is the real assignment.", 4),
    ]
    for pos, (kind, title, source, url, note, week) in enumerate(items):
        db.execute(
            """INSERT INTO items (plan_id,kind,title,source,url,note,week,position)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
            (plan, kind, title, source, url, note, week, pos),
        )

    all_ids = db.execute("SELECT id FROM users").fetchall()
    for uid in [r["id"] for r in all_ids]:
        db.execute("INSERT INTO assignments (plan_id,user_id) VALUES (%s,%s) ON CONFLICT DO NOTHING", (plan, uid))

    # Give the demo some visible progress so charts aren't empty.
    item_rows = db.execute("SELECT id, position FROM items WHERE plan_id=%s", (plan,)).fetchall()
    done_map = {members[0]: 5, members[1]: 3, members[2]: 1}
    for uid, count in done_map.items():
        for r in item_rows[:count]:
            db.execute(
                "INSERT INTO progress (user_id,item_id,done,completed_at) VALUES (%s,%s,1,%s)",
                (uid, r["id"], datetime.now().isoformat(timespec="seconds")),
            )


# ------------------------------------------------------------------- helpers
def current_user():
    """Resolve the acting user.

    Normally the session cookie does this. Preview iframes are cross-site, so
    browsers drop third-party cookies and every request would look anonymous
    (the "page just reloads" bug). The stateless fallback is a *signed* token
    via ?t=, propagated through every link — see issue_token/read_token.
    """
    uid = session.get("user_id")
    if uid:
        u = get_db().execute("SELECT * FROM users WHERE id=%s", (uid,)).fetchone()
        return u if (u and u.get("active", 1)) else None
    # Stateless fallback for cookie-less previews: a *signed* token, not a
    # guessable id. Tampering or expiry yields None.
    return read_token(request.args.get("t"))


def login_required(fn):
    @wraps(fn)
    def wrapper(*a, **kw):
        u = current_user()
        if not u:
            return redirect(url_for("landing"))
        if request.method == "GET" and request.endpoint not in ("updates","avatar","preview_page"):
            g.snapshot = live_state(u["id"])
        return fn(*a, **kw)
    return wrapper


def admin_required(fn):
    @wraps(fn)
    def wrapper(*a, **kw):
        u = current_user()
        if not u:
            return redirect(url_for("landing"))
        if u["role"] != "admin":
            flash(c('messages.that_area_is_for_the_plan_owner'), "warn")
            return redirect(url_for("dashboard"))
        if request.method == "GET" and request.endpoint not in ("updates","avatar","preview_page"):
            g.snapshot = live_state(u["id"])
        return fn(*a, **kw)
    return wrapper


def build_plan_view(plan_id, user_id):
    """Assemble a plan + this user's progress. Scoped to user_id."""
    db = get_db()
    plan = db.execute("SELECT * FROM plans WHERE id=%s", (plan_id,)).fetchone()
    if not plan:
        return None
    rows = db.execute(
        """SELECT i.*, COALESCE(p.done,0) AS done, p.completed_at
           FROM items i
           LEFT JOIN progress p ON p.item_id = i.id AND p.user_id = %s
           WHERE i.plan_id = %s
           ORDER BY i.week, i.position, i.id""",
        (user_id, plan_id),
    ).fetchall()

    total = len(rows)
    done = sum(1 for r in rows if r["done"])
    by_kind = {}
    for r in rows:
        by_kind.setdefault(r["kind"], {"total": 0, "done": 0})
        by_kind[r["kind"]]["total"] += 1
        by_kind[r["kind"]]["done"] += 1 if r["done"] else 0

    weeks = {}
    for r in rows:
        weeks.setdefault(r["week"] or 1, []).append(r)

    return {
        "plan": plan,
        "items": rows,
        "weeks": dict(sorted(weeks.items())),
        "total": total,
        "done": done,
        "pct": round((done / total) * 100) if total else 0,
        "by_kind": by_kind,
        "kinds": KIND_META,
    }


def days_left(plan):
    if not plan or not plan["end_date"]:
        return None
    try:
        end = datetime.strptime(plan["end_date"], "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None
    return (end - date.today()).days



def build_leaderboard(plan_id, viewer):
    """Share a ranking calculation. Only the owner gets identifiable rows."""
    db = get_db()
    today = date.today()
    groups = {}
    for day in growth.timeline(db, None, plan_id):
        groups.setdefault(day["user_id"], []).append(day)

    board = []
    for r in fetch_all("""SELECT u.id,u.name,a.leaderboard_opt_in FROM assignments a
            JOIN users u ON u.id=a.user_id WHERE a.plan_id=%s AND u.active=1
            ORDER BY u.name,u.id""", (plan_id,)):
        days = groups.get(r["id"], [])
        completed = [d for d in days if d["status"] in ("On time", "Late")]
        board.append(dict(
            id=r["id"], name=r["name"], initial=r["name"][:1].upper(),
            opt_in=bool(r["leaderboard_opt_in"]), is_you=r["id"] == viewer["id"],
            pct=100*len(completed)//max(1,len(days)), active_days=len(completed),
            last_active=completed[0]["due"] if completed else None,
            streak=growth.on_time_streak(days,today), due=bool(days and days[0]["due"] == today),
            logged_today=bool(completed and completed[0]["due"] == today), by_kind={},
        ))

    ranked = [b for b in board if b["opt_in"] and b["id"] in groups]
    ranked.sort(key=lambda b: (-b["pct"], -b["active_days"]))
    previous = None
    for index, b in enumerate(ranked, 1):
        score = b["pct"], b["active_days"]
        if score != previous:
            rank = index
        b["rank"] = rank
        previous = score

    summary = dict(today_logged=sum(b["logged_today"] for b in board),
                   total_members=sum(b["due"] for b in board), today_str=today.isoformat(),
                   participants=len(ranked))
    me = next((b for b in board if b["is_you"]), None)
    if viewer["role"] == "admin":
        members = {b["id"]: b for b in ranked}
        for stat in fetch_all("""SELECT a.user_id,
                CASE WHEN i.kind IN ('book','bible') THEN 'book'
                     WHEN i.kind IN ('video','audio') THEN 'audio' ELSE 'activity' END AS category,
                count(*) AS total,count(*) FILTER (WHERE p.done=1) AS done
                FROM assignments a JOIN items i ON i.plan_id=a.plan_id
                LEFT JOIN progress p ON p.item_id=i.id AND p.user_id=a.user_id
                WHERE a.plan_id=%s GROUP BY 1,2""", (plan_id,)):
            if stat["user_id"] in members:
                members[stat["user_id"]]["by_kind"][stat["category"]] = stat
        summary["board"] = ranked
    return summary, me


def joined_day_index(plan, user_id):
    """Which day of the plan did this member join on?

    A late joiner starts on the CURRENT day of the plan, not day 1. We use
    their assignment date so their history begins when they actually arrived —
    they should never be shown a backlog for days they weren't a member yet.
    """
    db = get_db()
    row = db.execute(
        "SELECT assigned_at FROM assignments WHERE plan_id=%s AND user_id=%s",
        (plan["id"] if hasattr(plan, "keys") else plan, user_id)).fetchone()
    if not row or not row["assigned_at"]:
        return 1
    try:
        joined = datetime.strptime(as_text(row["assigned_at"])[:10], "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return 1
    if plan["start_date"]:
        try:
            start = datetime.strptime(plan["start_date"], "%Y-%m-%d").date()
        except (ValueError, TypeError):
            start = joined
    else:
        start = joined
    return max(1, (joined - start).days + 1)


def day_view(plan_id, user_id, day_no):
    """Everything due on a specific day, plus this user's completion of it."""
    db = get_db()
    rows = db.execute(
        """SELECT i.*, COALESCE(p.done,0) AS done, p.completed_at
           FROM items i
           LEFT JOIN progress p ON p.item_id=i.id AND p.user_id=%s
           WHERE i.plan_id=%s AND coalesce(i.day,i.week,1)=%s
           ORDER BY i.position, i.id""",
        (user_id, plan_id, day_no)).fetchall()

    review = db.execute(
        """SELECT * FROM reviews WHERE user_id=%s AND plan_id=%s AND day=%s
           ORDER BY id DESC LIMIT 1""",
        (user_id, plan_id, day_no)).fetchone()

    total = len(rows)
    done = sum(1 for r in rows if r["done"])
    has_review = bool(review and all((review[k] or "").strip() for k in ("wins","application","challenges")))
    complete = done == total and has_review if total else has_review
    return {"tasks": rows, "review": review, "total": total, "done": done,
            "has_review": has_review, "complete": complete, "day": day_no}


# ------------------------------------------------------- member analytics
def _window_stats(user_id, start, end, completed_dates):
    """Tasks completed inside a date window, plus active days and reviews."""
    db = get_db()
    s_, e_ = start.isoformat(), end.isoformat()
    row = db.execute(
        """SELECT COUNT(*) AS done FROM progress
           WHERE user_id=%s AND done=1
             AND LEFT(completed_at::text,10) BETWEEN %s AND %s""",
        (user_id, s_, e_)).fetchone()
    days = db.execute(
        """SELECT DISTINCT LEFT(completed_at::text,10) AS d FROM progress
           WHERE user_id=%s AND done=1
             AND LEFT(completed_at::text,10) BETWEEN %s AND %s""",
        (user_id, s_, e_)).fetchall()
    reviews = db.execute(
        """SELECT COUNT(*) AS c FROM reviews
           WHERE user_id=%s AND LEFT(created_at::text,10) BETWEEN %s AND %s""",
        (user_id, s_, e_)).fetchone()
    logged = sum(start <= d <= end for d in completed_dates)
    total_days = max(1, (end - start).days + 1)
    return {
        "tasks": row["done"] or 0,
        "active_days": len({as_text(d["d"]) for d in days}),
        "reviews": reviews["c"] or 0,
        "logins": logged,
        "days_in_window": total_days,
        "engagement_pct": round(((logged) / total_days) * 100),
    }


def member_stats(user_id, plan_id):
    """Week / month / six-month picture for one member."""
    db = get_db()
    user = db.execute("SELECT * FROM users WHERE id=%s", (user_id,)).fetchone()
    plan = db.execute("SELECT * FROM plans WHERE id=%s", (plan_id,)).fetchone()
    if not user or not plan:
        return None

    today = date.today()
    start_week = (today - timedelta(days=6))
    start_month = (today - timedelta(days=29))
    start_half = today - timedelta(days=182)

    # Never count days before they joined. A plan with no start_date yet has
    # no meaningful join day, so fall back to "no floor" rather than crashing.
    joined_on = date.min
    try:
        jd = joined_day_index(plan, user_id)
        if plan["start_date"]:
            plan_start = datetime.strptime(plan["start_date"], "%Y-%m-%d").date()
            joined_on = plan_start + timedelta(days=jd - 1)
            start_week = max(start_week, joined_on)
            start_month = max(start_month, joined_on)
            start_half = max(start_half, joined_on)
    except Exception as exc:      # a half-built plan must not break Insights
        print(f"[stats] join-day fallback for user {user_id}: {exc}", flush=True)
        joined_on = date.min

    days = growth.timeline(db,user_id,plan_id)
    completed_dates = {d["due"] for d in days if d["status"] in ("On time","Late")}
    windows = {
        "week": _window_stats(user_id, start_week, today, completed_dates),
        "month": _window_stats(user_id, start_month, today, completed_dates),
        "half": _window_stats(user_id, start_half, today, completed_dates),
    }

    # 12-week trend: tasks completed per week (oldest → newest)
    trend = []
    horizon = today - timedelta(days=182)
    for w in range(11, -1, -1):
        w_end = today - timedelta(days=7 * w)
        w_start = w_end - timedelta(days=6)
        st = _window_stats(user_id, max(w_start, horizon), w_end, completed_dates)
        trend.append({"week_end": w_end, "tasks": st["tasks"], "active_days": st["active_days"]})

    # ── is this person improving? compare equal-length windows ─────────
    # Fair comparison: same number of days in each half, so a partial
    # month never loses to a complete one.
    prev_month_start = start_month - timedelta(days=30)
    prev_month_end = start_month - timedelta(days=1)
    prev_month = _window_stats(user_id, max(prev_month_start, joined_on),
                               prev_month_end, completed_dates)

    prev_week_start = start_week - timedelta(days=7)
    prev_week_end = start_week - timedelta(days=1)
    prev_week = _window_stats(user_id, max(prev_week_start, joined_on), prev_week_end, completed_dates)

    def _delta(now, before, field):
        a, b = now.get(field, 0), before.get(field, 0)
        if b == 0:
            return {"abs": a, "pct": None if a else 0, "dir": "up" if a else "flat"}
        change = round(((a - b) / b) * 100)
        return {"abs": a - b, "pct": change,
                "dir": "up" if change > 0 else ("down" if change < 0 else "flat")}

    comparison = {
        "month": {
            "now": windows["month"], "before": prev_month,
            "tasks": _delta(windows["month"], prev_month, "tasks"),
            "days": _delta(windows["month"], prev_month, "active_days"),
            "engagement": _delta(windows["month"], prev_month, "engagement_pct"),
        },
        "week": {
            "now": windows["week"], "before": prev_week,
            "tasks": _delta(windows["week"], prev_week, "tasks"),
        },
    }

    # day-of-week habit: which days do they show up?
    dow_rows = db.execute(
        """SELECT EXTRACT(DOW FROM completed_at::timestamptz) AS dow, COUNT(*) AS c
           FROM progress WHERE user_id=%s AND done=1 AND completed_at IS NOT NULL
           GROUP BY 1""", (user_id,)).fetchall()
    dow = {int(as_text(r["dow"])): r["c"] for r in dow_rows}

    overall = build_plan_view(plan_id, user_id)
    return {
        "user": user, "plan": plan, "joined_day": jd,
        "windows": windows, "trend": trend, "dow": dow,
        "comparison": comparison,
        "overall": overall,
        "streak": growth.on_time_streak(days, today),
    }


def admin_analytics(plan_id):
    """Every member's stats, for the admin overview."""
    db = get_db()
    members = db.execute(
        """SELECT u.* FROM users u JOIN assignments a ON a.user_id=u.id
           WHERE a.plan_id=%s AND u.active=1 ORDER BY u.name""", (plan_id,)).fetchall()
    out = []
    for m in members:
        st = member_stats(m["id"], plan_id)
        if st:
            out.append(st)
    out.sort(key=lambda x: -x["windows"]["month"]["tasks"])
    return out

# ------------------------------------------------------------------ wording
# Site wording editor: every key below is editable at Admin -> Site wording.
# Format: (key, label, default, widget, allow_html)
COPY_SECTIONS = [
    ("Navigation & footer", [
        ("nav.today", "Nav link — Today", "Today", "input", False),
        ("nav.plan", "Nav link — Full Plan", "Full Plan", "input", False),
        ("nav.board", "Nav link — The Board", "Leaderboard", "input", False),
        ("nav.review", "Nav link — Journal", "Journal", "input", False),
        ("nav.admin", "Nav link — Admin", "Admin", "input", False),
        ("nav.logout", "Nav — Log out", "Log out", "input", False),
        ("brand.sub", "Header brand subtitle", "Growth Plan", "input", False),
        ("footer.text", "Footer line",
         "Dream Team · Growth Plan",
         "input", False),
    ]),
    ("Landing — hero", [
        ("landing.eyebrow", "Hero eyebrow", "The Dream Team · Core Leaders", "input", False),
        ("landing.title1", "Hero title, line 1", "Formation,", "input", False),
        ("landing.title2", "Hero title, line 2 (italic)", "not information.", "input", False),
        ("landing.pair", "Hero small line (after the emojis)", "the Dream Team", "input", False),
        ("landing.hero_p", "Hero paragraph",
         "A personal Growth Plan for the leaders closest to the work. "
         "Books to read. Messages to sit with. Assignments to actually do. "
         "A plan you start together — and finish together.", "area", False),
        ("landing.chip1", "Chip 1", "📖 Reading", "input", False),
        ("landing.chip2", "Chip 2", "🎧 Audio", "input", False),
        ("landing.chip3", "Chip 3", "✅ Assignments", "input", False),
        ("landing.chip4", "Chip 4", "✍️ Review", "input", False),
        ("landing.demo_h", "Demo box heading (only shows in demo mode)",
         "Jump straight in · no login needed", "input", False),
        ("landing.demo_owner", "Demo button — owner", "Enter as Owner →", "input", False),
        ("landing.demo_member", "Demo button — member", "Enter as Member →", "input", False),
        ("landing.demo_pw", "Demo box manual-login hint (basic formatting)",
         'or log in manually — <code>admin@dreamteam.app</code> / <code>dreamteam</code>',
         "area", True),
    ]),
    ("Landing — sign in", [
        ("landing.login_h", "Sign-in heading", "Welcome back", "input", False),
        ("landing.login_sub", "Sign-in sub-line", "Pick up where you left off.", "input", False),
        ("landing.login_btn", "Sign-in button", "Log in", "input", False),
        ("landing.forgot", "Forgot-password link", "Forgot password?", "input", False),
        ("landing.login_note", "Sign-in note (basic formatting)",
         'Inner Circle members only. Access is by invitation — '
         '<span style="color:var(--text-soft)">check your invite link.</span>',
         "area", True),
        ("landing.reg_h", "Register heading", "Create your account", "input", False),
        ("landing.reg_sub", "Register sub-line",
         "You'll land on the active Growth Plan immediately.", "input", False),
        ("landing.reg_btn", "Register button", "Create account", "input", False),
        ("landing.reg_alt", "Register — text before the Log in link",
         "Already have one?", "input", False),
        ("landing.auth_note", "Line under the sign-in card",
         "Dream Team only · accounts are individual and private", "input", False),
    ]),
    ("Landing — how it runs", [
        ("landing.how_eyebrow", "Section eyebrow", "How the plan runs", "input", False),
        ("landing.how_h", "Section heading", "A plan with a shape, not a feed.", "input", False),
        ("landing.step1_h", "Step 1 heading", "You set the plan", "input", False),
        ("landing.step1_p", "Step 1 text",
         "Books, audio and assignments — each with an instruction, grouped into weeks, "
         "under a plan with an end date.", "area", False),
        ("landing.step2_h", "Step 2 heading", "They walk it out", "input", False),
        ("landing.step2_p", "Step 2 text",
         "Each leader gets their own account and their own progress. Nothing is shared, "
         "nothing is compared behind closed doors.", "area", False),
        ("landing.step3_h", "Step 3 heading", "You watch it move", "input", False),
        ("landing.step3_p", "Step 3 text",
         "See exactly where each person is — reading done, audio heard, assignments "
         "completed — without touching their record.", "area", False),
        ("landing.step4_h", "Step 4 heading", "They close it well", "input", False),
        ("landing.step4_p", "Step 4 text",
         "When the plan ends, a written review: what grew, what didn't, what changes "
         "next time.", "area", False),
    ]),
    ("Join (invite) page", [
        ("join.invalid_h", "Invalid invite heading", "This invite isn't live", "input", False),
        ("join.invalid_p", "Invalid invite text",
         "It may have already been used, been revoked, or expired. "
         "Ask the plan owner for a fresh link.", "area", False),
        ("join.invalid_btn", "Invalid invite button", "Back to the entrance", "input", False),
        ("join.eyebrow", "Invite eyebrow", "You're invited", "input", False),
        ("join.h", "Invite heading", "Welcome in.", "input", False),
        ("join.placed_before", "Plan line — before the plan name", "You'll be placed on", "input", False),
        ("join.placed_after", "Plan line — after the plan name", "straight away.", "input", False),
        ("join.once", "One-time-link note", "This link is yours alone and works once.", "input", False),
        ("join.name_label", "Name field label", "Your name", "input", False),
        ("join.email_label", "Email field label", "Email", "input", False),
        ("join.pw_label", "Password field label", "Choose a password", "input", False),
        ("join.email_hint", "Under the email field",
         "Set by your invite — this is the address it was issued for.", "input", False),
        ("join.btn", "Create-account button", "Create my account", "input", False),
        ("join.claimed", "Bottom line — before the Log in link",
         "Already claimed your invite?", "input", False),
    ]),
    ("Forgot password", [
        ("forgot.h", "Heading", "Forgot your password?", "input", False),
        ("forgot.p", "Explanation",
         "This is a private team — there's no self-serve reset by email yet. "
         "Your plan owner can generate a one-time reset link for you from the Admin area. "
         "Message them and they'll send you a link that works for 24 hours.", "area", False),
        ("forgot.btn", "Back button", "Back to sign in", "input", False),
    ]),
    ("Reset password", [
        ("reset.h", "Heading", "Set a new password", "input", False),
        ("reset.p", "Sub-line", "This link works once. Pick a password of at least 6 characters.", "input", False),
        ("reset.pw_label", "New password label", "New password", "input", False),
        ("reset.pw2_label", "Confirm label", "Confirm new password", "input", False),
        ("reset.btn", "Submit button", "Update password", "input", False),
        ("reset.invalid_h", "Expired-link heading", "Link no longer works", "input", False),
        ("reset.invalid_p", "Expired-link text",
         "This reset link has expired or has already been used. "
         "Ask your plan owner for a fresh one from Admin → your insights page.", "area", False),
        ("reset.invalid_btn", "Expired-link button", "Back to sign in", "input", False),
    ]),
    ("Today (dashboard)", [
        ("dash.empty_h", "No-plan heading", "No plan assigned yet", "input", False),
        ("dash.empty_p", "No-plan text",
         "Your Growth Plan hasn't been set up. It'll appear here the moment it is.", "input", False),
        ("dash.done_h", "Heading when the day is complete", "Today is done. 🍁", "input", False),
        ("dash.today_h", "Heading while the day is open", "Today", "input", False),
        ("dash.days_left", "“… days left in this plan” (the words only)",
         "days left in this plan", "input", False),
        ("dash.pill_complete", "Day-complete pill word", "complete", "input", False),
        ("dash.pill_tasks", "Task-count pill word", "tasks", "input", False),
        ("dash.review_pending", "Review-pending pill", "· review pending", "input", False),
        ("dash.full_btn", "Full plan button", "Full plan →", "input", False),
        ("dash.before_start", "Before-start warning",
         "This plan hasn't started yet — here's Day 1 so you can get ahead.", "input", False),
        ("dash.backlog_h", "Catch-up box heading", "Still open from earlier", "input", False),
        ("dash.backlog_finish", "Catch-up row action", "Finish →", "input", False),
        ("dash.see_full", "Catch-up “see full plan” link", "see full plan", "input", False),
        ("dash.open_resource", "Resource link", "Open resource →", "input", False),
        ("dash.rest", "Empty-day message ({day} = the day number)",
         "Nothing scheduled for Day {day}. Rest is part of the plan.", "area", False),
        ("dash.review_h", "Daily review heading", "Daily review", "input", False),
        ("dash.review_sub_done", "Daily review sub-line (already written)",
         "You wrote this today. Edit it if you've changed your mind.", "input", False),
        ("dash.review_sub_new", "Daily review sub-line (not yet written)",
         "Complete the three prompts below to record your review.", "input", False),
        ("dash.label_wins", "Review field label — wins", "What stood out / what moved?", "input", False),
        ("dash.label_friction", "Review field label — friction",
         "What's resisting / what got in the way?", "input", False),
        ("dash.ph_wins", "Review placeholder — wins", "One sentence is enough.", "input", False),
        ("dash.ph_friction", "Review placeholder — friction", "Be honest, not tidy.", "input", False),
        ("dash.rate", "Rating label", "Rate the day", "input", False),
        ("dash.btn_update", "Review button (already written)", "Update review", "input", False),
        ("dash.btn_submit", "Review button (new)", "Submit review", "input", False),
        ("dash.submitted", "Submitted badge", "✓ Submitted", "input", False),
        ("dash.pulse_eyebrow", "Team pulse eyebrow", "Team pulse", "input", False),
        ("dash.pulse_h", "Team pulse heading ({done} and {total} are filled in)",
         "{done} of {total} logged today", "input", False),
        ("dash.board_btn", "See-the-board button", "See the board →", "input", False),
    ]),
    ("Plan page", [
        ("plan.empty_h", "No-plan heading", "No plan assigned yet", "input", False),
        ("plan.empty_p", "No-plan text",
         "Your Growth Plan hasn't been set up. Once it's ready it will appear here — "
         "books, audio and assignments, all in one place.", "area", False),
        ("plan.eyebrow_fallback", "Eyebrow when the plan has no label", "Growth Plan", "input", False),
        ("plan.opened", "Meta word before the start date", "Opened", "input", False),
        ("plan.closes", "Meta word before the end date", "Closes", "input", False),
        ("plan.days_left", "Meta — “days left”", "days left", "input", False),
        ("plan.closes_today", "Meta — closes today", "Closes today", "input", False),
        ("plan.ended", "Meta — plan ended", "Plan ended", "input", False),
        ("plan.complete", "Progress ring label", "activities", "input", False),
        ("plan.done_of", "“done of” — the word “of”", "of", "input", False),
        ("plan.done_suffix", "“done of total …” — the word “done”", "done", "input", False),
        ("plan.work_eyebrow", "Work section eyebrow", "The work", "input", False),
        ("plan.week_h", "Work section heading", "Your plan, day by day", "input", False),
        ("plan.tick_hint", "Tick hint next to the heading",
         "Open each day to submit its required review.", "input", False),
        ("plan.week", "Day label before the number", "Day", "input", False),
        ("plan.open_resource", "Resource link", "Open resource →", "input", False),
        ("plan.close_h", "Close-card heading", "Ready to reflect?", "input", False),
        ("plan.close_p", "Close-card text",
         "Open Today to finish your activities and daily review.", "input", False),
        ("plan.close_btn", "Close-card button", "Go to Today →", "input", False),
    ]),
    ("Board", [
        ("board.empty_h", "No-plan heading", "No plan yet", "input", False),
        ("board.empty_p", "No-plan text",
         "Once you're on a Growth Plan, the board fills up.", "input", False),
        ("board.eyebrow", "Page eyebrow", "Accountability", "input", False),
        ("board.h", "Page heading", "Leaderboard", "input", False),
        ("board.sub", "Page sub-line",
         "Who's moving and who's quiet. Visibility is the point — nobody grows alone "
         "in the dark.", "area", False),
        ("board.today_eyebrow", "Today-card eyebrow (before the date)", "Today", "input", False),
        ("board.logged_line", "Under the big number", "have logged their plan today", "input", False),
        ("board.log_btn", "Log-today button", "Log today's plan →", "input", False),
        ("board.logged_badge", "Already-logged badge", "✓ You're logged today", "input", False),
        ("board.col_logged", "Column — logged today", "Logged today", "input", False),
        ("board.col_notyet", "Column — not yet", "Not yet", "input", False),
        ("board.nobody_first", "Empty state — logged column", "Nobody yet — be first.", "input", False),
        ("board.everyone", "Empty state — not-yet column", "Everyone showed up. 🍁", "input", False),
        ("board.standings", "Standings heading", "Standings", "input", False),
        ("board.rank_note", "Standings note", "Ranked by completion, then consistency", "input", False),
        ("board.th_rank", "Table header — rank", "#", "input", False),
        ("board.th_member", "Table header — member", "Member", "input", False),
        ("board.th_reading", "Table header — reading", "Reading", "input", False),
        ("board.th_audio", "Table header — audio", "Media", "input", False),
        ("board.th_activity", "Table header — activity", "Activity", "input", False),
        ("board.th_streak", "Table header — streak", "Streak", "input", False),
        ("board.th_progress", "Table header — progress", "Progress", "input", False),
        ("board.you_tag", "“you” tag next to your name", "you", "input", False),
        ("board.sub_logged", "Row sub-line — logged today", "logged today", "input", False),
        ("board.sub_last", "Row sub-line — last seen (before the date)", "last seen", "input", False),
        ("board.sub_none", "Row sub-line — no activity", "no activity yet", "input", False),
        ("board.empty_rows", "Empty board message", "Nobody on the board yet.", "input", False),
        ("board.day", "Streak unit (plural adds an s)", "day", "input", False),
        ("board.rank_h", "Help card — ranking heading", "How ranking works", "input", False),
        ("board.rank_p", "Help card — ranking text (basic formatting)",
         'Ranked by completed scheduled days as a percentage, then by days completed. All activities and the daily review are required. Streaks reflect on-time completion.', "area", True),
        ("board.vis_h", "Help card — visibility heading", "Your visibility", "input", False),
        ("board.vis_on", "Visibility text — visible",
         "Your progress counts toward rankings. Only you and your plan owner see your results.", "area", False),
        ("board.vis_off", "Visibility text — hidden",
         "Your progress is excluded from rankings. Your plan owner still sees your activity.", "area", False),
        ("board.hide_btn", "Visibility button — hide", "Hide me from the board", "input", False),
        ("board.show_btn", "Visibility button — show", "Show me on the board", "input", False),
    ]),
    ("Review page", [
        ("review.eyebrow", "Page eyebrow", "Reflection", "input", False),
        ("review.h", "Page heading", "The Review", "input", False),
        ("review.sub", "Page sub-line",
         "Information without reflection is noise. Once a week — or when the plan ends — "
         "write down what actually happened.", "area", False),
        ("review.new_h", "New-entry card heading", "Optional journal entry", "input", False),
        ("review.new_sub", "New-entry sub-line", "Honest beats polished.", "input", False),
        ("review.empty", "No-plan message",
         "No plan assigned yet — reviews unlock once you're on a plan.", "input", False),
        ("review.label_plan", "Field label — plan", "Plan", "input", False),
        ("review.label_week", "Field label — week", "Week", "input", False),
        ("review.label_wins", "Field label — wins", "Wins — what actually moved?", "input", False),
        ("review.label_friction", "Field label — friction",
         "Friction — what got in the way?", "input", False),
        ("review.label_rate", "Field label — rating", "Rate the week", "input", False),
        ("review.ph_wins", "Placeholder — wins",
         "I finished the Murray book and it confronted me...", "input", False),
        ("review.ph_friction", "Placeholder — friction",
         "I kept postponing the audio. Mornings are crowded.", "input", False),
        ("review.btn", "Save button", "Save review", "input", False),
        ("review.entries", "Entries heading (before the count)", "Your entries", "input", False),
        ("review.empty_entries", "No-entries message",
         "Nothing yet. The first entry is always the awkward one.", "input", False),
        ("review.tag_wins", "Entry tag — wins", "Wins", "input", False),
        ("review.tag_friction", "Entry tag — friction", "Friction", "input", False),
        ("review.week_pill", "Week pill (before the number)", "Week", "input", False),
    ]),
]

PAGE_NAMES = {
    "accountability":"Accountability & weekly reports", "admin":"Admin console",
    "admin_plan":"Manage a plan", "admin_member":"Member insights", "admin_copy":"Site wording editor",
    "admin_insights":"Team insights", "base":"Brand & navigation", "controls":"Shared controls & status labels",
    "hub":"Growth tools", "history":"Catch up", "dashboard":"Daily dashboard & reflections",
    "kinds":"Activity types", "planner":"Plan creator", "messages":"Messages & reminders",
    "review":"Journal", "landing":"Sign-in fields"
}
for section, phrases in PAGES.items():
    COPY_SECTIONS.append((PAGE_NAMES.get(section,section.title()), [
        (key, text if len(text)<68 else text[:64]+"…", text, "area" if len(text)>65 else "input",False)
        for key,text in phrases.items()
    ]))

COPY_DEFAULTS = {k: d for _sec, _fields in COPY_SECTIONS for k, _l, d, _w, _h in _fields}
COPY_FIELDS = [(k, l, d, w, h) for _sec, _f in COPY_SECTIONS for k, l, d, w, h in _f]


def _copy_overrides():
    cache = getattr(g, "_copy_ov", None)
    if cache is None:
        cache = {}
        try:
            for r in get_db().execute("SELECT key, value FROM copy").fetchall():
                cache[r["key"]] = r["value"]
        except Exception:
            pass
        g._copy_ov = cache
    return cache


def c(key):
    """Site wording: DB override if saved, else the built-in default."""
    return _copy_overrides().get(key, COPY_DEFAULTS.get(key, ""))


def browser_words():
    return {name:c(key) for name,key in BROWSER.items()}


def formatted_copy(key):
    # Escape all text first. Only these exact formatting tags may render as HTML.
    from markupsafe import Markup, escape
    value = str(escape(c(key)))
    for tag in ("b","strong","em","i","br","code","span"):
        for token in ("<"+tag+">","</"+tag+">",'<'+tag+' style="color:var(--text-soft)">'):
            value = value.replace(str(escape(token)), token)
    return Markup(value)


app.jinja_env.globals.update(c=c, browser_words=browser_words)


# -------------------------------------------------------------------- routes
@app.route("/")
def landing():
    if session.get("user_id"):
        return redirect(url_for("dashboard"))
    return render_template("landing.html", demo=DEMO_LOGIN)


@app.route("/register", methods=["POST"])
def register():
    name = (request.form.get("name") or "").strip()
    email = (request.form.get("email") or "").strip().lower()
    password = request.form.get("password") or ""
    invite_code = (request.form.get("invite") or "").strip()
    db = get_db()

    if not name or not email or len(password) < 6:
        flash(c('messages.name_email_and_a_password_of_at_least_6_ch'), "error")
        return redirect(url_for("landing", mode="register"))

    # ── invite-only gate ──────────────────────────────────────────────
    invite = db.execute(
        """SELECT * FROM invites WHERE token=%s AND revoked=0 AND used_at IS NULL FOR UPDATE""",
        (invite_code,)).fetchone()
    if not invite:
        flash(c('messages.that_invite_link_isn_t_valid_ask_the_plan_'), "error")
        return redirect(url_for("landing", mode="register"))
    if invite["email"].lower() != email:
        flash(c('messages.this_invite_was_issued_for_email_use_that_').replace('{email}', str(invite['email'])), "error")
        return redirect(url_for("landing", mode="register", t=invite_code))

    uid = insert_returning_id("INSERT INTO users (name,email,password_hash,role) VALUES (%s,%s,%s,'member')",
        (name, email, generate_password_hash(password)), )

    # Enrol new members in the current plan and upcoming schedules.
    db.execute("""INSERT INTO assignments(plan_id,user_id)
        SELECT id,%s FROM plans WHERE status='active' AND
        (start_date>current_date::text OR id=(SELECT id FROM plans
         WHERE status='active' AND coalesce(start_date,'')<=current_date::text
         AND (end_date IS NULL OR end_date>=current_date::text)
         ORDER BY start_date DESC NULLS LAST,id DESC LIMIT 1))
        ON CONFLICT DO NOTHING""", (uid,))
    db.execute("UPDATE invites SET used_at=CURRENT_TIMESTAMP WHERE id=%s", (invite["id"],))
    db.commit()

    unlink_phone(uid)
    session["user_id"] = uid
    user_row = db.execute("SELECT * FROM users WHERE id=%s", (uid,)).fetchone()
    flash(c('messages.welcome_to_the_dream_team_name').replace('{name}', str(name.split()[0])), "ok")
    return redirect(f"/dashboard?t={issue_token(user_row)}")


@app.route("/login", methods=["POST"])
def login():
    email = (request.form.get("email") or "").strip().lower()
    password = request.form.get("password") or ""
    u = get_db().execute("SELECT * FROM users WHERE email=%s", (email,)).fetchone()
    if u and check_password_hash(u["password_hash"], password):
        if not u.get("active", 1):
            flash(c('messages.this_account_has_been_removed_from_the_tea'),
                  "error")
            return redirect(url_for("landing"))
        unlink_phone(u["id"])
        session.clear()
        session["user_id"] = u["id"]
        return redirect(f"/dashboard?t={issue_token(u)}")
    flash(c('messages.email_or_password_is_not_right'), "error")
    return redirect(url_for("landing"))


@app.route("/join/<token>")
def join(token):
    """The invite link a leader receives. Pre-fills their email."""
    db = get_db()
    inv = db.execute(
        """SELECT * FROM invites WHERE token=%s AND revoked=0 AND used_at IS NULL""",
        (token,)).fetchone()

    if not inv:
        return render_template("join.html", valid=False, email=None, token=None), 410

    return render_template("join.html", valid=True,
                           email=inv["email"], token=token,
                           plan=db.execute(
                               "SELECT title FROM plans WHERE status='active' AND coalesce(start_date,'')<=current_date::text ORDER BY start_date DESC NULLS LAST,id DESC LIMIT 1"
                           ).fetchone())


DEMO_LOGIN = os.environ.get("DEMO_LOGIN", os.environ.get("SEED", "1")) != "0"


@app.route("/demo/<role>")
def demo_login(role):
    """One-click demo entry, so exploring v1 needs no typing.

    Hard-disabled when DEMO_LOGIN=0 (set automatically by SEED=0). This route
    signs you in as the first admin with no password, so leaving it reachable
    in production would hand the console to anyone who guesses the URL.
    """
    if not DEMO_LOGIN:
        abort(404)
    db = get_db()
    if role == "admin":
        u = db.execute("SELECT * FROM users WHERE role='admin' ORDER BY id LIMIT 1").fetchone()
    else:
        u = db.execute("SELECT * FROM users WHERE role='member' AND active=1 ORDER BY id LIMIT 1").fetchone()
    if not u:
        flash(c('messages.no_demo_account_available'), "error")
        return redirect(url_for("landing"))
    unlink_phone(u["id"])
    session.clear()
    session["user_id"] = u["id"]
    # signed token keeps the session alive even when cookies are blocked
    return redirect(f"/dashboard?t={issue_token(u)}")


@app.route("/healthz")
def healthz():
    """Probe for post-deploy verification: DB reachable, schema present.

    Deliberately answers with detail instead of crashing, so a broken deploy
    tells you *why* on this URL rather than in an opaque platform error.
    """
    info = {"app": "dream-team", "demo_login": DEMO_LOGIN,
            "database_url": "set" if os.environ.get("DATABASE_URL") else "MISSING"}
    if BOOT_ERROR is not None:
        info.update(ok=False, stage="startup",
                    error=f"{type(BOOT_ERROR).__name__}: {BOOT_ERROR}")
        return info, 500
    try:
        db = get_db()
        users = db.execute("SELECT COUNT(*) c FROM users").fetchone()["c"]
        plans = db.execute("SELECT COUNT(*) c FROM plans").fetchone()["c"]
        info.update(ok=True, users=users, plans=plans)
        return info
    except Exception as exc:
        info.update(ok=False, stage="query", error=f"{type(exc).__name__}: {exc}")
        return info, 500


@app.route("/logout")
def logout():
    unlink_phone()
    session.clear()
    return redirect(url_for("landing"))


@app.route("/dashboard")
@login_required
def dashboard():
    """Today. The first thing a member sees."""
    u = current_user()
    db = get_db()
    notice = db.execute("SELECT * FROM team_posts WHERE kind='announcement' ORDER BY id DESC LIMIT 1").fetchone()
    reply = db.execute("SELECT id FROM reviews WHERE user_id=%s AND feedback IS NOT NULL ORDER BY id DESC LIMIT 1", (u["id"],)).fetchone()
    pid = request.args.get("plan", type=int)
    plan = db.execute("""SELECT pl.*,a.assigned_at FROM plans pl JOIN assignments a ON a.plan_id=pl.id
           WHERE a.user_id=%s AND pl.status='active' AND coalesce(pl.start_date,'')<=current_date::text
           AND (pl.end_date IS NULL OR pl.end_date>=current_date::text OR pl.id=%s)
           AND (%s::int IS NULL OR pl.id=%s)
           ORDER BY pl.start_date DESC NULLS LAST,pl.id DESC LIMIT 1""",
           (u["id"],pid,pid,pid)).fetchone()
    context = dict(user=u,kinds=KIND_META, notice=notice, reply=reply)
    if not plan:
        return render_template("dashboard.html", today=None, **context)
    start = date.fromisoformat(plan["start_date"] or str(plan["assigned_at"])[:10])
    length = (date.fromisoformat(plan["end_date"]) - start).days + 1 if plan["end_date"] else None
    today_no = (date.today() - start).days + 1
    day = request.args.get("day", today_no, type=int)
    rows = growth.timeline(db, u["id"], plan["id"])
    by_day = {r["day"]: r for r in rows}
    selected = by_day.get(day)
    if not selected and (day != today_no or today_no > (length or today_no)):
        abort(404)
    view = day_view(plan["id"], u["id"], day)
    prompt = db.execute("SELECT question FROM daily_questions WHERE plan_id=%s AND day=%s",
                        (plan["id"], day)).fetchone()
    view["question"] = prompt["question"] if prompt else ""
    backlog = []
    for row in rows:
        if row["status"] == "Missed" and row["day"] != day:
            remaining = row["total"] - row["done"]
            reason = (str(remaining)+" "+c("messages.left")) if remaining else c("messages.review_only")
            backlog.append(dict(row, reason=reason))
    strip = []
    joined = (date.fromisoformat(str(plan["assigned_at"])[:10]) - start).days + 1
    for number in range(max(1, joined, day-6), day+1):
        row = by_day.get(number)
        state = "rest"
        if row:
            state = {"Pending":"today", "Missed":"missed", "On time":"complete", "Late":"late"}[row["status"]]
        strip.append(dict(day=number, state=state))
    data = dict(day=day, plan=plan, today=view, strip=strip,
                backlog=backlog[:3], backlog_count=len(backlog))
    return render_template("dashboard.html", today=data, selected=selected, length=length,
                           streak=growth.on_time_streak(rows, date.today()),
                           days_left=days_left(plan), today_str=date.today().isoformat(), **context)


@app.route("/plan")
@login_required
def full_plan():
    """The whole plan, week by week — the old dashboard."""
    u = current_user()
    db = get_db()
    assigned = db.execute(
        """SELECT pl.* FROM plans pl JOIN assignments a ON a.plan_id=pl.id
           WHERE a.user_id=%s AND coalesce(pl.start_date,'')<=current_date::text
           ORDER BY (pl.status='active') DESC,(pl.end_date IS NULL OR pl.end_date>=current_date::text) DESC,
           pl.start_date DESC NULLS LAST,pl.id DESC""",
        (u["id"],)).fetchall()
    views = [v for v in (build_plan_view(p["id"], u["id"]) for p in assigned) if v]
    current = views[0] if views else None
    review_count = db.execute(
        "SELECT COUNT(*) c FROM reviews WHERE user_id=%s", (u["id"],)).fetchone()["c"]
    available = {r["day"] for r in growth.timeline(db,u["id"],current["plan"]["id"])} if current else set()
    return render_template("plan.html", user=u, view=current, available=available, all_views=views,
                           days_left=days_left(current["plan"]) if current else None,
                           review_count=review_count, kinds=KIND_META)


@app.before_request
def sync_operation():
    """Insert the replay receipt in the same transaction as the original write."""
    key = request.headers.get("X-Operation")
    if not key:
        return
    if (request.method != "POST" or request.endpoint not in
            ("toggle","day_review","review","inbox","hub") or
            request.headers.get("Sec-Fetch-Site") == "cross-site" or
            not re.fullmatch("[0-9a-f]{32}",key)):
        abort(400)
    actor = current_user()
    if not actor or str(actor["id"]) != request.headers.get("X-Owner"):
        return jsonify(error="account"),401
    if request.endpoint=="hub" and request.form.get("action") not in ("goal","toggle","remove"):
        abort(403)
    g.syncing = True
    inserted = fetch_one("""INSERT INTO sync_receipts(user_id,operation) VALUES(%s,%s)
                            ON CONFLICT DO NOTHING RETURNING user_id""",(actor["id"],key))
    if not inserted:
        return jsonify(saved=True,duplicate=True)


@app.after_request
def offline_headers(response):
    if request.method=="GET" and request.endpoint in (
        "dashboard","full_plan","history","review","hub","team","inbox"
    ) and response.status_code==200 and session.get("user_id") and "t" not in request.args:
        response.headers["X-Offline-Owner"] = str(session["user_id"])
        response.headers["Cache-Control"] = "private, no-store"
    return response


@app.route("/toggle", methods=["POST"])
@login_required
def toggle():
    """Tick / untick an item. Ownership is enforced in the WHERE clause."""
    u = current_user()
    db = get_db()
    payload = request.get_json(silent=True) or {}
    item_id = payload.get("item_id")
    try:
        item_id = int(item_id)
    except (TypeError, ValueError):
        return jsonify({"error": "bad item"}), 400

    # Confirm the item belongs to a plan this user is assigned to.
    row = db.execute(
        """SELECT i.id,i.plan_id,coalesce(i.day,i.week,1) AS day FROM items i
           JOIN assignments a ON a.plan_id = i.plan_id AND a.user_id = %s
           WHERE i.id = %s""",
        (u["id"], item_id),
    ).fetchone()
    if not row:
        return jsonify({"error": "not yours"}), 403

    if not any(r["day"] == row["day"] for r in growth.timeline(db,u["id"],row["plan_id"])):
        return jsonify(error="This day is not available."), 403
    db.execute("SELECT id FROM assignments WHERE user_id=%s AND plan_id=%s FOR UPDATE",
               (u["id"],row["plan_id"]))
    existing = fetch_one("SELECT done FROM progress WHERE user_id=%s AND item_id=%s",
                         (u["id"],item_id))
    old = int(bool(existing and existing["done"]))
    new_state = payload.get("done",1-old)
    if new_state not in (0,1) or (g.get("syncing") and "done" not in payload):
        abort(400)
    if old != new_state:
        db.execute("""INSERT INTO progress (user_id,item_id,done,completed_at)
                      VALUES (%s,%s,%s,%s) ON CONFLICT(user_id,item_id)
                      DO UPDATE SET done=excluded.done,completed_at=excluded.completed_at""",
                   (u["id"],item_id,int(new_state),datetime.now().isoformat(timespec="seconds") if new_state else None))
    signal(db,"board",plan=row["plan_id"])
    signal(db,"progress",role="admin")
    db.commit()

    item = db.execute("SELECT plan_id FROM items WHERE id=%s", (item_id,)).fetchone()
    v = build_plan_view(item["plan_id"], u["id"])
    return jsonify({"saved":True,"done": new_state, "plan_pct": v["pct"], "plan_done": v["done"],
                    "plan_total": v["total"], "by_kind": v["by_kind"]})


@app.route("/day/<int:day_no>/review", methods=["POST"])
@login_required
def day_review(day_no):
    """Save all three reflections for an available plan day."""
    u = current_user()
    db = get_db()
    plan_id = request.form.get("plan_id")
    try:
        plan_id = int(plan_id)
    except (TypeError, ValueError):
        flash(c('messages.missing_plan'), "error")
        return redirect(url_for("dashboard"))

    if not db.execute("SELECT 1 FROM assignments WHERE plan_id=%s AND user_id=%s",
                      (plan_id, u["id"])).fetchone():
        flash(c('messages.that_plan_isn_t_yours'), "error")
        return redirect(url_for("dashboard"))

    if not any(r["day"] == day_no for r in growth.timeline(db,u["id"],plan_id)):
        abort(403)
    answers = [request.form.get(k, "").strip() for k in ("wins","application","challenges")]
    rating = request.form.get("rating", type=int)
    if not all(0 < len(a) <= 4000 for a in answers) or rating not in (None,1,2,3,4,5):
        flash(c('messages.answer_all_three_reflection_questions'), "error")
        return redirect(url_for("dashboard", plan=plan_id, day=day_no))
    db.execute("SELECT id FROM assignments WHERE user_id=%s AND plan_id=%s FOR UPDATE", (u["id"],plan_id))
    previous = db.execute("SELECT id,revision,wins,application,challenges,rating FROM reviews WHERE user_id=%s AND plan_id=%s AND day=%s ORDER BY id DESC LIMIT 1",
                          (u["id"],plan_id,day_no)).fetchone()
    revision = previous["revision"] if previous else 0
    if g.get("syncing") and request.form.get("revision",type=int) != revision:
        return jsonify(error="conflict", current=previous, revision=revision),409
    if previous:
        db.execute("UPDATE reviews SET revision=revision+1,wins=%s,application=%s,challenges=%s,rating=%s WHERE id=%s",
                   (*answers,rating,previous["id"]))
    else:
        db.execute("""INSERT INTO reviews (user_id,plan_id,week,day,wins,application,challenges,rating)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""", (u["id"],plan_id,day_no,day_no,*answers,rating))
    signal(db,"board",plan=plan_id)
    signal(db,"progress",role="admin")
    db.commit()
    if g.get("syncing"):
        return jsonify(saved=True)
    flash(c('messages.day_day_reflection_saved').replace('{day}', str(day_no)), "ok")
    return redirect(url_for("dashboard", plan=plan_id, day=day_no))


@app.route("/review", methods=["GET", "POST"])
@login_required
def review():
    u = current_user()
    db = get_db()
    assigned = db.execute(
        """SELECT pl.* FROM plans pl JOIN assignments a ON a.plan_id=pl.id
           WHERE a.user_id=%s AND coalesce(pl.start_date,'')<=current_date::text
           ORDER BY (pl.status='active') DESC,(pl.end_date IS NULL OR pl.end_date>=current_date::text) DESC,
           pl.start_date DESC NULLS LAST,pl.id DESC""",
        (u["id"],),
    ).fetchall()

    if request.method == "POST":
        plan_id = request.form.get("plan_id")
        try:
            plan_id = int(plan_id)
        except (TypeError, ValueError):
            flash(c('messages.pick_a_plan_first'), "error")
            return redirect(url_for("review"))
        ok = any(p["id"] == plan_id for p in assigned)
        if not ok:
            flash(c('messages.that_plan_isn_t_yours'), "error")
            return redirect(url_for("review"))
        db.execute(
            """INSERT INTO reviews (user_id,plan_id,week,wins,challenges,rating)
               VALUES (%s,%s,%s,%s,%s,%s)""",
            (u["id"], plan_id, request.form.get("week") or None,
             (request.form.get("wins") or "").strip(),
             (request.form.get("challenges") or "").strip(),
             request.form.get("rating", type=int) if request.form.get("rating", type=int) in range(1,6) else None),
        )
        db.commit()
        if g.get("syncing"):
            return jsonify(saved=True)
        flash(c('messages.review_saved_this_is_how_the_plan_actually'), "ok")
        return redirect(url_for("review"))

    entries = db.execute(
        """SELECT r.*, pl.title AS plan_title, q.question FROM reviews r
           JOIN plans pl ON pl.id = r.plan_id LEFT JOIN daily_questions q ON q.plan_id=r.plan_id AND q.day=r.day
           WHERE r.user_id=%s ORDER BY r.id DESC""",
        (u["id"],),
    ).fetchall()
    return render_template("review.html", user=u, plans=assigned, entries=entries)


@app.route("/team")
@login_required
def team():
    u = current_user()
    plan = fetch_one("""SELECT p.* FROM plans p WHERE status='active'
           AND coalesce(start_date,'')<=current_date::text
           AND (end_date IS NULL OR end_date>=current_date::text)
           AND (%s OR EXISTS (SELECT 1 FROM assignments a WHERE a.plan_id=p.id AND a.user_id=%s))
           ORDER BY start_date DESC NULLS LAST,id DESC LIMIT 1""", (u["role"]=="admin",u["id"]))
    if not plan:
        return render_template("team.html", user=u, data=None)
    data, me = build_leaderboard(plan["id"],u)
    return render_template("team.html", user=u, data=data, plan=plan, me=me,
                           streak=me["streak"] if me else 0)


@app.route("/leaderboard/visibility", methods=["POST"])
@login_required
def leaderboard_visibility():
    u = current_user()
    db = get_db()
    on = 1 if request.form.get("opt_in") == "1" else 0
    db.execute("UPDATE assignments SET leaderboard_opt_in=%s WHERE user_id=%s", (on, u["id"]))
    db.commit()
    flash(c('messages.visibility_updated') if on else c('messages.you_re_now_hidden_from_the_board'), "ok")
    return redirect(url_for("team"))


# --------------------------------------------------------------------- admin
@app.route("/admin")
@admin_required
def admin_home():
    u = current_user()
    db = get_db()
    plans = db.execute("SELECT * FROM plans ORDER BY id DESC").fetchall()
    members = db.execute(
        "SELECT * FROM users WHERE role='member' AND active=1 ORDER BY name"
    ).fetchall()
    removed = db.execute(
        "SELECT * FROM users WHERE role='member' AND active=0 ORDER BY name"
    ).fetchall()

    roster = []
    for m in members:
        plans_for = db.execute(
            """SELECT pl.id, pl.title FROM plans pl
               JOIN assignments a ON a.plan_id=pl.id WHERE a.user_id=%s""",
            (m["id"],),
        ).fetchall()
        summary = []
        for p in plans_for:
            v = build_plan_view(p["id"], m["id"])
            summary.append({"id": p["id"], "title": p["title"],
                            "pct": v["pct"], "done": v["done"], "total": v["total"]})
        roster.append({"member": m, "plans": summary})

    plan_stats = []
    for p in plans:
        n_items = db.execute("SELECT COUNT(*) c FROM items WHERE plan_id=%s",
                             (p["id"],)).fetchone()["c"]
        n_members = db.execute("SELECT COUNT(*) c FROM assignments WHERE plan_id=%s",
                               (p["id"],)).fetchone()["c"]
        plan_stats.append({"plan": p, "n_items": n_items, "n_members": n_members})

    invites = db.execute(
        """SELECT i.*, u.name AS created_name FROM invites i
           LEFT JOIN users u ON u.id = i.created_by
           ORDER BY i.id DESC LIMIT 25""").fetchall()

    draft = None
    source = request.args.get("duplicate", type=int)
    if source:
        original = next((p for p in plans if p["id"]==source),None)
        if not original:
            abort(404)
        try:
            draft = growth.duplicate(db,original)
        except ValueError as exc:
            flash(c("messages.plans_longer_than_366_days_cannot_be_copie"),"error")
    today = date.today().isoformat()
    live = sum(p["status"]=="active" and (p["start_date"] or "")<=today<=(p["end_date"] or today) for p in plans)
    return render_template("admin.html", user=u, roster=roster, draft=draft, today=today, live_count=live,
                           plan_stats=plan_stats, members=members,
                           invites=invites, kinds=KIND_META, removed=removed)


def _invite_token():
    return secrets.token_urlsafe(24)


@app.route("/admin/member/<int:user_id>")
@admin_required
def admin_member(user_id):
    """One member's week / month / six-month picture."""
    db = get_db()
    plan = db.execute(
        """SELECT pl.* FROM plans pl JOIN assignments a ON a.plan_id=pl.id
           WHERE a.user_id=%s
           ORDER BY (coalesce(pl.start_date,'')<=current_date::text) DESC,(pl.status='active') DESC,(pl.end_date IS NULL OR pl.end_date>=current_date::text) DESC,
           pl.start_date DESC NULLS LAST,pl.id DESC LIMIT 1""",
        (user_id,)).fetchone()
    if not plan:
        flash(c('messages.that_member_isn_t_on_a_plan_yet'), "warn")
        return redirect(url_for("admin_home"))

    st = member_stats(user_id, plan["id"])
    if not st:
        flash(c('messages.no_stats_available'), "error")
        return redirect(url_for("admin_home"))

    recent = db.execute(
        """SELECT r.*, p.title AS plan_title, q.question, LEFT(r.created_at::text,10) AS on_day
           FROM reviews r JOIN plans p ON p.id=r.plan_id LEFT JOIN daily_questions q ON q.plan_id=r.plan_id AND q.day=r.day
           WHERE r.user_id=%s ORDER BY r.id DESC""",
        (user_id,)).fetchall()

    return render_template("admin_member.html", user=current_user(), m=st,
                           plan=plan, recent=recent,
                           days_left=days_left(plan))


@app.route("/admin/insights")
@admin_required
def admin_insights():
    """All members side by side: this week, this month, six months."""
    db = get_db()
    plan = db.execute(
        "SELECT * FROM plans WHERE status='active' AND coalesce(start_date,'')<=current_date::text ORDER BY start_date DESC NULLS LAST,id DESC LIMIT 1").fetchone()
    if not plan:
        flash(c('messages.no_active_plan'), "warn")
        return redirect(url_for("admin_home"))
    rows = admin_analytics(plan["id"])
    return render_template("admin_insights.html", user=current_user(),
                           rows=rows, plan=plan)


@app.post("/admin/plans/<int:plan_id>/wording")
@admin_required
def edit_content(plan_id):
    db = get_db()
    plan = db.execute("SELECT * FROM plans WHERE id=%s", (plan_id,)).fetchone()
    if not plan:
        abort(404)
    field = lambda name: request.form.get(name, "").strip()
    target = url_for("admin_plan", plan_id=plan_id)
    if not field("title"):
        flash(c('messages.please_enter_a_title'), "error")
        return redirect(target)
    if "item" in request.form:
        task = {k: field(k) for k in ("title","url","note","source")}
        task["kind"] = "activity"
        try:
            validate_days([dict(tasks=[task],question="")],1)
        except ValueError:
            flash(c('messages.check_the_activity_title_instructions_and_'), "error")
            return redirect(target)
        db.execute("""UPDATE items SET title=%s,source=%s,note=%s,url=%s
                      WHERE id=%s AND plan_id=%s""", (task["title"],task["source"],task["note"],
                      task["url"],request.form.get("item", type=int),plan_id))
    else:
        prompts = {r["day"]:field(f"prompt_{r['day']}") for r in db.execute(
            "SELECT day FROM daily_questions WHERE plan_id=%s",(plan_id,))
            if f"prompt_{r['day']}" in request.form}
        if field("question"):
            day = request.form.get("day",0,type=int)
            limit = 366
            if plan["end_date"] and plan["start_date"]:
                limit = (date.fromisoformat(plan["end_date"])-date.fromisoformat(plan["start_date"])).days+1
            if not 1 <= day <= limit:
                flash(c('messages.choose_a_day_within_the_plan_dates'), "error")
                return redirect(target)
            prompts[day] = field("question")
        db.execute("UPDATE plans SET title=%s,subtitle=%s,season_label=%s,description=%s WHERE id=%s",
                   (field("title"),field("subtitle"),field("season_label"),field("description"),plan_id))
        for day, prompt in prompts.items():
            if len(prompt)>500:
                abort(400)
            if prompt:
                db.execute("""INSERT INTO daily_questions(plan_id,day,question) VALUES (%s,%s,%s)
                     ON CONFLICT(plan_id,day) DO UPDATE SET question=excluded.question
                     WHERE daily_questions.question<>excluded.question""",(plan_id,day,prompt))
            else:
                db.execute("DELETE FROM daily_questions WHERE plan_id=%s AND day=%s",(plan_id,day))
    signal(db,"plan",plan=plan_id)
    db.commit()
    flash(c('messages.plan_wording_updated'), "ok")
    return redirect(target)


def signal(db, topic, *, recipient=None, role=None, plan=None):
    db.execute("""INSERT INTO updates (user_id,topic)
        SELECT id,%s FROM users WHERE active=1 AND
        (id=%s OR role=%s OR id IN (SELECT user_id FROM assignments WHERE plan_id=%s))
        ORDER BY id ON CONFLICT (user_id,topic) DO UPDATE
        SET revision=updates.revision+1, unread=true""", (topic,recipient,role,plan))


def live_state(uid):
    rows = fetch_all("""SELECT topic,revision,unread,0 AS unread_count FROM updates WHERE user_id=%s
        UNION ALL SELECT 'messages',max(m.id),bool_or(NOT m.seen),count(*) FILTER (WHERE NOT m.seen)
        FROM direct_messages m JOIN users u ON u.id=m.sender AND u.active=1
        WHERE recipient=%s HAVING count(*)>0""",(uid,uid))
    state = {r["topic"]: [r["revision"], r["unread"]] for r in rows}
    for row in rows:
        if row["topic"] == "messages":
            state["messages"].append(row["unread_count"])
    return state


@app.get("/updates")
@login_required
def updates():
    return jsonify(live_state(current_user()["id"])), 200, {"Cache-Control":"no-store"}


@app.route("/messages", methods=["GET","POST"])
@login_required
def inbox():
    u = current_user()
    uid = u["id"]
    db = get_db()
    contacts = fetch_all("""SELECT u.id,u.name,count(m.id) AS unread FROM users u
        LEFT JOIN direct_messages m ON m.sender=u.id AND m.recipient=%s AND NOT m.seen
        WHERE u.active=1 AND u.role=%s GROUP BY u.id ORDER BY count(m.id) DESC,u.name,u.id""",
        (uid,"member" if u["role"]=="admin" else "admin"))
    peer = request.args.get("peer",type=int)
    if peer is None and contacts and request.method=="GET" and u["role"]=="member":
        peer = contacts[0]["id"]
    contact = next((p for p in contacts if p["id"]==peer),None)
    if not contact and (request.method=="POST" or "peer" in request.args):
        abort(403)
    if request.method=="POST":
        if request.headers.get("Sec-Fetch-Site")=="cross-site":
            abort(403)
        body = request.form.get("body","").strip()
        if not 1 <= len(body) <= 3000 or "\x00" in body:
            abort(400)
        db.execute("INSERT INTO direct_messages(sender,recipient,body) VALUES (%s,%s,%s)",(uid,peer,body))
        db.commit()
        notify_phones("messages",peer)
        if g.get("syncing"):
            return jsonify(saved=True)
        return redirect(_url_for_carrying_identity("inbox",peer=peer))
    thread = []
    if contact:
        thread = fetch_all("""SELECT * FROM direct_messages WHERE
            (sender=%s AND recipient=%s) OR (sender=%s AND recipient=%s) ORDER BY id""",(peer,uid,uid,peer))
        if thread and contact["unread"] and not request.headers.get("X-Snapshot"):
            db.execute("""UPDATE direct_messages SET seen=true WHERE sender=%s
                AND recipient=%s AND id<=%s AND NOT seen""",(peer,uid,thread[-1]["id"]))
            db.commit()
            contact["unread"]=0
    return render_template("inbox.html",user=u,contacts=contacts,contact=contact,thread=thread)


def unlink_phone(next_user=None):
    device = request.cookies.get("push_device")
    if device:
        db = get_db()
        db.execute("DELETE FROM push_devices WHERE device=%s AND user_id IS DISTINCT FROM %s",
                   (device,next_user))
        db.commit()


def notify_phones(topic, recipient=None):
    # The message or announcement is already committed. A push outage must
    # never encourage someone to resubmit the same content.
    try:
        phone_push.send(get_db(),topic,recipient)
    except Exception:
        app.logger.error("Could not dispatch %s notifications",topic)


@app.post("/phone")
@login_required
def phone():
    if not request.is_json or request.headers.get("Sec-Fetch-Site")=="cross-site":
        abort(403)
    uid = current_user()["id"]
    db = get_db()
    data = request.get_json()
    if data == {"disable":True}:
        unlink_phone()
        result = jsonify(enabled=False)
        result.delete_cookie("push_device")
        return result
    try:
        endpoint, keys, topics = phone_push.validate(data)
    except (TypeError,ValueError):
        abort(400)
    device = request.cookies.get("push_device") or secrets.token_urlsafe(32)
    db.execute("DELETE FROM push_devices WHERE device=%s AND endpoint<>%s",(device,endpoint))
    db.execute("""INSERT INTO push_devices(endpoint,user_id,device,keys_json,topics)
        VALUES (%s,%s,%s,%s,%s) ON CONFLICT(endpoint) DO UPDATE SET
        device=excluded.device,user_id=excluded.user_id,keys_json=excluded.keys_json,
        topics=excluded.topics""",(endpoint,uid,device,keys,topics))
    db.commit()
    result = jsonify(enabled=True)
    result.set_cookie("push_device",device,httponly=True,secure=request.is_secure,
                      samesite="Lax",max_age=31536000)
    return result


@app.get("/cron/reminders")
def daily_reminders():
    secret = os.getenv("CRON_SECRET")
    if not secret or not secrets.compare_digest(request.headers.get("Authorization",""),"Bearer "+secret):
        abort(401)
    phone_push.send(get_db(),"reminders")
    return "",204,{"Cache-Control":"no-store"}


@app.route("/settings",methods=["GET","POST"])
@login_required
def settings():
    from io import BytesIO
    from PIL import Image, ImageOps
    u = current_user()
    if request.method=="GET":
        device = fetch_one("SELECT topics FROM push_devices WHERE user_id=%s AND device=%s",
                           (u["id"],request.cookies.get("push_device")))
        return render_template("settings.html",user=u,push_key=phone_push.public_key(get_db()),
                               topics=device["topics"] if device else [],cron_ready=bool(os.getenv("CRON_SECRET")))
    if request.headers.get("Sec-Fetch-Site")=="cross-site":
        abort(403)
    name = request.form.get("name","").strip()
    photo = request.files.get("photo")
    db = get_db()
    try:
        if not 1 <= len(name) <= 80 or "\x00" in name:
            raise ValueError
        if photo:
            raw = photo.stream.read(4000001)
            if len(raw)>4000000:
                raise ValueError
            with Image.open(BytesIO(raw),formats=["JPEG","PNG","WEBP"]) as img:
                if img.width*img.height>24000000:
                    raise ValueError
                img.thumbnail((512,512))
                output = BytesIO()
                ImageOps.fit(ImageOps.exif_transpose(img).convert("RGB"),(256,256)).save(output,"JPEG")
            db.execute("""INSERT INTO photos(user_id,image) VALUES (%s,%s)
                ON CONFLICT(user_id) DO UPDATE SET image=excluded.image""",(u["id"],output.getvalue()))
        elif request.form.get("remove"):
            db.execute("DELETE FROM photos WHERE user_id=%s",(u["id"],))
    except (OSError,ValueError,Image.DecompressionBombError,SyntaxError):
        flash(c("live.invalid"),"error")
        return redirect(_url_for_carrying_identity("settings"))
    db.execute("UPDATE users SET name=%s WHERE id=%s",(name,u["id"]))
    db.commit()
    return redirect(_url_for_carrying_identity("settings"))


@app.get("/photos/<int:uid>")
@login_required
def avatar(uid):
    u = current_user()
    row = fetch_one("""SELECT image FROM photos JOIN users ON id=user_id
        WHERE id=%s AND (id=%s OR role='admin' OR %s='admin')""",(uid,u["id"],u["role"]))
    if not row:
        abort(404)
    return app.response_class(row["image"],mimetype="image/jpeg",headers={"Cache-Control":"private,no-store"})


@app.context_processor
def page_words():
    actor = current_user()
    owner = bool(actor and actor["role"] == "admin")
    words = PageWords(owner, c, COPY_DEFAULTS, formatted_copy, preview=request.endpoint == "preview_page")
    if owner:
        for key in BROWSER.values():
            words.register(key)
    live = {}
    photos = set()
    if actor and request.endpoint != "preview_page":
        uid = actor["id"]
        topic = {"hub":"posts","review":"feedback","accountability":"progress",
                 "dashboard":"plan","full_plan":"plan"}.get(request.endpoint)
        live = g.snapshot if hasattr(g,"snapshot") else live_state(uid)
        if topic in live and live[topic][1] and not request.headers.get("X-Snapshot"):
            db = get_db()
            db.execute("""UPDATE updates SET unread=false WHERE user_id=%s AND topic=%s
                          AND revision=%s""",(uid,topic,live[topic][0]))
            db.commit()
            live[topic][1] = False
        if request.endpoint == "inbox" and "messages" in live:
            live["messages"][1:] = live_state(uid).get("messages",[0,False,0])[1:]
        photos = {r["user_id"] for r in fetch_all("""SELECT user_id FROM photos JOIN users ON id=user_id
            WHERE %s OR role='admin' OR user_id=%s""",(owner,uid))}
    return dict(live=live,photos=photos,word=words.text, status_word=words.status, placeholder=words.placeholder,
                browser_keys=BROWSER,
                content_word=words.content,
                option_word=words.option, page_words=words, preview_pages=PREVIEWS)


@app.get("/admin/preview/<page>")
@admin_required
def preview_page(page):
    if page not in PREVIEWS:
        abort(404)
    return render_template(page + ".html", preview_page=page, **sample_page(page, KIND_META))


def store_word(db, key, value):
    if value == COPY_DEFAULTS[key]:
        db.execute("DELETE FROM copy WHERE key=%s", (key,))
    else:
        db.execute("""INSERT INTO copy (key, value) VALUES (%s,%s)
                      ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value,
                      updated_at=CURRENT_TIMESTAMP""", (key, value))


@app.post("/admin/wording")
@admin_required
def save_page_words():
    if request.headers.get("Sec-Fetch-Site") == "cross-site" or not request.is_json:
        abort(403)
    changes = request.get_json(silent=True)
    if not isinstance(changes, dict) or not changes or len(changes) > len(COPY_DEFAULTS):
        abort(400)
    values = {}
    for key, change in changes.items():
        target = content_target(key)
        if (key not in COPY_DEFAULTS and not target) or not isinstance(change, dict):
            abort(400)
        value = change.get("value")
        limit = CONTENT_FIELDS[target[0]][2] if target else 4000
        if not isinstance(change.get("before"), str) or "\x00" in change["before"]:
            abort(400)
        if not isinstance(value, str) or not 1 <= len(value.strip()) <= limit or "\x00" in value:
            return jsonify(error=f"Enter between 1 and {limit} characters."), 400
        values[key] = value.strip()
    db = get_db()
    db.execute("LOCK TABLE copy IN SHARE ROW EXCLUSIVE MODE")
    for key, value in values.items():
        target = content_target(key)
        before = changes[key]["before"]
        if target:
            valid = update_content(db, target, before, value)
        else:
            valid = c(key) == before
            if valid:
                store_word(db, key, value)
        if not valid:
            db.rollback()
            return jsonify(error="This wording changed in another window. Reload to see the latest version."), 409
    if any(key.startswith("post:") for key in values):
        signal(db,"posts",role="member")
    db.commit()
    return jsonify(saved=values)


@app.route("/admin/copy", methods=["GET", "POST"])
@admin_required
def admin_copy():
    """Site wording editor — every member-facing word, no code needed."""
    db = get_db()
    if request.method == "POST":
        if request.headers.get("Sec-Fetch-Site") == "cross-site":
            abort(403)
        db.execute("LOCK TABLE copy IN SHARE ROW EXCLUSIVE MODE")
        revision = db.execute("SELECT COALESCE(max(updated_at),'') AS rev FROM copy").fetchone()["rev"]
        if request.form.get("_revision", revision) != revision:
            flash(c('messages.the_wording_changed_in_another_window_relo'), "error")
            return redirect(url_for("admin_copy"))
        for key, _label, default, _widget, is_html in COPY_FIELDS:
            if key not in request.form:
                continue
            val = request.form.get(key, "").replace("\r\n","\n").strip() or default
            if len(val) > 4000:
                abort(400)
            store_word(db, key, val)
        db.commit()
        flash(c('messages.site_wording_saved'), "ok")
        return redirect(url_for("admin_copy"))
    ov = _copy_overrides()
    sections = [
        (title, [(key, label, ov.get(key, default), default, widget)
                 for key, label, default, widget, _h in fields])
        for title, fields in COPY_SECTIONS
    ]
    revision = db.execute("SELECT COALESCE(max(updated_at),'') AS rev FROM copy").fetchone()["rev"]
    return render_template("admin_copy.html", sections=sections, user=current_user(), revision=revision)


@app.route("/admin/invites", methods=["POST"])
@admin_required
def create_invite():
    u = current_user()
    db = get_db()
    email = (request.form.get("email") or "").strip().lower()
    if not email or "@" not in email:
        flash(c('messages.enter_a_valid_email_address'), "error")
        return redirect(url_for("admin_home"))

    existing = db.execute("SELECT id FROM users WHERE email=%s", (email,)).fetchone()
    if existing:
        flash(c('messages.email_already_has_an_account').replace('{email}', str(email)), "warn")
        return redirect(url_for("admin_home"))

    token = _invite_token()
    db.execute("INSERT INTO invites (email, token, created_by) VALUES (%s,%s,%s)",
               (email, token, u["id"]))
    db.commit()
    flash(c('messages.invite_created_for_email_copy_the_link_bel').replace('{email}', str(email)), "ok")
    return redirect(url_for("admin_home"))


@app.route("/admin/invites/<int:invite_id>/revoke", methods=["POST"])
@admin_required
def revoke_invite(invite_id):
    db = get_db()
    db.execute("UPDATE invites SET revoked=1 WHERE id=%s", (invite_id,))
    db.commit()
    flash(c('messages.invite_revoked'), "ok")
    return redirect(url_for("admin_home"))


@app.route("/admin/plans/new", methods=["POST"])
@admin_required
def create_plan():
    db = get_db()
    title = (request.form.get("title") or "").strip()
    if not title:
        flash(c('messages.a_plan_needs_a_title'), "error")
        return redirect(url_for("admin_home"))
    days = []
    if "schedule" in request.form:
        try:
            start = date.fromisoformat(request.form.get("start_date", ""))
            end = date.fromisoformat(request.form.get("end_date", ""))
            days = validate_days(json.loads(request.form["schedule"]), (end - start).days + 1)
        except ValueError:
            return app.response_class(c("messages.invalid_plan"), status=400, mimetype="text/plain")
    pid = insert_returning_id("""INSERT INTO plans (title,subtitle,description,season_label,start_date,end_date,status)
           VALUES (%s,%s,%s,%s,%s,%s,'active')""",
        (title, request.form.get("subtitle"), request.form.get("description"),
         request.form.get("season_label"),
         request.form.get("start_date") or None, request.form.get("end_date") or None), )

    with db.cursor() as cur:
        cur.executemany(
            "INSERT INTO daily_questions (plan_id,day,question) VALUES (%s,%s,%s)",
            [(pid, n, day["question"].strip()) for n, day in enumerate(days, 1)
             if day["question"].strip()])
        cur.executemany(
            """INSERT INTO items (plan_id,kind,title,url,note,week,day,position,source)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            [(pid, task["kind"], task["title"], task["url"], task["note"], n, n, pos,task.get("source",""))
             for n, day in enumerate(days, 1) for pos, task in enumerate(day["tasks"], 1)])
    for uid in request.form.getlist("assign_to"):
        db.execute("INSERT INTO assignments (plan_id,user_id) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                   (pid, uid))
    signal(db,"plan",plan=pid)
    db.commit()
    flash(c('messages.scheduled_for_date').replace('{date}', start.isoformat()) if days and start > date.today() else c('messages.growth_plan_created'), "ok")
    return redirect(url_for("admin_plan", plan_id=pid))


@app.route("/admin/plans/<int:plan_id>")
@admin_required
def admin_plan(plan_id):
    u = current_user()
    db = get_db()
    plan = db.execute("SELECT * FROM plans WHERE id=%s", (plan_id,)).fetchone()
    if not plan:
        flash(c('messages.no_such_plan'), "error")
        return redirect(url_for("admin_home"))
    items = db.execute(
        "SELECT * FROM items WHERE plan_id=%s ORDER BY COALESCE(day,week), position, id", (plan_id,)
    ).fetchall()
    assigned = db.execute(
        """SELECT u.* FROM users u JOIN assignments a ON a.user_id=u.id
           WHERE a.plan_id=%s ORDER BY u.name""",
        (plan_id,),
    ).fetchall()
    all_members = db.execute("SELECT * FROM users WHERE role='member' ORDER BY name").fetchall()

    per_member = [{"member": m, "view": build_plan_view(plan_id, m["id"])} for m in assigned]

    return render_template("admin_plan.html", user=u, plan=plan, items=items,
                           assigned=assigned, all_members=all_members,
                           per_member=per_member, kinds=KIND_META,
                           questions=db.execute("SELECT day,question FROM daily_questions WHERE plan_id=%s ORDER BY day", (plan_id,)).fetchall())


@app.route("/admin/plans/<int:plan_id>/items", methods=["POST"])
@admin_required
def add_item(plan_id):
    db = get_db()
    title = (request.form.get("title") or "").strip()
    kind = request.form.get("kind")
    link = request.form.get("url", "").strip()
    if link and not re.match(r"^https?://[^/\s]+",link):
        flash(c('messages.use_an_http_or_https_resource_link'), "error")
        return redirect(url_for("admin_plan", plan_id=plan_id))
    if not title or kind not in KIND_META:
        flash(c('messages.item_needs_a_title_and_a_valid_type'), "error")
        return redirect(url_for("admin_plan", plan_id=plan_id))
    day_raw = request.form.get("day") or request.form.get("week") or 1
    try:
        day = int(day_raw)
    except ValueError:
        day = 1
    plan = db.execute("SELECT start_date,end_date FROM plans WHERE id=%s",(plan_id,)).fetchone()
    if not plan:
        abort(404)
    if plan["start_date"] and plan["end_date"] and day > (date.fromisoformat(plan["end_date"])-date.fromisoformat(plan["start_date"])).days+1:
        flash(c('messages.choose_a_day_within_the_plan_dates'), "error")
        return redirect(url_for("admin_plan", plan_id=plan_id))
    if not 1 <= day <= 366:
        abort(400)
    week = day
    pos = db.execute("SELECT COALESCE(MAX(position),0)+1 p FROM items WHERE plan_id=%s",
                     (plan_id,)).fetchone()["p"]
    db.execute(
        """INSERT INTO items (plan_id,kind,title,source,url,note,week,day,position)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (plan_id, kind, title, request.form.get("source"), request.form.get("url"),
         request.form.get("note"), week, day, pos),
    )
    signal(db,"plan",plan=plan_id)
    db.commit()
    return redirect(url_for("admin_plan", plan_id=plan_id))


@app.route("/admin/items/<int:item_id>/delete", methods=["POST"])
@admin_required
def delete_item(item_id):
    db = get_db()
    row = db.execute("SELECT plan_id FROM items WHERE id=%s", (item_id,)).fetchone()
    db.execute("DELETE FROM items WHERE id=%s", (item_id,))
    if row:
        signal(db,"plan",plan=row["plan_id"])
    db.commit()
    flash(c('messages.item_removed'), "ok")
    return redirect(url_for("admin_plan", plan_id=row["plan_id"] if row else 0))


@app.route("/admin/plans/<int:plan_id>/assign", methods=["POST"])
@admin_required
def assign_members(plan_id):
    db = get_db()
    wanted = set(request.form.getlist("assign_to"))
    existing = {str(r["user_id"]) for r in db.execute(
        "SELECT user_id FROM assignments WHERE plan_id=%s", (plan_id,)).fetchall()}
    for uid in wanted - existing:
        db.execute("INSERT INTO assignments (plan_id,user_id) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                   (plan_id, uid))
    for uid in sorted(existing - wanted):
        signal(db,"plan",recipient=int(uid))
        db.execute("DELETE FROM assignments WHERE plan_id=%s AND user_id=%s", (plan_id, uid))
    signal(db,"plan",plan=plan_id)
    db.commit()
    flash(c('messages.roster_updated'), "ok")
    return redirect(url_for("admin_plan", plan_id=plan_id))


@app.route("/admin/plans/<int:plan_id>/status", methods=["POST"])
@admin_required
def plan_status(plan_id):
    db = get_db()
    new = request.form.get("status")
    if new in ("active", "archived"):
        db.execute("UPDATE plans SET status=%s WHERE id=%s", (new, plan_id))
        signal(db,"plan",plan=plan_id)
        db.commit()
    return redirect(url_for("admin_plan", plan_id=plan_id))


@app.route("/admin/plans/<int:plan_id>/delete", methods=["POST"])
@admin_required
def delete_plan(plan_id):
    """Cascade-deletes the plan, its items, assignments, ticks and reviews."""
    db = get_db()
    signal(db,"plan",plan=plan_id)
    db.execute("DELETE FROM plans WHERE id=%s", (plan_id,))
    db.commit()
    flash(c('messages.plan_deleted_its_days_items_and_everyone_s'), "ok")
    return redirect(url_for("admin_home"))


@app.route("/admin/members/<int:user_id>/remove", methods=["POST"])
@admin_required
def remove_member(user_id):
    """Soft remove: keeps all history, blocks sign-in, hides from board/stats."""
    db = get_db()
    m = db.execute("SELECT * FROM users WHERE id=%s AND role='member'",
                   (user_id,)).fetchone()
    if not m:
        flash(c('messages.member_not_found'), "error")
        return redirect(url_for("admin_home"))
    db.execute("UPDATE users SET active=0 WHERE id=%s", (user_id,))
    db.commit()
    flash(c('messages.name_has_been_removed_from_the_team_their_').replace('{name}', str(m['name'])),
          "ok")
    return redirect(url_for("admin_home"))


@app.route("/admin/members/<int:user_id>/restore", methods=["POST"])
@admin_required
def restore_member(user_id):
    """Bring a removed member back — nothing was ever deleted."""
    db = get_db()
    m = db.execute("SELECT * FROM users WHERE id=%s AND role='member'",
                   (user_id,)).fetchone()
    if not m:
        flash(c('messages.member_not_found'), "error")
        return redirect(url_for("admin_home"))
    if m.get("active", 1):
        flash(c('messages.name_is_already_active').replace('{name}', str(m['name'])), "warn")
        return redirect(url_for("admin_home"))
    db.execute("UPDATE users SET active=1 WHERE id=%s", (user_id,))
    db.commit()
    flash(c('messages.name_has_been_restored_they_can_sign_in_ag').replace('{name}', str(m['name'])), "ok")
    return redirect(url_for("admin_home"))


@app.route("/admin/members/<int:user_id>/erase", methods=["POST"])
@admin_required
def erase_member(user_id):
    """Hard delete: removes the account and, via FK cascade, all their data."""
    db = get_db()
    m = db.execute("SELECT * FROM users WHERE id=%s AND role='member'",
                   (user_id,)).fetchone()
    if not m:
        flash(c('messages.member_not_found'), "error")
        return redirect(url_for("admin_home"))
    db.execute("DELETE FROM users WHERE id=%s", (user_id,))
    db.commit()
    flash(c('messages.name_and_all_their_data_have_been_permanen').replace('{name}', str(m['name'])), "ok")
    return redirect(url_for("admin_home"))


@app.route("/admin/members/<int:user_id>/reset-password", methods=["POST"])
@admin_required
def reset_password_request(user_id):
    """Mints a one-time, 24h reset link the admin sends by hand (no email yet)."""
    db = get_db()
    m = db.execute("SELECT * FROM users WHERE id=%s", (user_id,)).fetchone()
    if not m:
        flash(c('messages.member_not_found'), "error")
        return redirect(url_for("admin_home"))
    db.execute("UPDATE resets SET used_at=CURRENT_TIMESTAMP "
               "WHERE user_id=%s AND used_at IS NULL", (m["id"],))
    token = secrets.token_urlsafe(24)
    expires = (datetime.now() + timedelta(hours=24)).isoformat(timespec="seconds")
    db.execute("INSERT INTO resets (user_id, token, expires_at) VALUES (%s, %s, %s)",
               (m["id"], token, expires))
    db.commit()
    return redirect(url_for("admin_home", reset=token))


def _reset_row(token):
    db = get_db()
    r = db.execute("SELECT * FROM resets WHERE token=%s", (token,)).fetchone()
    if not r or r["used_at"]:
        return None
    if r["expires_at"] < datetime.now().isoformat(timespec="seconds"):
        return None
    return r


@app.route("/reset/<token>", methods=["GET", "POST"])
def reset_password(token):
    r = _reset_row(token)
    if not r:
        return render_template("reset.html", valid=False, token=None), 410
    if request.method == "GET":
        return render_template("reset.html", valid=True, token=token)
    pw = request.form.get("password") or ""
    pw2 = request.form.get("password2") or ""
    if len(pw) < 6:
        flash(c('messages.password_must_be_at_least_6_characters'), "error")
        return redirect(url_for("reset_password", token=token))
    if pw != pw2:
        flash(c('messages.the_two_passwords_don_t_match'), "error")
        return redirect(url_for("reset_password", token=token))
    db = get_db()
    db.execute("UPDATE users SET password_hash=%s WHERE id=%s",
               (generate_password_hash(pw), r["user_id"]))
    db.execute("UPDATE resets SET used_at=CURRENT_TIMESTAMP WHERE id=%s", (r["id"],))
    db.commit()
    flash(c('messages.password_updated_sign_in_with_your_new_pas'), "ok")
    return redirect(url_for("landing"))


@app.route("/forgot")
def forgot():
    return render_template("forgot.html")


@app.route("/api/admin/member/<int:user_id>/plan/<int:plan_id>")
@admin_required
def api_member_plan(user_id, plan_id):
    v = build_plan_view(plan_id, user_id)
    if not v:
        return jsonify({"error": "missing"}), 404
    return jsonify({
        "member": db_user_name(user_id), "plan": v["plan"]["title"],
        "pct": round(100*len(completed)/max(1,len(days))),
        "by_kind": v["by_kind"],
        "items": [{"id": i["id"], "title": i["title"], "kind": i["kind"],
                   "done": i["done"], "week": i["week"]} for i in v["items"]],
    })


def db_user_name(uid):
    row = get_db().execute("SELECT name FROM users WHERE id=%s", (uid,)).fetchone()
    return row["name"] if row else "Unknown"


@app.get("/admin/accountability")
@admin_required
def accountability():
    db = get_db()
    plans = db.execute("""SELECT * FROM plans WHERE status='active'
        AND (start_date IS NULL OR start_date<=current_date::text)
        ORDER BY (end_date IS NULL OR end_date>=current_date::text) DESC,start_date DESC NULLS LAST,id DESC""").fetchall()
    pid = request.args.get("plan", type=int)
    plan = next((p for p in plans if p["id"] == pid), plans[0] if plans else None)
    rows = []
    if plan:
        members = db.execute("""SELECT u.id,u.name FROM users u JOIN assignments a ON a.user_id=u.id
            WHERE a.plan_id=%s AND u.active=1 AND u.role='member' ORDER BY u.name""", (plan["id"],)).fetchall()
        rows = [growth.report(db, m, plan["id"], c) for m in members]
    return render_template("accountability.html", user=current_user(), rows=rows, plans=plans,
                           plan=plan, today=date.today(), since=date.today()-timedelta(days=6))


@app.post("/admin/feedback/<int:entry>")
@admin_required
def feedback(entry):
    db = get_db()
    text = request.form.get("feedback", "").strip()
    if not 1 <= len(text) <= 3000:
        abort(400)
    row = db.execute("UPDATE reviews SET feedback=%s WHERE id=%s RETURNING user_id", (text,entry)).fetchone()
    if not row:
        abort(404)
    signal(db,"feedback",recipient=row["user_id"])
    db.commit()
    flash(c('messages.private_feedback_saved_to_the_member_s_jou'), "ok")
    return redirect(url_for("admin_member", user_id=row["user_id"]))


@app.route("/growth", methods=["GET","POST"])
@login_required
def hub():
    from urllib.parse import urlsplit
    db = get_db()
    u = current_user()
    if request.method == "POST":
        action = request.form.get("action")
        text = request.form.get("text", "").strip()
        item = request.form.get("id", type=int)
        if action in ("goal","announcement","resource") and not 1 <= len(text) <= 2000:
            abort(400)
        if action == "goal":
            db.execute("INSERT INTO goals (user_id,title) VALUES (%s,%s)", (u["id"], text))
        elif action == "toggle":
            if g.get("syncing"):
                db.execute("UPDATE goals SET done=%s WHERE user_id=%s AND id=%s",
                           (request.form.get("done")=="1",u["id"],item))
            else:
                db.execute("UPDATE goals SET done=NOT done WHERE user_id=%s AND id=%s", (u["id"],item))
        elif action == "remove":
            db.execute("DELETE FROM goals WHERE user_id=%s AND id=%s", (u["id"],item))
        elif u["role"] != "admin":
            abort(403)
        elif action == "unpublish":
            db.execute("DELETE FROM team_posts WHERE id=%s", (item,))
        elif action in ("announcement","resource"):
            link = request.form.get("url", "").strip()
            if action == "resource":
                try:
                    parsed = urlsplit(link)
                    if parsed.scheme != "https" or not parsed.hostname or len(link)>2048:
                        abort(400)
                except ValueError:
                    abort(400)
            else:
                link = ""
            if item:
                db.execute("UPDATE team_posts SET body=%s,url=%s WHERE id=%s AND kind=%s",(text,link,item,action))
            else:
                db.execute("INSERT INTO team_posts (kind,body,url) VALUES (%s,%s,%s)", (action,text,link))
        else:
            abort(400)
        if action in ("announcement","resource","unpublish"):
            signal(db,"posts",role="member")
        db.commit()
        if action=="announcement" and not item:
            notify_phones("announcements")
        if g.get("syncing"):
            return jsonify(saved=True)
        return redirect(url_for("hub"))
    goals = db.execute("SELECT * FROM goals WHERE user_id=%s ORDER BY done,id DESC", (u["id"],)).fetchall()
    posts = db.execute("SELECT * FROM team_posts ORDER BY id DESC").fetchall()
    return render_template("hub.html", user=u, goals=goals, posts=posts)


@app.get("/history")
@login_required
def history():
    u = current_user()
    return render_template("history.html", user=u, rows=growth.timeline(get_db(),u["id"]))


@app.get("/sw.js")
def worker():
    return app.send_static_file("sw.js")


# ── Startup migration ────────────────────────────────────────────────
# Vercel is serverless: several instances can cold-start at the same moment
# against a brand-new database. Postgres advisory locks make the DDL safe to
# run concurrently, and a short retry covers the window where Neon is still
# waking up. Failures are loud — a silent skip here is what makes deploys
# "work" and then 500 on every page.
_BOOTSTRAP_LOCK_ID = 918273645


class NoDatabase(RuntimeError):
    pass


def ensure_owner(db):
    """Guarantee a way in.

    With SEED=0 a fresh database has zero accounts, so nobody could ever log
    in — and the admin console (the only place invites are minted) needs an
    admin to reach it. On an empty install we create the owner from
    OWNER_EMAIL / OWNER_PASSWORD. If those aren't set we fall back to the
    known demo owner so the deploy still works, but say so loudly.
    """
    if db.execute("SELECT COUNT(*) c FROM users").fetchone()["c"] > 0:
        return

    email = (os.environ.get("OWNER_EMAIL") or "admin@dreamteam.app").strip().lower()
    password = os.environ.get("OWNER_PASSWORD") or "dreamteam"
    name = (os.environ.get("OWNER_NAME") or "Daniel (Lead)").strip()

    if not os.environ.get("OWNER_PASSWORD"):
        print("[startup] WARNING: OWNER_PASSWORD not set — owner account uses the "
              "default demo password. Set it in Vercel before real use.", flush=True)

    insert_returning_id(
        "INSERT INTO users (name,email,password_hash,role) VALUES (%s,%s,%s,'admin')",
        (name, email, generate_password_hash(password)), db=db)
    db.commit()
    print(f"[startup] owner account created: {email}", flush=True)


def _bootstrap(attempts=3):
    import time

    if not DATABASE_URL:
        raise NoDatabase(
            "DATABASE_URL is not set. In Vercel open Storage → Create Database "
            "→ Neon, connect it to this project, then redeploy.")

    seed = os.environ.get("SEED", "1") != "0"
    last_exc = None
    for attempt in range(1, attempts + 1):
        try:
            db = psycopg.connect(DATABASE_URL, row_factory=dict_row)
            try:
                db.execute("SELECT pg_advisory_lock(%s)", (_BOOTSTRAP_LOCK_ID,))
                try:
                    for stmt in _split_sql(SCHEMA):
                        db.execute(stmt)
                    db.commit()
                    migrate(db)
                    ensure_owner(db)
                    if seed and db.execute(
                            "SELECT COUNT(*) c FROM users").fetchone()["c"] == 0:
                        seed_demo(db)
                    db.commit()
                finally:
                    db.execute("SELECT pg_advisory_unlock(%s)", (_BOOTSTRAP_LOCK_ID,))
            finally:
                db.close()
            print(f"[startup] schema ready (attempt {attempt})", flush=True)
            return None
        except Exception as exc:
            last_exc = exc
            print(f"[startup] attempt {attempt}/{attempts} failed: {exc}", flush=True)
            time.sleep(1.5 * attempt)

    print(f"[startup] FATAL: could not prepare database: {last_exc}", flush=True)
    print("[startup] Set DATABASE_URL (Vercel → Storage → Neon) and redeploy.", flush=True)
    return last_exc


# NEVER raise during import on a serverless platform. An exception here makes
# Vercel return a bare FUNCTION_INVOCATION_FAILED with no traceback and no
# usable log, which tells you nothing. Instead we keep the failure, boot the
# app anyway, and surface the reason on /healthz and on every page.
BOOT_ERROR = None
try:
    _FAILED = _bootstrap()
    if _FAILED is not None:
        BOOT_ERROR = _FAILED
except Exception as exc:
    BOOT_ERROR = exc
    print(f"[startup] FATAL: {exc}", flush=True)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False)
