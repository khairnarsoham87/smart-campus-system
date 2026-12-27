r"""
gate.py - the main gate: who may come in, and who came in.

Every student (ST-00001), teacher (SF), member of the other staff (NT), the office (OF) and the services (SV) and visitor (VS) has an ID and a QR code on the ID card.
The same ID can be on the own phone (own_id.py): there the code changes twice a minute, so a picture of it is worth nothing.
Security scans the card with a camera, or types the ID. The system then shows the name and photo and writes the entry.
A visitor gets a pass with an end time. The card proves who somebody is, and a person looks at the photo.
The face is saved only after the person agreed (faces.py). The saved face of a visitor is deleted at the exit.
The QR code contains a signature made with the secret key of this system, so nobody can invent a valid code.
"""
import csv
import hashlib
import hmac
import io
import json
import os
import secrets
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import cv2
import numpy as np
from flask import Response, abort, g, jsonify, redirect, render_template, request, send_from_directory, url_for

import classes
import database
import enroll
import leave
import marks
import permission
import names
import twin

KINDS = {"student": ("Student", "ST"), "staff": ("Teaching staff", "SF"), "support": ("Non-teaching staff", "NT"), "office": ("Office staff", "OF"), "service": ("Security and services", "SV"), "visitor": ("Visitor", "VS")}
OWN = "Own phone"            # people.created_by of somebody who registered without the office
HOW = {"scan": "Card scanned", "typed": "ID typed", "pass": "Visitor pass", "face": "By face", "seen": "By face, inside", "forgot": "Without a scan", "cancel": "Cancelled by security",
       "night": "End of the day", "phone": "Card scanned, phone", "self": "Own phone, face checked", "card": "Card and face", "own": "ID on the phone", "nopass": "Left without permission", "allowed": "Allowed to leave", "office": "Allowed by the office", "picture": "Picture of the ID card", "checked": "Checked by security",
       "mark": "No entry at the gate, seen by a camera", "fine": "Seen by a camera, marked as fine"}
OWN_CODE, OWN_OLD = 30, 2    # the QR code of an ID on a phone changes every 30 seconds, the two before it still work
AGAIN_SECONDS = 15           # the same card in front of the camera for some seconds = one scan
PAGE_SIZE = 50
WARN_DAYS, WARN_PERIOD = 3, 30   # no scan on 3 days within 30 days = strict warning
MOST_ROWS = 25000            # people in one CSV file


def signature(secret, code):
    return hmac.new(secret.encode(), f"gate:{code}".encode(), hashlib.sha256).hexdigest()[:12]


def qr_text(secret, code):
    return f"SC:{code}:{signature(secret, code)}"


def own_text(secret, code, back=0):
    """The QR code of an ID on the own phone. It carries the time, so a screenshot sent to a friend is too old when it arrives."""
    slot = int(time.time() // OWN_CODE) - back
    return f"SP:{code}:{hmac.new(secret.encode(), f'own:{code}:{slot}'.encode(), hashlib.sha256).hexdigest()[:12]}"


def card_text(secret, code):
    """The QR code on the ID card that a person saved as a picture. A picture can be sent to a friend, so it never makes an entry without a look at the face."""
    return f"SI:{code}:{hmac.new(secret.encode(), f'picture:{code}'.encode(), hashlib.sha256).hexdigest()[:12]}"


def ours(text):
    """A QR code that is not from this system must not be taken for a typed number."""
    return text if text[:3].upper() in ("SC:", "SP:", "SI:") else "SC:foreign"


def read_text(secret, text):
    """What was scanned or typed -> (ID, 'scan' / 'own' / 'picture' / 'typed'), or (None, reason)."""
    text = (text or "").strip()[:80]
    if text.upper().startswith("SI:"):
        parts = text.split(":")
        code = parts[1].upper() if len(parts) == 3 else ""
        if code and hmac.compare_digest(parts[2].lower().encode(), card_text(secret, code).split(":")[2].encode()):
            return code, "picture"
        return None, "This QR code was not made by this system. Do not let the person in without a check."
    if text.upper().startswith("SP:"):
        parts = text.split(":")
        code = parts[1].upper() if len(parts) == 3 else ""
        if code and any(hmac.compare_digest(own_text(secret, code, back).split(":")[2].encode(), parts[2].lower().encode()) for back in range(-1, OWN_OLD + 1)):
            return code, "own"
        return None, "This code is too old. It must be the ID that is open on the phone now, not a picture of it."
    if text.upper().startswith("SC:"):
        parts = text.split(":")
        code = parts[1].upper() if len(parts) == 3 else ""
        if code and hmac.compare_digest(parts[2].lower().encode(), signature(secret, code).encode()):
            return code, "scan"
        return None, "This QR code was not made by this system. Do not let the person in without a check."
    if not text:
        return None, "Scan a card or type an ID."
    return text.upper(), "typed"


def new_code(db, kind):
    prefix = KINDS[kind][1]
    last = db.execute("SELECT MAX(CAST(SUBSTR(code, 4) AS INTEGER)) FROM people WHERE code LIKE ?", (prefix + "-%",)).fetchone()[0]
    return f"{prefix}-{(last or 0) + 1:05d}"


def add_person(db, kind, name, number="", place=("", "", 0), phone="", meets="", valid_until=None, by="", post=""):
    """place = (course, branch, year), see classes.py"""
    code = new_code(db, kind)
    db.execute("INSERT INTO people (code, kind, name, number, post, team, course, branch, year, phone, meets, valid_until, created_by, created_at) "
               "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (code, kind, name, number, post, classes.title(kind, *place), *place, phone, meets, valid_until, by, database.now()))
    return code


FORGOT_DAYS = "(SELECT COUNT(DISTINCT SUBSTR(at, 1, 10)) FROM gate_log WHERE person_id = p.id AND how = 'forgot' AND at >= ?)"


def period_start():
    return (datetime.now() - timedelta(days=WARN_PERIOD)).strftime(database.TIME_FORMAT)


def coverage(db):
    """-> (students and staff who may come in, how many of them have a saved face)"""
    return tuple(db.execute("SELECT COUNT(*), COALESCE(SUM(EXISTS (SELECT 1 FROM faces WHERE person_id = p.id)), 0) FROM people p "
                            "WHERE active = 1 AND kind != 'visitor'").fetchone())


def register(app, db, admin, answer, setting, number, camera_choice):
    def secret():
        return setting("secret_key")

    def find(code):
        return db().execute("SELECT * FROM people WHERE code = ?", (code,)).fetchone() or abort(404)

    def field(name, size=60):
        return " ".join(request.form.get(name, "").split())[:size]

    def inside_rows():
        """People whose newest accepted scan is an entry. It stays valid until security writes the exit."""
        return db().execute(
            "SELECT p.*, l.at FROM people p JOIN gate_log l ON l.id = (SELECT MAX(id) FROM gate_log WHERE person_id = p.id AND direction IN ('in', 'out')) "
            "WHERE l.direction = 'in' ORDER BY l.id DESC").fetchall()

    def check(text, way, by="scan"):
        code, how = read_text(secret(), text)
        if not code:
            return {"ok": False, "title": "Not accepted", "message": how}
        person = db().execute("SELECT * FROM people WHERE code = ?", (code,)).fetchone()
        if not person and how == "typed":                         # the roll number, also from the barcode of the old college card, or an RFID card
            found = db().execute("SELECT * FROM people WHERE card != '' AND card = ?", (code,)).fetchall() or \
                db().execute("SELECT * FROM people WHERE number = ? COLLATE NOCASE ORDER BY branch, course, year LIMIT 30", (code,)).fetchall()
            if len(found) > 1:                                    # the same roll number in different classes
                return {"ok": False, "title": "Which one?", "message": f"{len(found)} people have the number {code}. Choose the person, or type the ID.",
                        "choices": [{"code": p["code"], "name": p["name"], "info": p["team"] or KINDS[p["kind"]][0], "photo": person_photo(p)} for p in found]}
            person = found[0] if found else None
        if not person:
            return {"ok": False, "title": "Unknown ID", "message": f"There is no {code} in the register. Make a visitor pass first."}
        code, how = person["code"], "phone" if how == "scan" and by == "phone" else how
        kind = KINDS[person["kind"]][0]
        result = {"name": person["name"], "code": code, "kind": kind, "info": ", ".join(x for x in (person["post"] or kind, person["team"], person["number"]) if x),
                  "photo": person_photo(person), "face": enroll.status(db(), person["id"]) if setting("face_on") and enroll.ready() else "off"}
        now = database.now()
        last = db().execute("SELECT * FROM gate_log WHERE person_id = ? ORDER BY id DESC LIMIT 1", (person["id"],)).fetchone()
        border = (datetime.now() - timedelta(seconds=AGAIN_SECONDS)).strftime(database.TIME_FORMAT)
        repeat = last is not None and last["at"] >= border
        reason = "This ID is blocked. Ask the office." if not person["active"] else \
            "The visitor pass has expired." if person["valid_until"] and person["valid_until"] < now else None
        accepted = db().execute("SELECT direction, at FROM gate_log WHERE person_id = ? AND direction IN ('in', 'out') ORDER BY id DESC LIMIT 1",
                                (person["id"],)).fetchone()
        is_in = accepted is not None and accepted["direction"] == "in"
        direction = "out" if way == "out" else "refused" if reason else "in"      # an expired visitor may always leave
        soon = (datetime.now() - timedelta(minutes=10)).strftime(database.TIME_FORMAT)
        inside = direction == "in" and is_in
        # the same card again. After more than 10 minutes the person probably left without a scan: a new entry
        repeat = (repeat and last["direction"] == direction) or (inside and accepted["at"] >= soon)
        if direction == "in" and not is_in and person["joined"] == "new":      # registered with the own phone: a person looks at the college ID card one time
            return result | {"ok": False, "title": "Check the college ID card", "repeat": False, "locked": True, "new": True, "ask": True,
                             "message": f"{person['name']} registered with the own phone and comes in for the first time. Are photo, name and number the same as on the college ID card?"}
        if direction == "out" and is_in and leave.missing(db(), person):
            row, teacher = leave.current(db(), person["id"]), only_teacher(person)
            if teacher:
                return result | {"ok": False, "title": "No permission to leave", "repeat": False,
                                 "message": (f"{person['name']} asked for it, {teacher} has not answered yet." if row and row["state"] == "asked" else f"{row['by_user']} refused it today." if row else
                                             f"{person['name']} has not asked yet.") + f" The class teacher {teacher} has to allow it on the phone. In an emergency an administrator can do it."}
            return result | {"ok": False, "title": "No permission to leave", "repeat": False, "leave": True,
                             "message": f"{person['name']} asked for it: {row['reason'] or 'no reason given'}. Nobody has answered yet." if row and row["state"] == "asked" else
                             f"{row['by_user']} refused it today." if row else "This person may not leave yet. Call the class teacher or the office first."}
        lock = marks.locked(db(), person["id"]) if direction == "in" and not is_in else None
        if lock:                                                  # somebody tried it with a wrong face: a person must look, then press the button
            return result | {"ok": False, "title": "Locked: check the person", "repeat": False, "locked": True,
                             "message": f"{marks.why(lock)} Compare the photo and the ID card with the person here."}
        if by == "camera" and direction == "in" and not is_in and result["face"] == "saved":
            return result | {"ok": True, "title": "Look into the camera", "repeat": False, "wait": True,
                             "message": "The entry is made when the face belongs to this card."}      # names.py compares and writes the entry
        if how == "picture" and direction == "in" and not is_in:   # a picture of a card can be sent around: first a look at the person
            return result | {"ok": False, "title": "Compare the face", "repeat": False, "locked": True, "ask": True,
                             "message": f"This is a saved picture of an ID card. Is the person here {person['name']}, as on the photo?"}
        if not repeat:
            db().execute("INSERT INTO gate_log (person_id, direction, how, at, by_user) VALUES (?, ?, ?, ?, ?)",
                         (person["id"], direction, how, now, g.user["name"]))
            if direction == "out":
                leave.went(db(), person["id"])
                if person["kind"] == "visitor":
                    forget_face(person["id"])
            db().commit()
        days = forgot_days(person["id"]) if direction == "in" else 0
        if days >= WARN_DAYS:
            result["warning"] = f"Strict warning: this person did not scan the card on {days} days within {WARN_PERIOD} days. Send them to the office."
        titles = {"in": "Entry", "out": "Exit", "refused": "Do not let in"}
        return result | {"ok": direction != "refused", "title": titles[direction], "repeat": repeat,
                         "message": reason if direction == "refused" else
                         "Goodbye." if direction == "out" else
                         f"Already inside since {accepted['at'][11:16] if accepted['at'][:10] == now[:10] else accepted['at'][:16]}. Is this the same person? A card must not be passed on." if inside else
                         "Compare the photo with the person." if person["photo"] else "Check the ID card: there is no photo in the register."}

    def unlock(code):
        """Security looked at the person and the ID card after somebody else had used this ID: the lock goes, the entry is made, the red mark stays."""
        person = find(code)
        if leave.is_inside(db(), person["id"]) and not marks.locked(db(), person["id"]):
            return answer(False, f"{person['name']} is inside already.")
        if not person["active"]:
            return answer(False, "This ID is blocked. Ask the office.")
        if person["joined"] == "new":
            enroll.confirm(db(), person["id"], g.user["name"])
            db().execute("UPDATE people SET joined = 'ok' WHERE id = ?", (person["id"],))
        marks.unlock(db(), person["id"], g.user["name"])
        db().execute("INSERT INTO gate_log (person_id, direction, how, at, by_user) VALUES (?, 'in', 'checked', ?, ?)", (person["id"], database.now(), g.user["name"]))
        db().commit()
        return answer(True, f"{person['name']} is checked and entered.")

    @app.post("/gate/unlock/<code>")
    def gate_unlock(code):
        return unlock(code)

    def only_teacher(person):
        """The class teachers who decide, when this user may not do it instead of them."""
        return "" if g.user["role"] == "admin" else permission.decides(db(), person)

    def let_out(code):
        """Security allows it and the person goes now."""
        person = find(code)
        if only_teacher(person):
            return answer(False, f"The class teacher {only_teacher(person)} has to allow this.")
        leave.let_go(db(), person["id"], g.user["name"], "At the gate")
        db().commit()
        return answer(True, f"{person['name']} may go. The exit is written.")

    @app.post("/gate/out/<code>")
    def gate_out(code):
        return let_out(code)

    @app.post("/gate/leave/<code>")
    def gate_leave(code):
        """The answer to somebody who asked on the own phone."""
        person, allowed = find(code), request.form.get("allow") == "1"
        if only_teacher(person):
            return answer(False, f"The class teacher {only_teacher(person)} has to answer this.")
        if allowed:
            leave.let_go(db(), person["id"], g.user["name"])
        else:
            leave.decide(db(), person["id"], False, g.user["name"])
        db().commit()
        return answer(True, f"{person['name']} may leave. The entry is ended, and the phone shows it. The way out is free for {leave.MINUTES} minutes." if allowed else f"{person['name']} may not leave. The phone shows it.")

    @app.post("/gate/free")
    @admin
    def gate_free():
        """The college closes early: today everybody may leave, and no camera reports it."""
        free = request.form.get("free") == "1"
        database.set_setting(db(), "exit_free", database.now()[:10] if free else "")
        database.bump(db())
        db().commit()
        return answer(True, "Everybody may leave today." if free else "From now on a permission is needed again.")

    def person_photo(person):
        return url_for("phone_picture" if g.get("phone") else "media", name=person["photo"]) if person["photo"] else None

    def forget_face(person):
        enroll.forget(db(), person)

    @app.post("/phone/waiting/<code>")
    def phone_waiting(code):
        """Security has seen the ID card of somebody who registered with the own phone: is it the same person?"""
        person = find(code)
        new = person["joined"] == "new"
        if request.form.get("same") == "1":
            count = enroll.confirm(db(), person["id"], g.user["name"]) or new
            message = f"{person['name']} is checked. From now on the face is enough." if new else f"Face of {person['name']} confirmed. From now on no scan is needed."
            db().execute("UPDATE people SET joined = 'ok' WHERE id = ? AND joined = 'new'", (person["id"],))
        else:
            count = enroll.status(db(), person["id"]) == "waiting" or new
            message = f"The photo sent for {person['name']} is deleted."
            if new and person["created_by"] == OWN:
                remove(person)
                message = f"The registration of {person['name']} is deleted."
            else:
                enroll.reject(db(), person["id"])
                if new:
                    db().execute("UPDATE people SET joined = NULL, own_key = NULL, far_key = NULL WHERE id = ?", (person["id"],))
                    if "-own" in (person["photo"] or ""):
                        remove_photo(person["photo"])
                        db().execute("UPDATE people SET photo = NULL WHERE id = ?", (person["id"],))
        db().commit()
        return answer(bool(count), message if count else "Nothing is waiting for this person.", request.referrer if "/people" in (request.referrer or "") else url_for("gate"))

    @app.get("/phone/picture/<path:name>")
    def phone_picture(name):
        """The register photo on the phone of security. Nothing else from the media folder."""
        if not g.user or not name.startswith("people/"):
            abort(404)
        twin.fetch(name)
        return send_from_directory(database.MEDIA_DIR, name, max_age=600)

    def save_face(person, picture, where):
        """A photo of somebody who agreed -> (saved?, message). Used at the gate, on the People page and on the phone of security. The caller commits."""
        vec, problem = enroll.face_of(picture)
        if vec is None:
            return False, problem
        other = enroll.owner(db(), vec)
        if other and other != person["id"]:
            row = db().execute("SELECT name, code FROM people WHERE id = ?", (other,)).fetchone()
            return False, f"This face is already saved for {row['name']} ({row['code']}). Check whose card this is."
        if not other and enroll.status(db(), person["id"]) == "saved":
            return False, f"This is not the saved face of {person['name']}. Check whose card this is."
        like = enroll.like_photo(db(), person["id"], vec)
        if like is not None and like < enroll.faces.OTHER and g.user["role"] != "admin":
            return False, f"This does not look like the photo of {person['name']} in the register. Check whose card this is."
        enroll.store(db(), person["id"], vec, f"{where}, {g.user['name']}")
        return True, f"Face of {person['name']} saved."

    @app.post("/gate/photo/check")
    def gate_photo_check():
        """Is the photo good enough? Asked while the person is still standing there. Nothing is saved."""
        file = request.files.get("photo")
        vec, problem = enroll.face_of(enroll.open_picture(file.read() if file else b""))
        return jsonify(ok=vec is not None, message=problem or "The face is clear.")

    @app.post("/gate/photo/<code>")
    def gate_photo(code):
        """Photo of somebody who is in the register already, from a file or a camera: the photo for security, and the face for the cameras."""
        person, file, admin_ = find(code), request.files.get("photo"), g.user["role"] == "admin"
        data = file.read() if file else b""
        picture, agreed = enroll.open_picture(data), request.form.get("agreed") == "1"
        if picture is None:
            return answer(False, enroll.face_of(None)[1])
        if not agreed and not admin_:
            return answer(False, "Ask the person first, then set the tick.")
        if not agreed:
            save_photo(code, data)
            db().commit()
            return answer(True, f"Photo of {person['name']} saved. The cameras do not know the face, because the permission is missing.")
        if not setting("face_on"):
            return answer(False, "Face recognition is switched off in Settings.")
        saved, message = save_face(person, picture, "at the gate" if request.form.get("where") == "gate" else "on the People page")
        if saved and (admin_ or not person["photo"]):
            save_photo(code, data)
        db().commit()
        return answer(saved, message + (" The name appears on the live picture as soon as a camera sees the face." if saved else ""))

    @app.post("/gate/face/<code>")
    def gate_face(code):
        """The person at the gate agreed: the engine saves the face while the person is in front of the camera."""
        person = find(code)
        if not setting("face_on"):
            return answer(False, "Face recognition is switched off in Settings.", url_for("gate"))
        db().execute("UPDATE people SET face_ok = 1, face_note = ? WHERE id = ?", (f"{database.now()[:10]}, at the gate, {g.user['name']}", person["id"]))
        db().commit()
        return answer(True, f"{person['name']}, look into the camera.", url_for("gate"))

    def forgot_days(person):
        return db().execute(f"SELECT {FORGOT_DAYS} FROM people p WHERE id = ?", (period_start(), person)).fetchone()[0]

    def one_person(text):
        """An ID, a roll number or a name -> (person, None) or (None, what to do)"""
        found = db().execute("SELECT * FROM people WHERE kind != 'visitor' AND (code = ? OR name = ? COLLATE NOCASE OR (number != '' AND number = ? COLLATE NOCASE)) LIMIT 30",
                             (text.upper(), text, text)).fetchall() if text else []
        if not found and len(text) >= 3:
            found = db().execute("SELECT * FROM people WHERE kind != 'visitor' AND name LIKE ? LIMIT 6", (f"%{text}%",)).fetchall()
        if len(found) == 1:
            return found[0], None
        return None, ("Nobody in the register has this ID or name. A new person must go to the main gate." if not found else
                      "More than one person: " + "; ".join(f"{p['name']}, {p['team'] or 'no class'}, {p['code']}" for p in found[:10]) + (f"; and {len(found) - 10} more" if len(found) > 10 else "") + ". Write the ID.")

    @app.post("/incidents/<int:number_>/person")
    def incident_person(number_):
        """A hidden face: security says who it was. The person gets the red mark, and on an exit camera the exit is written."""
        row = db().execute("SELECT * FROM incidents WHERE id = ? AND rule = 'hidden'", (number_,)).fetchone() or abort(404)
        person, problem = one_person(field("who"))
        if problem:
            return answer(False, problem, url_for("incident", number_=number_))
        start = row["started_at"]
        if row["person_id"] and row["person_id"] != person["id"]:      # it was somebody else: take back what the first choice has written
            db().execute("DELETE FROM red_marks WHERE person_id = ? AND at = ? AND kind IN ('hidden', 'left')", (row["person_id"], start))
            db().execute("DELETE FROM gate_log WHERE person_id = ? AND at = ? AND direction = 'out' AND how IN ('nopass', 'id')", (row["person_id"], start))
        if row["person_id"] != person["id"]:
            marks.add(db(), person["id"], "hidden", f"{row['camera_code']}, {row['place']}", at=start)
        db().execute("UPDATE incidents SET person_id = ?, review = 'Real', reviewed_by = ? WHERE id = ?", (person["id"], g.user["name"], number_))
        text, camera = f"It was {person['name']} ({person['code']}).", db().execute("SELECT role FROM cameras WHERE id = ?", (row["camera_id"],)).fetchone()
        last = db().execute("SELECT direction, at FROM gate_log WHERE person_id = ? AND direction IN ('in', 'out') ORDER BY id DESC LIMIT 1", (person["id"],)).fetchone()
        if camera and camera["role"] == "exit" and last and last["direction"] == "in" and start[:10] <= last["at"] <= start:
            alone = leave.closed(person["kind"], leave.rules(db()), database.parse(start)) and leave.missing(db(), person)
            db().execute("INSERT INTO gate_log (person_id, direction, how, at, by_user) VALUES (?, 'out', ?, ?, ?)", (person["id"], "nopass" if alone else "id", start, g.user["name"]))
            leave.went(db(), person["id"])
            if alone:
                marks.add(db(), person["id"], "left", f"{row['camera_code']}, {row['place']}", at=start)
            text += f" The exit at {start[11:16]} is written{', without permission' if alone else ''}."
        database.add_note(db(), number_, g.user["name"], text)
        database.bump(db())
        db().commit()
        return answer(True, text + " The attendance shows it in red.", url_for("incident", number_=number_))

    @app.post("/incidents/<int:number_>/regular")
    def incident_regular(number_):
        """Staff know this person: a student or member of staff who did not scan the card. An entry is written, the alert stops, the day counts."""
        row = db().execute("SELECT * FROM incidents WHERE id = ? AND rule = 'unverified'", (number_,)).fetchone() or abort(404)
        back, now = url_for("incident", number_=number_), database.now()
        if row["started_at"][:10] != now[:10]:
            return answer(False, "This works only on the day of the incident.", back)
        person, problem = one_person(field("who"))
        if problem:
            return answer(False, problem, back)
        if not person["active"]:
            return answer(False, f"{person['name']} is blocked and may not come in. Ask the office.", back)
        db().execute("INSERT INTO gate_log (person_id, direction, how, at, by_user) VALUES (?, 'in', 'forgot', ?, ?)", (person["id"], now, g.user["name"]))
        clothes = db().execute("SELECT sig FROM incident_clothes WHERE incident_id = ?", (number_,)).fetchone()
        if clothes:
            db().execute("INSERT OR REPLACE INTO gate_clothes (person_id, sig, at) VALUES (?, ?, ?)", (person["id"], clothes["sig"], time.time()))
        days = forgot_days(person["id"])
        result = f"Strict warning: no scan on {days} days within {WARN_PERIOD} days." if days >= WARN_DAYS else f"Reminder {days} of {WARN_DAYS - 1}: scan the card at the gate."
        db().execute("UPDATE incidents SET review = 'False alarm', reviewed_by = ? WHERE id = ?", (g.user["name"], number_))
        db().execute("UPDATE no_entry SET cleared = ? WHERE incident_id = ? AND cleared IS NULL", (person["id"], number_))
        database.add_note(db(), number_, g.user["name"], f"This is {person['name']} ({person['code']}), who did not scan the card. {result}")
        db().commit()
        more = "" if clothes else " The clothes were not visible, so another camera can still report this person."
        return answer(True, f"{person['name']} is entered. {result}{more}", back)

    @app.get("/gate")
    def gate():
        inside = inside_rows()
        log = db().execute("SELECT l.*, p.code, p.name, p.kind, p.team FROM gate_log l JOIN people p ON p.id = l.person_id "
                           "ORDER BY l.id DESC LIMIT 12").fetchall()
        missed = {r["person_id"]: forgot_days(r["person_id"]) for r in log if r["how"] == "forgot"}
        locks = [dict(r, why=marks.why(r)) for r in marks.all_locked(db())]
        rule = leave.rules(db())
        now = database.now()
        counts = {k: sum(r["kind"] == k for r in inside) for k in KINDS}
        late = [r for r in inside if r["valid_until"] and r["valid_until"] < now]
        cameras = db().execute("SELECT id, code, place, role, link GLOB '[0-9]*' AND LENGTH(link) < 3 AS webcam FROM cameras WHERE is_on = 1 ORDER BY role = 'gate' DESC, code").fetchall()
        total, with_face = coverage(db())
        return render_template({"1": "_gate.html", "leaves": "_leaves.html"}.get(request.args.get("part"), "gate.html"), log=log, counts=counts, missed=missed, WARN_DAYS=WARN_DAYS, inside=inside[:20], late=late, leaves=[dict(r, waits=only_teacher(r)) for r in leave.waiting(db())], exit_rule=rule, exit_free=rule["free"] == now[:10],
                               exit_kinds=" and ".join(classes.MANY[k].lower() for k in leave.GROUPS if k in (rule["kinds"] or [])).capitalize(),
                               fresh=db().execute("SELECT COUNT(*) FROM people WHERE joined = 'new'").fetchone()[0],
                               visitors=[r for r in inside if r["kind"] == "visitor"], cameras=cameras, KINDS=KINDS, total=total, with_face=with_face, locks=locks, photo_cameras=photo_cameras(), face_on=setting("face_on") and enroll.ready(),
                               HOW=HOW, came=came_today(), scan_cameras=[c for c in cameras if c["role"] != "inside"][:4], **camera_choice(),
                               phones=db().execute("SELECT f.*, u.name AS user FROM phones f JOIN users u ON u.id = f.user_id WHERE f.active = 1 AND f.used_at >= ? ORDER BY f.id DESC LIMIT 20",
                                                   ((datetime.now() - timedelta(hours=12)).strftime(database.TIME_FORMAT),)).fetchall(), phone_on=setting("phone_on"), self_on=setting("self_on") and setting("face_on"),
                               waiting=db().execute(names.WAITING, (names.waiting_since(),)).fetchone()[0])

    @app.get("/gate/faces")
    def gate_faces():
        """The face scan: who stands in front of the gate cameras now. Asked about twice a second while the page is open."""
        people, unknown, now = {}, {"unknown": 0, "look": 0, "dark": 0}, time.time()
        for camera in db().execute("SELECT id, code FROM cameras WHERE role != 'inside' AND is_on = 1").fetchall():
            start = os.path.join(database.LIVE_DIR, f"{camera['id']}.gate")
            try:
                with open(start, "w"):                            # the engine writes the answer only while somebody asks
                    pass
                with open(start + ".json", encoding="utf-8") as file:
                    seen = json.load(file)
            except (OSError, ValueError):
                continue
            if now - seen["at"] > 3:
                continue
            for p in seen["people"]:
                if p["who"]:
                    people[p["who"]] = (p["state"], camera["code"], bool(p.get("face")), bool(p.get("saved")))
                else:
                    unknown[p["state"]] += 1
        rows = []
        for who, (state, code, face, saved) in people.items():
            person = db().execute("SELECT * FROM people WHERE id = ?", (who,)).fetchone()
            if not person:
                continue
            last = db().execute("SELECT direction, how, at FROM gate_log WHERE person_id = ? AND direction IN ('in', 'out') ORDER BY id DESC LIMIT 1", (who,)).fetchone()
            lock = marks.locked(db(), who) if state == "card" else None
            if lock:
                state = "locked"
            free = leave.going(db(), who) if state == "card" else None
            if free:
                state = "going"
            rows.append({"why": marks.why(lock) if lock else f"Allowed by {free['by_user']}. Free to go until {free['until_at'][11:16]}." if free else "", "how": HOW.get(last["how"], "") if last else "", "by_face": bool(last and last["how"] in ("face", "seen")), "face": face, "saved": saved, "code": person["code"], "name": person["name"], "info": ", ".join(x for x in (person["team"] or KINDS[person["kind"]][0], person["number"] and f"no.\u00a0{person['number']}") if x),
                         "photo": person_photo(person), "state": state, "camera": code, "at": last["at"][11:16] if last else "",
                         "today": bool(last and last["at"][:10] == database.now()[:10]),
                         "fresh": bool(last and names.seconds_ago(last["at"]) < 6)})
        return jsonify(people=rows, last=db().execute("SELECT COALESCE(MAX(id), 0) FROM gate_log").fetchone()[0], **unknown)

    def photo_cameras():
        return db().execute("SELECT id, code, place, status FROM cameras WHERE is_on = 1 ORDER BY status = 'online' DESC, role = 'gate' DESC, code").fetchall()

    def came_today():
        return db().execute("SELECT COUNT(DISTINCT person_id) FROM gate_log WHERE direction = 'in' AND at >= ?", (database.now()[:10],)).fetchone()[0]

    @app.get("/gate/board")
    def gate_board():
        """A big screen at the gate: people see their own name while they walk past. Whose name does not appear goes to the desk."""
        rows = db().execute("SELECT l.*, p.code, p.name, p.kind, p.team, p.photo FROM gate_log l JOIN people p ON p.id = l.person_id "
                            "WHERE l.direction = 'in' AND l.how NOT IN ('seen', 'forgot') AND l.at >= ? ORDER BY l.id DESC LIMIT 7", (database.now()[:10],)).fetchall()
        cameras = db().execute("SELECT id, code, place FROM cameras WHERE role = 'gate' ORDER BY code").fetchall()
        return render_template("_board.html" if request.args.get("part") else "board.html", rows=rows, cameras=cameras, KINDS=KINDS, HOW=HOW, came=came_today(), self_on=setting("phone_on") and setting("self_on") and setting("face_on"))

    @app.post("/gate/exit/<code>")
    def gate_exit(code):
        """Security cancels the entry: the person said goodbye at the gate."""
        person = find(code)
        leave.went(db(), person["id"])
        if any(r["id"] == person["id"] for r in inside_rows()):
            db().execute("INSERT INTO gate_log (person_id, direction, how, at, by_user) VALUES (?, 'out', 'cancel', ?, ?)",
                         (person["id"], database.now(), g.user["name"]))
            if person["kind"] == "visitor":
                forget_face(person["id"])
            db().commit()
        return answer(True, f"The entry of {person['name']} is cancelled.", url_for("gate"))

    @app.post("/gate/check")
    def gate_check():
        return jsonify(check(request.form.get("code"), request.form.get("way")))

    def body_step(camera):
        """After the card the person steps back: the other cameras can only know somebody whose clothes were seen here."""
        row = db().execute("SELECT s.person_id, s.at, s.face, p.name, p.code, p.face_ok, (SELECT COUNT(*) FROM faces WHERE person_id = p.id) AS looks, (SELECT direction FROM gate_log WHERE person_id = p.id ORDER BY id DESC LIMIT 1) AS direction, "
                           "(SELECT at FROM gate_clothes WHERE person_id = p.id) AS body FROM gate_seen s JOIN people p ON p.id = s.person_id "
                           "WHERE s.camera_id = ? AND s.at > ? ORDER BY s.id DESC LIMIT 1", (camera, time.time() - 120)).fetchone()
        if not row or row["direction"] != "in" and row["face"] not in ("wait", "other"):
            return None
        if row["direction"] != "in":                              # card with a saved face: no entry without the face
            return {"name": row["name"], "code": row["code"], "body": False, "face": row["face"], "ask": False, "wait_face": row["face"] == "wait", "entered": False, "done": False,
                    "slow": time.time() - row["at"] > 12}
        on = setting("face_on")
        body = row["body"] is not None and row["body"] > row["at"] + 0.5
        return {"name": row["name"], "code": row["code"], "body": body, "entered": True, "face": row["face"] if on else None, "ask": bool(on and not row["face_ok"]),
                "wait_face": bool(on and row["face_ok"] and not row["looks"]), "done": body or bool(on and row["face"] in ("saved", "same"))}

    @app.post("/gate/look/<int:number_>")
    def gate_look(number_):
        """Is there a QR code in the newest picture of this camera?"""
        try:
            with open(os.path.join(database.LIVE_DIR, f"{number_}.jpg"), "rb") as file:
                picture = cv2.imdecode(np.frombuffer(file.read(), np.uint8), cv2.IMREAD_GRAYSCALE)
        except OSError:
            picture = None
        if picture is None:
            return jsonify(found=False, picture=False)
        try:
            text, corners = cv2.QRCodeDetector().detectAndDecode(picture)[:2]
        except cv2.error:                                         # OpenCV fails on some half visible codes
            text, corners = "", None
        if not text:
            return jsonify(found=False, picture=True, step=body_step(number_))
        result = check(ours(text), request.form.get("way"), "camera")
        if result["ok"]:                                          # names.py shows the name above the person who holds this card
            x, y = np.asarray(corners).reshape(-1, 2).mean(axis=0)
            db().execute("DELETE FROM gate_seen WHERE at < ?", (time.time() - 3600,))
            db().execute("INSERT INTO gate_seen (person_id, camera_id, x, y, at, face) SELECT id, ?, ?, ?, ?, ? FROM people WHERE code = ?",
                         (number_, float(x) / picture.shape[1], float(y) / picture.shape[0], time.time(), "wait" if result.get("wait") else None, result["code"]))
            db().commit()
        return jsonify(found=True, picture=True, step=body_step(number_), **result)

    @app.post("/gate/visitor")
    def gate_visitor():
        name, (phone, problem), meets = field("name"), classes.mobile(field("phone", 20)), field("meets", 80)
        if len(name) < 2 or len(meets) < 2:
            return answer(False, "Write the name of the visitor, the phone number and whom they meet.", url_for("gate"))
        if problem:
            return answer(False, problem, url_for("gate"))
        until = datetime.now() + timedelta(hours=number(request.form.get("hours"), 1, 12, 2))
        code = add_person(db(), "visitor", name, phone=phone, meets=meets, valid_until=until.strftime(database.TIME_FORMAT), by=g.user["name"])
        person = find(code)
        db().execute("INSERT INTO gate_log (person_id, direction, how, at, by_user) VALUES (?, 'in', 'pass', ?, ?)",
                     (person["id"], database.now(), g.user["name"]))
        db().commit()
        return redirect(url_for("person_card", code=code))

    @app.get("/people/<code>/card")
    def person_card(code):
        person = find(code)
        if person["kind"] != "visitor" and g.user["role"] != "admin":
            abort(403)
        return render_template("cards.html", people=[person], KINDS=KINDS, back=url_for("gate" if person["kind"] == "visitor" else "people"))

    @app.get("/people/<code>/qr.png")
    def person_qr(code):
        person = find(code)
        if person["kind"] != "visitor" and g.user["role"] != "admin":
            abort(403)
        picture = cv2.QRCodeEncoder.create().encode(qr_text(secret(), code))
        picture = cv2.copyMakeBorder(picture, 2, 2, 2, 2, cv2.BORDER_CONSTANT, value=255)
        picture = cv2.resize(picture, None, fx=8, fy=8, interpolation=cv2.INTER_NEAREST)
        return Response(cv2.imencode(".png", picture)[1].tobytes(), mimetype="image/png")

    # ---------------- the register (admin) ----------------
    def people_query():
        kind, text, face = request.args.get("kind"), request.args.get("find", "").strip()[:60], request.args.get("face")
        used = classes.chosen(request.args)
        where, values = classes.where(used, "people")
        where.append("1")
        if request.args.get("noclass"):
            used["noclass"] = 1
            where.append("branch = '' AND kind != 'visitor'")
        if kind in KINDS:
            where.append("kind = ?")
            values.append(kind)
        if text:
            where.append("(name LIKE ? OR code LIKE ? OR number LIKE ? OR team LIKE ?)")
            values += [f"%{text}%"] * 4
        faces_of = "EXISTS (SELECT 1 FROM {} WHERE person_id = people.id)"
        rules = {"saved": faces_of.format("faces"), "none": "NOT " + faces_of.format("faces"), "waiting": faces_of.format("faces_waiting"), "blocked": "active = 0"}
        if face in rules:
            where.append(rules[face])
        used = {"kind": kind if kind in KINDS else "", "find": text, "face": face if face in rules else "", **used}
        return " AND ".join(where), values, {k: v for k, v in used.items() if v}

    @app.get("/people")
    @admin
    def people():
        where, values, used = people_query()
        total = db().execute(f"SELECT COUNT(*) FROM people WHERE {where}", values).fetchone()[0]
        pages = max(1, -(-total // PAGE_SIZE))
        page = number(request.args.get("page"), 1, pages, 1)
        rows = db().execute(f"SELECT people.*, (SELECT MAX(at) FROM gate_log WHERE person_id = people.id AND direction = 'in') AS last_in, (SELECT COUNT(*) FROM faces WHERE person_id = people.id) AS looks, "
                            f"(SELECT COUNT(*) FROM faces_waiting WHERE person_id = people.id) AS sent, {FORGOT_DAYS.replace('p.id', 'people.id')} AS forgot FROM people "
                            f"WHERE {where} ORDER BY id DESC LIMIT ? OFFSET ?", [period_start()] + values + [PAGE_SIZE, (page - 1) * PAGE_SIZE]).fetchall()
        return render_template("cards.html" if request.args.get("cards") else "people.html", people=rows, cameras=photo_cameras(), KINDS=KINDS, total=total, page=page,
                               pages=pages, used=used, WARN_DAYS=WARN_DAYS, back=url_for("people", page=page, **used), COURSES=classes.COURSES, YEARS=classes.YEARS, branches=setting("branches"), offices=classes.OFFICES, posts=classes.POSTS,
                               newest=db().execute("SELECT course, branch, year FROM people WHERE kind = 'student' AND branch != '' ORDER BY id DESC LIMIT 1").fetchone(),
                               fresh=db().execute("SELECT COUNT(*) FROM people WHERE joined = 'new'").fetchone()[0], phone_on=setting("phone_on"), join_on=setting("join_on"),
                               coverage=coverage(db()), sent=db().execute("SELECT COUNT(DISTINCT person_id) FROM faces_waiting").fetchone()[0], face_on=setting("face_on") and enroll.ready())

    @app.post("/people/new")
    @admin
    def person_new():
        kind, name = request.form.get("kind"), field("name")
        if kind not in leave.GROUPS or len(name) < 2:
            return answer(False, "Choose the group and write the full name.", url_for("people"))
        *place, problem = classes.from_form(request.form, kind, setting("branches"))
        post = classes.read_post(request.form.get("post"), kind)
        problem = problem or ("Choose the post." if kind in classes.STAFF and not post else None)
        roll, wrong_roll = classes.roll_number(field("number", 30), kind)
        tel, wrong_tel = classes.mobile(field("phone", 20))
        problem = wrong_roll or problem or wrong_tel or card_problem(field("card", 30))
        old = db().execute("SELECT name, code FROM people WHERE kind = ? AND number = ? COLLATE NOCASE AND team = ?", (kind, roll, classes.title(kind, *place))).fetchone() if not problem else None
        if old:
            problem = f"The number {roll} belongs to {old['name']} ({old['code']}) in this class already."
        if problem:
            return answer(False, problem, url_for("people"))
        code = add_person(db(), kind, name, roll, place, tel, by=g.user["name"], post=post)
        db().execute("UPDATE people SET card = ? WHERE code = ?", (field("card", 30).upper(), code))
        file = request.files.get("photo")
        data = file.read() if file and file.filename else b""
        message = save_photo(code, data)
        if data and not message:
            saved, message = face_from_photo(find(code), data) if request.form.get("agreed") == "1" else (False, "The permission was not ticked.")
            message = " Face saved, the cameras show the name now." if saved else f" The photo is saved, but the cameras do not know the face. {message} Use Add face in the list." if setting("face_on") else ""
        db().commit()
        return answer(True, f"{name} added with ID {code}.{message}", url_for("people"))

    def card_problem(card, person=0):
        """One RFID card belongs to one person."""
        old = db().execute("SELECT name, code FROM people WHERE card = ? AND id != ?", (card.upper(), person)).fetchone() if card else None
        return f"This RFID card belongs to {old['name']} ({old['code']}) already." if old else None

    def face_from_photo(person, data):
        """-> (saved?, message). Only for people who agreed."""
        vec, problem = enroll.face_of(enroll.open_picture(data))
        if vec is None:
            return False, problem
        other = enroll.owner(db(), vec)
        if other and other != person["id"]:
            row = find(db().execute("SELECT code FROM people WHERE id = ?", (other,)).fetchone()["code"])
            return False, f"This face is already saved for {row['name']} ({row['code']})."
        enroll.forget(db(), person["id"])
        enroll.store(db(), person["id"], vec, f"from the register photo, {g.user['name']}")
        return True, "Face saved."

    @app.post("/people/photo")
    @admin
    def people_photo():
        """One photo of the folder of ID card photos. The file name is the ID or the roll number: 101.jpg or ST-00001.jpg"""
        file = request.files.get("photo")
        name = os.path.splitext(os.path.basename((file.filename if file else "").replace("\\", "/")))[0].strip()[:60]
        rows = db().execute("SELECT * FROM people WHERE kind != 'visitor' AND (code = ? COLLATE NOCASE OR (number != '' AND number = ? COLLATE NOCASE)) LIMIT 2", (name, name)).fetchall()
        if len(rows) != 1:
            return answer(False, "Nobody in the register has this ID or roll number." if not rows else "More than one person has this number. Use the ID as file name.", file=name)
        data = file.read()
        problem = save_photo(rows[0]["code"], data)
        if problem:
            return answer(False, problem.strip(), file=name)
        saved, message = face_from_photo(rows[0], data) if request.form.get("agreed") == "1" and setting("face_on") else (True, "Photo saved.")
        db().commit()
        return answer(saved, message if saved else f"{message} The photo is in the register, the face is not.", file=name, person=rows[0]["name"], photo=True)

    def portrait(data):
        """Bytes of a photo -> a square picture with the face in the middle, or None."""
        picture = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if picture is None:
            return None
        height, width = picture.shape[:2]
        side = min(height, width)
        top, left = (height - side) // 4, (width - side) // 2         # a square, a little more from the top: the face
        face = enroll.face_box(picture)
        if face:                                                      # the face in the middle, with hair and shoulders
            x1, y1, x2, y2 = face
            side = int(min(side, max(64, 2.2 * max(x2 - x1, y2 - y1))))
            left = int(min(max(0, (x1 + x2 - side) / 2), width - side))
            top = int(min(max(0, (y1 + y2 - side) / 2), height - side))
        return cv2.resize(picture[top:top + side, left:left + side], (320, 320), interpolation=cv2.INTER_AREA)

    def save_photo(code, data, own=False):
        """own = taken by the person during the registration: deleted again when security says it is somebody else."""
        if not data:
            return ""
        picture = portrait(data)
        if picture is None:
            return " The photo was not saved: use a JPG or PNG picture."
        folder = os.path.join(database.MEDIA_DIR, "people")
        os.makedirs(folder, exist_ok=True)
        old = db().execute("SELECT photo FROM people WHERE code = ?", (code,)).fetchone()["photo"]
        name = f"{code}-{'own' if own else ''}{int(time.time())}.jpg" if old or own else f"{code}.jpg"      # a new name, so no browser shows the old photo
        cv2.imwrite(os.path.join(folder, name), picture)
        db().execute("UPDATE people SET photo = ? WHERE code = ?", (f"people/{name}", code))
        if old and old != f"people/{name}":
            remove_photo(old)
        return ""

    def waiting_photo(number_, data):
        """The photo of a registration that waits for the office (joining.py) -> its name."""
        picture = portrait(data)
        name = f"people/join-{number_}-{secrets.token_hex(4)}.jpg"
        os.makedirs(os.path.join(database.MEDIA_DIR, "people"), exist_ok=True)
        return name if picture is not None and cv2.imwrite(os.path.join(database.MEDIA_DIR, name), picture) else None

    def remove_photo(photo):
        try:
            os.remove(os.path.join(database.MEDIA_DIR, photo))
        except OSError:
            pass

    @app.post("/people/import")
    @admin
    def people_import():
        file = request.files.get("file")
        data = file.read() if file and file.filename else b""
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1252", "replace")
        reader = csv.DictReader(io.StringIO(text))
        columns = {(c or "").strip().lower(): c for c in reader.fieldnames or []}
        if "name" not in columns:
            return answer(False, "The first line of the file must contain the column names: name, kind, number, course, branch, year, phone.", url_for("people"))

        def cell(row, *names):
            return next((" ".join(str(row[columns[n]] or "").split())[:60] for n in names if n in columns), "")

        # the roll number starts at 1 again in every class
        known = {(r["kind"], r["team"], r["number"]) for r in db().execute("SELECT kind, team, number FROM people WHERE number != ''")}
        branches, fresh = classes.table(setting("branches")), []
        following = {k: int(new_code(db(), k)[3:]) for k in leave.GROUPS}
        cards = {r["card"] for r in db().execute("SELECT card FROM people WHERE card != ''")}
        rows, skipped, no_phone, now = [], 0, 0, database.now()
        for row in reader:
            kind = classes.read_group(cell(row, "kind", "type", "group"))
            post = classes.read_post(cell(row, "post", "designation"), kind)
            name, roll = cell(row, "name"), cell(row, "number", "roll", "roll number")
            course = classes.read_course(cell(row, "course")) if kind == "student" else ""
            year = classes.read_year(cell(row, "year"), course) if kind == "student" else 0
            branch = classes.read_branch(cell(row, "branch", "department"), (*branches.get(course, []), *classes.flat(branches), *classes.OFFICES))
            if course == "Pharmacy" and "pharm" not in branch.lower():      # "B.Pharm" stands in the column course
                branch = "D.Pharm" if cell(row, "course").lower().replace(".", "").startswith("d") else "B.Pharm"
            team = classes.title(kind, course, branch, year) if branch or course else cell(row, "class", "team")
            if len(name) < 2 or (roll and (kind, team, roll) in known) or len(rows) >= MOST_ROWS:
                skipped += 1
                continue
            if branch and course and branch not in branches[course] and len(branches[course]) < classes.MOST_BRANCHES:
                branches[course].append(branch)                       # a branch that is not in Settings yet
                fresh.append(f"{branch} ({course})")
            known.add((kind, team, roll))
            card = cell(row, "card", "rfid", "rfid card").upper()
            card = "" if card in cards else card
            cards.add(card)
            tel, wrong = classes.mobile(cell(row, "phone"))
            no_phone += bool(wrong and cell(row, "phone"))
            rows.append((f"{KINDS[kind][1]}-{following[kind]:05d}", kind, name, roll, post, team, course, branch, year, tel, "", card,
                         g.user["name"], now))
            following[kind] += 1
        db().executemany("INSERT INTO people (code, kind, name, number, post, team, course, branch, year, phone, meets, card, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
        if fresh:
            database.set_setting(db(), "branches", branches)
        db().commit()
        return answer(bool(rows), f"{len(rows)} people added." + (f" {skipped} lines skipped (no name, or the number is already in this class)." if skipped else "") +
                      (f" {no_phone} phone numbers were not valid and are left empty." if no_phone else "") +
                      (f" New branches: {', '.join(fresh)}." if fresh else ""),
                      url_for("people"))

    def remove(person):
        """Everything about this person. The caller commits."""
        forget_face(person["id"])
        for table in ("gate_log", "gate_seen", "gate_clothes", "seen", "red_marks", "leaves", "absences", "class_teachers", "incident_people", "joins"):
            db().execute(f"DELETE FROM {table} WHERE person_id = ?", (person["id"],))
        db().execute("UPDATE incidents SET person_id = NULL WHERE person_id = ?", (person["id"],))
        db().execute("UPDATE users SET person_id = NULL, active = CASE role WHEN 'admin' THEN active ELSE 0 END WHERE person_id = ?", (person["id"],))      # no ID card, no account
        db().execute("DELETE FROM people WHERE id = ?", (person["id"],))
        if person["photo"]:
            remove_photo(person["photo"])

    @app.post("/people/<code>")
    @admin
    def person_change(code):
        person = find(code)
        if request.form.get("action") == "face":
            forget_face(person["id"])
            db().commit()
            return answer(True, f"The saved face of {person['name']} is deleted.", url_for("people"))
        if request.form.get("action") == "edit":
            name = field("name")
            if person["kind"] == "visitor" or len(name) < 2:
                return answer(False, "Write the full name.")
            *place, problem = classes.from_form(request.form, person["kind"], setting("branches"), (person["course"], person["branch"]))
            problem = problem or card_problem(field("card", 30), person["id"])
            tel, wrong_tel = classes.mobile(field("phone", 20)) if field("phone", 20) and field("phone", 20) != person["phone"] else (field("phone", 20), None)
            roll, wrong_roll = classes.roll_number(field("number", 30), person["kind"]) if field("number", 30) != person["number"] else (person["number"], None)
            if wrong_roll or problem or wrong_tel:
                return answer(False, wrong_roll or problem or wrong_tel)
            db().execute("UPDATE people SET name = ?, number = ?, post = ?, phone = ?, card = ?, course = ?, branch = ?, year = ?, team = ?, edit_ok = ? WHERE id = ?",
                         (name, roll, classes.read_post(request.form.get("post"), person["kind"]), tel, field("card", 30).upper(), *place, classes.title(person["kind"], *place),
                          request.form.get("again") == "1", person["id"]))      # again: the person may correct the own details one time on the phone
            database.bump(db())
            db().commit()
            return answer(True, f"{name} ({code}) saved.")
        if request.form.get("action") == "delete":
            remove(person)
            db().commit()
            return answer(True, f"{person['name']} deleted, with photo and entries.", url_for("people"))
        db().execute("UPDATE people SET active = ? WHERE id = ?", (request.form.get("active") == "1", person["id"]))
        db().commit()
        return answer(True, f"{person['name']} can {'' if request.form.get('active') == '1' else 'not '}come in.", url_for("people"))

    return SimpleNamespace(check=check, find=find, save_face=save_face, unlock=unlock, let_out=let_out, save_photo=save_photo, waiting_photo=waiting_photo, remove_photo=remove_photo, ours=ours, one_person=one_person)
