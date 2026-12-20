import unittest

from planner import validate_days


class PlannerTest(unittest.TestCase):
    def setUp(self):
        self.task = dict(kind="prayer", title="Pray for 30 minutes", note="", url="")
        self.day = dict(question="Who needs encouragement?", tasks=[self.task])

    def test_manual_rest_day(self):
        days = [self.day, dict(question="", tasks=[])]
        self.assertEqual(validate_days(days, 2), days)

    def test_video(self):
        self.task.update(kind="video",title="Watch",url="https://example.org/leadership.mp4")
        self.assertEqual(validate_days([self.day],1)[0]["tasks"][0]["kind"],"video")

    def test_invalid_schedule(self):
        for days in ([], [self.day] * 2, [{"question": "", "tasks": [None]}]):
            with self.subTest(days=days), self.assertRaises(ValueError):
                validate_days(days, 1)

    def test_invalid_activity(self):
        for key, value in (("kind", "other"), ("url", "javascript:void(0)"), ("title", " ")):
            self.day["tasks"] = [{**self.task, key: value}]
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_days([self.day], 1)
