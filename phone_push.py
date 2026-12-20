"""Device registration and delivery through browser Web Push services."""
import base64
import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from py_vapid import Vapid
from pywebpush import webpush, WebPushException
import requests

import growth

SCHEMA = """
CREATE TABLE IF NOT EXISTS push_identity (
    singleton BOOLEAN PRIMARY KEY CHECK(singleton),
    pem BYTEA NOT NULL
);
CREATE TABLE IF NOT EXISTS push_devices (
    endpoint TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    device TEXT UNIQUE NOT NULL,
    keys_json TEXT NOT NULL,
    topics TEXT[] NOT NULL,
    reminded DATE
);
CREATE INDEX IF NOT EXISTS push_owner ON push_devices(user_id);
"""
TOPICS = {
    "messages": ("New message", "Open Dream Team to read your private message.", "/messages"),
    "announcements": ("Team announcement", "A new announcement is ready in Tools.", "/growth"),
    "reminders": ("Daily growth plan", "Take a moment for today’s activities and review.", "/dashboard"),
}
# Only allow known browser push services. Never follow an endpoint redirect.
ENDPOINT = re.compile(
    r"https://(?:fcm\.googleapis\.com|(?:[a-z0-9-]+\.)?push\.apple\.com|"
    r"updates\.push\.services\.mozilla\.com|[a-z0-9.-]+\.notify\.windows\.com)/[!-~]+"
)


class PushSession(requests.Session):
    def request(self, *args, **kwargs):
        kwargs["allow_redirects"] = False
        return super().request(*args, **kwargs)


def identity(db):
    row = db.execute("SELECT pem FROM push_identity WHERE singleton").fetchone()
    if not row:
        key = Vapid()
        key.generate_keys()
        db.execute("INSERT INTO push_identity VALUES(true,%s) ON CONFLICT DO NOTHING",
                   (key.private_pem(),))
        db.commit()
        row = db.execute("SELECT pem FROM push_identity WHERE singleton").fetchone()
    return Vapid.from_pem(row["pem"])


def public_key(db):
    raw = identity(db).public_key.public_bytes(serialization.Encoding.X962,
                                                serialization.PublicFormat.UncompressedPoint)
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def validate(data):
    if not isinstance(data, dict):
        raise ValueError
    endpoint, keys, topics = data.get("endpoint"), data.get("keys"), data.get("topics")
    if not isinstance(endpoint, str) or len(endpoint)>2048 or not ENDPOINT.fullmatch(endpoint):
        raise ValueError
    if not isinstance(topics, list) or not topics or any(t not in TOPICS for t in topics):
        raise ValueError
    if not isinstance(keys, dict) or set(keys) != {"auth","p256dh"}:
        raise ValueError
    def decode(name, length):
        value = keys[name]
        if not isinstance(value,str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}",value):
            raise ValueError
        raw = base64.urlsafe_b64decode(value+"==")
        if len(raw)!=length:
            raise ValueError
        return raw
    decode("auth",16)
    ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(),decode("p256dh",65))
    return endpoint, json.dumps(keys), topics


def send(db, topic, recipient=None):
    """Claim reminders atomically so concurrent cron invocations cannot duplicate them."""
    if topic == "reminders":
        if not db.execute("SELECT 1 FROM push_devices WHERE 'reminders'=ANY(topics) LIMIT 1").fetchone():
            return
        pending = {d["user_id"] for d in growth.timeline(db,None) if d["status"]=="Pending"}
        rows = db.execute("""UPDATE push_devices SET reminded=current_date
            WHERE user_id=ANY(%s) AND 'reminders'=ANY(topics)
            AND reminded IS DISTINCT FROM current_date RETURNING *""", (list(pending),)).fetchall()
    else:
        rows = db.execute("""SELECT d.* FROM push_devices d JOIN users u ON u.id=d.user_id
            WHERE u.active=1 AND %s=ANY(d.topics) AND (u.id=%s OR (%s AND u.role='member'))""",
            (topic,recipient,topic=="announcements")).fetchall()
    if not rows:
        return
    key = identity(db)
    db.commit()
    title, body, path = TOPICS[topic]
    payload = json.dumps(dict(title=title,body=body,path=path,tag=topic))

    def deliver(row):
        try:
            with PushSession() as session:
                response = webpush(subscription_info=dict(endpoint=row["endpoint"],keys=json.loads(row["keys_json"])),
                    data=payload,vapid_private_key=key,requests_session=session,
                    vapid_claims={"sub":"https://dream-team-rose.vercel.app"},
                    timeout=4,ttl=14400 if topic=="reminders" else 86400)
                return response.status_code
        except WebPushException as exc:
            return getattr(exc.response,"status_code",0)
        except Exception:
            logging.warning("Push delivery failed for one device")
            return 0

    with ThreadPoolExecutor(max_workers=10) as pool:
        for row, code in zip(rows,pool.map(deliver,rows)):
            if code in (404,410):
                db.execute("DELETE FROM push_devices WHERE device=%s AND endpoint=%s",
                           (row["device"],row["endpoint"]))
            elif not 200 <= code < 300:
                logging.warning("Push service returned status %s",code)
                if topic=="reminders":
                    db.execute("UPDATE push_devices SET reminded=NULL WHERE device=%s",(row["device"],))
    db.commit()
