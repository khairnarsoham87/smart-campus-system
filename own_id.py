r"""
own_id.py - everybody makes the own ID with the own phone, on the port for phones (phone.py). The office types nothing. Soham's wish, 25 Dec.

/join   1. "I am new": group (student, teaching staff, non-teaching staff), name, number, class. Or "I have an ID": number and name.
        2. A video of the own face (alive.py), with permission, or one photo if the video does not work. One face can have only one ID, so nobody registers
           twice or for a friend. Without a sure sign of life the ID always waits for security, whatever the switch in Settings says.
        3. The registration waits for an administrator (joining.py). After Confirm the ID card is on the phone. At the first entry security compares the
           person with the college ID card one time (switch in Settings).
/me     The profile, everything on one page: the ID card with photo, name, number and a QR code that changes every 30 seconds, the own entry, permission
        to leave (leave.py), the ID card as a picture, the own days. Name, number and class are changed only by the office (Soham, 25 Dec).
        The mobile number can be changed any time. Only the phone with the secret key of this ID sees the page: nobody can open or change another one.
The phone never writes an exit. An entry is made only at the gate (self_entry.py, a camera, or security).

The ID stays on the phone where the face was shown, every visit makes the cookie new. On a new phone the live face has to be shown again (no photo),
and the old phone loses the ID.
Kept: 128 numbers of the face and one photo for the ID card. Of the video only small pictures are sent, they are checked in memory and not saved.
"""
import hmac
import secrets
import threading
import time
from datetime import datetime
from types import SimpleNamespace

import cv2
import numpy as np
from flask import abort, g, jsonify, make_response, redirect, render_template, request, send_from_directory, session, url_for

import activity
import alive
import classes
import database
import enroll
import faces
import far
import gate
import joining
import leave
import marks
import permission
import phone
import self_entry
import twin

MINUTES = 20                 # to finish the registration
VIDEOS, VIDEO_MINUTES = 30, 10      # videos from one phone, then a break
SIDES = ["left", "right"]    # a new registration: slowly to both sides, the order does not matter
COOKIE, DAYS = "own_id", 400
making = threading.Lock()    # two videos at the same moment must not make two people
films = {}                   # address of a phone -> [videos, since]
CARRY = 120                  # seconds to bring the ID from the public link to the address in the college Wi-Fi
carried = {}                 # one-time code -> (person id, valid until)


def details(db, form, kind, branches, person=0, keep=None):
    """The form of the registration and of the correction -> ({"name", "number", "phone", "place", "post"}, None) or (None, what is wrong)"""
    name, wrong_name = classes.full_name(form.get("name"))
    number, wrong_number = classes.roll_number(form.get("number"), kind)
    *place, wrong_place = classes.from_form(form, kind, branches, keep)
    post = classes.read_post(form.get("post"), kind)
    wrong_place = wrong_place or ("Choose your post." if kind in classes.STAFF and not post else None)
    tel, wrong_tel = classes.mobile(form.get("phone"))
    problem = wrong_name or wrong_number or wrong_place or wrong_tel
    if not problem and db.execute("SELECT 1 FROM people WHERE phone = ? AND kind != 'visitor' AND id != ? AND NOT (number = ? COLLATE NOCASE AND team = ?)",
                                  (tel, person, number, classes.title(kind, *place))).fetchone():
        problem = "This phone number belongs to another ID already. Write the number of your own phone."
    problem = problem or (joining.taken(db, kind, number, classes.title(kind, *place), tel) if not person else None)
    if problem:
        return None, problem
    data = {"kind": kind, "name": name, "number": number, "phone": tel, "place": place, "post": post}
    old = db.execute("SELECT * FROM people WHERE kind = ? AND number = ? COLLATE NOCASE AND team = ? AND id != ?",
                     (kind, number, classes.title(kind, *place), person)).fetchone()
    return dict(data, old=dict(old) if old else None), None


def sent_by(db, vec):
    """Whose face is this, among the people who are not checked yet? One face must not make two IDs."""
    rows = db.execute("SELECT person_id, look FROM faces_waiting WHERE LENGTH(look) = 512").fetchall()
    best = max(rows, key=lambda r: float(np.frombuffer(r["look"], np.float32) @ vec), default=None)
    return best["person_id"] if best and float(np.frombuffer(best["look"], np.float32) @ vec) >= faces.SAME else None


def one_photo(files):
    """A photo instead of a video, only for a new registration: the face must be clear, but nothing proves that it is alive."""
    picture = enroll.open_picture(files[0]) if files else None
    vec, problem = enroll.face_of(picture)
    return {"vec": vec, "picture": picture, "ok": False, "live": False, "text": problem}


def register(app, db, answer, setting, tools):
    def closed():
        return None if setting("join_on") and setting("face_on") and enroll.ready() else (
            render_template("phone_note.html", title="Registration is closed", text="Ask the college office when it opens. Security at the main gate can always help you."), 403)

    def asked():
        """The registration of this phone that waits for the college office, or was refused. None = there is none."""
        number, _, key = request.cookies.get(COOKIE, "").partition(".")
        row = db().execute("SELECT * FROM joins WHERE id = ?", (int(number[1:]),)).fetchone() if number[:1] == "w" and number[1:].isdigit() and len(number) < 12 else None
        saved = row[side()] if row else None
        if saved and hmac.compare_digest(saved.encode(), key.encode()):
            return row
        return db().execute(f"SELECT * FROM joins WHERE {side()} = ?", (key,)).fetchone() if number[:1] == "w" and len(key) > 30 else None      # as in me()

    def me():
        """The person whose ID is on this phone, or None."""
        number, _, key = request.cookies.get(COOKIE, "").partition(".")
        if number[:1] == "w":                                     # confirmed a moment ago: the cookie still has the number of the registration
            row = asked()
            number = str(row["person_id"] or "") if row else ""
        row = db().execute("SELECT * FROM people WHERE id = ? AND kind != 'visitor'", (int(number),)).fetchone() if number.isdigit() and len(number) < 12 else None
        saved = row[side()] if row else None
        if saved and hmac.compare_digest(saved.encode(), key.encode()):
            return row
        return db().execute(f"SELECT * FROM people WHERE {side()} = ? AND kind != 'visitor'", (key,)).fetchone() if len(key) > 30 else None      # confirmed while the college computer was off: the number can be another one (twin.take)

    def side():
        """The public link and the college Wi-Fi are two addresses, so the browser keeps two cookies: one key for each."""
        return "far_key" if g.get("far") else "own_key"

    def begun():
        """What was written on the first page: {"id"} of somebody in the register, or {"new": details}. Kept in the signed cookie, nothing is saved yet."""
        found = session.get("join")
        return found if isinstance(found, dict) and time.time() - found.get("at", 0) < MINUTES * 60 else None

    def known(found):
        return db().execute("SELECT * FROM people WHERE id = ? AND active = 1 AND kind != 'visitor'", (found["id"],)).fetchone() if found and "id" in found else None

    def begin(**what):
        session["join"] = {**what, "at": time.time(), "key": secrets.token_hex(8)}
        session.permanent = True
        return redirect(url_for("phone_join"))

    @app.route("/join", methods=["GET", "POST"])
    def phone_join():
        if closed():
            return closed()
        error, form, have = None, {}, request.args.get("have") == "1"
        if request.method == "POST":
            session.pop("join", None)
            form = request.form
            if form.get("again") == "1":
                return redirect(url_for("phone_join"))
            if form.get("have") == "1":
                have = True
                person, error = phone.identify(db(), form.get("number"), form.get("name"))
                if person and twin.COPY and enroll.status(db(), person["id"]) != "none":
                    person, error = None, twin.FACE               # the numbers of the saved face never leave the college
                if person:
                    return begin(id=person["id"])
            else:
                kind = form.get("kind") if form.get("kind") in leave.GROUPS else "student"
                new, error = details(db(), form, kind, setting("branches"))
                old = new.pop("old") if new else None
                if old and old["active"] and phone.same_name(new["name"], old["name"]) and twin.COPY and enroll.status(db(), old["id"]) != "none":
                    old, new, error = None, None, twin.FACE
                if old and old["active"] and phone.same_name(new["name"], old["name"]):      # the office has entered this person already
                    return begin(id=old["id"], phone=new["phone"])
                if old:
                    error = f"The number {new['number']} is registered in this class with another name. Check your number, or ask the college office."
                elif new:
                    return begin(new=new)
        found = begun() if request.method == "GET" else None
        person = known(found)
        if (me() or asked()) and not found and request.method == "GET" and request.args.get("other") != "1":
            return redirect(url_for("phone_me"))
        new = found.get("new") if found else None
        state = enroll.status(db(), person["id"]) if person else None
        return render_template("join.html", person=person, new=new, team=classes.title(new["kind"], *new["place"]) if new else "", error=error, form=form, have=have,
                               KINDS=gate.KINDS, GROUPS=leave.GROUPS, branches=setting("branches"), offices=classes.OFFICES, COURSES=classes.COURSES, YEARS=classes.YEARS,
                               state=state, moves=self_entry.steps(found["key"]) if state == "saved" else SIDES), 400 if error else 200

    @app.post("/join/face")
    def phone_join_face():
        """The video or the photo of the face. Only here something is saved."""
        found = begun()
        person, new = known(found), found.get("new") if found else None
        if closed():
            return answer(False, "Registration is closed.")
        if not person and not new:
            return answer(False, "This took too long. Reload the page and write your details again.")
        have = person is not None and enroll.status(db(), person["id"]) == "saved"      # only opens the ID on this phone: nothing new is saved
        young, (parent, wrong) = request.form.get("age") == "under", classes.full_name(request.form.get("parent"))
        if not have and (request.form.get("agreed") != "1" or request.form.get("age") not in ("adult", "under")):
            return answer(False, "Choose your age and tick that you agree.")
        if not have and young and wrong:
            return answer(False, "Under 18 a parent or guardian must agree. Write their first and last name.")
        count = films.setdefault(request.remote_addr or "?", [0, time.time()])
        if time.time() - count[1] > VIDEO_MINUTES * 60:
            count[:] = [0, time.time()]
        if count[0] >= far.many(VIDEOS):
            return answer(False, f"Too many tries. Wait {VIDEO_MINUTES} minutes, or go to security at the main gate.", stop=True)
        count[0] += 1
        asked = self_entry.tasks.pop(found["key"], None) if have else None
        if have and (not asked or time.time() - asked["at"] > self_entry.LIVE):
            return answer(False, "That took too long. Read the steps and record at once.", moves=self_entry.steps(found["key"]))
        files = [f.read() for f in request.files.getlist("photo")[:alive.MOST]]
        with self_entry.two:
            seen = one_photo(files) if request.form.get("still") == "1" and not have else alive.check(files, asked["moves"] if have else SIDES)
        if have and not seen["ok"]:
            return answer(False, seen["text"], moves=self_entry.steps(found["key"]))
        if seen["vec"] is None:
            return answer(False, seen["text"])
        vec, note = seen["vec"], f"own phone, {'live face' if seen['live'] else 'photo'}{', parent ' + parent if young else ', 18 or older'}"
        with making:
            if have:
                like, other = self_entry.compare(db(), person["id"], vec)
                if like is None or other or like < faces.OTHER:
                    activity.add(db(), gate.OWN, "People", f"Somebody tried to open the ID of {person['name']} ({person['code']}) with another face.", warn=True)
                    db().commit()
                    return answer(False, f"This is not the face of {person['name']}. An ID opens only for its own face.", title="Not your ID", stop=True)
                if like < faces.SAME:
                    return answer(False, "The face is not clear enough to compare. Turn towards the light and take off cap and glasses.", moves=self_entry.steps(found["key"]))
                return finish(person["id"], "Your ID is on this phone now.")
            if new and joining.same_face(db(), vec):
                return answer(False, "You have registered already. The college office checks it. Open this page on the phone where you registered, or ask the office.", title="Registered already", stop=True)
            owner = enroll.owner(db(), vec) or sent_by(db(), vec)
            if owner and (not person or owner != person["id"]):
                return answer(False, "This face has an ID already. Choose \u201cI have an ID\u201d and write the number and name you used. If that is wrong, go to the college office.", title="Registered already", stop=True)
            photo = cv2.imencode(".jpg", seen["picture"], [cv2.IMWRITE_JPEG_QUALITY, 92])[1].tobytes()
            check = bool(setting("join_check"))
            if person:
                if enroll.status(db(), person["id"]) == "waiting" and owner != person["id"]:
                    return answer(False, "Somebody has sent another face for this ID. Go to security at the main gate with your college ID card.", title="Go to security", stop=True)
                like = enroll.like_photo(db(), person["id"], vec)
                if like is not None and like < faces.OTHER:
                    return answer(False, "This does not look like the photo in the register. Go to security at the main gate with your college ID card.", title="Not the same person", stop=True)
                check = check and not (like is not None and like >= faces.SAME)
                code = person["code"]
                if not person["phone"] and found.get("phone"):
                    db().execute("UPDATE people SET phone = ? WHERE id = ?", (found["phone"], person["id"]))
            else:
                free = details(db(), {**new, "branch": new["place"][1], "course": new["place"][0], "year": str(new["place"][2]), "post": new.get("post", "")}, new["kind"], setting("branches"))[0]
                if not free or free["old"]:
                    return answer(False, "This number was registered a moment ago. Go to the college office.", stop=True)
                number = joining.add(db(), free, vec, note, seen["live"], g.far)
                db().execute("UPDATE joins SET photo = ? WHERE id = ?", (tools.waiting_photo(number, photo), number))
                activity.add(db(), gate.OWN, "People", f"{free['name']} registered with the own phone and waits for the college office.")
                return finish(f"w{number}", "Your registration is sent. The college office checks it.")
            check = check or not seen["live"] or g.far             # not sure that it was a living face, or registered at home: security has to look at the person
            if not person["photo"]:
                tools.save_photo(code, photo, own=True)
            enroll.reject(db(), person["id"])
            enroll.wait(db(), person["id"], vec, note)
            if not check:
                enroll.confirm(db(), person["id"], "the photo of the office" if person["photo"] else "the settings of the office")
            db().execute("UPDATE people SET joined = ? WHERE id = ?", ("new" if check else "ok", person["id"]))
            activity.add(db(), gate.OWN, "People", f"{person['name']} ({code}) registered with the own phone.")
            database.bump(db())
            return finish(person["id"], "Your ID is ready.")

    def finish(person, text):
        """This phone shows the ID from now on, and no other one."""
        key = secrets.token_urlsafe(24)
        table, number = ("joins", person[1:]) if str(person)[:1] == "w" else ("people", person)
        db().execute(f"UPDATE {table} SET {side()} = ? WHERE id = ?", (key, number))
        db().commit()
        session.pop("join", None)
        return keep(make_response(answer(True, text, go=url_for("phone_me"))), person, key)

    def keep(reply, person, key):
        reply.set_cookie(COOKIE, f"{person}.{key}", max_age=DAYS * 86400, httponly=True, samesite="Lax", secure=g.far)
        return reply

    # ---------------------------------------------------------------- the ID on the phone
    def now(person):
        """Everything on the page that changes by itself."""
        last = db().execute("SELECT direction, at FROM gate_log WHERE person_id = ? AND direction IN ('in', 'out') ORDER BY id DESC LIMIT 1", (person["id"],)).fetchone()
        inside, today = last is not None and last["direction"] == "in", last is not None and last["at"][:10] == database.now()[:10]
        rule, row = leave.rules(db()), leave.current(db(), person["id"])
        must = leave.closed(person["kind"], rule)
        state, line = "ok", "Not entered today. The entry is made at the main gate."
        if not person["active"]:
            state, line = "bad", "This ID is blocked. Go to the college office."
        elif marks.locked(db(), person["id"]):
            state, line = "bad", "This ID is locked, because somebody used it with another face. Go to security at the main gate."
        elif person["joined"] == "new":
            state, line = "wait", "Not checked yet. Show this page and your college ID card to security at the main gate one time."
        elif inside:
            state, line = "in", f"Inside since {last['at'][11:16] if today else last['at'][:16]}."
        elif today:
            line = f"You left at {last['at'][11:16]}."
        free = leave.going(db(), person["id"])
        go = {"state": "free", "text": "You may leave now. The camera or security at the gate writes the exit."}
        if free and state == "ok":                            # allowed: the entry has ended already
            state, line = "go", f"You may leave. Your entry ended at {free['decided_at'][11:16]}."
            go = {"state": "given", "text": f"Allowed by {free['by_user']}. Go out through the main gate until {free['until_at'][11:16]}. When you come back, scan the code at the gate again."}
        elif must:
            go = {"state": "none", "text": "You need permission to leave the campus now."}
            if not inside:
                go = {"state": "out", "text": "You are not inside the campus now. When you are inside and want to go home early, ask here."}
            elif row:
                go = {"state": row["state"], "text": {"asked": f"You asked at {row['asked_at'][11:16]}. {permission.decides(db(), person) or 'Security or the office'} has to allow it. The answer appears here.", "refused": "Your request was refused. Speak with your class teacher or the office."}.get(row["state"], "Allowed.")}
        return {"state": state, "line": line, "inside": inside and state != "bad", "leaving": state in ("in", "go"), "leave": go, "image": phone.qr_image(gate.own_text(setting("secret_key"), person["code"])) if state != "bad" else None}

    def days(person):
        """The newest days of this person: first entry, last exit, and what is red. As in the attendance of the college."""
        rows = db().execute(f"SELECT SUBSTR(at, 1, 10) AS day, MIN(CASE WHEN direction = 'in' THEN at END) AS came, MAX(CASE WHEN direction = 'out' AND how != 'night' THEN at END) AS went "
                            f"FROM {marks.CAME} WHERE person_id = ? GROUP BY day HAVING came IS NOT NULL ORDER BY day DESC LIMIT 10", (person["id"],)).fetchall()
        red = {}
        for r in db().execute(f"SELECT day, kind FROM red_marks WHERE person_id = ? AND {marks.RED} ORDER BY id", (person["id"],)):
            red.setdefault(r["day"], []).append(marks.TEXT[r["kind"]])
        today, here = database.now()[:10], leave.is_inside(db(), person["id"])

        def went(r):
            if r["day"] == today and here:
                return "Inside"
            return r["went"][11:16] if r["went"] and r["went"] > r["came"] else "Not seen"
        return [{"day": datetime.strptime(r["day"], "%Y-%m-%d").strftime("%a %d %b"), "came": r["came"][11:16], "went": went(r), "red": red.get(r["day"], [])} for r in rows]

    def asks_me(person):
        """How many students wait for the answer of this class teacher."""
        mine = permission.classes_of(db(), person["id"])
        return sum((r["course"], r["branch"], r["year"]) in mine for r in (*leave.waiting(db()), *permission.waiting_home(db()))) if mine else 0

    def gone(text="This phone has no ID now. Register, or open your ID with number, name and face."):
        return render_template("phone_note.html", title="No ID on this phone", text=text, link=url_for("phone_join"), label="Register or open my ID"), 401

    @app.get("/me")
    def phone_me():
        person = me()
        if not person:
            row = asked()
            return render_template("wait.html", row=row, KINDS=gate.KINDS) if row else gone()
        page = render_template("me.html", person=person, now=now(person), days=days(person), card=phone.qr_image(gate.card_text(setting("secret_key"), person["code"])), KINDS=gate.KINDS, branches=setting("branches"), offices=classes.OFFICES, COURSES=classes.COURSES, YEARS=classes.YEARS, teachers=permission.teachers(db(), person), my_classes=permission.classes_of(db(), person["id"]), asks=asks_me(person),
                               at_gate=time.time() - session.get("at_gate", 0) < self_entry.AT_GATE)
        return keep(make_response(page), person["id"], person[side()])      # the ID stays on this phone as long as it is used once a year

    @app.get("/me/carry")
    def phone_me_carry():
        """At the gate, in the college Wi-Fi: the ID was made at home with the public link. Brings it to the address in the Wi-Fi, with a code for one use."""
        person = me() if g.far else None
        near = phone.link("") if person else None
        if not person and asked():
            return redirect(url_for("phone_me"))
        if not near:
            return gone("There is no ID on this phone. Write your number and name at the gate, or open your ID with your face.") if g.far else (redirect(url_for("phone_me")))
        for old in [c for c, (_, until) in carried.items() if until < time.time()]:
            carried.pop(old, None)
        code = secrets.token_urlsafe(18)
        carried[code] = (person["id"], time.time() + CARRY)
        return redirect(f"{near}/me/carry/{code}")

    @app.get("/me/carry/<code>")
    def phone_me_carried(code):
        number, until = carried.pop(code, (None, 0))
        if until < time.time():
            return gone("This took too long. Scan the code at the gate again.")
        key = secrets.token_urlsafe(24)
        db().execute("UPDATE people SET own_key = ? WHERE id = ?", (key, number))
        db().commit()
        session.pop("enter", None)
        return keep(redirect(url_for("phone_me")), number, key)

    @app.get("/me/now")
    def phone_me_now():
        person = me()
        row = None if person else asked()
        if row:
            return jsonify(ok=True, state=row["state"])
        return jsonify(ok=True, **now(person)) if person else (jsonify(ok=False), 401)

    @app.get("/me/photo")
    def phone_me_photo():
        person = me()
        if not person or not person["photo"]:
            abort(404)
        twin.fetch(person["photo"])
        return send_from_directory(database.MEDIA_DIR, person["photo"], max_age=600)

    @app.post("/me/edit")
    def phone_me_edit():
        """Only when the office has allowed it (page of the person), and then one time. The office sees what was changed."""
        person = me()
        if not person:
            return answer(False, "This phone has no ID now.")
        if not person["edit_ok"]:
            return answer(False, "Only the college office can change an ID. Go there with your college ID card.")
        new, problem = details(db(), request.form, person["kind"], setting("branches"), person["id"], (person["course"], person["branch"]))
        if problem:
            return answer(False, problem)
        if new["old"]:
            return answer(False, f"The number {new['number']} belongs to somebody else in this class. Check your number, or ask the college office.")
        team = classes.title(person["kind"], *new["place"])
        old = {"name": person["name"], "number": person["number"], "class": person["team"], "post": person["post"], "phone": person["phone"]}
        fresh = {"name": new["name"], "number": new["number"], "class": team, "post": new["post"], "phone": new["phone"]}
        changed = [f"{k}: {old[k] or 'empty'} to {fresh[k] or 'empty'}" for k in old if old[k] != fresh[k]]
        if not changed:
            return answer(False, "Nothing is different. You can still correct it one time.")
        note = "; ".join(changed)[:400]
        db().execute("UPDATE people SET name = ?, number = ?, phone = ?, post = ?, course = ?, branch = ?, year = ?, team = ?, edited_at = ?, edit_note = ?, edit_ok = 0 WHERE id = ? AND edit_ok = 1",
                     (new["name"], new["number"], new["phone"], new["post"], *new["place"], team, database.now(), note, person["id"]))
        activity.add(db(), gate.OWN, "People", f"{new['name']} ({person['code']}) corrected the own details. {note}", warn=True)
        database.bump(db())
        db().commit()
        return answer(True, "Your details are corrected.", go=url_for("phone_me"))

    @app.post("/me/phone")
    def phone_me_phone():
        """The mobile number is not on the card, so it can be changed any time."""
        person = me()
        if not person or not person["active"]:
            return answer(False, "This phone has no valid ID now.")
        tel, problem = classes.mobile(request.form.get("phone"))
        if problem:
            return answer(False, problem)
        if tel == person["phone"]:
            return answer(False, "This is your number already.")
        if db().execute("SELECT 1 FROM people WHERE phone = ? AND kind != 'visitor' AND id != ?", (tel, person["id"])).fetchone():
            return answer(False, "This phone number belongs to another ID already. Write the number of your own phone.")
        db().execute("UPDATE people SET phone = ? WHERE id = ?", (tel, person["id"]))
        activity.add(db(), gate.OWN, "People", f"{person['name']} ({person['code']}) changed the own mobile number.")
        db().commit()
        return answer(True, "Your new mobile number is saved.")

    @app.post("/me/here")
    def phone_me_here():
        """Right after an entry with the own face (self_entry.py): the ID stays on this phone."""
        number, at = session.get("proved", (None, 0))
        session.pop("proved", None)
        person = db().execute("SELECT * FROM people WHERE id = ? AND active = 1 AND kind != 'visitor'", (number,)).fetchone() if time.time() - at < 5 * 60 else None
        if not person:
            return answer(False, "This took too long. Open your ID with number, name and face.", go=url_for("phone_join", have=1))
        return finish(person["id"], "Your ID is on this phone now.")

    @app.post("/me/leave")
    def phone_me_leave():
        """The short form on the profile. The page /permission can do more: stay at home, another teacher."""
        person, reason = me(), " ".join(request.form.get("reason", "").split())[:120]
        if not person or not person["active"]:
            return answer(False, "This phone has no valid ID now.")
        if not leave.closed(person["kind"], leave.rules(db())):
            return answer(False, "You need no permission now.")
        if leave.current(db(), person["id"]):
            return answer(False, "You have asked already. The answer appears on this page.")
        if not now(person)["inside"]:
            return answer(False, "You are not inside the campus.")
        if len(reason) < 3:
            return answer(False, "Write the reason, for example: doctor at 14:30.")
        known = permission.teachers(db(), person)
        teacher = known[0]["name"] if known else " ".join(request.form.get("teacher_name", "").split())[:60]
        if len(teacher) < 3:
            return answer(False, "Write the name of the teacher who should allow it.")
        leave.ask(db(), person["id"], reason, known[0]["id"] if known else None, teacher)
        db().commit()
        return answer(True, f"Your request was sent. {permission.decides(db(), person) or 'Security at the main gate'} answers it.", go=url_for("phone_me"))

    @app.context_processor
    def carry_link():
        return {"carry": lambda: far.public("/me/carry") if g.get("outside") and not g.get("far") else None}

    return SimpleNamespace(me=me)
