"""
web.py - the website. start.py runs it. The engine is a separate process: both share data/campus.db and data/.
Every page needs sign-in. Cameras, Rules, Settings and Users are only for the role "admin".
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from functools import wraps
from urllib.parse import quote, unquote, urlencode, urlsplit

import cv2
import numpy as np
from flask import (Flask, Response, abort, flash, g, jsonify, redirect, render_template, request,
                   send_from_directory, session, url_for)
from markupsafe import Markup
from werkzeug.security import check_password_hash, generate_password_hash

import accounts
import activity
import attendance
import byhand
import daily
import camera as cam
import classes
import database
import evidence
import far
import gate
import hidden
import joining
import leave
import notify
import onvif
import own_id
import permission
import mutes
import phone
import recorder
import rules as rulebook
import remote
import self_entry
import storage as store
import strangers
import traffic
import twin
import window
from flask.sessions import SecureCookieSessionInterface
from icons import ICONS

database.setup()
app = Flask(__name__)
_db = database.connect()
app.secret_key = database.get_setting(_db, "secret_key")
_db.close()
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_NAME="smartcampus",
                  PERMANENT_SESSION_LIFETIME=timedelta(hours=12), MAX_CONTENT_LENGTH=4 * 1024 * 1024)



class Sessions(SecureCookieSessionInterface):
    """The cookie of the public link (https, far.py) never travels without encryption."""
    def get_cookie_secure(self, _app):
        return bool(request.environ.get("campus.far"))


app.session_interface = Sessions()

REVIEWS = {"New": "New", "Checking": "Checking", "Real": "Confirmed", "False alarm": "False alarm"}
WAITING = "(review IN ('New', 'Checking') AND muted = 0)"      # what a person still has to look at
PAGE_SIZE = 20
MIN_PASSWORD = accounts.MIN_PASSWORD
failed_logins = {}                # email -> [count, blocked until]
search_result = {}                # address -> ONVIF service of the last search for cameras
last_watched = {}                 # camera id -> when somebody last looked at its live picture
default_password = {}             # password hash -> is it still the first one? (checking is slow, so remember it)


# ---------------------------------------------------------------- helpers
def db():
    if "db" not in g:
        g.db = database.connect()
    return g.db


@app.teardown_appcontext
def close_db(_error):
    connection = g.pop("db", None)
    if connection is not None:
        connection.close()


def setting(key):
    if "settings" not in g:
        g.settings = database.all_settings(db())
    return g.settings.get(key)


def parse_time(text):
    try:
        return datetime.strptime(text or "", database.TIME_FORMAT)
    except ValueError:
        return None


def day_name(moment):
    if moment.date() == date.today():
        return "Today"
    if moment.date() == date.today() - timedelta(days=1):
        return "Yesterday"
    return f"{moment.day} {moment:%b %Y}"


@app.template_filter("when")
def when(text, seconds=True):
    moment = parse_time(text)
    return f"{day_name(moment)}, {moment:%H:%M:%S}" if moment and seconds else f"{day_name(moment)}, {moment:%H:%M}" if moment else "Not known"


@app.template_filter("full")
def full(text):
    """For paper: never "Today"."""
    moment = parse_time(text)
    return f"{moment.day} {moment:%B %Y}, {moment:%H:%M:%S}" if moment else "Not known"


@app.template_filter("clock")
def clock(text):
    moment = parse_time(text)
    return f"{moment:%H:%M:%S}" if moment else ""


@app.template_filter("upfirst")
def upfirst(text):
    """A capital letter at the start, the rest stays ("from 26 Dec" -> "From 26 Dec")."""
    return text[:1].upper() + text[1:]


@app.template_filter("epoch")
def epoch(text):
    moment = parse_time(text)
    return int(moment.timestamp()) if moment else 0


@app.template_filter("span")
def span(seconds):
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds} s"
    if seconds < 3600:
        return f"{seconds // 60} min {seconds % 60:02d} s"
    return f"{seconds // 3600} h {seconds % 3600 // 60:02d} min"


@app.template_filter("size")
def size(number):
    for unit in ("bytes", "KB", "MB"):
        if number < 1024:
            return f"{number:.0f} {unit}"
        number /= 1024
    return f"{number:.1f} GB"


def duration(row):
    start, end = parse_time(row["started_at"]), parse_time(row["ended_at"] or row["last_seen"])
    return (end - start).total_seconds() if start and end else 0


def icon(name):
    return Markup(f'<svg class="icon" viewBox="0 0 24 24" aria-hidden="true">{ICONS[name]}</svg>')


def picture_url(row):
    return url_for("media", name=row["snapshot"], v=f"{row['best_score']:.2f}-{row['times']}") if row["snapshot"] else None


def token():
    if "token" not in session:
        session["token"] = secrets.token_urlsafe(24)
    return session["token"]


def static_url(name):
    """The file time in the address: after a change the browser never shows the old file."""
    return url_for("static", filename=name, v=int(os.path.getmtime(os.path.join(app.static_folder, name))))


app.jinja_env.globals.update(icon=icon, token=token, picture_url=picture_url, duration=duration, REVIEWS=REVIEWS,
                             static_url=static_url, COURSES=classes.COURSES, YEARS=classes.YEARS, SHORTER=classes.SHORTER, POSTS=classes.POSTS, MANY=classes.MANY, GROUPS=classes.GROUPS, flat=classes.flat, RULES=rulebook.RULES, BY_HAND=rulebook.BY_HAND)


def wants_json():
    return request.path.startswith("/api/") or request.headers.get("X-Fetch") == "1"


def answer(ok, message, target=None, **more):
    """One reply for both kinds of form: sent by app.js (JSON) or by the browser itself (redirect)."""
    area, text = activity.AREAS.get(request.endpoint), g.get("activity", message if ok else "")      # g.activity: a better text than the message
    if area and text and g.get("user"):
        activity.add(db(), g.user["name"], area, text)
        db().commit()
    if wants_json():
        return jsonify(ok=ok, message=message, **more), 200 if ok else 400
    flash(message, "ok" if ok else "error")
    return redirect(target or url_for("dashboard"))


def changed():
    """Cameras, rules or settings changed: the engine reloads within 2 seconds."""
    database.bump(db())
    db().commit()


def number(text, low, high, default):
    try:
        return max(low, min(high, int(float(text))))
    except (TypeError, ValueError, OverflowError):
        return default


# ---------------------------------------------------------------- sign-in and safety
def stamp(user):
    """Changes with the password: a new password signs out every other browser."""
    return hashlib.sha256(user["password"].encode()).hexdigest()[:16]


# pages without the sign-in of security: for the phones of students and staff. Each of them checks for itself who it is
OPEN = ("login", "phone_admin", "phone_sign_in", "phone_home", "phone_leave", "phone_join", "phone_join_face", "phone_enter_code", "phone_enter", "phone_enter_photo",
        "phone_me_carry", "phone_me_carried", "phone_me", "phone_me_now", "phone_me_photo", "phone_me_edit", "phone_me_leave", "phone_me_phone", "phone_me_here",
        "phone_permission", "phone_permission_now", "phone_permission_ask", "phone_me_class", "phone_me_class_answer", "phone_me_class_missing")


@app.before_request
def guard():
    g.user = g.phone = None
    if request.endpoint in ("phone_enter_photo", "phone_join_face"):      # up to 130 small pictures of one short video
        request.max_content_length = 12 * 1024 * 1024
    g.far = bool(request.environ.get("campus.far"))               # through the public link: set by far.py only, no phone can write it
    endpoint = request.endpoint or ""
    g.office = remote.device(db(), request) if g.far and setting("relay_on") and remote.office_page(endpoint, request) else None      # a phone or computer an administrator has connected
    g.outside = g.far and not g.office or request.environ.get("SERVER_PORT") == str(phone.PORT)
    if g.outside and not g.far and request.remote_addr not in ("127.0.0.1", request.host.split(":")[0]):
        phone.seen["at"] = time.time()                            # a device that is not this computer: the network lets phones through
    if g.outside and request.path == "/" and setting("phone_on"):
        return redirect(url_for("phone_home") if request.cookies.get(phone.COOKIE) else url_for("phone_me") if request.cookies.get(own_id.COOKIE) else
                        url_for("phone_join") if setting("join_on") else url_for("phone_permission") if g.far else url_for("phone_enter"))      # only the address was typed
    if g.far and not g.office and endpoint == "login" and setting("relay_on") and setting("phone_on"):
        return redirect(url_for("phone_admin"))
    if g.outside and (not setting("phone_on") or endpoint != "static" and not endpoint.startswith("phone_")):
        return Response("Not found", 404, mimetype="text/plain")      # a phone in the network sees the pages of phone.py and nothing else
    if g.far and not g.office and (endpoint not in far.PAGES or not setting("relay_on")):      # from the internet still fewer: nobody enters from home
        return render_template("phone_note.html", title="This works only at the college", text="Your entry is made at the main gate. Show your ID card to security there, or connect the phone to the Wi-Fi of the college and scan the code on the screen."), 403
    if endpoint in ("static", "ping"):
        return None
    if g.outside:
        number_, _, key = request.cookies.get(phone.COOKIE, "").partition(".")
        g.phone = db().execute("SELECT * FROM phones WHERE id = ? AND active = 1", (int(number_) if number_.isdigit() and len(number_) < 12 else 0,)).fetchone()
        if g.phone and hmac.compare_digest(g.phone["key"].encode(), key.encode()):
            g.user = db().execute("SELECT * FROM users WHERE id = ? AND active = 1", (g.phone["user_id"],)).fetchone()
            if g.user and (g.user["role"] not in accounts.NEEDS_CARD or not accounts.still(db(), g.user, request)):      # an administrator never works on a phone
                g.user = g.phone = None
            if g.user and g.phone["used_at"][:16] != database.now()[:16]:
                db().execute("UPDATE phones SET used_at = ? WHERE id = ?", (database.now(), g.phone["id"]))
                db().commit()
        else:
            g.phone = None
    elif session.get("user"):
        user = db().execute("SELECT * FROM users WHERE id = ? AND active = 1", (session["user"],)).fetchone()
        if user and session.get("stamp") == stamp(user) and accounts.still(db(), user, request) and not (g.far and user["role"] != "admin"):
            g.user = user
            if g.office and g.office["used_at"][:13] != database.now()[:13]:
                db().execute("UPDATE devices SET used_at = ? WHERE id = ?", (database.now(), g.office["id"]))
                db().commit()
        else:
            session.clear()
    if request.method == "POST":
        sent = request.headers.get("X-Token") or request.form.get("token") or ""
        if not hmac.compare_digest(sent.encode(), session.get("token", "").encode()) or not sent:
            if wants_json():
                return jsonify(ok=False, message="This page is too old. Reload it and try again."), 400
            return render_template("error.html", code=400, title="This page is too old",
                                   text="It was open for too long, so nothing was changed. Open the page again and repeat the action."), 400
    if g.user is None and endpoint not in OPEN:
        if g.outside and not wants_json():
            return redirect(url_for("phone_home"))
        if wants_json() or request.endpoint in ("live_picture", "media"):
            return jsonify(ok=False, message="Sign in again."), 401
        return redirect(url_for("login", next=request.full_path.rstrip("?") if request.method == "GET" else None))
    if twin.COPY and endpoint in twin.NEEDS and (request.method == "POST" or endpoint in ("recordings_clip", "incident_evidence")):
        back = urlsplit(request.referrer or "")
        return answer(False, twin.NEEDS[endpoint], safe_next(back.path) if back.netloc == request.host else None)
    return None


def admin(view):
    @wraps(view)
    def inner(*args, **kwargs):
        if g.user["role"] != "admin":
            abort(403)
        return view(*args, **kwargs)
    return inner


@app.after_request
def headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["Content-Security-Policy"] = ("default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; style-src 'self' 'unsafe-inline'; "
                                                   "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
    if request.endpoint not in ("static", "media", "recording"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.context_processor
def common():
    if not g.get("user") or g.get("outside"):
        return {"copy": twin.COPY, "copy_since": twin.day_text, "far": bool(g.get("far")), "app_name": setting("app_name"), "college": setting("college"), "college_address": setting("college_address")}
    remind = False
    if g.user["role"] == "admin":
        first = db().execute("SELECT password FROM users WHERE email = ? AND active = 1", (database.FIRST_USERS[0][1],)).fetchone()
        if first:
            if first["password"] not in default_password:
                default_password[first["password"]] = check_password_hash(first["password"], database.FIRST_USERS[0][2])
            remind = default_password[first["password"]]
    return {"copy": twin.COPY, "copy_since": twin.day_text, "far": bool(g.get("far")), "app_name": setting("app_name"), "college": setting("college"), "college_address": setting("college_address"), "user": g.user, "is_admin": g.user["role"] == "admin",
            "remind_password": remind, "test_mode": setting("test_mode"), "first_state": state_data()}


@app.errorhandler(403)
@app.errorhandler(404)
@app.errorhandler(405)
@app.errorhandler(413)
@app.errorhandler(500)
def problem(error):
    texts = {403: ("Only for administrators", "Your account can watch cameras and review incidents. Ask an administrator to change cameras, rules or settings."),
             404: ("Not found", "This page or incident does not exist. It may have been deleted."),
             405: ("Not possible here", "Open the page from the menu and try again."),
             413: ("Too much data", "The form is too large. Shorten it and try again.")}
    code = getattr(error, "code", 500)
    if g.get("outside") and not wants_json():
        return render_template("phone_note.html", title="This did not work", text="Go back and try again. If it happens again, tell security."), code
    title, text = texts.get(code, ("Something went wrong", "The page could not be made. Try again. If it happens again, close the Smart Campus window and start it again."))
    if wants_json():
        return jsonify(ok=False, message=text), code
    return render_template("error.html", code=code, title=title, text=text), code


VERSION = window.version()          # of the files this program was started with


@app.get("/ping")
def ping():
    return Response(f"Smart Campus system {VERSION}", mimetype="text/plain")


def safe_next(target):
    target = target or ""
    return target if re.match(r"^/(?![/\\])[^\\\r\n]*$", target) and not target.startswith("/login") else url_for("dashboard")


@app.route("/login", methods=["GET", "POST"])
def login():
    if g.user:
        return redirect(url_for("dashboard"))
    error, email = None, ""
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()[:200]
        count, until = failed_logins.get(email, [0, 0])
        if until > time.time():
            error = f"Too many wrong tries. Wait {int(until - time.time()) + 1} seconds and try again."
        else:
            user = accounts.find(db(), email)
            right = bool(user) and check_password_hash(user["password"], request.form.get("password", ""))
            problem = (g.far and remote.refuse(user, request.form.get("password", "")) or accounts.refuse(db(), user, request)) if right else None
            if problem:
                failed_logins.pop(email, None)
                activity.add(db(), user["name"], "Sign-in", "Not opened: " + problem, warn=True)
                db().commit()
                return render_template("login.html", error=problem, email=email), 403
            if right:
                failed_logins.pop(email, None)
                session.clear()
                session.permanent = True
                session.update(user=user["id"], stamp=stamp(user))
                token()
                activity.add(db(), user["name"], "Sign-in", f"Signed in through the public link, {g.office['name']}." if g.office else "Signed in.")
                reply = redirect(safe_next(request.args.get("next")))
                accounts.bind(db(), user, request, reply, secure=g.far)
                db().commit()
                return reply
            if len(failed_logins) > 1000:
                failed_logins.clear()
            count += 1
            failed_logins[email] = [count % 5, time.time() + 60 if count >= 5 else 0]
            known = user or db().execute("SELECT name FROM users WHERE lower(email) = ?", (email,)).fetchone()      # an unknown text is not written: it can be a password in the wrong field
            activity.add(db(), known["name"] if known else "Unknown", "Sign-in", "Wrong password." if known else "Tried to sign in with an email or ID that has no account.", warn=True)
            db().commit()
            error = "The email, ID or password is wrong."
    return render_template("login.html", error=error, email=email), 401 if error else 200


@app.post("/logout")
def logout():
    activity.add(db(), g.user["name"], "Sign-in", "Signed out.")
    db().commit()
    session.clear()
    return redirect(url_for("login"))


@app.route("/account", methods=["GET", "POST"])
def account():
    if request.method == "POST":
        new = request.form.get("new", "")
        if not check_password_hash(g.user["password"], request.form.get("old", "")):
            return answer(False, "The current password is wrong. Nothing was changed.", url_for("account"))
        if len(new) < MIN_PASSWORD:
            return answer(False, f"Use at least {MIN_PASSWORD} characters for the new password.", url_for("account"))
        if new != request.form.get("again", ""):
            return answer(False, "The two new passwords are different. Type them again.", url_for("account"))
        password = generate_password_hash(new)
        db().execute("UPDATE users SET password = ? WHERE id = ?", (password, g.user["id"]))
        db().commit()
        session["stamp"] = stamp({"password": password})
        return answer(True, "Password changed. Other browsers were signed out.", url_for("account"))
    return render_template("account.html", card=db().execute("SELECT * FROM people WHERE id = ?", (g.user["person_id"] or 0,)).fetchone())


# ---------------------------------------------------------------- live state
def engine_state():
    if twin.COPY:
        return {"ok": False, "level": "bad", "text": "College computer is off"}
    age, text = time.time() - float(setting("engine_at") or 0), setting("engine_text") or ""
    if text.startswith("Loading") and age < 120:
        return {"ok": False, "level": "wait", "text": "AI is starting"}
    if age < 10:
        return {"ok": True, "level": "ok", "text": "AI is running"}
    return {"ok": False, "level": "bad", "text": "AI is not running"}


def camera_rows():
    """Cameras with the status the user should see (an old status means nothing when the engine is stopped)."""
    engine = engine_state()
    active = {r["camera_id"]: r for r in db().execute(
        "SELECT * FROM incidents WHERE state = 'active' AND review != 'False alarm' AND muted = 0 ORDER BY severity = 'High', id")} if engine["ok"] else {}
    result = []
    for row in db().execute("SELECT * FROM cameras ORDER BY code"):
        item = {k: row[k] for k in ("id", "code", "place", "role", "fps", "persons", "no_entry", "blurred", "seen_at", "is_on")}
        item["status"] = "off" if not row["is_on"] else ("starting" if row["status"] == "off" else row["status"]) if engine["ok"] else "waiting"
        item["seen"] = when(row["seen_at"]) if row["seen_at"] else ""
        item["webcam"] = row["link"].isdigit()
        hot = active.get(row["id"])
        item["alert"] = {"id": hot["id"], "title": hot["title"], "high": hot["severity"] == "High"} if hot else None
        result.append(item)
    return result


def brief(row):
    return {"id": row["id"], "title": row["title"], "severity": row["severity"], "code": row["camera_code"], "place": row["place"],
            "who": [r[0] for r in db().execute("SELECT p.name FROM incident_people i JOIN people p ON p.id = i.person_id WHERE i.incident_id = ? ORDER BY i.at LIMIT 3", (row["id"],))],
            "time": clock(row["started_at"]), "picture": picture_url(row), "test": bool(row["is_test"]), "by": row["by_user"], "url": url_for("incident", number_=row["id"])}


def state_data(since=None):
    today = date.today().strftime("%Y-%m-%d")
    counts = db().execute(
        f"SELECT COALESCE(SUM(is_test = 0 AND state = 'active' AND review != 'False alarm' AND muted = 0), 0) AS active, "
        f"COALESCE(SUM(is_test = 0 AND {WAITING}), 0) AS waiting, COALESCE(SUM(is_test = 0 AND started_at >= ?), 0) AS today, "
        "COALESCE(MAX(id), 0) AS last, COUNT(*) || '-' || COALESCE(SUM(times), 0) || '-' || COALESCE(SUM(state = 'active'), 0) || '-' || "
        "COALESCE(SUM(review = 'Real'), 0) || '-' || COALESCE(SUM(review = 'Checking'), 0) || '-' || COALESCE(SUM(review = 'New'), 0) || '-' || "
        "COALESCE(SUM(muted), 0) || '-' || COUNT(clip) || '-' || COUNT(snapshot) || '-' || COALESCE(ROUND(SUM(best_score), 1), 0) AS mark FROM incidents", (today,)).fetchone()
    notes = db().execute("SELECT (SELECT COUNT(*) || '-' || COALESCE(MAX(id), 0) FROM notes) || '-' || (SELECT COUNT(*) || '-' || COALESCE(MAX(id), 0) FROM mutes "
                         "WHERE until IS NULL OR until > ?)", (database.now(),)).fetchone()[0]
    fresh = [] if since is None else [brief(r) for r in db().execute("SELECT * FROM incidents WHERE id > ? AND muted = 0 ORDER BY id DESC LIMIT 3", (since,))]
    cameras, asked, home, joins = camera_rows(), leave.waiting(db()), permission.waiting_home(db()), joining.waiting(db())
    loud = db().execute("SELECT * FROM incidents WHERE severity = 'High' AND review = 'New' AND muted = 0 AND (last_seen >= ? OR rule = 'emergency' AND state = 'active') "
                        "ORDER BY rule = 'emergency' DESC, id DESC LIMIT 1",
                        ((datetime.now() - timedelta(seconds=60)).strftime(database.TIME_FORMAT),)).fetchone()
    return {"alarm": brief(loud) if loud else None, "now": time.time(), "engine": engine_state(), "cameras": cameras, "active": counts["active"], "waiting": counts["waiting"],
            "today": counts["today"], "last": counts["last"], "mark": f"{today}-{counts['mark']}-{notes}-{db().execute('SELECT COALESCE(MAX(id), 0) FROM gate_log').fetchone()[0]}-{strangers.mark(db())}-{len(joins)}.{joins[-1]['id'] if joins else 0}-{len(asked)}-{asked[-1]['id'] if asked else 0}-{len(home)}-{db().execute("SELECT COUNT(*) || '.' || COALESCE(MAX(decided_at), '') FROM absences").fetchone()[0]}", "fresh": fresh, "asked": len(asked), "home": len(home),
            "joins": len(joins), "online": sum(c["status"] == "online" for c in cameras), "on": sum(bool(c["is_on"]) for c in cameras)}


@app.get("/api/state")
def api_state():
    return jsonify(state_data(request.args.get("since", type=int)))


def watched(number_):
    """Tells the engine that somebody looks at this camera: it writes the live picture more often then."""
    if time.time() - last_watched.get(number_, 0) > 1 and os.path.exists(os.path.join(database.LIVE_DIR, f"{number_}.jpg")):
        last_watched[number_] = time.time()
        try:
            with open(os.path.join(database.LIVE_DIR, f"{number_}.want"), "w"):
                pass
        except OSError:
            pass


@app.get("/live/<int:number_>.jpg")
def live_picture(number_):
    watched(number_)
    path, mark = os.path.join(database.LIVE_DIR, f"{number_}.jpg"), ""
    try:
        mark = str(os.stat(path).st_mtime_ns)
        if mark == request.args.get("have"):                      # the browser has this one already
            return "", 204
        with open(path, "rb") as file:
            data = file.read()
        if g.far:                                                 # mobile data: a small picture
            picture = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
            scale = min(1.0, 800 / picture.shape[1])
            data = cv2.imencode(".jpg", cv2.resize(picture, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA), [cv2.IMWRITE_JPEG_QUALITY, 60])[1].tobytes()
    except (OSError, cv2.error, AttributeError):                  # not there, or half written
        data = b""
    return Response(data, mimetype="image/jpeg", headers={"X-Picture": mark}) if data else ("", 204)     # 204: no (new) picture at this moment, not an error


@app.get("/live/<int:number_>/photo.jpg")
def clean_picture(number_):
    """For the photo of a person: the newest picture without boxes and names. The engine writes it only while somebody asks."""
    watched(number_)
    path = os.path.join(database.LIVE_DIR, f"{number_}.clean.jpg")
    try:
        if os.path.exists(os.path.join(database.LIVE_DIR, f"{number_}.jpg")):
            with open(os.path.join(database.LIVE_DIR, f"{number_}.photo"), "w"):
                pass
        with open(path, "rb") as file:
            data = file.read() if time.time() - os.path.getmtime(path) < 3 else b""      # never an old picture: it could be somebody else
    except OSError:
        data = b""
    return Response(data, mimetype="image/jpeg") if data else ("", 204)


@app.get("/media/<path:name>")
def media(name):
    twin.fetch(name)
    return send_from_directory(database.MEDIA_DIR, name, conditional=True, max_age=3600)


# ---------------------------------------------------------------- dashboard and live
@app.get("/")
def dashboard():
    test = 1 if setting("test_mode") else 0
    attention = db().execute(
        f"SELECT * FROM incidents WHERE is_test <= ? AND ({WAITING} OR (state = 'active' AND review = 'Real' AND muted = 0)) "
        "ORDER BY state = 'active' DESC, severity = 'High' DESC, id DESC LIMIT 6", (test,)).fetchall()
    attention = attention[:max(3, sum(r["state"] == "active" for r in attention))]     # one row, so the timeline stays in view
    total = db().execute(f"SELECT COUNT(*) FROM incidents WHERE is_test <= ? AND ({WAITING} OR (state = 'active' AND review = 'Real' AND muted = 0))",
                         (test,)).fetchone()[0]
    start = datetime.combine(date.today(), datetime.min.time())
    marks = {}
    for row in db().execute("SELECT * FROM incidents WHERE is_test <= ? AND started_at >= ? ORDER BY id", (test, start.strftime(database.TIME_FORMAT))):
        begin = (parse_time(row["started_at"]) - start).total_seconds()
        kind = "false" if row["review"] == "False alarm" or row["muted"] and row["review"] != "Real" else "hot" if row["state"] == "active" and row["severity"] == "High" \
            else "wait" if row["review"] != "Real" else "real"
        marks.setdefault(row["camera_id"], []).append(
            {"row": row, "left": begin / 864, "width": max(0.0, duration(row)) / 864, "kind": kind})
    lines = [{"id": c["id"], "code": c["code"], "place": c["place"], "marks": marks.pop(c["id"], [])} for c in camera_rows()]
    for left in marks.values():                                  # a camera deleted today still had incidents
        first = left[0]["row"]
        lines.append({"id": 0, "code": first["camera_code"], "place": first["place"] if first["camera_id"] else "Other places", "marks": left})
    last = db().execute("SELECT started_at FROM incidents WHERE is_test <= ? ORDER BY id DESC LIMIT 1", (test,)).fetchone()
    tests = db().execute("SELECT COUNT(*) FROM incidents WHERE is_test = 1 AND started_at >= ?", (start.strftime(database.TIME_FORMAT),)).fetchone()[0]
    return render_template("_dashboard.html" if request.args.get("part") else "dashboard.html", attention=attention, total=total,
                           lines=lines, last=last, tests=tests, state=state_data(), blocked=mutes.load(db()), noisy=mutes.noisy(db(), test),
                           codes={c["id"]: c["code"] for c in db().execute("SELECT id, code FROM cameras")})


@app.get("/live")
def live():
    red = strangers.rows(db())
    return render_template("_no_entry.html" if request.args.get("part") else "live.html", cameras=sorted(camera_rows(), key=lambda c: not c["is_on"]), red=red[:12], more=len(red[12:]), gate_used=strangers.gate_used(db()))


# ---------------------------------------------------------------- incidents
def incident_filter(args):
    where, values, used = [], [], {}
    if args.get("review") == "waiting":
        where.append(WAITING)
        used["review"] = "waiting"
    elif args.get("review") in REVIEWS:
        where.append("review = ?")
        values.append(args["review"])
        used["review"] = args["review"]
    if args.get("rule") in rulebook.RULES or args.get("rule") in rulebook.BY_HAND:
        where.append("rule = ?")
        values.append(args["rule"])
        used["rule"] = args["rule"]
    if args.get("camera"):
        where.append("camera_code = ?")
        values.append(args["camera"])
        used["camera"] = args["camera"]
    for key, sign in (("from", ">="), ("to", "<")):
        try:
            day = datetime.strptime(args.get(key, ""), "%Y-%m-%d")
        except ValueError:
            continue
        used[key] = args[key]
        where.append(f"started_at {sign} ?")
        values.append((day + timedelta(days=key == "to")).strftime(database.TIME_FORMAT))
    show = args.get("test", "1" if setting("test_mode") else "0") == "1"      # in test mode every new incident is a test: show them
    if show != bool(setting("test_mode")):
        used["test"] = "1" if show else "0"
    if not show:
        where.append("is_test = 0")
    return " AND ".join(where) or "1", values, used


@app.get("/incidents")
def incidents():
    search = request.args.get("number", "").strip().lstrip("#")
    if search:
        if search.isdigit() and len(search) < 12 and db().execute("SELECT 1 FROM incidents WHERE id = ?", (int(search),)).fetchone():
            return redirect(url_for("incident", number_=int(search)))
        flash(f"There is no incident with number {search[:20]}.", "error")
        return redirect(url_for("incidents"))
    where, values, used = incident_filter(request.args)
    total = db().execute(f"SELECT COUNT(*) FROM incidents WHERE {where}", values).fetchone()[0]
    pages = max(1, -(-total // PAGE_SIZE))
    page = number(request.args.get("page"), 1, pages, 1)
    rows = db().execute(f"SELECT * FROM incidents WHERE {where} ORDER BY id DESC LIMIT ? OFFSET ?", values + [PAGE_SIZE, (page - 1) * PAGE_SIZE]).fetchall()
    codes = [r[0] for r in db().execute("SELECT code FROM cameras UNION SELECT camera_code FROM incidents WHERE camera_code IS NOT NULL ORDER BY 1")]
    return render_template("_incidents.html" if request.args.get("part") else "incidents.html", rows=rows, total=total, page=page, pages=pages,
                           who=names_in([r["id"] for r in rows]), used=used, query=urlencode(used), codes=codes, blocked=len(mutes.load(db())), show_test="is_test = 0" not in where,
                           hidden=0 if total else db().execute("SELECT COUNT(*) FROM incidents WHERE is_test = 1").fetchone()[0])


def names_in(numbers):
    """The names of the people in these incidents -> {incident: [names]}."""
    found = {}
    for r in db().execute(f"SELECT i.incident_id, p.name FROM incident_people i JOIN people p ON p.id = i.person_id WHERE i.incident_id IN ({','.join('?' * len(numbers))}) ORDER BY p.name", numbers):
        found.setdefault(r["incident_id"], []).append(r["name"])
    return found


def find_incident(number_):
    row = db().execute("SELECT * FROM incidents WHERE id = ?", (number_,)).fetchone()
    return row or abort(404)


def incident_data(number_):
    row = find_incident(number_)
    notes = db().execute("SELECT * FROM notes WHERE incident_id = ? ORDER BY id", (number_,)).fetchall()
    offset = epoch(row["started_at"]) - epoch(row["clip_start"]) if row["clip_start"] else 0
    there = db().execute("SELECT p.* FROM incident_people i JOIN people p ON p.id = i.person_id WHERE i.incident_id = ? ORDER BY p.name", (number_,)).fetchall()
    return {"there": there, "path": strangers.of_incident(db(), number_) if row["rule"] == "unverified" else [], "row": row, "notes": notes, "offset": max(0, offset), "advice": rulebook.advice(row["rule"], row["title"]),
            "blocked": mutes.find(mutes.load(db()), row["camera_id"], mutes.kind(row["rule"], row["title"]), database.now())}


@app.get("/incidents/<int:number_>")
def incident(number_):
    data = incident_data(number_)
    part = request.args.get("part")
    if part in ("head", "media", "facts"):
        return render_template(f"_incident_{part}.html", **data)
    test = data["row"]["is_test"]
    older = db().execute("SELECT MAX(id) FROM incidents WHERE id < ? AND is_test <= ?", (number_, test)).fetchone()[0]
    newer = db().execute("SELECT MIN(id) FROM incidents WHERE id > ? AND is_test <= ?", (number_, test)).fetchone()[0]
    row, film = data["row"], None
    began = parse_time(row["started_at"])
    if db().execute("SELECT 1 FROM films WHERE camera_id = ? AND start_at < ? AND end_at > ? LIMIT 1", (row["camera_id"], began.timestamp() + 5, began.timestamp() - 5)).fetchone():
        film = max(0, began.hour * 3600 + began.minute * 60 + began.second - 5)
    who = hidden.could_be(db(), row) if row["rule"] == "hidden" and not row["person_id"] else (0, [])
    was = db().execute("SELECT * FROM people WHERE id = ?", (row["person_id"],)).fetchone() if row["person_id"] else None
    return render_template("incident.html", today=database.now()[:10], older=older, newer=newer, film=film, inside=who[0], could_be=who[1], was=was, **data)


@app.get("/incidents/<int:number_>/print")
def incident_print(number_):
    return render_template("incident_print.html", printed=database.now(), **incident_data(number_))


@app.post("/incidents/<int:number_>/review")
def incident_review(number_):
    row, value = find_incident(number_), request.form.get("review")
    if value not in REVIEWS:
        abort(404)
    if value != row["review"]:
        db().execute("UPDATE incidents SET review = ?, reviewed_by = ? WHERE id = ?", (value, g.user["name"] if value != "New" else None, number_))
        if row["by_user"] and row["state"] == "active" and value in ("Real", "False alarm"):      # an emergency is over when a person has decided
            db().execute("UPDATE incidents SET state = 'ended', ended_at = ?, last_seen = ? WHERE id = ?", (database.now(), database.now(), number_))
        if row["rule"] == "unverified":                               # security has looked at this person: no red box and no alert any more (strangers.look), or again
            db().execute("UPDATE no_entry SET cleared = 0 WHERE incident_id = ? AND cleared IS NULL" if value == "False alarm" else
                         "UPDATE no_entry SET cleared = NULL WHERE incident_id = ? AND cleared = 0", (number_,))
        database.add_note(db(), number_, g.user["name"], f"Marked as {REVIEWS[value]}." if value != "New" else "Review cleared. Waiting for review again.")
        db().commit()
    return answer(True, f"Incident {number_} marked as {REVIEWS[value].lower()}.", url_for("incident", number_=number_))


@app.post("/incidents/<int:number_>/note")
def incident_note(number_):
    find_incident(number_)
    text = request.form.get("text", "").strip()[:2000]
    if not text:
        return answer(False, "Write something in the note first.", url_for("incident", number_=number_))
    database.add_note(db(), number_, g.user["name"], text)
    db().commit()
    return answer(True, "Note added.", url_for("incident", number_=number_))


@app.post("/incidents/<int:number_>/delete")
@admin
def incident_delete(number_):
    if find_incident(number_)["state"] == "active":
        return answer(False, "This incident is still active. Delete it after it has ended.", url_for("incident", number_=number_))
    database.delete_incident(db(), number_)
    db().commit()
    return answer(True, f"Incident {number_} and its files were deleted.", url_for("incidents"))


# ---------------------------------------------------------------- cameras
TYPES = {"auto": "Any brand, automatic", "cpplus": "CP Plus / Dahua", "hikvision": "Hikvision", "uniview": "Uniview", "tapo": "TP-Link Tapo", "reolink": "Reolink",
         "phone": "Phone (IP Webcam app)", "webcam": "Laptop or USB webcam", "other": "Other address"}
# brand -> (video address, main stream, sub stream, how a saved address is recognised)
PATHS = {"cpplus": ("cam/realmonitor?channel={n}&subtype={s}", "0", "1", r"cam/realmonitor\?channel=(\d+)&subtype=(\d)(?:&.*)?"),
         "hikvision": ("Streaming/Channels/{n}0{s}", "1", "2", r"Streaming/Channels/(\d+)0(\d)(?:\?.*)?"),
         "uniview": ("unicast/c{n}/s{s}/live", "0", "1", r"unicast/c(\d+)/s(\d)/live"),
         "reolink": ("h264Preview_{n:02d}_{s}", "main", "sub", r"h264Preview_(\d+)_(main|sub)"),
         "tapo": ("stream{s}", "1", "2", r"()stream([12])")}
MOST_WEBCAMS = 6


def describe(link):
    """A saved link -> the fields of the form. The password is never part of it."""
    data = {"type": "other", "host": "", "port": "554", "user": "", "channel": 1, "stream": "sub", "index": "0", "address": cam.hide_password(link),
            "has_password": False}
    if link.isdigit():
        return dict(data, type="webcam", index=link, address="")
    found = re.fullmatch(r"http://(?:([^:@/]*):([^@/]*)@)?([^/:@]+):(\d+)/video", link)
    if found:
        return dict(data, type="phone", user=unquote(found[1] or ""), has_password=bool(found[2]), host=found[3], port=found[4], address="")
    found = re.fullmatch(r"rtsp://([^:@/]*):([^@/]*)@([^/:@]+):(\d+)/(.*)", link)
    if found:
        base = dict(data, user=unquote(found[1]), has_password=bool(found[2]), host=found[3], port=found[4], address="")
        for kind, (_, main, _, pattern) in PATHS.items():
            parts = re.fullmatch(pattern, found[5])
            if parts:
                return dict(base, type=kind, channel=int(parts[1] or 1), stream="main" if parts[2] == main else "sub")
    data["has_password"] = ":***@" in data["address"]
    return data


def phone_login(link):
    found = re.match(r"http://([^:@/]*):([^@/]*)@", link or "")
    return (found[1], found[2]) if found else ("", "")


def saved_password(link):
    found = re.match(r"\w+://[^:/@]+:(.*)@", link or "")
    return found[1] if found else ""


def build_links(form, old="", count=1):
    """The form -> (list of links, error message). More than one link: several channels of one recorder."""
    kind, host = form.get("type"), form.get("host", "").strip()
    if kind == "webcam":
        index = form.get("index", "0")
        return ([index], None) if index in [str(i) for i in range(MOST_WEBCAMS)] else ([], "Choose a webcam from the list.")
    if kind == "other":
        address = form.get("address", "").strip()
        if ":***@" in address:
            address = address.replace(":***@", f":{saved_password(old)}@", 1)
        if not address:
            return [], "Enter the camera address."
        if cam.is_network(address):
            return [address], None
        path = address if os.path.isabs(address) else os.path.join(database.HERE, address)
        if address.isdigit() or not os.path.isfile(path):
            return [], "Use an address that starts with rtsp:// or http://, or the path of a video file on this computer."
        return [address], None
    if kind not in TYPES:
        return [], "Choose the camera type."
    if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.\-]*[A-Za-z0-9])?", host):
        return [], "Enter the IP address of the camera, for example 192.168.1.20."
    port = number(form.get("port"), 1, 65535, {"phone": 8080, "auto": 80}.get(kind, 554))
    if kind == "phone":
        link, error = phone_link(f"{host}:{port}", *(unquote(x) for x in phone_login(old)))       # the login of the app was written on the page Phones as cameras
        return ([link] if link else []), error
    user = form.get("user", "").strip()
    if not user:
        return [], "Enter the user name of the camera."
    channel, main = number(form.get("channel"), 1, 256, 1), form.get("stream") == "main"
    password = form.get("password") or unquote(saved_password(old))
    if kind == "auto":
        try:
            everything = onvif.connect(host, user, password, port, search_result.get(host))
        except onvif.CameraError as error:
            return [], str(error)
        chosen = everything[channel - 1:channel - 1 + count]
        return ([c["main" if main else "sub"]["uri"] for c in chosen], None) if chosen else ([], f"This device has only {len(everything)} channels.")
    path, first, second, _ = PATHS[kind]
    start = f"rtsp://{quote(user, safe='')}:{quote(password, safe='')}@{host}:{port}/"
    return [start + path.format(n=n, s=first if main else second) for n in range(channel, channel + count)], None


def build_link(form, old=""):
    links, error = build_links(form, old)
    return (links[0] if links else None), error


def next_code():
    used = [int(m[1]) for r in db().execute("SELECT code FROM cameras") if (m := re.fullmatch(r"CAM-(\d+)", r["code"]))]
    return f"CAM-{max(used, default=0) + 1:02d}"


ROLES = {"inside": "Inside the campus", "gate": "Main gate, people walk in", "exit": "Exit, people walk out"}


def insert_camera(code, place, link, role="inside", record=1):
    db().execute("INSERT INTO cameras (code, place, link, role, record, created_at) VALUES (?, ?, ?, ?, ?, ?)", (code, place, link, role, record, database.now()))


def host_of(link):
    try:
        return urlsplit(link).hostname if cam.is_network(link) else None
    except ValueError:
        return None


def find_camera(number_):
    return db().execute("SELECT * FROM cameras WHERE id = ?", (number_,)).fetchone() or abort(404)


@app.get("/cameras")
@admin
def cameras():
    links = {r["id"]: r["link"] for r in db().execute("SELECT id, link FROM cameras")}
    rows = camera_rows()
    for row in rows:
        info = describe(links[row["id"]])
        row["type"] = TYPES[info["type"]]
        row["address"] = f"Webcam {info['index']}" if info["type"] == "webcam" else info["host"] + (
            f", channel {info['channel']}" if info["type"] in PATHS and info["type"] != "tapo" else "") if info["host"] else info["address"]
    return render_template("cameras.html", rows=rows)


@app.route("/cameras/new", methods=["GET", "POST"])
@app.route("/cameras/<int:number_>", methods=["GET", "POST"])
@admin
def camera_edit(number_=None):
    row = find_camera(number_) if number_ else None
    if row:
        data = dict(describe(row["link"]), code=row["code"], place=row["place"], role=row["role"], record=row["record"])
    else:
        data = dict(describe(""), type="auto", code=next_code(), place="", address="", port="80", role="inside", record=1)
        if request.args.get("host"):                               # from the page "Find cameras"
            data.update(host=request.args["host"][:60], type="cpplus", port="554")
    error = None
    if request.method == "POST":
        code, place = request.form.get("code", "").strip()[:20], request.form.get("place", "").strip()[:60]
        role = request.form.get("role") if request.form.get("role") in ROLES else row["role"] if row else "inside"
        data["record"] = record = int(request.form.get("record") == "1")
        count = 1 if row else number(request.form.get("count"), 1, 64, 1)
        links, error = build_links(request.form, row["link"] if row else "", count)
        link = links[0] if links else ""
        if not code or not place:
            error = "Enter a code and a place, for example CAM-02 and Main gate."
        elif not error and db().execute("SELECT 1 FROM cameras WHERE code = ? COLLATE NOCASE AND id != ?", (code, number_ or 0)).fetchone():
            error = f"The code {code} is already used by another camera."
        elif not error and link.isdigit():
            other = db().execute("SELECT code FROM cameras WHERE link = ? AND id != ?", (link, number_ or 0)).fetchone()
            error = f"Webcam {link} is already used by {other['code']}. Windows allows one use at a time." if other else None
        elif not error and not row and (other := db().execute("SELECT code, place FROM cameras WHERE link = ?", (link,)).fetchone()):
            error = f"This camera is already added: {other['code']}, {other['place']}."
        if not error:
            if row:
                db().execute("UPDATE cameras SET code = ?, place = ?, link = ?, role = ?, record = ? WHERE id = ?", (code, place, link, role, record, number_))
            else:
                insert_camera(code, place, link, role, record)
                old = {r["link"] for r in db().execute("SELECT link FROM cameras")}
                more = [new for new in links[1:] if new not in old]
                for i, new in enumerate(more, 2):
                    insert_camera(next_code(), f"{place} {i}"[:60], new, role, record)
                if more:
                    changed()
                    return answer(True, f"{len(more) + 1} cameras added. Write the real place of each one in the list.", url_for("cameras"))
            changed()
            return answer(True, f"{code} saved. " + ("" if row and not row["is_on"] else "The picture appears in a few seconds."), url_for("cameras"))
        data.update({k: v for k, v in request.form.items() if k in data and k != "has_password"})       # keep what was typed
        data["address"] = cam.hide_password(data["address"])
    return render_template("camera_edit.html", row=row, data=data, types={k: v for k, v in TYPES.items() if k != "auto" or not row}, webcams=MOST_WEBCAMS,
                           ROLES=ROLES, error=error), 400 if error else 200


@app.post("/cameras/<int:number_>/place")
@admin
def camera_place(number_):
    row, place = find_camera(number_), " ".join(request.form.get("place", "").split())[:60]
    if not place:
        return answer(False, "Write the place of the camera.", url_for("cameras"))
    if place != row["place"]:
        db().execute("UPDATE cameras SET place = ? WHERE id = ?", (place, number_))
        changed()
    return answer(True, f"{row['code']} is now at {place}.", url_for("cameras"))


def gate_choice():
    """For "Connect a camera" on the page Main gate: webcams that are free, and cameras that are already there."""
    if g.user["role"] != "admin":
        return {}
    rows = db().execute("SELECT id, code, place, role, link, is_on FROM cameras ORDER BY code").fetchall()
    used = {r["link"]: r["code"] for r in rows if r["link"].isdigit()}
    order = [str(n) for n in (*range(1, MOST_WEBCAMS), 0)]                    # a USB webcam first
    return {"other_cameras": [r for r in rows if r["role"] != "gate"], "named_gate": [r for r in rows if r["role"] == "inside" and r["is_on"] and re.search(r"\bgate\b", r["place"], re.I)], "gate_cameras": [r for r in rows if r["role"] == "gate"], "ROLES": ROLES,
            "webcams": [(n, webcam_name(int(n)), used.get(n)) for n in order]}


def webcam_name(n):
    return {0: "Built-in webcam of the laptop", 1: "USB webcam"}.get(n, f"USB webcam {n}")


@app.post("/gate/camera")
@admin
def gate_camera():
    """Which camera scans the faces at the main gate? A webcam, a phone, or a camera that is already there."""
    form, back = request.form, url_for("gate")
    if form.get("action") == "remove":
        row = find_camera(form.get("camera", type=int) or 0)
        db().execute("UPDATE cameras SET role = 'inside' WHERE id = ?", (row["id"],))
        changed()
        return answer(True, f"{row['code']} no longer enters people. It still watches.", back)
    kind, place = form.get("type"), " ".join(form.get("place", "").split())[:60] or "Main gate"
    if kind == "added":
        row = db().execute("SELECT * FROM cameras WHERE id = ?", (form.get("camera", type=int) or 0,)).fetchone()
        if not row:
            return answer(False, "Choose a camera from the list.", back)
    elif kind in ("webcam", "phone"):
        if kind == "phone":
            link, error = phone_link(form.get("host", ""))
        else:
            link, error = build_link(form)
        if error:
            return answer(False, error, back)
        row = db().execute("SELECT * FROM cameras WHERE link = ?", (link,)).fetchone()
        if not row:
            if kind == "phone" and not phone_answers(link):
                return answer(False, "No phone answers at this address. " + PHONE_HELP, back)
            code = next_code()
            insert_camera(code, place, link, "gate")
            changed()
            return answer(True, f"{code} scans the faces at the gate now. The picture appears in a few seconds.", back)
    else:
        return answer(False, "Choose a camera.", back)
    db().execute("UPDATE cameras SET role = 'gate', is_on = 1 WHERE id = ?", (row["id"],))
    changed()
    return answer(True, f"{row['code']} scans the faces at the gate now.", back)


PHONE_HELP = "Is the app open and the camera started? Are phone and computer in the same Wi-Fi?"


def phone_link(text, user="", password=""):
    """What stands on the screen of the phone, for example http://192.168.1.5:8080 -> (video address, error message)"""
    found = re.fullmatch(r"(?:https?://)?([A-Za-z0-9](?:[A-Za-z0-9.\-]*[A-Za-z0-9])?)(?::(\d{1,5}))?(?:/.*)?", " ".join(text.split()))
    if not found or not 1 <= int(found[2] or 8080) <= 65535:
        return None, "Write the address that the app shows, for example 192.168.1.5:8080."
    login = f"{quote(user, safe='')}:{quote(password, safe='')}@" if user else ""
    return f"http://{login}{found[1]}:{found[2] or 8080}/video", None


def phone_answers(link):
    parts = urlsplit(link)
    return onvif.is_open(parts.hostname, parts.port, 3)


@app.route("/cameras/phones", methods=["GET", "POST"])
@admin
def phones_connect():
    """Phones as cameras, many at once. Every phone is asked for a picture first, so a wrong address is noticed here and not later."""
    if request.method == "GET":
        rows = db().execute("SELECT code, place, link FROM cameras ORDER BY code").fetchall()
        return render_template("phones_connect.html", ROLES=ROLES, own=[ip for ip, _ in onvif.own_networks()], phones=[r for r in rows if describe(r["link"])["type"] == "phone"])
    form = request.form
    hosts, places, roles = (form.getlist(k)[:12] for k in ("host", "place", "role"))
    if not hosts or not len(hosts) == len(places) == len(roles):
        return answer(False, "Write the address and the place of the phone.")
    user, password = form.get("user", "").strip()[:60], form.get("password", "")[:120]
    links = [phone_link(h, user, password) for h in hosts]
    old = {phone_key(r["link"]): r["code"] for r in db().execute("SELECT code, link FROM cameras")}

    def ask(link):
        if not phone_answers(link):
            return None, "No phone answers here. " + PHONE_HELP
        try:
            picture, message = cam.test_source(link)
        except Exception:
            picture, message = None, ""
        return picture, "" if picture is not None else "The phone answers, but sends no picture. Press Start server in the app. If the app asks for a password, write it below."
    wanted = list(dict.fromkeys(link for link, error in links if link and phone_key(link) not in old))
    with ThreadPoolExecutor(max_workers=6) as pool:
        replies = dict(zip(wanted, pool.map(ask, wanted)))
    results, added = [], 0
    for (link, error), place, role in zip(links, places, roles):
        place, code = " ".join(place.split())[:60], old.get(phone_key(link)) if link else None
        picture, problem = replies.get(link, (None, "")) if not error and not code else (None, error or f"This phone is already connected: {code}.")
        if picture is None or not place:
            results.append({"ok": False, "text": problem or "Write the place of this phone."})
            continue
        code = old[phone_key(link)] = next_code()
        insert_camera(code, place, link, role if role in ROLES else "inside")
        added += 1
        small = cv2.resize(picture, (320, max(1, round(320 * picture.shape[0] / picture.shape[1]))), interpolation=cv2.INTER_AREA)
        results.append({"ok": True, "text": f"Connected as {code}.", "image": "data:image/jpeg;base64," + base64.b64encode(cv2.imencode(".jpg", small)[1].tobytes()).decode()})
    if added:
        changed()
    failed = len(results) - added
    return answer(added > 0, (f"{added} phone{'s' if added != 1 else ''} connected. The live picture appears in a few seconds." if added else "No phone was connected.") +
                  (f" {failed} did not work, see above." if added and failed else ""), results=results, added=added)


def phone_key(link):
    """The same phone, with or without a password in the address."""
    parts = urlsplit(link) if link and cam.is_network(link) else None
    return (parts.hostname, parts.port) if parts and parts.scheme == "http" else link


@app.get("/cameras/find")
@admin
def cameras_find():
    return render_template("cameras_find.html")


@app.post("/cameras/find")
@admin
def cameras_search():
    """Asks the own network which cameras are there. About 5 seconds."""
    networks = onvif.own_networks()
    if not networks:
        return answer(False, "This computer is not connected to a network. Connect the network cable or the Wi-Fi of the cameras first.")
    added = {}
    for r in db().execute("SELECT code, link FROM cameras"):
        added.setdefault(host_of(r["link"]), []).append(r["code"])
    found = onvif.search(networks)
    search_result.clear()
    search_result.update({f["host"]: f["service"] for f in found if f["kind"] == "onvif"})
    return answer(True, "", found=[{"host": f["host"], "kind": f["kind"], "name": f["name"], "added": added.get(f["host"], []),
                                    "form": url_for("camera_edit", host=f["host"])} for f in found], networks=[str(n) for _, n in networks])


@app.post("/cameras/find/add")
@admin
def cameras_add_found():
    """Signs in at the chosen devices and adds every camera of them. A recorder gives one camera per channel."""
    form, hosts = request.form, [h for h in dict.fromkeys(request.form.getlist("host")) if re.fullmatch(r"[0-9.]{7,15}", h)][:64]
    phones = [h for h in dict.fromkeys(request.form.getlist("phone")) if re.fullmatch(r"[0-9.]{7,15}", h)][:16]
    if not hosts and not phones:
        return answer(False, "Choose at least one device.")
    user, password, main = form.get("user", "").strip(), form.get("password", ""), form.get("stream") == "main"
    if hosts and not user:
        return answer(False, "Enter the user name and password of the cameras.")

    def ask(host):
        try:
            return host, onvif.connect(host, user, password, 80, search_result.get(host)), None
        except onvif.CameraError as error:
            return host, [], str(error)
    with ThreadPoolExecutor(max_workers=8) as pool:
        replies = list(pool.map(ask, hosts))
    old, problems, added = {r["link"] for r in db().execute("SELECT link FROM cameras")}, [], 0
    for host, everything, error in replies:
        if error:
            problems.append({"host": host, "text": error})
        for c in everything:
            link = c["main" if main else "sub"]["uri"]
            if link not in old:
                old.add(link)
                insert_camera(next_code(), f"{host} channel {c['number']}" if len(everything) > 1 else host, link)
                added += 1
    for host in phones:
        link = f"http://{host}:{onvif.PHONE_PORT}/video"
        if link not in old:
            insert_camera(next_code(), f"Phone {host}", link)
            added += 1
    if added:
        changed()
    text = f"{added} camera{'s' if added != 1 else ''} added." if added else "These cameras were already added." if not problems else "No camera was added."
    return answer(bool(added) or not problems, text, problems=problems, added=added, list=url_for("cameras"))


@app.post("/cameras/test")
@admin
def camera_test():
    old = request.form.get("id", type=int)
    link, error = build_link(request.form, find_camera(old)["link"] if old else "")
    if error:
        return answer(False, error)
    used = db().execute("SELECT * FROM cameras WHERE link = ? AND is_on = 1", (link,)).fetchone()
    if used and link.isdigit() and engine_state()["level"] == "wait":
        return answer(False, "The AI is starting and opens this webcam now. Test again in a minute.")
    if used and engine_state()["ok"]:                              # Windows opens a webcam only once: show the engine's picture
        try:
            with open(os.path.join(database.LIVE_DIR, f"{used['id']}.jpg"), "rb") as file:
                return answer(True, f"Working. {used['code']} is using this camera now, this is its live picture.",
                              image="data:image/jpeg;base64," + base64.b64encode(file.read()).decode())
        except OSError:
            if link.isdigit():
                return answer(False, f"{used['code']} already uses this webcam but gets no picture. Close other programs that use the webcam (Zoom, Teams, Camera).")
    if cam.is_network(link):                                       # is anything there at all? A quick and clear answer
        try:
            parts = urlsplit(link)
            host, port = parts.hostname, parts.port or {"rtsp": 554, "http": 80, "https": 443}[parts.scheme.lower()]
            socket.create_connection((host, port), timeout=4).close()
        except (OSError, ValueError, KeyError, UnicodeError):
            return answer(False, "No device answers at this address. Check the IP address and port, that the camera has power, "
                                 "and that this computer is on the same network.")
    try:
        picture, message = cam.test_source(link)
    except Exception:
        picture, message = None, "The camera could not be opened. Check the address."
    if picture is None:
        if link.isdigit():
            message = f"Webcam {link} was not found. It may be switched off with the camera key of the laptop, or used by Zoom, Teams or Camera. Then test again."
        elif cam.is_network(link):
            message = "The device answers, but gives no picture. Check the user name, password and channel."
        return answer(False, message)
    ok, jpeg = cv2.imencode(".jpg", cam.shrink(picture, 960), [cv2.IMWRITE_JPEG_QUALITY, 80])
    return answer(True, message, image="data:image/jpeg;base64," + base64.b64encode(jpeg.tobytes()).decode())


@app.post("/cameras/<int:number_>/switch")
@admin
def camera_switch(number_):
    row, on = find_camera(number_), 1 if request.form.get("on") == "1" else 0
    db().execute("UPDATE cameras SET is_on = ? WHERE id = ?", (on, number_))
    changed()
    return answer(True, f"{row['code']} switched {'on' if on else 'off'}.", url_for("cameras"))


@app.post("/cameras/<int:number_>/delete")
@admin
def camera_delete(number_):
    row = find_camera(number_)
    db().execute("DELETE FROM cameras WHERE id = ?", (number_,))
    changed()
    recorder.erase(db(), db().execute("SELECT id, path FROM films WHERE camera_id = ?", (number_,)).fetchall())
    return answer(True, f"{row['code']} deleted. Its incidents are kept.", url_for("cameras"))


# ---------------------------------------------------------------- rules
def camera_rules(row):
    try:
        return rulebook.clean(json.loads(row["rules"] or "{}"))
    except ValueError:
        return rulebook.clean({})


@app.route("/rules", methods=["GET", "POST"])
@admin
def rules():
    everyone = db().execute("SELECT * FROM cameras ORDER BY code").fetchall()
    if not everyone:
        return render_template("rules.html", cameras=[], row=None)
    row = next((c for c in everyone if c["id"] == request.args.get("camera", type=int)), everyone[0])
    if request.method == "POST":
        data, form, missing = {}, request.form, []
        for key, rule in rulebook.RULES.items():
            level = form.get(f"{key}-sensitivity", "medium")
            level = level if level in rulebook.LEVELS else "medium"
            try:
                zone = json.loads(form.get(f"{key}-zone") or "[]")
            except ValueError:
                zone = []
            data[key] = {"on": form.get(f"{key}-on") == "1", "sensitivity": level, "seconds": rule["seconds"][rulebook.LEVELS.index(level)],
                         "limit": form.get(f"{key}-limit") or rule.get("limit", 0), "from": form.get(f"{key}-from", ""),
                         "to": form.get(f"{key}-to", ""), "zone": zone if isinstance(zone, list) else [], "alert": form.get(f"{key}-alert") == "1"}
        fixed = rulebook.clean(data)
        g.activity = activity.rules_changed(row["code"], camera_rules(row), fixed)
        missing = [rulebook.RULES[k]["title"] for k in data if data[k]["on"] and not fixed[k]["on"]]
        db().execute("UPDATE cameras SET rules = ? WHERE id = ?", (json.dumps(fixed), row["id"]))
        changed()
        if missing:
            return answer(False, f"Saved, but {' and '.join(missing)} stays off until you draw its area.", url_for("rules", camera=row["id"]))
        return answer(True, f"Rules of {row['code']} saved. They work within 2 seconds.", url_for("rules", camera=row["id"]))
    return render_template("rules.html", cameras=everyone, row=row, values=camera_rules(row), demo=setting("demo_mode"), people=gate.coverage(db()),
                           GROUPS=rulebook.GROUPS, PLACES=rulebook.PLACES, NO_HOURS=rulebook.NO_HOURS)


@app.post("/rules/<int:number_>/copy")
@admin
def rules_copy(number_):
    source, targets = camera_rules(find_camera(number_)), request.form.getlist("to", type=int)
    done = []
    for target in targets:
        row = db().execute("SELECT * FROM cameras WHERE id = ? AND id != ?", (target, number_)).fetchone()
        if row:
            own = camera_rules(row)                                # every camera sees another place: keep its own drawn areas
            copy = {k: dict(v, zone=own[k]["zone"]) for k, v in source.items()}
            db().execute("UPDATE cameras SET rules = ? WHERE id = ?", (json.dumps(rulebook.clean(copy)), target))
            done.append(row["code"])
    if not done:
        return answer(False, "Choose at least one camera.", url_for("rules", camera=number_))
    changed()
    return answer(True, f"Rules copied to {', '.join(done)}. Drawn areas were not copied.", url_for("rules", camera=number_))


# ---------------------------------------------------------------- reports
def report_range():
    today = date.today()
    try:
        first = datetime.strptime(request.args.get("from", ""), "%Y-%m-%d").date()
        last = datetime.strptime(request.args.get("to", ""), "%Y-%m-%d").date()
        if first > last:
            first, last = last, first
        return max(first, last - timedelta(days=91)), last
    except ValueError:
        return today - timedelta(days=6), today


def report_rows(first, last):
    return db().execute("SELECT * FROM incidents WHERE is_test = 0 AND started_at >= ? AND started_at < ? ORDER BY id",
                        (f"{first} 00:00:00", f"{last + timedelta(days=1)} 00:00:00")).fetchall()


@app.get("/reports")
def reports():
    first, last = report_range()
    rows = report_rows(first, last)

    def split(group):
        real, false = sum(r["review"] == "Real" for r in group), sum(r["review"] == "False alarm" for r in group)
        return {"real": real, "false": false, "wait": len(group) - real - false, "all": len(group)}

    days = []
    for i in range((last - first).days + 1):
        day = first + timedelta(days=i)
        days.append(dict(split([r for r in rows if r["started_at"][:10] == str(day)]), day=day))
    hours = [dict(split([r for r in rows if int(r["started_at"][11:13]) == h]), hour=h) for h in range(24)]

    def table(key, name=lambda v: v):
        groups = {}
        for row in rows:
            groups.setdefault(row[key] or "Deleted camera", []).append(row)
        return sorted((dict(split(v), name=name(k)) for k, v in groups.items()), key=lambda x: -x["all"])

    places = {r["camera_code"]: r["place"] for r in rows}
    today = date.today()
    presets = [("Today", today, today), ("7 days", today - timedelta(days=6), today), ("30 days", today - timedelta(days=29), today)]
    return render_template("reports.html", first=first, last=last, days=days, hours=hours, total=split(rows), presets=presets,
                           types=table("rule", rulebook.title_of), by_hand=sum(r["by_user"] is not None for r in rows),
                           by_camera=table("camera_code", lambda k: "Other places" if k == byhand.NO_CAMERA else f"{k}, {places.get(k, '')}" if places.get(k) else k),
                           people=traffic.table(db(), first, last), entries=traffic.entries(db(), first, last))


@app.get("/reports/people.csv")
def reports_people():
    first, last = report_range()
    rows = [["Date", "Hour", "Camera", "Place", "Most people at the same time", "Usual"]]
    for r in db().execute("SELECT t.*, c.code, c.place FROM traffic t JOIN cameras c ON c.id = t.camera_id WHERE t.hour >= ? AND t.hour < ? ORDER BY t.hour, c.code", (str(first), str(last + timedelta(days=1)))):
        rows.append((r["hour"][:10], f"{r['hour'][11:]}:00", r["code"], r["place"], r["most"], round(r["total"] / r["looks"], 1)))
    return attendance.sheet(f"people_{first}_to_{last}", rows)


@app.get("/reports.csv")
def reports_csv():
    first, last = report_range()
    rows = [["Number", "Type", "Severity", "Camera", "Place", "Started", "Ended", "Seconds", "Times", "Review", "Reviewed by", "Seen by", "Details"]]
    for r in report_rows(first, last):
        rows.append((r["id"], r["title"], r["severity"], r["camera_code"], r["place"], r["started_at"], r["ended_at"],
                     int(duration(r)), r["times"], REVIEWS.get(r["review"], r["review"]), r["reviewed_by"], r["by_user"] or "AI", r["details"]))
    return attendance.sheet(f"incidents_{first}_to_{last}", rows)


# ---------------------------------------------------------------- settings
def folder_size(folder):
    total = 0
    for base, _, files in os.walk(folder):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(base, name))
            except OSError:
                pass
    return total


def health():
    if twin.COPY:                                                 # the numbers of the small server say nothing about the college
        return None
    import psutil
    disk, memory = psutil.disk_usage(database.DATA_DIR), psutil.virtual_memory()
    return {"cpu": psutil.cpu_percent(interval=0.1), "memory": memory.percent, "free": disk.free, "disk": disk.percent,
            "media": folder_size(database.MEDIA_DIR), "database": os.path.getsize(database.DB_PATH)}


@app.get("/settings")
@admin
def settings():
    users = db().execute("SELECT u.*, p.code, p.name AS holder, p.photo, p.active AS card_active FROM users u LEFT JOIN people p ON p.id = u.person_id ORDER BY u.active DESC, u.role, u.name").fetchall()
    guards = db().execute("SELECT code, name, team, post FROM people WHERE active = 1 AND kind IN ('service', 'support', 'office') AND id NOT IN (SELECT person_id FROM users WHERE person_id IS NOT NULL) "
                          "ORDER BY post LIKE '%security%' DESC, name LIMIT 200").fetchall()
    values = {k: setting(k) for k in database.DEFAULT_SETTINGS if k != "telegram_token"}
    return render_template("settings.html", s=values, has_token=bool(setting("telegram_token")), users=users, health=health(),
                           guards=guards, fps=setting("engine_speed"), min_password=MIN_PASSWORD, summary=daily.text(db()), tape=recorder.used(db()),
                           phone={"problem": phone.status["problem"], "address": phone.link("/phone") and phone.link("")},
                           devices=remote.connected(db()), copy_text=far.copy_text(), admin_link=far.state["url"] + "/admin" if far.state["url"] else None,
                           line={"made": bool(setting("relay_url") and (setting("relay_key") or twin.COPY)), "online": far.online(), "problem": far.state["problem"], "address": far.state["url"]})


@app.post("/system/<action>")
@admin
def system_action(action):
    """Stop everything, or make the icon on the desktop again."""
    if action == "icon":
        done = window.make_icon()
        return answer(done, "The icon Smart Campus is on the desktop." if done else "Windows did not allow it. Start the system with START.bat.", url_for("settings") + "#health")
    if action != "stop":
        abort(404)
    if g.far:
        return answer(False, "The system can be stopped only on the college computer itself, because from here nobody could start it again.", url_for("settings") + "#health")
    if not app.config.get("stop"):
        return answer(False, "This works only when the system was started with START.bat or the icon on the desktop.", url_for("settings") + "#health")
    app.config["stop"]()
    return answer(True, "Smart Campus stops now. No camera is watched any more. Start it again with the icon on the desktop.", url_for("settings") + "#health")


@app.post("/settings/<section>")
@admin
def settings_save(section):
    form, new, target = request.form, {}, url_for("settings") + f"#{section}"
    if section == "general":
        new = {"app_name": form.get("app_name", "").strip()[:40] or "Smart Campus", "college": form.get("college", "").strip()[:80],
               "college_address": "\n".join(x.strip() for x in form.get("college_address", "").splitlines() if x.strip())[:400]}
    elif section == "detection":
        quality = number(form.get("quality"), 480, 800, 640)
        new = {"demo_mode": form.get("demo_mode") == "1", "test_mode": form.get("test_mode") == "1", "unattended_alert": form.get("unattended_alert") == "1", "face_on": form.get("face_on") == "1",
               "quality": quality if quality in (480, 640, 800) else 640, "night_end": form["night_end"] if rulebook.is_time(form.get("night_end")) and form["night_end"] < "23:50" else ""}
    elif section == "clips":
        limits = {"quiet_seconds": (5, 300), "reopen_seconds": (10, 1800), "pre_seconds": (0, 15), "post_seconds": (0, 15),
                  "max_clip_seconds": (20, 300), "keep_days": (1, 365), "max_gb": (1, 2000)}
        new = {k: number(form.get(k), low, high, setting(k)) for k, (low, high) in limits.items()}
        new["reopen_seconds"] = max(new["reopen_seconds"], new["quiet_seconds"])
    elif section == "recording":
        mode = form.get("record")
        new = {"record": mode if mode in recorder.MODES else setting("record"), "record_days": number(form.get("record_days"), 1, 90, setting("record_days")),
               "record_gb": number(form.get("record_gb"), 1, 8000, setting("record_gb"))}
    elif section == "classes":
        new = {"branches": {c: classes.branches_from(form.get(f"branches_{c}", "")[:4000]) for c in classes.COURSES}}
        if not any(new["branches"].values()):
            return answer(False, "Write at least one branch.", target)
    elif section == "phones":
        new = {"phone_on": form.get("phone_on") == "1", "relay_on": form.get("relay_on") == "1", "copy_on": form.get("copy_on") == "1", "join_on": form.get("phone_on") == "1" and form.get("join_on") == "1", "self_on": form.get("self_on") == "1", "join_check": form.get("join_check") == "1"}
        if form.get("join_on") == "1" and not new["phone_on"]:
            return answer(False, "Students can only register when phones are allowed. Switch on both.", target)
        name, password = form.get("wifi_name", "").strip()[:32], form.get("wifi_password", "").strip()[:63]
        if password and not name:
            return answer(False, "Write the name of the Wi-Fi, too.", target)
        if password and len(password) < 8:
            return answer(False, "A Wi-Fi password has at least 8 characters.", target)
        new.update(wifi_name=name)
        if password or name != setting("wifi_name"):              # an empty field keeps the password of the same Wi-Fi
            new["wifi_password"] = password
    elif section == "leaving":
        new = {"exit_on": form.get("exit_on") == "1", "exit_kinds": [k for k in leave.GROUPS if k in form.getlist("exit_kinds")], "exit_teacher": form.get("exit_teacher") == "1",
               **{k: form[k] if rulebook.is_time(form.get(k)) else "" for k in ("exit_from", "exit_until")}}
        if bool(new["exit_from"]) != bool(new["exit_until"]):
            return answer(False, "Write both times, or leave both empty.", target)
        if new["exit_on"] and not new["exit_kinds"]:
            return answer(False, "Choose who needs permission, or switch it off.", target)
    elif section == "daily":
        new = {k: datetime.strptime(form[k], "%H:%M").strftime("%H:%M") if rulebook.is_time(form.get(k)) else "" for k in ("late_after", "summary_at")}
    elif section == "telegram":
        new = {"telegram_chat": form.get("telegram_chat", "").strip()[:60], "telegram_medium": form.get("telegram_medium") == "1"}
        if form.get("telegram_token", "").strip():
            new["telegram_token"] = form["telegram_token"].strip()[:120]
        if form.get("remove") == "1":
            new = {"telegram_token": "", "telegram_chat": ""}
    else:
        abort(404)
    g.activity = activity.settings_changed(database.all_settings(db()), new)
    for key, value in new.items():
        database.set_setting(db(), key, value)
    changed()
    return answer(True, "Telegram disconnected." if form.get("remove") == "1" else "Settings saved.", target)


@app.post("/telegram/<action>")
@admin
def telegram(action):
    """Find my chat / Send a test message. The token must never be shown, also not inside an error text."""
    secret = request.form.get("telegram_token", "").strip() or setting("telegram_token")
    if not re.fullmatch(r"\d+:[A-Za-z0-9_\-]+", secret or ""):
        return answer(False, "Enter the bot token first. BotFather gives it to you in Telegram, it looks like 123456789:ABC...")
    offline = "Telegram could not be reached. Check that this computer has internet."
    if action == "find":
        chats, message = notify.find_chats(secret)
        if chats is None:
            return answer(False, offline if message.startswith("Not reachable") else f"Telegram says: {message}. Check the token.")
        if not chats:
            return answer(False, "No chat found yet. Open your bot in Telegram, press Start or send it a message, then try again.")
        return answer(True, "Choose your chat, then save.", chats=[{"id": i, "name": n} for i, n in chats])
    if action == "test":
        ok, message = notify.send_now(secret, request.form.get("telegram_chat", "").strip(), f"Test message from {setting('app_name')}. Alerts will arrive here.")
        if ok:
            return answer(True, "Test message sent. Look at your phone.")
        return answer(False, offline if message.startswith("Not sent") else f"Telegram says: {message}".replace(secret, "***"))
    if action == "summary":
        if not setting("telegram_chat"):
            return answer(False, "Connect Telegram first, a little higher on this page.")
        ok, message = notify.send_now(secret, setting("telegram_chat"), daily.text(db()))
        return answer(True, "Sent. Look at your phone.") if ok else answer(False, offline if message.startswith("Not sent") else f"Telegram says: {message}".replace(secret, "***"))
    abort(404)


activity.register(app, db, admin, attendance.sheet)
mutes.register(app, db, admin, answer, changed)
recorder.register(app, db, setting, camera_rows, admin, answer)
byhand.register(app, db, answer, setting)
evidence.register(app, db, find_incident)
store.register(app, db, admin, answer, setting, number, incident_filter)
attendance.register(app, db, admin, answer, setting, number, gate.KINDS, gate.HOW)
desk = gate.register(app, db, admin, answer, setting, number, gate_choice)
accounts.register(app, db, admin, answer, desk.one_person, stamp)
phone.register(app, db, admin, answer, setting, desk)
remote.register(app, db, admin, answer)
own = own_id.register(app, db, answer, setting, desk)
joining.register(app, db, admin, answer, setting, desk)
self_entry.register(app, db, answer, setting, own.me)
permission.register(app, db, admin, answer, setting, own.me, gate.KINDS)
