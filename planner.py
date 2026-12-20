"""Daily growth plan validation."""
from urllib.parse import urlsplit

KIND_META = {
    "book": {"label": "Book reading", "icon": "📖", "order": 1},
    "video": {"label": "Video", "icon": "🎬", "order": 7},
    "audio": {"label": "Audio", "icon": "🎧", "order": 2},
    "activity": {"label": "Activity", "icon": "✅", "order": 3},
    "bible": {"label": "Bible reading", "icon": "📜", "order": 4},
    "prayer": {"label": "Prayer", "icon": "🙏", "order": 5},
    "meditation": {"label": "Meditation", "icon": "🌿", "order": 6},
}


def validate_days(days, count):
    if not isinstance(days, list) or not 1 <= len(days) == count <= 366:
        raise ValueError("Check the plan dates and number of days.")
    for day in days:
        if not isinstance(day, dict) or not isinstance(day.get("tasks"), list):
            raise ValueError("Each day needs a task list.")
        if not isinstance(day.get("question"), str) or len(day["question"]) > 500:
            raise ValueError("Check the daily reflection question.")
        if len(day["tasks"]) > 20:
            raise ValueError("Use up to 20 activities per day.")
        for task in day["tasks"]:
            if not isinstance(task, dict) or task.get("kind") not in tuple(KIND_META):
                raise ValueError("Choose a valid activity type.")
            task.setdefault("source", "")
            for field, limit in (("source", 300), ("title", 200), ("note", 1000), ("url", 2048)):
                if not isinstance(task.get(field), str) or len(task[field]) > limit:
                    raise ValueError("Check the activity details.")
                task[field] = task[field].strip()
            if not task["title"]:
                raise ValueError("Give every activity a title.")
            if task["url"]:
                link = urlsplit(task["url"])
                if link.scheme not in ("http", "https") or not link.hostname:
                    raise ValueError("Use a full HTTP or HTTPS link.")
    return days
