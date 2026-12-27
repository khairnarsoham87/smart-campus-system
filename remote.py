r"""
remote.py - the pages of the administrator on a phone or a computer anywhere, through the public link (far.py). Soham's decision, 26 Dec.

/admin   The door. A device is connected one time: an administrator who is signed in already (on the college computer or on a connected phone) presses
         "Connect a device" in Settings and gets a code, good for 15 minutes and for one device. Then email and password are asked, as always.
         So a password alone opens nothing in the internet: without a connected device the sign-in page is not even shown (guard() in web.py).
Only administrators. Security works on its own phone with /phone (accounts.py). "Remove" in Settings ends a device at once, for example a lost phone.
The database keeps only the SHA-256 of codes and keys.
"""
import hashlib
import re
import secrets
import time

import accounts
import activity
import database
import far

COOKIE, DAYS = "admin_device", 180
MINUTES = 15                     # a code is good for so long
TRIES, ALL_TRIES, PAUSE = 8, 60, 15 * 60      # wrong codes from one address, from everybody, in 15 minutes
LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"      # no I, O, 0, 1: they look the same
BOTH = ("phone_waiting", "phone_picture")         # pages of the office that also belong to the phone of security
wrong = {}                       # address -> [count, since]


def mark(text):
    return hashlib.sha256(text.encode()).hexdigest()


def device(db, request):
    """The connected device that asks, or None."""
    key = request.cookies.get(COOKIE, "")
    return db.execute("SELECT * FROM devices WHERE active = 1 AND key = ?", (mark(key),)).fetchone() if len(key) > 30 else None


def office_page(endpoint, request):
    """Pages of the website for the computer. The pages for phones stay what they are, also on a connected phone."""
    return bool(endpoint) and endpoint != "static" and (not endpoint.startswith("phone_") or endpoint in BOTH and "gate_phone" not in request.cookies)


def refuse(user, password):
    """Right password, connected device: may this account sign in through the link? -> what is wrong, or None"""
    if user["role"] != "admin":
        return "This link is for administrators. Security opens the scanner link of the main gate on the own phone."
    if password == database.FIRST_USERS[0][2]:
        return "This is still the first password, and everybody knows it. Change it on the college computer first, then sign in here."
    return None


def too_many(address, count=True):
    now, full = time.time(), False
    for old in [k for k, (_, at) in wrong.items() if now - at > PAUSE]:
        wrong.pop(old, None)
    for key, most in ((address, TRIES), ("all", ALL_TRIES)):
        row = wrong.setdefault(key, [0, now])
        full = full or row[0] >= most
        row[0] += count
    return full


def connected(db):
    return db.execute("SELECT * FROM devices WHERE active = 1 AND key IS NOT NULL ORDER BY used_at DESC").fetchall()


def register(app, db, admin, answer):
    from flask import g, make_response, redirect, render_template, request, session, url_for

    import phone

    @app.route("/admin", methods=["GET", "POST"])
    def phone_admin():
        if not g.get("far"):
            return render_template("phone_note.html", title="Open the public link", text="The pages of the administrator open on a phone only through the public address, because it is encrypted. It stands in Settings, Admin from anywhere."), 404
        if device(db(), request):
            return redirect(url_for("dashboard"))
        if request.method == "GET":
            return render_template("admin_in.html", error=None)
        code = re.sub(r"[^A-Z0-9]", "", request.form.get("code", "").upper())[:20]
        if too_many(request.remote_addr or "?"):
            return render_template("admin_in.html", error="Too many wrong codes. Wait 15 minutes, then make a new code."), 429
        row = db().execute("SELECT * FROM devices WHERE active = 1 AND key IS NULL AND code = ? AND code_until > ?", (mark(code), time.time())).fetchone() if len(code) == 8 else None
        if not row:
            return render_template("admin_in.html", error="This code is wrong or too old. Make a new one in Settings, Admin from anywhere."), 400
        wrong.pop(request.remote_addr or "?", None)
        key, name = secrets.token_urlsafe(32), accounts.device_name(request.user_agent)
        db().execute("UPDATE devices SET code = NULL, code_until = 0, key = ?, name = ?, used_at = ? WHERE id = ?", (mark(key), name, database.now(), row["id"]))
        activity.add(db(), row["by_user"], "Sign-in", f"A device was connected for the administrator link: {name}.", warn=True)
        db().commit()
        session.clear()
        reply = make_response(redirect(url_for("login")))
        reply.set_cookie(COOKIE, key, max_age=DAYS * 86400, httponly=True, samesite="Lax", secure=True)
        return reply

    @app.post("/devices/new")
    @admin
    def device_new():
        """Shows a code one time. Codes that nobody used are deleted."""
        address = far.public("/admin")
        if not address:
            return answer(False, "The public link is not connected now. Look at Settings, Phones.", url_for("settings") + "#devices")
        code = "".join(secrets.choice(LETTERS) for _ in range(8))
        db().execute("DELETE FROM devices WHERE key IS NULL AND (code_until < ? OR by_user = ?)", (time.time(), g.user["name"]))
        db().execute("INSERT INTO devices (name, code, code_until, by_user, created_at, used_at) VALUES ('', ?, ?, ?, ?, '')",
                     (mark(code), time.time() + MINUTES * 60, g.user["name"], database.now()))
        activity.add(db(), g.user["name"], "Sign-in", "Made a code to connect a device for the administrator link.")
        db().commit()
        return render_template("device_new.html", code=f"{code[:4]}-{code[4:]}", address=address, image=phone.qr_image(f"{address}#{code}"), minutes=MINUTES)

    @app.post("/devices/<int:number_>/remove")
    @admin
    def device_remove(number_):
        row = db().execute("SELECT * FROM devices WHERE id = ? AND active = 1", (number_,)).fetchone()
        db().execute("UPDATE devices SET active = 0, key = NULL WHERE id = ?", (number_,))
        db().commit()
        return answer(True, f"{row['name'] if row else 'The device'} is removed. It cannot open the pages of the administrator any more.", url_for("settings") + "#devices")
