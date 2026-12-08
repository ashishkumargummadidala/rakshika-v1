import os, sys, tempfile, time, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as A

PW = "correct-horse-1"


class Base(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.tmp = tempfile.mkdtemp()
        self.app = A.create_app({
            "TESTING": True, "SECRET_KEY": "t", "DATABASE": os.path.join(self.tmp, "t.db"),
            "SMS_SENDER": lambda cfg, to, body: (self.sent.append((to, body)) or ("sent", ""))})

    def client(self):
        c = self.app.test_client()
        c.csrf = c.get("/api/me").json["csrf"]
        return c

    def call(self, c, method, path, data=None, csrf=True):
        h = {"X-CSRF-Token": c.csrf} if csrf else {}
        return getattr(c, method)(path, json=data, headers=h)

    def user(self, name="alice", contacts=1):
        c = self.client()
        r = self.call(c, "post", "/api/register", {"username": name, "password": PW, "adult": True, "agree": True})
        self.assertEqual(r.status_code, 201, r.json)
        c.csrf = r.json["csrf"]
        for i in range(contacts):
            r = self.call(c, "post", "/api/contacts", {"name": f"C{i}", "phone": f"+91987654321{i}", "consent": True})
            self.assertEqual(r.status_code, 200, r.json)
        return c


class Auth(Base):
    def test_register_validation(self):
        c = self.client()
        ok = {"username": "ok_name", "password": PW, "adult": True, "agree": True}
        for patch in ({"username": "ab"}, {"username": "Bad Name!"}, {"password": "short"},
                      {"password": "ok_name"}, {"adult": False}, {"agree": False}, {"adult": None}):
            self.assertEqual(self.call(c, "post", "/api/register", {**ok, **patch}).status_code, 400, patch)

    def test_duplicate_username(self):
        self.user("alice")
        r = self.call(self.client(), "post", "/api/register", {"username": "ALICE", "password": PW, "adult": True, "agree": True})
        self.assertEqual(r.status_code, 409)

    def test_csrf_required(self):
        c = self.client()
        r = self.call(c, "post", "/api/register", {"username": "bob_1", "password": PW, "adult": True, "agree": True}, csrf=False)
        self.assertEqual(r.status_code, 403)

    def test_login_rate_limit_and_hash(self):
        self.user("alice")
        c = self.client()
        for _ in range(5):
            self.assertEqual(self.call(c, "post", "/api/login", {"username": "alice", "password": "nope-nope-nope"}).status_code, 401)
        self.assertEqual(self.call(c, "post", "/api/login", {"username": "alice", "password": PW}).status_code, 429)
        import sqlite3
        h = sqlite3.connect(self.app.config["DATABASE"]).execute("SELECT pw_hash FROM users").fetchone()[0]
        self.assertTrue(h.startswith(("scrypt:", "pbkdf2:")) and PW not in h)

    def test_login_persists_and_logout(self):
        self.user("alice")
        c = self.client()
        old = c.csrf
        r = self.call(c, "post", "/api/login", {"username": "alice", "password": PW})
        self.assertEqual(r.status_code, 200)
        c.csrf = r.json["csrf"]
        self.assertNotEqual(old, c.csrf)  # token rotates on login
        self.assertEqual(c.get("/api/me").json["user"], "alice")  # survives a "refresh"
        self.assertEqual(self.call(c, "post", "/api/logout").status_code, 200)
        self.assertIsNone(c.get("/api/me").json["user"])

    def test_unauthenticated_blocked(self):
        c = self.client()
        for p in ("/api/contacts", "/api/incidents", "/api/timer", "/api/export"):
            self.assertEqual(c.get(p).status_code, 401, p)
        self.assertEqual(self.call(c, "post", "/api/sos", {}).status_code, 401)


class Contacts(Base):
    def test_validation_and_limit(self):
        c = self.user(contacts=0)
        post = lambda d: self.call(c, "post", "/api/contacts", d).status_code
        self.assertEqual(post({"name": "x", "phone": "9876543210", "consent": True}), 400)  # no country code
        self.assertEqual(post({"name": "x", "phone": "+919876543210"}), 400)  # no consent
        self.assertEqual(post({"name": "", "phone": "+919876543210", "consent": True}), 400)
        for i in range(5):
            self.assertEqual(post({"name": "x", "phone": f"+91987654321{i}", "consent": True}), 200)
        self.assertEqual(post({"name": "x", "phone": "+919876543219", "consent": True}), 400)

    def test_isolation_between_users(self):
        a, b = self.user("alice"), self.user("bobby")
        cid = a.get("/api/contacts").json["contacts"][0]["id"]
        self.call(b, "delete", f"/api/contacts/{cid}")
        self.assertEqual(len(a.get("/api/contacts").json["contacts"]), 1)
        self.assertEqual(b.get("/api/contacts").json["contacts"][0]["name"], "C0")  # not alice's data leaking


class Sos(Base):
    def test_sos_sends_with_location(self):
        c = self.user(contacts=2)
        r = self.call(c, "post", "/api/sos", {"lat": 12.9716, "lng": 77.5946, "accuracy": 20.4}).json
        self.assertEqual((r["delivered"], r["total"]), (2, 2))
        self.assertIn("maps.google.com/?q=12.971600,77.594600", self.sent[0][1])
        self.assertEqual(len(self.sent), 2)

    def test_sos_without_location_never_invents_one(self):
        c = self.user()
        self.call(c, "post", "/api/sos", {})
        self.assertIn("Location: not available", self.sent[0][1])
        self.assertNotIn("28.6139", self.sent[0][1])  # old New Delhi fallback is gone

    def test_sos_reports_failure_honestly(self):
        self.app.config["SMS_SENDER"] = lambda *a: ("not_configured", "SMS provider is not configured on this server")
        c = self.user(contacts=2)
        r = self.call(c, "post", "/api/sos", {"lat": 1, "lng": 2}).json
        self.assertEqual(r["delivered"], 0)
        self.assertEqual(len(r["contacts"]), 2)  # client needs these for the SMS-app fallback
        self.assertEqual(c.get("/api/incidents").json["incidents"][0]["delivered"], 0)

    def test_bad_location_rejected(self):
        c = self.user()
        for d in ({"lat": 999, "lng": 0}, {"lat": "x", "lng": 0}, {"lat": 1}, {"lat": float("nan"), "lng": 0}):
            self.assertEqual(self.call(c, "post", "/api/sos", d).status_code, 400, d)

    def test_message_sanitised_and_rate_limited(self):
        c = self.user()
        self.call(c, "post", "/api/sos", {"message": "hi\r\nFrom: someone-else" + "x" * 500})
        self.assertEqual(self.sent[0][1].count("From:"), 2)  # injected newline neutralised (one is ours, one is flattened text)
        self.assertLess(len(self.sent[0][1]), 400)
        for _ in range(9):
            self.call(c, "post", "/api/sos", {})
        self.assertEqual(self.call(c, "post", "/api/sos", {}).status_code, 429)


class Timer(Base):
    def test_expired_timer_alerts_once(self):
        c = self.user()
        self.call(c, "post", "/api/timer", {"minutes": 5, "lat": 10, "lng": 20})
        A.process_expired(self.app)
        self.assertEqual(self.sent, [])  # not expired yet
        import sqlite3
        k = sqlite3.connect(self.app.config["DATABASE"]); k.execute("UPDATE checkins SET deadline=?", (time.time() - 1,)); k.commit()
        A.process_expired(self.app); A.process_expired(self.app)
        self.assertEqual(len(self.sent), 1)  # second call must not double-send
        t = c.get("/api/timer").json["timer"]
        self.assertEqual(t["status"], "expired")
        self.assertIn("delivered to 1 of 1", t["outcome"])

    def test_safe_cancels(self):
        c = self.user()
        self.call(c, "post", "/api/timer", {"minutes": 5})
        self.call(c, "post", "/api/timer/safe")
        import sqlite3
        k = sqlite3.connect(self.app.config["DATABASE"]); k.execute("UPDATE checkins SET deadline=?", (time.time() - 1,)); k.commit()
        A.process_expired(self.app)
        self.assertEqual(self.sent, [])

    def test_timer_bounds(self):
        c = self.user()
        for m in (0, 241, "x", None):
            self.assertEqual(self.call(c, "post", "/api/timer", {"minutes": m}).status_code, 400, m)


class Account(Base):
    def test_export_and_delete_removes_everything(self):
        c = self.user()
        self.call(c, "post", "/api/sos", {"lat": 1, "lng": 2})
        self.call(c, "post", "/api/timer", {"minutes": 5})
        self.assertEqual(len(c.get("/api/export").json["incidents"]), 1)
        self.assertEqual(self.call(c, "post", "/api/account/delete", {"password": "wrong-wrong-1"}).status_code, 403)
        self.assertEqual(self.call(c, "post", "/api/account/delete", {"password": PW}).status_code, 200)
        import sqlite3
        k = sqlite3.connect(self.app.config["DATABASE"])
        for t in ("users", "contacts", "incidents", "checkins"):
            self.assertEqual(k.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0], 0, t)

    def test_headers_and_pages(self):
        c = self.client()
        r = c.get("/")
        self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")
        self.assertNotIn("unsafe-inline", r.headers["Content-Security-Policy"])
        for p in ("/privacy", "/terms", "/sw.js", "/manifest.webmanifest"):
            self.assertEqual(c.get(p).status_code, 200, p)


if __name__ == "__main__":
    unittest.main()
