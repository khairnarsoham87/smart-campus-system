r"""
self_entry.py - a student makes the own entry with the own phone, on the port for phones (phone.py). Nobody has to wait for security.

    1. Scan the QR code on the screen at the gate. It changes every minute, so a saved link does not work from home or from the classroom.
    2. Write the roll number (or ID) and the name. With the own ID on this phone the profile opens at once (own_id.py), with the button for the entry.
    3. Make a short video of the own face and turn the head slowly to the sides on the page, for example left, left, right. The sides are new every time.
       The face must be the one that is saved for this ID, and it must be alive: alive.py refuses a photo, a photo on another phone and an older video.
       A number and a name alone never make an entry.

A wrong face (somebody tries it for a friend): no entry. The ID is locked and gets a red mark in the attendance, until security has checked
the person at the gate (marks.py). The pictures are compared and thrown away.
Honest limit: a live video call with the friend, held in front of the phone, moves like a real head. So the QR code belongs next to security.
"""
import hashlib
import hmac
import threading
import time

from flask import redirect, render_template, request, session, url_for

import alive
import database
import enroll
import faces
import marks
import phone

MINUTE, OLD_CODES = 60, 2     # the code changes every minute, the two before it still work
AT_GATE = 6 * 60              # seconds to finish after the code was scanned
LIVE = 120                    # seconds from the steps on the page to the finished video. Too short to get a new video from a friend at home
WRONG = 2                     # so many videos of a wrong face lock the ID. A face from the register that belongs to somebody else: at once
UNCLEAR = 4                   # so many videos that prove nothing: go to security, nothing is locked
tasks = {}                    # person id -> {"moves", "at"}: the turns that are asked for now, good for one video
bad = {}                      # person id -> [wrong faces, unclear videos, since]
two = threading.Semaphore(2)  # one check needs about 2 seconds of the computer. More than two at a time would slow down the cameras


def gate_code(secret, back=0):
    return hmac.new(secret.encode(), f"enter:{int(time.time() // MINUTE) - back}".encode(), hashlib.sha256).hexdigest()[:10]


def valid(secret, code):
    return any(hmac.compare_digest(gate_code(secret, back).encode(), code.encode()) for back in range(OLD_CODES + 1))


def steps(person):
    """The turns this person has to do in the video. A reload of the page does not give other ones."""
    for old in [k for k, v in tasks.items() if time.time() - v["at"] > LIVE]:
        tasks.pop(old, None)
    return tasks.setdefault(person, {"moves": alive.task(), "at": time.time()})["moves"]


def compare(db, person, vec):
    """-> (how similar to the saved face of this person, id of somebody else whose face this clearly is)"""
    with enroll.lock:
        faces.load(db)
        like = faces.score(person, vec)
        who, best, second = faces.best(vec)
    other = who if who not in (None, person) and best >= faces.limit() and best - second >= faces.CLEARER else None
    return like, other


def register(app, db, answer, setting, own):
    def ready():
        return setting("phone_on") and setting("self_on") and setting("face_on") and enroll.ready()

    def note(title, text, status=200):
        return render_template("phone_note.html", title=title, text=text), status

    def closed():
        if not ready():
            return note("Entry by phone is closed", "Go to the main gate. The camera there or security makes your entry.", 403)
        if time.time() - session.get("at_gate", 0) > AT_GATE:
            return note("Scan the code at the main gate", "The entry by phone works only at the gate. Scan the QR code on the screen there with the camera of your phone.", 403)
        return None

    def entering():
        number, at = session.get("enter", (None, 0))
        return db().execute("SELECT * FROM people WHERE id = ? AND kind != 'visitor'", (number,)).fetchone() if time.time() - at < AT_GATE else None

    def entry(person):
        """The entry that is valid now, or None."""
        last = db().execute("SELECT direction, at FROM gate_log WHERE person_id = ? AND direction IN ('in', 'out') ORDER BY id DESC LIMIT 1", (person["id"],)).fetchone()
        return last["at"] if last and last["direction"] == "in" and last["at"][:10] == database.now()[:10] else None

    def lock(person, other):
        marks.add(db(), person["id"], "face", "Own phone", other)
        db().commit()
        bad.pop(person["id"], None)
        return answer(False, f"This is not the face of {person['name']}. No entry was made. The ID is locked now, and {person['name']} has to go to security at the main gate.", locked=True)

    @app.context_processor
    def gate_link():
        """For the Main gate page and the screen at the gate."""
        def enter_code():
            address = phone.link(url_for("phone_enter_code", code=gate_code(setting("secret_key")))) if ready() else None
            return {"image": phone.qr_image(address), "address": address} if address else None
        return {"enter_code": enter_code}

    @app.get("/gate/code")
    def enter_code_part():
        """The QR code of this minute, for a page that is open."""
        return render_template("_enter_code.html")

    @app.get("/enter/<code>")
    def phone_enter_code(code):
        if not ready():
            return closed()
        if not valid(setting("secret_key"), code[:20]):
            return note("This code is too old", "The code on the screen changes every minute. Scan it again.", 410)
        session["at_gate"] = time.time()
        session.pop("enter", None)
        session.permanent = True
        return redirect(url_for("phone_me") if own() else url_for("phone_enter"))

    @app.route("/enter", methods=["GET", "POST"])
    def phone_enter():
        stop = closed()
        if stop:
            return stop
        error, person = None, entering()
        if request.method == "POST":
            session.pop("enter", None)
            if request.form.get("again") == "1":
                session["enter_other"] = time.time()
                return redirect(url_for("phone_enter"))
            person, error = phone.identify(db(), request.form.get("number"), request.form.get("name"))
            if person:
                session["enter"] = (person["id"], time.time())
                return redirect(url_for("phone_enter"))
        elif not person and own() and time.time() - session.get("enter_other", 0) > AT_GATE:      # the ID is on this phone: nothing to type
            person = own()
            session["enter"] = (person["id"], time.time())
        state = None
        if person:
            state = "blocked" if not person["active"] else "locked" if marks.locked(db(), person["id"]) else "inside" if entry(person) else "new" if person["joined"] == "new" else \
                "ready" if enroll.status(db(), person["id"]) == "saved" else "no face"
        return render_template("enter.html", person=person, error=error, state=state, since=entry(person) if person else None, join=setting("join_on"),
                               moves=steps(person["id"]) if state == "ready" else []), 400 if error else 200

    @app.post("/enter/photo")
    def phone_enter_photo():
        if closed():
            return answer(False, "This took too long. Scan the QR code at the gate again.")
        person = entering()
        if not person or not person["active"]:
            return answer(False, "This took too long. Scan the QR code at the gate again.")
        if marks.locked(db(), person["id"]):
            return answer(False, "This ID is locked. Go to security at the main gate.", locked=True)
        if entry(person):
            return answer(True, f"{person['name']} is inside since {entry(person)[11:16]}.", done=True)
        if person["joined"] == "new":
            return answer(False, "Show your college ID card to security at the main gate one time. After that your phone makes the entry.", stop=True)
        count = bad.setdefault(person["id"], [0, 0, time.time()])
        if time.time() - count[2] > phone.TRY_MINUTES * 60:
            count[:] = [0, 0, time.time()]
        if count[1] >= UNCLEAR:
            return answer(False, "The face could not be checked. Go to security at the main gate.", stop=True)
        if enroll.status(db(), person["id"]) != "saved":
            return answer(False, "No face is saved for this ID. Go to security at the main gate.", stop=True)
        asked = tasks.pop(person["id"], None)                      # good for one video
        if not asked or time.time() - asked["at"] > LIVE:
            return answer(False, "That took too long. Read the steps and record at once.", moves=steps(person["id"]))
        with two:
            seen = alive.check([f.read() for f in request.files.getlist("photo")[:alive.MOST]], asked["moves"])

        def again(text):
            count[1] += 1 if seen["ok"] or seen["why"] in alive.WRONG else 1 / 3      # too dark, too short, face not visible: that is no try to cheat
            if count[1] >= UNCLEAR:
                return answer(False, text + " That was the last try. Go to security at the main gate.", stop=True)
            return answer(False, text, moves=steps(person["id"]))
        if seen["vec"] is None:
            return again(seen["text"])
        like, other = compare(db(), person["id"], seen["vec"])
        if like is None:
            return answer(False, "No face is saved for this ID. Go to security at the main gate.", stop=True)
        if other or like < faces.OTHER:
            count[0] += 1
            if other or count[0] >= WRONG:
                return lock(person, other)
            return answer(False, f"This is not the face of {person['name']}. Nobody can enter for somebody else. One more wrong face locks this ID.", moves=steps(person["id"]))
        if not seen["ok"]:
            return again(seen["text"])
        if like < faces.SAME:
            return again("The face is not clear enough to compare. Turn towards the light and take off cap and glasses.")
        if entry(person):                                          # two phones at the same moment
            return answer(True, f"{person['name']} is inside since {entry(person)[11:16]}.", done=True)
        bad.pop(person["id"], None)
        now = database.now()
        db().execute("INSERT INTO gate_log (person_id, direction, how, at, by_user) VALUES (?, 'in', 'self', ?, 'Own phone')", (person["id"], now))
        db().commit()
        mine = own()
        if not mine:                                              # the face was proved a second ago: the ID may stay on this phone, if the person wants it
            session["proved"] = (person["id"], time.time())
        return answer(True, f"Entry at {now[11:16]}. Welcome, {person['name']}. The cameras know you now.", done=True, keep=None if mine else url_for("phone_me_here"),
                      profile=url_for("phone_me") if mine and mine["id"] == person["id"] else None)
