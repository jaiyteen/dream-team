"""Plan calendar and reporting. Dates use the same server calendar as daily reviews."""
from datetime import date, timedelta
from urllib.parse import urlencode


def timeline(db, user_id, plan_id=None):
    """One row per assigned day with activities or a custom reflection."""
    rows = db.execute("""
        WITH assigned AS (
          SELECT a.user_id,p.id, p.title, p.end_date, a.assigned_at::date AS joined,
                 coalesce(nullif(p.start_date,'')::date,a.assigned_at::date) AS start
          FROM assignments a JOIN plans p ON p.id=a.plan_id
          JOIN users u ON u.id=a.user_id AND u.active=1
          WHERE (%s::int IS NULL OR a.user_id=%s) AND p.status='active'
            AND (%s::int IS NULL OR p.id=%s)
        ), days AS (
          SELECT i.plan_id, coalesce(i.day,i.week,1) AS day FROM items i JOIN assigned a ON a.id=i.plan_id
          UNION SELECT q.plan_id,q.day FROM daily_questions q JOIN assigned a ON a.id=q.plan_id
        ), ticks AS (
          SELECT a.user_id,i.plan_id,coalesce(i.day,i.week,1) AS day,count(*) AS total,
                 count(*) FILTER (WHERE t.done=1) AS done,
                 max(t.completed_at::date) FILTER (WHERE t.done=1) AS last_tick
          FROM items i JOIN assigned a ON a.id=i.plan_id
          LEFT JOIN progress t ON t.item_id=i.id AND t.user_id=a.user_id
          GROUP BY 1,2,3
        ), reflections AS (
          SELECT r.user_id,r.plan_id,r.day,min(r.created_at::date) AS submitted
          FROM reviews r JOIN assigned a ON a.id=r.plan_id
          WHERE r.user_id=a.user_id AND r.day IS NOT NULL
            AND r.wins ~ '[^[:space:]]' AND r.application ~ '[^[:space:]]'
            AND r.challenges ~ '[^[:space:]]'  GROUP BY 1,2,3
        )
        SELECT a.user_id,a.id AS plan_id,a.title,d.day,a.start+d.day-1 AS due,
               coalesce(t.total,0) AS total,coalesce(t.done,0) AS done,t.last_tick,r.submitted
        FROM days d JOIN assigned a ON a.id=d.plan_id
        LEFT JOIN ticks t ON t.plan_id=d.plan_id AND t.day=d.day AND t.user_id=a.user_id
        LEFT JOIN reflections r ON r.plan_id=d.plan_id AND r.day=d.day AND r.user_id=a.user_id
        WHERE a.start+d.day-1 BETWEEN a.joined AND least(current_date, nullif(a.end_date,'')::date)
        ORDER BY due DESC, a.id DESC
    """, (user_id, user_id, plan_id, plan_id)).fetchall()
    for row in rows:
        row["status"] = completion(row, date.today())
    return rows


def completion(row, today):
    if row["submitted"] and row["done"] == row["total"]:
        finished = max(row["last_tick"] or row["submitted"], row["submitted"])
        return "Late" if finished > row["due"] else "On time"
    return "Missed" if row["due"] < today else "Pending"


def on_time_streak(rows, today):
    # A pending day does not break yesterday's streak. Rest days are neutral.
    streak = 0
    for row in rows:
        if row["due"] == today and row["status"] == "Pending":
            continue
        if row["status"] != "On time":
            break
        streak += 1
    return streak


def report(db, member, plan_id, wording):
    today = date.today()
    rows = timeline(db, member["id"], plan_id)
    week = [r for r in rows if (today - r["due"]).days < 7]
    current = rows[0] if rows and rows[0]["due"] == today else None
    state = "Rest day"
    reminder = None
    if current:
        state = "Completed" if current["status"] == "On time" else (
            "In progress" if current["done"] or current["submitted"] else "Not started")
        left = current["total"] - current["done"]
        todo = [str(left)+" "+wording("controls.activity" if left==1 else "controls.activities")] if left else []
        if not current["submitted"]:
            todo.append(wording("messages.your_daily_reflection"))
        if todo:
            remaining = (" "+wording("messages.and")+" ").join(todo)
            message = wording("messages.hi_name_you_have_remaining_left_today_on_d").replace(
                "{name}", member["name"].split()[0]).replace("{remaining}", remaining)
            reminder = "https://wa.me/?" + urlencode({"text": message})
    recent = [r for r in rows if (today - r["due"]).days in (1, 2)]
    inactive = len(recent) == 2 and not any(
        d and d >= today - timedelta(days=2)
        for r in rows for d in (r["last_tick"], r["submitted"]))
    return dict(member=member, current=current, state=state, reminder=reminder,
                inactive=inactive, streak=on_time_streak(rows, today), week=week,
                timely=sum(r["status"] == "On time" for r in week),
                late=sum(r["status"] == "Late" for r in week),
                reviews=sum(bool(r["submitted"]) for r in week))


def duplicate(db, plan):
    items = db.execute("SELECT * FROM items WHERE plan_id=%s ORDER BY position,id", (plan["id"],)).fetchall()
    prompts = db.execute("SELECT * FROM daily_questions WHERE plan_id=%s", (plan["id"],)).fetchall()
    size = max([1] + [i["day"] or i["week"] or 1 for i in items] + [q["day"] for q in prompts])
    if plan["start_date"] and plan["end_date"]:
        size = max(size, (date.fromisoformat(plan["end_date"]) - date.fromisoformat(plan["start_date"])).days + 1)
    if size > 366:
        raise ValueError("Plans longer than 366 days cannot be copied.")
    days = [dict(question="", tasks=[]) for _ in range(size)]
    for q in prompts:
        days[q["day"]-1]["question"] = q["question"]
    for item in items:
        day = item["day"] or item["week"] or 1
        days[day-1]["tasks"].append({key: item[key] or "" for key in ("kind","title","source","note","url")})
    return dict(plan=plan, days=days)
