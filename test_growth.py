"""Use a disposable PostgreSQL database in TEST_DATABASE_URL for the route tests."""
import json
import os
import secrets
import unittest
from datetime import date, timedelta
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from growth import completion, on_time_streak


class CalendarTests(unittest.TestCase):
    def test_status_and_streak(self):
        today = date.today()
        yesterday = today - timedelta(days=1)
        row = dict(due=yesterday, submitted=None, total=2, done=2, last_tick=yesterday)
        self.assertEqual(completion(row, today), "Missed")
        row["submitted"] = today
        self.assertEqual(completion(row, today), "Late")
        row["submitted"] = yesterday
        self.assertEqual(completion(row, today), "On time")
        rows = [dict(due=today, status="Pending"), dict(due=yesterday, status="On time"),
                dict(due=yesterday-timedelta(days=2), status="Late")]
        self.assertEqual(on_time_streak(rows, today), 1)


@unittest.skipUnless(os.getenv("TEST_DATABASE_URL"), "Requires a disposable PostgreSQL database")
class GrowthFlow(unittest.TestCase):
    def setUp(self):
        import psycopg
        from psycopg.conninfo import make_conninfo
        from psycopg import sql
        schema = "growth_" + secrets.token_hex(8)
        self.db = psycopg.connect(os.environ["TEST_DATABASE_URL"], autocommit=True)
        self.addCleanup(self.db.close)
        name = sql.Identifier(schema)
        self.db.execute(sql.SQL("CREATE SCHEMA {}").format(name))
        self.addCleanup(self.db.execute, sql.SQL("DROP SCHEMA {} CASCADE").format(name))
        self.db.execute(sql.SQL("SET search_path TO {}").format(name))
        url = make_conninfo(os.environ["TEST_DATABASE_URL"], options="-c search_path="+schema)
        env = patch.dict(os.environ, DATABASE_URL=url, SEED="0", DEMO_LOGIN="0")
        env.start()
        self.addCleanup(env.stop)
        import app
        self.assertEqual(app.DATABASE_URL, url)
        self.assertIsNone(app.BOOT_ERROR)
        self.owner = app.app.test_client()
        self.member = app.app.test_client()
        self.other = app.app.test_client()
        with self.owner.session_transaction() as session:
            session["user_id"] = 1

    def test_launch(self):
        db = self.db
        today = date.today()
        task = dict(kind="prayer", title="Pray for 30 minutes", url="", note="")
        day = dict(question="What changed?", tasks=[task])
        for name, start in [("Current",today-timedelta(days=2)),("Future",today+timedelta(days=4))]:
            result = self.owner.post("/admin/plans/new", data=dict(
                title=name, start_date=start.isoformat(), end_date=(start+timedelta(days=3)).isoformat(),
                schedule=json.dumps([day]*4)))
            self.assertEqual(result.status_code, 302)
        for client, name in [(self.member,"Grace"), (self.other,"Ruth")]:
            email = name.lower()+"@example.org"
            self.owner.post("/admin/invites", data={"email":email})
            token = db.execute("SELECT token FROM invites WHERE email=%s",(email,)).fetchone()[0]
            self.assertEqual(client.get("/join/"+token).status_code,200)
            client.post("/register",data=dict(name=name,email=email,invite=token,password="test-only"))
            self.assertEqual(client.get("/join/"+token).status_code,410)
            self.assertIn(b"Current",client.get("/dashboard").data)
            for path in ("/dashboard","/review","/history","/plan","/team"):
                self.assertNotIn(b"Future",client.get(path).data)
        self.assertEqual(self.member.post("/toggle",json={"item_id":1}).status_code,403)
        db.execute("UPDATE assignments SET assigned_at=(current_date-2)::text WHERE user_id=2")
        report = self.owner.get("/admin/accountability").data
        self.assertIn(b"Inactive",report)
        self.assertIn(b"wa.me",report)
        self.assertIn(b"Missed",self.member.get("/history").data)
        self.assertEqual(self.member.post("/toggle",json={"item_id":5}).status_code,403)
        self.assertEqual(self.member.post("/toggle",json={"item_id":4}).status_code,403)
        self.assertEqual(self.member.post("/toggle",json={"item_id":1}).status_code,200)
        data = dict(plan_id=1, wins="Private revelation", challenges="Time")
        self.member.post("/day/1/review",data=data)
        self.assertEqual(db.execute("SELECT count(*) FROM reviews").fetchone()[0],0)
        data["application"]="Listen"
        for _ in range(2):
            self.member.post("/day/1/review",data=data)
        self.assertEqual(db.execute("SELECT count(*) FROM reviews").fetchone()[0],1)
        self.assertIn(b"Late",self.member.get("/history").data)
        self.assertIn(b"Late",self.owner.get("/admin/accountability").data)
        self.owner.post("/admin/feedback/1",data={"feedback":"Keep going"})
        self.other.post("/admin/feedback/1",data={"feedback":"Bad"})
        self.assertIn(b"Keep going",self.member.get("/review").data)
        self.assertNotIn(b"Keep going",self.other.get("/review").data)
        self.assertNotIn(b"Grace",self.other.get("/team").data)
        self.assertEqual(self.member.post("/growth",data=dict(action="announcement",text="No")).status_code,403)
        self.owner.post("/growth",data=dict(action="announcement",text="Team update"))
        self.assertIn(b"Team update",self.other.get("/dashboard").data)
        self.owner.post("/growth",data=dict(action="resource",text="Sermon",url="https://example.org"))
        self.assertIn(b"Sermon",self.other.get("/growth").data)
        self.member.post("/growth",data=dict(action="goal",text="My secret goal"))
        self.assertNotIn(b"My secret goal",self.other.get("/growth").data)
        recovery = self.owner.post("/admin/members/2/reset-password")
        token = parse_qs(urlsplit(recovery.location).query)["reset"][0]
        self.member.get("/logout")
        self.assertEqual(self.member.get("/reset/"+token).status_code,200)
        self.member.post("/reset/"+token,data=dict(password="test-new",password2="test-new"))
        self.assertEqual(self.member.get("/reset/"+token).status_code,410)
        self.member.post("/login",data=dict(email="grace@example.org",password="test-new"))
        self.assertIn(b"Private revelation",self.member.get("/review").data)
        # Site wording and plan content are independent of submitted member answers.
        key = "dashboard.what_did_you_learn_today"
        self.assertEqual(self.member.post("/admin/copy", data={key:"Changed"}).status_code,302)
        self.assertNotIn(b"Changed", self.member.get("/dashboard").data)
        self.assertIn(key.encode(), self.owner.get("/admin/copy").data)
        self.owner.post("/admin/copy", data={key:"New <question>", "landing.login_note":"<img src=x>"})
        self.assertIn(b"New &lt;question&gt;",self.member.get("/dashboard").data)
        self.assertNotIn(b"<img src=x>",self.owner.application.test_client().get("/").data)
        self.owner.post("/admin/copy", data={key:"What did you learn today?"})
        self.assertIsNone(db.execute("SELECT key FROM copy WHERE key=%s",(key,)).fetchone())
        self.owner.post("/admin/plans/1/wording", data={"title":"Revised","prompt_3":"Reflect on this"})
        self.owner.post("/admin/plans/1/wording", data={"title":"New activity","item":3})
        page = self.member.get("/dashboard").data
        for phrase in (b"Reflect on this", b"New activity", b"Revised"):
            self.assertIn(phrase,page)
        self.assertIn(b"Private revelation",self.member.get("/review").data)
        # The visual editor is owner-only. Preview data never comes from a mentee.
        from visual_editor import PREVIEWS
        self.assertNotIn(b'data-word=',self.member.get("/dashboard").data)
        for page in PREVIEWS:
            preview = self.owner.get("/admin/preview/"+page)
            self.assertEqual(preview.status_code,200)
            self.assertIn(b'id="pencil"',preview.data)
            self.assertNotIn(b"Private revelation",preview.data)
            self.assertEqual(self.member.get("/admin/preview/"+page).status_code,302)
        edits = {key:dict(before="What did you learn today?",value="What surprised you?"),
                 "plan_title:1":dict(before="Revised",value="New name")}
        self.assertEqual(self.member.post("/admin/wording",json=edits).status_code,302)
        self.assertEqual(self.owner.post("/admin/wording",json=edits).status_code,200)
        page = self.member.get("/dashboard").data
        self.assertIn(b"What surprised you?",page)
        self.assertIn(b"New name",page)
        edits["plan_title:1"] = dict(before="New name",value="Conflicted")
        self.assertEqual(self.owner.post("/admin/wording",json=edits).status_code,409)
        self.assertNotIn(b"Conflicted",self.member.get("/dashboard").data)
        self.assertEqual(self.owner.post("/admin/wording",json={"reviews:1":edits[key]}).status_code,400)
        self.assertEqual(self.owner.post("/admin/wording",json=edits,
                         headers={"Sec-Fetch-Site":"cross-site"}).status_code,403)
        # A manual legacy check-in, a journal entry and a tick cannot replace the review.
        self.assertEqual(self.member.post("/checkin").status_code,404)
        db.execute("INSERT INTO checkins(user_id,day) VALUES(2,current_date::text)")
        self.member.post("/review",data=dict(plan_id=1,week=1,wins="Journal only"))
        self.member.post("/toggle",json={"item_id":3})
        badge = b'class="done-badge"'
        self.assertNotIn(badge,self.member.get("/team").data)
        self.assertIn(b"<b>0</b><span",self.owner.get("/team").data)
        self.member.post("/day/3/review",data=dict(data,application="  "))
        self.assertNotIn(badge,self.member.get("/team").data)
        self.member.post("/day/3/review",data=data)
        self.assertIn(badge,self.member.get("/team").data)
        self.assertIn(b"<b>1</b><span",self.owner.get("/team").data)
        self.member.post("/toggle",json={"item_id":3})
        self.assertNotIn(badge,self.member.get("/team").data)
        self.assertTrue(self.owner.get("/updates").json["progress"][1])
        self.assertEqual(self.owner.get("/admin/accountability").status_code,200)
        self.assertFalse(self.owner.get("/updates").json["progress"][1])

        self.owner.post("/messages?peer=2",data={"body":"Private encouragement"})
        self.owner.post("/messages?peer=2",data={"body":"Second message"})
        self.assertEqual(self.member.get("/updates").json["messages"][1:], [True,2])
        self.assertRegex(self.member.get("/dashboard").data, rb'id="unread-count"[^>]*>2</b>')
        self.assertNotIn("messages",self.other.get("/updates").json)
        self.assertEqual(self.other.get("/messages?peer=2").status_code,403)
        self.assertEqual(self.other.post("/messages?peer=2",data={"body":"Hi"}).status_code,403)
        self.assertNotIn(b"Private encouragement",self.other.get("/messages").data)
        self.assertIn(b"Private encouragement",self.member.get("/messages").data)
        self.assertEqual(self.member.get("/updates").json["messages"][1:], [False,0])
        self.member.post("/messages?peer=1",data={"body":"Thank you"})
        self.assertIn(b"Thank you",self.owner.get("/messages?peer=2").data)
        self.assertNotIn(b"Thank you",self.owner.get("/messages?peer=3").data)
        self.assertTrue(self.member.get("/updates").json["posts"][1])
        self.member.get("/growth")
        self.assertFalse(self.member.get("/updates").json["posts"][1])

        from io import BytesIO
        from PIL import Image
        for client in (self.owner,self.member):
            photo = BytesIO()
            Image.new("RGB",(40,30)).save(photo,"PNG")
            photo.seek(0)
            client.post("/settings",data=dict(name="Test Profile",photo=(photo,"file.png")))
            self.assertIn(b"Test Profile",client.get("/settings").data)
        self.assertEqual(self.other.get("/photos/2").status_code,404)
        self.assertEqual(self.member.get("/photos/1").mimetype,"image/jpeg")
        self.assertEqual(self.owner.get("/photos/2").mimetype,"image/jpeg")
        self.member.post("/settings",data=dict(name="Bad",photo=(BytesIO(b"bad"),"file.png")))
        self.assertIn(b"Test Profile",self.member.get("/settings").data)
        self.member.post("/settings",data=dict(name="Grace",remove="on"))
        self.assertEqual(self.owner.get("/photos/2").status_code,404)
        db.execute("UPDATE plans SET start_date=current_date::text WHERE id=2")
        self.assertIn(b"Future",self.member.get("/dashboard").data)
        self.check_offline()
        self.check_push()

    def check_offline(self):
        def headers():
            return {"X-Owner":"2","X-Operation":secrets.token_hex(16)}
        db=self.db
        self.assertEqual(self.member.get("/dashboard").headers["X-Offline-Owner"],"2")
        self.assertNotIn("X-Offline-Owner",self.member.get("/dashboard?t=private").headers)
        self.assertNotIn("X-Offline-Owner",self.owner.get("/admin").headers)
        self.owner.post("/messages?peer=2",data={"body":"Keep unread"})
        self.member.get("/messages",headers={"X-Snapshot":"1"})
        self.assertEqual(self.member.get("/updates").json["messages"][2],1)
        key=headers()
        for _ in range(2):
            self.assertTrue(self.member.post("/messages?peer=1",headers=key,
                                             data={"body":"Sent once"}).json["saved"])
        self.assertEqual(db.execute("SELECT count(*) FROM direct_messages WHERE body='Sent once'").fetchone()[0],1)
        self.assertEqual(self.other.post("/messages?peer=1",headers=key,data={"body":"Wrong"}).status_code,401)
        for path,data in [("/review",dict(plan_id=1,wins="Journal retry")),
                          ("/growth",dict(action="goal",text="Goal retry"))]:
            key=headers()
            for _ in range(2):
                self.assertTrue(self.member.post(path,headers=key,data=data).json["saved"])
        self.assertEqual(db.execute("SELECT count(*) FROM reviews WHERE wins='Journal retry'").fetchone()[0],1)
        self.assertEqual(db.execute("SELECT count(*) FROM goals WHERE title='Goal retry'").fetchone()[0],1)
        for _ in range(2):
            self.assertEqual(self.member.post("/toggle",headers=headers(),
                json={"item_id":3,"done":1}).json["done"],1)
        self.member.post("/toggle",headers=headers(),json={"item_id":3,"done":0})
        # The same offline edit must not overwrite a more recent answer.
        data=dict(plan_id=1,revision=0,wins="Phone",application="Learn",challenges="Time")
        key=headers()
        reply=self.member.post("/day/3/review",headers=key,data=data)
        self.assertEqual(reply.status_code,409)
        self.assertNotEqual(reply.json["current"]["wins"],"Phone")
        data["revision"]=reply.json["revision"]
        for _ in range(2):
            self.assertTrue(self.member.post("/day/3/review",headers=key,data=data).json["saved"])
        self.assertEqual(db.execute("SELECT revision FROM reviews WHERE wins='Phone'").fetchone()[0],
                         data["revision"]+1)


    def check_push(self):
        import phone_push
        import requests
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        import base64
        public = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
            serialization.Encoding.X962,serialization.PublicFormat.UncompressedPoint)
        device = dict(endpoint="https://web.push.apple.com/demo",
                      keys=dict(p256dh=base64.urlsafe_b64encode(public).decode().rstrip("="),
                                auth=secrets.token_urlsafe(16)),
                      topics=list(phone_push.TOPICS))
        self.assertEqual(self.member.post("/phone",json=dict(device,endpoint="https://example.org")).status_code,400)
        self.assertEqual(self.member.post("/phone",json=device).status_code,200)
        self.assertIn(b'data-active="yes"',self.member.get("/settings").data)
        response = requests.Response()
        response.status_code = 201
        response._content = b""
        with patch.object(phone_push.PushSession,"post",return_value=response) as post:
            self.owner.post("/messages?peer=3",data=dict(body="Different recipient"))
            self.assertFalse(post.called)
            self.owner.post("/messages?peer=2",data=dict(body="Private message"))
            self.assertEqual(post.call_count,1)
            self.assertNotIn(b"Private message",post.call_args.kwargs["data"])
            self.owner.post("/growth",data=dict(action="announcement",text="New announcement"))
            self.assertEqual(post.call_count,2)
            with patch.dict(os.environ,CRON_SECRET="test"):
                cron = "/cron/reminders"
                headers = {"Authorization":"Bearer test"}
                self.assertEqual(self.owner.get(cron).status_code,401)
                for _ in range(2):
                    self.assertEqual(self.owner.get(cron,headers=headers).status_code,204)
                self.assertEqual(post.call_count,3)
                self.db.execute("UPDATE push_devices SET reminded=NULL")
                self.db.execute("UPDATE plans SET status='archived'")
                self.owner.get(cron,headers=headers)
                self.assertEqual(post.call_count,3)
            self.member.post("/phone",json=dict(device,topics=["messages"]))
            self.owner.post("/growth",data=dict(action="announcement",text="Muted"))
            self.assertEqual(post.call_count,3)
            response.status_code = 410
            self.owner.post("/messages?peer=2",data=dict(body="Expired"))
            self.assertEqual(self.db.execute("SELECT count(*) FROM push_devices").fetchone()[0],0)
            self.member.post("/phone",json=device)
            self.member.post("/phone",json={"disable":True})
            self.assertEqual(self.db.execute("SELECT count(*) FROM push_devices").fetchone()[0],0)
            self.member.post("/phone",json=device)
            self.member.get("/logout")
            self.assertEqual(self.db.execute("SELECT count(*) FROM push_devices").fetchone()[0],0)
