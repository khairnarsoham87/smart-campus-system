"""
accounts.py - who may sign in, and from where. Soham's rules, late on 25 Dec:

- Only an administrator makes accounts, as many as the college needs (Settings, Users).
- Security has an ID card like everybody else: an account of security belongs to one person of the register. Without a card, or with a blocked one, it does not open.
- One account of security works on one device. The first sign-in chooses it: this browser gets a long secret (cookie "device"), the database keeps only its SHA-256.
  Another device is refused, also with the right password, until an administrator presses "Release device". Then the old device is signed out.
- Security signs in with the ID number and the password: on the computer of the gate (/login), or on a phone, which can then only scan cards (/phone, phone.py).
  An administrator signs in only on the computer of the college, never on a phone and never through the public link.
"""
import hashlib
import hmac
import re
import secrets
import time

from werkzeug.security import check_password_hash, generate_password_hash

import activity
import database
import far

NEEDS_CARD = ("security",)       # roles that need an ID card and are bound to one device
COOKIE, DAYS = "device", 400
TRIES, PAUSE = 5, 15 * 60        # on a phone: wrong passwords for one account, then a break
MIN_PASSWORD = 8
tries = {}                       # (typed ID, through the public link) -> [count, since]
nobody = generate_password_hash(secrets.token_hex(8))      # an unknown ID takes as long as a wrong password


def find(db, typed):
    """The account for an email or an ID number."""
    return db.execute("SELECT * FROM users WHERE active = 1 AND (lower(email) = ? OR person_id = (SELECT id FROM people WHERE code = ? COLLATE NOCASE))", (typed.lower(), typed)).fetchone()


def device_name(agent):
    text = agent.string or ""
    for word, name in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android phone"), ("Windows", "Windows computer"), ("Mac OS", "Mac"), ("Linux", "Linux computer")):
        if word in text:
            return name
    return "Unknown device"


def mark(secret):
    return hashlib.sha256(secret.encode()).hexdigest()


def same_device(user, request):
    secret = request.cookies.get(COOKIE, "")
    return bool(secret and user["device"]) and hmac.compare_digest(user["device"], mark(secret))


def card(db, user):
    """-> what is wrong with the ID card of this account, or None."""
    if user["role"] not in NEEDS_CARD:
        return None
    person = db.execute("SELECT * FROM people WHERE id = ?", (user["person_id"] or 0,)).fetchone()
    if not person:
        return "This account has no ID card yet. An administrator connects it in Settings, under Users."
    return None if person["active"] else f"The ID card {person['code']} is blocked. Ask an administrator."


def refuse(db, user, request):
    """Right password: may this account open here? -> what is wrong, or None."""
    problem = card(db, user)
    if not problem and user["role"] in NEEDS_CARD and user["device"] and not same_device(user, request):
        problem = f"This account works on one device only: {user['device_name']}, since {user['device_at'][8:10]}.{user['device_at'][5:7]}. {user['device_at'][11:16]}. An administrator can release it in Settings, under Users."
    return problem


def still(db, user, request):
    """Checked with every page: released, blocked or without a card = signed out at once."""
    return user["role"] not in NEEDS_CARD or same_device(user, request) and card(db, user) is None


def bind(db, user, request, reply, secure=False):
    """The first device of an account of security. The caller commits."""
    if user["role"] not in NEEDS_CARD:
        return
    secret = request.cookies.get(COOKIE, "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{40,60}", secret):
        secret = secrets.token_urlsafe(32)
    if not user["device"]:
        db.execute("UPDATE users SET device = ?, device_name = ?, device_at = ? WHERE id = ?", (mark(secret), device_name(request.user_agent), database.now(), user["id"]))
        activity.add(db, user["name"], "Sign-in", f"The account works on this device from now on: {device_name(request.user_agent)}.")
    reply.set_cookie(COOKIE, secret, max_age=DAYS * 86400, httponly=True, samesite="Lax", secure=secure)


def release(db, number):
    db.execute("UPDATE users SET device = NULL, device_name = NULL, device_at = NULL WHERE id = ?", (number,))
    db.execute("UPDATE phones SET active = 0 WHERE user_id = ?", (number,))


def on_phone(db, typed, password, request, outside_link):
    """Sign-in of security on a phone -> (account, None) or (None, what is wrong)."""
    typed = " ".join(typed.split())[:80]
    key, now = (typed.lower(), bool(outside_link)), time.time()
    for old in [k for k, (_, since) in tries.items() if now - since > PAUSE]:
        tries.pop(old, None)
    place = (request.remote_addr or "?", "address")
    if tries.get(key, (0, 0))[0] >= TRIES or tries.get(place, (0, 0))[0] >= far.many(20):
        return None, "Too many wrong tries. Wait 15 minutes, or ask an administrator for a new password."
    user = find(db, typed) if typed else None
    right = check_password_hash(user["password"] if user else nobody, password)
    if not user or not right or user["role"] not in NEEDS_CARD:      # the same words for everything: nobody finds out which accounts exist
        for k in (key, place):
            tries[k] = [tries.get(k, (0, now))[0] + 1, now]
        if user:
            activity.add(db, user["name"], "Sign-in", "Wrong password on a phone." if not right else "An administrator account was used on a phone. That is not possible.", warn=True)
        return None, "The ID or the password is wrong. Only accounts of security open here."
    problem = refuse(db, user, request)
    if not problem and password == database.FIRST_USERS[1][2]:
        problem = "This is still the first password, and everybody knows it. Ask an administrator for a new one."
    if problem:
        activity.add(db, user["name"], "Sign-in", "Not opened: " + problem, warn=True)
        return None, problem
    tries.pop(key, None)
    return user, None


def register(app, db, admin, answer, person_of, stamp):
    """The user list of the page Settings."""
    from flask import abort, g, request, session, url_for

    def target():
        return url_for("settings") + "#users"

    def owner(text, number=0):
        """-> (person, None) or (None, problem): one person, one account."""
        person, problem = person_of(" ".join(text.split())[:60])
        if problem:
            return None, "Nobody in the register has this ID. Register the person first, and confirm the registration on the page People." if problem.startswith("Nobody") else problem
        if not person["active"]:
            return None, f"The ID card of {person['name']} is blocked."
        other = db().execute("SELECT name FROM users WHERE person_id = ? AND id != ?", (person["id"], number)).fetchone()
        return (None, f"{person['name']} has an account already.") if other else (person, None)

    @app.post("/users/new")
    @admin
    def user_new():
        form, role = request.form, "admin" if request.form.get("role") == "admin" else "security"
        password, person = form.get("password", "").strip(), None
        if role == "security" or form.get("who", "").strip():
            person, problem = owner(form.get("who", ""))
            if problem:
                return answer(False, problem if form.get("who", "").strip() else "Write the ID number of the person. Security needs an ID card too.", target())
        name, email = (person["name"], person["code"].lower()) if role == "security" else (form.get("name", "").strip()[:60], form.get("email", "").strip().lower()[:120])
        if role == "admin" and (not name or not re.fullmatch(r"[^@\s]+@[^@\s]+", email)):
            return answer(False, "Enter a name and an email address.", target())
        if len(password) < MIN_PASSWORD:
            return answer(False, f"Use at least {MIN_PASSWORD} characters for the password.", target())
        if db().execute("SELECT 1 FROM users WHERE lower(email) = ?", (email,)).fetchone():
            return answer(False, f"There is an account for {email.upper() if role == 'security' else email} already.", target())
        db().execute("INSERT INTO users (name, email, password, role, created_at, person_id) VALUES (?, ?, ?, ?, ?, ?)",
                     (name, email, generate_password_hash(password), role, database.now(), person["id"] if person else None))
        db().commit()
        return answer(True, f"{name} can sign in now with {person['code'] if role == 'security' else email}." + (" The first device stays the only one." if role == "security" else ""), target())

    @app.post("/users/<int:number_>")
    @admin
    def user_change(number_):
        form = request.form
        row = db().execute("SELECT * FROM users WHERE id = ?", (number_,)).fetchone() or abort(404)
        action = form.get("action")
        if action == "password":
            if len(form.get("password", "")) < MIN_PASSWORD:
                return answer(False, f"Use at least {MIN_PASSWORD} characters for the password.", target())
            password = generate_password_hash(form["password"])
            db().execute("UPDATE users SET password = ? WHERE id = ?", (password, number_))
            db().execute("UPDATE phones SET active = 0 WHERE user_id = ?", (number_,))
            db().commit()
            if number_ == g.user["id"]:
                session["stamp"] = stamp({"password": password})
            return answer(True, f"New password set for {row['name']}.", target())
        if action == "card":
            person, problem = owner(form.get("who", ""), number_)
            if problem:
                return answer(False, problem, target())
            db().execute("UPDATE users SET person_id = ? WHERE id = ?", (person["id"], number_))
            db().commit()
            return answer(True, f"{row['name']} belongs to the ID card {person['code']} ({person['name']}) now.", target())
        if action == "device":
            release(db(), number_)
            db().commit()
            return answer(True, f"The device of {row['name']} is released. The next sign-in chooses the new one.", target())
        if number_ == g.user["id"]:                                # so there is always at least one admin who can sign in
            return answer(False, "You cannot change your own role or switch off your own account.", target())
        if action == "role":
            role = "admin" if form.get("role") == "admin" else "security"
            db().execute("UPDATE users SET role = ? WHERE id = ?", (role, number_))
            release(db(), number_)
            message = f"{row['name']} is now {'an administrator' if role == 'admin' else 'a security officer'}."
        elif action == "active":
            on = 1 if form.get("active") == "1" else 0
            db().execute("UPDATE users SET active = ? WHERE id = ?", (on, number_))
            message = f"{row['name']} {'can sign in again' if on else 'can no longer sign in'}."
        else:
            abort(404)
        db().commit()
        return answer(True, message, target())
