"""Owner-only, request-local metadata for the wording shown on one screen."""
from datetime import date
from markupsafe import Markup

PREVIEWS = {
    "landing": "Sign in",
    "join": "Accept an invitation",
    "forgot": "Forgot password",
    "reset": "Reset password",
    "dashboard": "Today",
    "plan": "Full plan",
    "team": "Leaderboard",
    "review": "Journal",
    "history": "Catch up",
    "hub": "Growth tools",
}


class PageWords:
    def __init__(self, owner, lookup, defaults, formatted, preview=False):
        self.preview = preview
        self.owner = owner
        self.lookup = lookup
        self.defaults = defaults
        self.formatted = formatted
        self.fields = {}

    def register(self, key):
        if self.owner:
            self.fields[key] = dict(value=self.lookup(key), default=self.defaults[key])
        return key

    def text(self, key, rich=False):
        value = self.formatted(key) if rich else self.lookup(key)
        if not self.owner:
            return value
        self.register(key)
        return Markup('<span data-word="{}">{}</span>').format(key, value)

    def content(self, kind, identifier, value, day=None):
        if not self.owner or self.preview or not identifier or not value:
            return value
        key = f"{kind}:{identifier}"
        if day is not None:
            key += f":{day}"
        scope = {
            "plans": "Changes this plan wherever it appears.",
            "items": "Changes this activity for everyone on this plan.",
            "daily_questions": "Changes this question alongside past and future answers.",
            "team_posts": "Changes this post for the whole team.",
        }
        table, _, limit = CONTENT_FIELDS[kind]
        self.fields[key] = dict(value=value, scope=scope[table], limit=limit)
        return Markup('<span data-word="{}">{}</span>').format(key, value)

    def status(self, value):
        key = "controls." + value.lower().replace(" ", "_")
        return self.text(key) if key in self.defaults else value

    def placeholder(self, key):
        result = Markup('placeholder="{}"').format(self.lookup(key))
        if self.owner:
            result += Markup(' data-word="{}"').format(self.register(key))
        return result

    def option(self, key):
        if self.owner:
            return Markup('data-option-word="{}"').format(self.register(key))
        return ""


def sample_page(page, kinds):
    """Render the real templates without impersonating or querying a member."""
    today = date.today()
    plan = dict(id=0, title="Servant leadership", subtitle="Leading by example",
                start_date=today.isoformat(), season_label="Growth plan")
    if page in ("landing", "join", "forgot", "reset"):
        return dict(valid=True, token="", plan=plan, email="leader@example.org", demo=False)
    tasks = [
        dict(id=1, kind="bible", title="Read Mark 1", done=1),
        dict(id=2, kind="prayer", title="Pray for your team", done=0),
    ]
    row = dict(due=today, day=1, plan_id=0, title=plan["title"], total=2, done=1,
               status="Pending", submitted=False)
    daily = dict(tasks=tasks, total=2, done=1, complete=False, has_review=False)
    return dict(
        user=dict(name="Grace Adeyemi", role="member"), kinds=kinds, plan=plan,
        today=dict(plan=plan, day=1, today=daily, strip=[dict(day=1, state="today")]),
        today_str=today.isoformat(), selected=row, length=7, days_left=6, streak=0,
        view=dict(plan=plan, pct=50, done=1, total=2, weeks={1:tasks},
                  by_kind={task["kind"]:dict(done=task["done"], total=1) for task in tasks}),
        available=[1], review_count=0, plans=[plan], entries=[], goals=[], posts=[],
        rows=[row], me=dict(logged_today=False,rank=2,pct=60,opt_in=True),
        data=dict(participants=5,total_members=5, today_logged=2, today_str=today.isoformat()),
    )


# These are the only database columns the pencil can change. Reviews, member
# accounts, goals and progress are deliberately outside this set.
CONTENT_FIELDS = {
    "plan_title": ("plans", "title", 4000),
    "plan_label": ("plans", "season_label", 4000),
    "plan_subtitle": ("plans", "subtitle", 4000),
    "plan_description": ("plans", "description", 4000),
    "activity_title": ("items", "title", 200),
    "activity_source": ("items", "source", 300),
    "activity_note": ("items", "note", 1000),
    "post": ("team_posts", "body", 2000),
    "question": ("daily_questions", "question", 500),
}


def content_target(key):
    kind, *parts = key.split(":")
    if kind not in CONTENT_FIELDS or len(parts) != (2 if kind == "question" else 1):
        return None
    if not all(part.isascii() and part.isdigit() and 0 < len(part) <= 10 for part in parts):
        return None
    return (kind, [int(part) for part in parts])


def update_content(db, target, before, value):
    from psycopg import sql
    kind, ids = target
    table, column, _ = CONTENT_FIELDS[kind]
    where = sql.SQL("plan_id=%s AND day=%s") if kind == "question" else sql.SQL("id=%s")
    statement = sql.SQL("UPDATE {} SET {}=%s WHERE {} AND {}=%s").format(
        sql.Identifier(table), sql.Identifier(column), where, sql.Identifier(column))
    return db.execute(statement, (value, *ids, before)).rowcount == 1
