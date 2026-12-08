"""Rakshika - personal safety web app (Flask + SQLite, installable as a phone PWA)."""
import base64, hmac, math, os, re, secrets, sqlite3, threading, time
import urllib.error, urllib.parse, urllib.request
from datetime import timedelta
from functools import wraps

from flask import Flask, g, jsonify, render_template, request, send_from_directory, session
from werkzeug.security import check_password_hash, generate_password_hash

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, pw_hash TEXT NOT NULL, created INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS contacts(
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  name TEXT NOT NULL, phone TEXT NOT NULL, relation TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS incidents(
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  kind TEXT NOT NULL, title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', location TEXT NOT NULL DEFAULT '',
  lat REAL, lng REAL, accuracy REAL, delivered INTEGER, total INTEGER,
  resolved INTEGER NOT NULL DEFAULT 0, created INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS checkins(
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  deadline REAL NOT NULL, lat REAL, lng REAL, accuracy REAL,
  status TEXT NOT NULL DEFAULT 'active', outcome TEXT NOT NULL DEFAULT '', created INTEGER NOT NULL);
"""
USERNAME = re.compile(r"^[a-z0-9_]{3,30}$")
PHONE = re.compile(r"^\+[1-9]\d{7,14}$")
MAX_CONTACTS = 5
DEFAULT_SOS = "I need help. Please call me or contact emergency services."

_hits, _lock = {}, threading.Lock()  # shortcut: per-process memory, move to a shared store if you run several workers


def too_many(key, limit, window):
    now = time.time()
    with _lock:
        q = _hits[key] = [t for t in _hits.get(key, []) if now - t < window]
        return len(q) >= limit


def hit(key):
    with _lock:
        _hits.setdefault(key, []).append(time.time())


def connect(path):
    c = sqlite3.connect(path, timeout=10)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    return c


def twilio_send(cfg, to, body):
    """Returns (status, detail); status is sent | failed | not_configured. Never raises."""
    sid, tok, frm = cfg.get("TWILIO_SID"), cfg.get("TWILIO_AUTH_TOKEN"), cfg.get("TWILIO_FROM")
    if not (sid and tok and frm):
        return "not_configured", "SMS provider is not configured on this server"
    if frm.startswith("whatsapp:"):
        to = "whatsapp:" + to
    req = urllib.request.Request(
        f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json",
        data=urllib.parse.urlencode({"To": to, "From": frm, "Body": body}).encode(),
    )
    req.add_header("Authorization", "Basic " + base64.b64encode(f"{sid}:{tok}".encode()).decode())
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return ("sent", "") if r.status in (200, 201) else ("failed", f"provider returned HTTP {r.status}")
    except urllib.error.HTTPError as e:
        return "failed", f"provider rejected the message (HTTP {e.code})"
    except Exception:
        return "failed", "could not reach the SMS provider"


def clean(v, n):
    return re.sub(r"[\x00-\x1f\x7f]", " ", str(v or "")).strip()[:n]


def read_fix(d):
    """(lat, lng, accuracy) from a request body; (None,)*3 if absent; ValueError if malformed."""
    lat, lng, acc = d.get("lat"), d.get("lng"), d.get("accuracy")
    if lat is None and lng is None:
        return None, None, None
    try:
        lat, lng = float(lat), float(lng)
        acc = None if acc is None else float(acc)
    except (TypeError, ValueError):
        raise ValueError("Invalid location")
    if not (math.isfinite(lat) and math.isfinite(lng) and -90 <= lat <= 90 and -180 <= lng <= 180):
        raise ValueError("Invalid location")
    if acc is not None and not (math.isfinite(acc) and acc >= 0):
        acc = None
    return lat, lng, acc


def alert_body(message, username, lat, lng, acc):
    loc = (f"https://maps.google.com/?q={lat:.6f},{lng:.6f}" + (f" (accuracy about {int(acc)} m)" if acc is not None else "")
           if lat is not None else "not available")
    return f"{message}\nFrom: {username}\nLocation: {loc}\nTime: {time.strftime('%H:%M', time.gmtime())} UTC"


def dispatch(app, conn, user_id, username, kind, title, message, lat, lng, acc):
    """Try to text every trusted contact, log an incident, return honest per-contact results."""
    contacts = conn.execute("SELECT name, phone FROM contacts WHERE user_id=?", (user_id,)).fetchall()
    body = alert_body(message, username, lat, lng, acc)
    results = []
    for c in contacts:
        status, detail = app.config["SMS_SENDER"](app.config, c["phone"], body)
        results.append({"name": c["name"], "status": status, "detail": detail})
    delivered = sum(r["status"] == "sent" for r in results)
    cur = conn.execute(
        "INSERT INTO incidents(user_id,kind,title,description,lat,lng,accuracy,delivered,total,created)"
        " VALUES(?,?,?,?,?,?,?,?,?,?)",
        (user_id, kind, title, body, lat, lng, acc, delivered, len(results), int(time.time())))
    conn.commit()
    return {"incident_id": cur.lastrowid, "delivered": delivered, "total": len(results), "results": results,
            "body": body, "contacts": [{"name": c["name"], "phone": c["phone"]} for c in contacts]}


def process_expired(app):
    """Send the alert for every timer whose deadline has passed. Safe to call from several workers."""
    conn = connect(app.config["DATABASE"])
    try:
        rows = conn.execute(
            "SELECT c.id, c.user_id, c.lat, c.lng, c.accuracy, u.username FROM checkins c JOIN users u ON u.id=c.user_id"
            " WHERE c.status='active' AND c.deadline<=?", (time.time(),)).fetchall()
        for r in rows:
            # shortcut: claim-then-send, so a crash mid-send loses that alert; add a retry state if that matters
            if conn.execute("UPDATE checkins SET status='expired' WHERE id=? AND status='active'", (r["id"],)).rowcount != 1:
                continue
            conn.commit()
            res = dispatch(app, conn, r["user_id"], r["username"], "timer", "Safety timer expired",
                           "My safety timer ran out and I did not check in. Please try to reach me.",
                           r["lat"], r["lng"], r["accuracy"])
            if res["total"] == 0:
                outcome = "No alert sent: you have no trusted contacts."
            elif res["delivered"] == 0:
                outcome = "Alert could not be delivered to any contact. It is logged in your Log tab."
            else:
                outcome = f"Alert delivered to {res['delivered']} of {res['total']} contacts."
            conn.execute("UPDATE checkins SET outcome=? WHERE id=?", (outcome, r["id"]))
            conn.commit()
    finally:
        conn.close()


def create_app(test_config=None):
    app = Flask(__name__)
    os.makedirs(app.instance_path, exist_ok=True)
    app.config.update(
        DATABASE=os.environ.get("DATABASE") or os.path.join(app.instance_path, "rakshika.db"),
        TWILIO_SID=os.environ.get("TWILIO_SID"), TWILIO_AUTH_TOKEN=os.environ.get("TWILIO_AUTH_TOKEN"),
        TWILIO_FROM=os.environ.get("TWILIO_FROM"),
        OPERATOR_NAME=os.environ.get("OPERATOR_NAME"), SUPPORT_EMAIL=os.environ.get("SUPPORT_EMAIL"),
        OPERATOR_ADDRESS=os.environ.get("OPERATOR_ADDRESS"),
        SMS_SENDER=twilio_send, RUN_WORKER=True, MAX_CONTENT_LENGTH=16 * 1024,
        SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "0") == "1",
        PERMANENT_SESSION_LIFETIME=timedelta(days=30),
    )
    app.config.update(test_config or {})
    if not app.config.get("SECRET_KEY"):
        key = os.environ.get("SECRET_KEY")
        path = os.path.join(app.instance_path, "secret_key")
        if not key:
            if not os.path.exists(path):
                with open(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600), "w") as f:
                    f.write(secrets.token_hex(32))
            key = open(path).read().strip()
        app.config["SECRET_KEY"] = key
    if os.environ.get("TRUST_PROXY") == "1":
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)

    with connect(app.config["DATABASE"]) as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript(SCHEMA)
    _hits.clear()
    dummy_hash = generate_password_hash("not-a-real-password")

    def db():
        if "db" not in g:
            g.db = connect(app.config["DATABASE"])
        return g.db

    @app.teardown_appcontext
    def close_db(_):
        c = g.pop("db", None)
        if c:
            c.close()

    def err(msg, code=400):
        return jsonify(error=msg), code

    def body():
        d = request.get_json(silent=True)
        return d if isinstance(d, dict) else {}

    def auth(f):
        @wraps(f)
        def wrapper(*a, **kw):
            uid = session.get("uid")
            g.user = db().execute("SELECT id, username FROM users WHERE id=?", (uid,)).fetchone() if uid else None
            return f(*a, **kw) if g.user else err("Please sign in", 401)
        return wrapper

    def sms_enabled():
        return all(app.config.get(k) for k in ("TWILIO_SID", "TWILIO_AUTH_TOKEN", "TWILIO_FROM"))

    # ---- security ---------------------------------------------------------------------------
    @app.before_request
    def csrf_guard():
        if request.path.startswith("/api/") and request.method not in ("GET", "HEAD"):
            tok = session.get("csrf", "")
            if not tok or not hmac.compare_digest(tok.encode(), request.headers.get("X-CSRF-Token", "").encode()):
                return err("Session expired, reload the page", 403)

    @app.after_request
    def headers(r):
        r.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; "
            "frame-ancestors 'none'; form-action 'self'; object-src 'none'")
        r.headers["X-Content-Type-Options"] = "nosniff"
        r.headers["Referrer-Policy"] = "no-referrer"
        r.headers["Permissions-Policy"] = "geolocation=(self), microphone=(self), camera=()"
        if app.config["SESSION_COOKIE_SECURE"]:
            r.headers["Strict-Transport-Security"] = "max-age=31536000"
        if request.path.startswith("/api/") or request.path in ("/", "/sw.js"):
            r.headers["Cache-Control"] = "no-store" if request.path.startswith("/api/") else "no-cache"
        return r

    # ---- pages ------------------------------------------------------------------------------
    @app.get("/")
    def index():
        return send_from_directory(app.static_folder, "index.html")

    @app.get("/sw.js")
    def sw():
        return send_from_directory(app.static_folder, "sw.js", mimetype="text/javascript")

    @app.get("/manifest.webmanifest")
    def manifest():
        return send_from_directory(app.static_folder, "manifest.webmanifest", mimetype="application/manifest+json")

    @app.get("/privacy")
    def privacy():
        return render_template("privacy.html", cfg=app.config)

    @app.get("/terms")
    def terms():
        return render_template("terms.html", cfg=app.config)

    # ---- auth -------------------------------------------------------------------------------
    @app.get("/api/me")
    def me():
        session.setdefault("csrf", secrets.token_urlsafe(24))
        uid = session.get("uid")
        u = db().execute("SELECT username FROM users WHERE id=?", (uid,)).fetchone() if uid else None
        return jsonify(user=u["username"] if u else None, csrf=session["csrf"], sms_enabled=sms_enabled())

    def start_session(uid):
        session.clear()
        session.permanent = True
        session["uid"], session["csrf"] = uid, secrets.token_urlsafe(24)

    @app.post("/api/register")
    def register():
        d = body()
        u, p = clean(d.get("username"), 30).lower(), str(d.get("password") or "")
        if not USERNAME.match(u):
            return err("Username must be 3-30 characters: letters, digits or underscore")
        if not 10 <= len(p) <= 128 or p.lower() == u:
            return err("Password must be 10-128 characters and not your username")
        if d.get("adult") is not True or d.get("agree") is not True:
            return err("You must confirm you are 18 or older and accept the Terms and Privacy Policy")
        ip = request.remote_addr
        if too_many(("reg", ip), 10, 3600):
            return err("Too many sign-ups from this network, try later", 429)
        hit(("reg", ip))
        try:
            cur = db().execute("INSERT INTO users(username,pw_hash,created) VALUES(?,?,?)",
                               (u, generate_password_hash(p), int(time.time())))
            db().commit()
        except sqlite3.IntegrityError:
            return err("That username is taken", 409)
        start_session(cur.lastrowid)
        return jsonify(user=u, csrf=session["csrf"]), 201

    @app.post("/api/login")
    def login():
        d = body()
        u, p, ip = clean(d.get("username"), 30).lower(), str(d.get("password") or ""), request.remote_addr
        if too_many(("login", ip, u), 5, 900) or too_many(("loginip", ip), 30, 900):
            return err("Too many attempts, wait 15 minutes", 429)
        row = db().execute("SELECT id, pw_hash FROM users WHERE username=?", (u,)).fetchone()
        ok = check_password_hash(row["pw_hash"] if row else dummy_hash, p) and row
        if not ok:
            hit(("login", ip, u)); hit(("loginip", ip))
            return err("Wrong username or password", 401)
        start_session(row["id"])
        return jsonify(user=u, csrf=session["csrf"])

    @app.post("/api/logout")
    def logout():
        session.clear()
        session["csrf"] = secrets.token_urlsafe(24)
        return jsonify(csrf=session["csrf"])

    @app.post("/api/account/delete")
    @auth
    def delete_account():
        row = db().execute("SELECT pw_hash FROM users WHERE id=?", (g.user["id"],)).fetchone()
        if not check_password_hash(row["pw_hash"], str(body().get("password") or "")):
            return err("Wrong password", 403)
        db().execute("DELETE FROM users WHERE id=?", (g.user["id"],))  # cascades to every table
        db().commit()
        session.clear()
        session["csrf"] = secrets.token_urlsafe(24)
        return jsonify(ok=True, csrf=session["csrf"])

    @app.get("/api/export")
    @auth
    def export():
        q = lambda sql: [dict(r) for r in db().execute(sql, (g.user["id"],))]
        return jsonify(username=g.user["username"],
                       contacts=q("SELECT name,phone,relation FROM contacts WHERE user_id=?"),
                       incidents=q("SELECT kind,title,description,location,lat,lng,accuracy,delivered,total,resolved,created FROM incidents WHERE user_id=?"),
                       timers=q("SELECT deadline,lat,lng,status,outcome,created FROM checkins WHERE user_id=?"))

    # ---- contacts ---------------------------------------------------------------------------
    @app.get("/api/contacts")
    @auth
    def contacts_list():
        rows = db().execute("SELECT id,name,phone,relation FROM contacts WHERE user_id=? ORDER BY id", (g.user["id"],))
        return jsonify(contacts=[dict(r) for r in rows])

    @app.post("/api/contacts")
    @auth
    def contacts_add():
        d = body()
        name, rel = clean(d.get("name"), 60), clean(d.get("relation"), 30)
        phone = re.sub(r"[\s\-().]", "", str(d.get("phone") or ""))
        if not name:
            return err("Name is required")
        if not PHONE.match(phone):
            return err("Phone must include the country code, e.g. +919876543210")
        if d.get("consent") is not True:
            return err("Confirm this person knows and agrees to be your emergency contact")
        n = db().execute("SELECT COUNT(*) FROM contacts WHERE user_id=?", (g.user["id"],)).fetchone()[0]
        if n >= MAX_CONTACTS:
            return err(f"You can save at most {MAX_CONTACTS} contacts")
        db().execute("INSERT INTO contacts(user_id,name,phone,relation) VALUES(?,?,?,?)", (g.user["id"], name, phone, rel))
        db().commit()
        return contacts_list()

    @app.delete("/api/contacts/<int:cid>")
    @auth
    def contacts_del(cid):
        db().execute("DELETE FROM contacts WHERE id=? AND user_id=?", (cid, g.user["id"]))
        db().commit()
        return contacts_list()

    # ---- SOS --------------------------------------------------------------------------------
    @app.post("/api/sos")
    @auth
    def sos():
        d = body()
        try:
            lat, lng, acc = read_fix(d)
        except ValueError as e:
            return err(str(e))
        since = int(time.time()) - 3600
        if db().execute("SELECT COUNT(*) FROM incidents WHERE user_id=? AND kind='sos' AND created>?",
                        (g.user["id"], since)).fetchone()[0] >= 10:
            return err("SOS limit reached for this hour. Call 112 directly.", 429)
        msg = clean(d.get("message"), 200) or DEFAULT_SOS
        return jsonify(dispatch(app, db(), g.user["id"], g.user["username"], "sos", "SOS alert", msg, lat, lng, acc))

    # ---- safety timer -----------------------------------------------------------------------
    @app.get("/api/timer")
    @auth
    def timer_get():
        r = db().execute("SELECT status,deadline,outcome FROM checkins WHERE user_id=? ORDER BY id DESC LIMIT 1",
                         (g.user["id"],)).fetchone()
        return jsonify(timer=dict(r) if r else None, now=time.time())

    @app.post("/api/timer")
    @auth
    def timer_start():
        d = body()
        try:
            lat, lng, acc = read_fix(d)
            minutes = int(d.get("minutes"))
        except (ValueError, TypeError):
            return err("Invalid timer or location")
        if not 1 <= minutes <= 240:
            return err("Timer must be 1 to 240 minutes")
        db().execute("UPDATE checkins SET status='safe' WHERE user_id=? AND status='active'", (g.user["id"],))
        db().execute("INSERT INTO checkins(user_id,deadline,lat,lng,accuracy,created) VALUES(?,?,?,?,?,?)",
                     (g.user["id"], time.time() + minutes * 60, lat, lng, acc, int(time.time())))
        db().commit()
        return timer_get()

    @app.patch("/api/timer")
    @auth
    def timer_location():
        try:
            lat, lng, acc = read_fix(body())
        except ValueError as e:
            return err(str(e))
        if lat is not None:
            db().execute("UPDATE checkins SET lat=?,lng=?,accuracy=? WHERE user_id=? AND status='active'",
                         (lat, lng, acc, g.user["id"]))
            db().commit()
        return jsonify(ok=True)

    @app.post("/api/timer/safe")
    @auth
    def timer_safe():
        db().execute("UPDATE checkins SET status='safe' WHERE user_id=? AND status='active'", (g.user["id"],))
        db().commit()
        return timer_get()

    # ---- incident log -----------------------------------------------------------------------
    @app.get("/api/incidents")
    @auth
    def incidents_list():
        rows = db().execute("SELECT id,kind,title,description,location,lat,lng,delivered,total,resolved,created"
                            " FROM incidents WHERE user_id=? ORDER BY created DESC, id DESC LIMIT 100", (g.user["id"],))
        return jsonify(incidents=[dict(r) for r in rows])

    @app.post("/api/incidents")
    @auth
    def incidents_add():
        d = body()
        title = clean(d.get("title"), 120)
        if not title:
            return err("Title is required")
        db().execute("INSERT INTO incidents(user_id,kind,title,description,location,created) VALUES(?,?,?,?,?,?)",
                     (g.user["id"], "report", title, clean(d.get("description"), 2000), clean(d.get("location"), 200),
                      int(time.time())))
        db().commit()
        return incidents_list()

    @app.post("/api/incidents/<int:iid>/resolve")
    @auth
    def incidents_resolve(iid):
        db().execute("UPDATE incidents SET resolved=1 WHERE id=? AND user_id=?", (iid, g.user["id"]))
        db().commit()
        return incidents_list()

    @app.delete("/api/incidents/<int:iid>")
    @auth
    def incidents_del(iid):
        db().execute("DELETE FROM incidents WHERE id=? AND user_id=?", (iid, g.user["id"]))
        db().commit()
        return incidents_list()

    # ---- background timer worker ------------------------------------------------------------
    if app.config["RUN_WORKER"] and not app.testing:
        def loop():
            while True:
                try:
                    process_expired(app)
                except Exception as e:  # keep the worker alive
                    app.logger.error("timer worker error: %s", type(e).__name__)
                time.sleep(15)
        threading.Thread(target=loop, daemon=True, name="timer-worker").start()

    return app


if __name__ == "__main__":
    create_app().run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
