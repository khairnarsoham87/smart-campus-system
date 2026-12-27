"""
byhand.py - incidents that a person reports, not the AI.

Three ways:  "Report an incident" (what, where, when, photo)
             "Make an incident" on the page Recordings (the video of that moment becomes the clip, so it is kept)
             Emergency: alarm on every open screen and on Telegram until somebody has looked at it. Also on the phone of the guard.

The name of the person is saved with it. Nothing here is ever shown as something the AI saw.
"""
import os
import threading
import time
from datetime import datetime

import cv2

import database
import enroll
import notify
import recorder
import rules as rulebook

NO_CAMERA = "No camera"
BEFORE = 5                # the clip starts this many seconds before the moment
EMERGENCY_CLIP = (30, 60) # seconds before and after the button was pressed
SAME_PLACE = 600          # the button pressed again within 10 minutes at the same place: one incident, one alarm


def media(number, name):
    path = os.path.join(database.MEDIA_DIR, "incidents", str(number))
    os.makedirs(path, exist_ok=True)
    return os.path.join(path, name)


def live_picture(camera_id):
    """What the camera shows now, or None when the picture is old."""
    path = os.path.join(database.LIVE_DIR, f"{camera_id}.jpg")
    try:
        if time.time() - os.path.getmtime(path) > 15:
            return None
        with open(path, "rb") as file:
            return enroll.open_picture(file.read())
    except OSError:
        return None


def create(db, who, kind, camera, place, text, start, seconds=0, photo=None, active=False):
    """camera = row of the table cameras or None. Gives the number of the new incident."""
    about = rulebook.BY_HAND[kind]
    test = 1 if database.get_setting(db, "test_mode") else 0
    begin, end = datetime.fromtimestamp(start).strftime(database.TIME_FORMAT), datetime.fromtimestamp(start + seconds).strftime(database.TIME_FORMAT)
    number = db.execute(
        "INSERT INTO incidents (camera_id, camera_code, place, rule, title, severity, details, state, started_at, last_seen, ended_at, review, reviewed_by, is_test, by_user) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (camera["id"] if camera else None, camera["code"] if camera else NO_CAMERA, camera["place"] if camera else place, kind, about["title"], about["severity"], text,
         "active" if active else "ended", begin, end, None if active else end, "New" if active else "Real", None if active else who, test, who)).lastrowid
    picture = photo if photo is not None else live_picture(camera["id"]) if camera and active else None
    if picture is not None:
        cv2.imwrite(media(number, "snapshot.jpg"), picture, [cv2.IMWRITE_JPEG_QUALITY, 88])
        db.execute("UPDATE incidents SET snapshot = ? WHERE id = ?", (f"incidents/{number}/snapshot.jpg", number))
    database.add_note(db, number, who, ("Pressed the emergency button. " if active else "Reported by hand. ") + (text or ""))
    db.commit()
    return number


def attach_clip(number, camera_id, start, end):
    """Takes the video out of the recordings. The last minute is still being written, so this can take two minutes."""
    db = database.connect()
    try:
        while time.time() < end + recorder.FILM_SECONDS + 15 and not db.execute("SELECT 1 FROM films WHERE camera_id = ? AND end_at >= ?", (camera_id, end)).fetchone():
            time.sleep(3)
        if not db.execute("SELECT 1 FROM incidents WHERE id = ? AND clip IS NULL", (number,)).fetchone():
            return False
        part, path = media(number, "clip.part.mp4"), media(number, "clip.mp4")
        with recorder.cutting:
            real = recorder.cut(db, camera_id, start, end, part)
        if real is None:
            return False
        os.replace(part, path)
        row = db.execute("SELECT * FROM incidents WHERE id = ?", (number,)).fetchone()
        if not row:                                                # deleted in the meantime
            os.remove(path)
            return False
        if not row["snapshot"]:
            began = datetime.strptime(row["started_at"], database.TIME_FORMAT).timestamp()
            picture = recorder.picture_at(path, max(0, began - real))
            if picture is not None:
                cv2.imwrite(media(number, "snapshot.jpg"), picture, [cv2.IMWRITE_JPEG_QUALITY, 88])
                db.execute("UPDATE incidents SET snapshot = ? WHERE id = ?", (f"incidents/{number}/snapshot.jpg", number))
        db.execute("UPDATE incidents SET clip = ?, clip_start = ? WHERE id = ?",
                   (f"incidents/{number}/clip.mp4", datetime.fromtimestamp(real).strftime(database.TIME_FORMAT), number))
        db.commit()
        return True
    except Exception as error:                                     # the report itself is saved, only the video is missing
        print(f"Clip of incident {number} could not be made: {error}", flush=True)
        return False
    finally:
        db.close()


def clip_later(number, camera_id, start, end):
    threading.Thread(target=attach_clip, args=(number, camera_id, start, end), daemon=True).start()


def resume():
    """After a restart: clips of the last day that were still waiting."""
    db = database.connect()
    border = datetime.fromtimestamp(time.time() - 86400).strftime(database.TIME_FORMAT)
    for row in db.execute("SELECT * FROM incidents WHERE by_user IS NOT NULL AND clip IS NULL AND camera_id IS NOT NULL AND started_at > ?", (border,)).fetchall():
        begin = datetime.strptime(row["started_at"], database.TIME_FORMAT).timestamp()
        before, after = EMERGENCY_CLIP if row["rule"] == "emergency" else (BEFORE, 60)
        length = datetime.strptime(row["last_seen"], database.TIME_FORMAT).timestamp() - begin if row["rule"] != "emergency" else 0
        clip_later(row["id"], row["camera_id"], begin - before, begin + (length or after))
    db.close()


def emergency(db, who, camera, place, text):
    """(incident number, is it a new one)"""
    since = datetime.fromtimestamp(time.time() - SAME_PLACE).strftime(database.TIME_FORMAT)
    open_one = db.execute("SELECT id FROM incidents WHERE rule = 'emergency' AND state = 'active' AND place = ? AND started_at > ? ORDER BY id DESC",
                          (camera["place"] if camera else place, since)).fetchone()
    if open_one:
        db.execute("UPDATE incidents SET times = times + 1, last_seen = ? WHERE id = ?", (database.now(), open_one["id"]))
        database.add_note(db, open_one["id"], who, "Pressed the emergency button again. " + text)
        db.commit()
        return open_one["id"], False
    now = time.time()
    number = create(db, who, "emergency", camera, place, text, now, active=True)
    if camera:
        clip_later(number, camera["id"], now - EMERGENCY_CLIP[0], now + EMERGENCY_CLIP[1])
    settings = database.all_settings(db)
    if not settings["test_mode"]:
        row = db.execute("SELECT * FROM incidents WHERE id = ?", (number,)).fetchone()
        notify.send_later(settings["telegram_token"], settings["telegram_chat"],
                          notify.alert_text(row["title"], "High", row["place"], row["camera_code"], row["started_at"], text, by=who),
                          os.path.join(database.MEDIA_DIR, row["snapshot"]) if row["snapshot"] else None)
    return number, True


def register(app, db, answer, setting):
    from flask import g, redirect, render_template, request, url_for

    def everyone():
        return db().execute("SELECT id, code, place FROM cameras ORDER BY code").fetchall()

    def where():
        """The place of the form: a camera, or a written place."""
        camera = db().execute("SELECT * FROM cameras WHERE id = ?", (request.form.get("camera", 0, type=int),)).fetchone()
        return camera, " ".join(request.form.get("place", "").split())[:60]

    def words(name="text", most=1000):
        return request.form.get(name, "").strip()[:most]

    def raise_alarm(target):
        camera, place = where()
        if not camera and not place:
            return answer(False, "Choose the place, so help knows where to go.", target)
        number, new = emergency(db(), g.user["name"], camera, place, words(most=300))
        return answer(True, "The alarm is on." if new else "The alarm for this place is on already. Your message was added.", url_for("incident", number_=number) if not g.outside else target,
                      number=number, url=url_for("incident", number_=number) if not g.outside else None)

    @app.context_processor
    def places():
        return {"alarm_places": everyone} if g.get("user") else {}

    @app.post("/emergency")
    def emergency_now():
        return raise_alarm(url_for("dashboard"))

    @app.post("/phone/emergency")
    def phone_emergency():
        return raise_alarm(url_for("phone_home"))

    @app.route("/incidents/report", methods=["GET", "POST"])
    def incident_report():
        if request.method == "GET":
            return render_template("report.html", cameras=everyone(), now=datetime.now().strftime("%Y-%m-%dT%H:%M"))
        form, target = request.form, url_for("incident_report")
        camera, place = where()
        text, kind = words(), form.get("kind")
        if kind not in rulebook.BY_HAND or kind == "emergency":
            return answer(False, "Choose what happened.", target)
        if not camera and not place:
            return answer(False, "Choose a camera or write the place.", target)
        if not text:
            return answer(False, "Write in a few words what happened.", target)
        seconds = max(10, min(600, form.get("seconds", 60, type=int)))
        exact = form.get("at", type=float)                         # from the page Recordings: this very second
        if exact:
            start = exact
        else:
            try:
                start = datetime.strptime(form.get("when", ""), "%Y-%m-%dT%H:%M").timestamp()
            except ValueError:
                return answer(False, "Enter the day and the time.", target)
        if start > time.time() + 60:
            return answer(False, "This time is in the future. Correct the time.", target)
        photo, file = None, request.files.get("photo")
        if file and file.filename:
            photo = enroll.open_picture(file.read())
            if photo is None:
                return answer(False, "The photo could not be read. Use a JPG or PNG picture.", target)
        number = create(db(), g.user["name"], kind, camera, place, text, start, seconds if exact else 0, photo)
        if camera:
            clip_later(number, camera["id"], start - BEFORE, start + seconds)
        return answer(True, f"Incident {number} saved.", url_for("incident", number_=number), url=url_for("incident", number_=number))
