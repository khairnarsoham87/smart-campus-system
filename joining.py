"""
joining.py - a new registration waits here until an administrator confirms it. Soham's rule, 25 Dec: before that nobody gets an ID card.

/join on the phone (own_id.py) writes one line into the table "joins": details, one photo, the 128 numbers of the face. There is no person in the register
yet, no ID number and no QR code, so nobody can enter with it, no list and no attendance shows the person, and the cameras do not know the face: who walks
around with a registration that nobody confirmed gets the same alert as a stranger.

/people/waiting   The administrator sees photo and details and presses Confirm or Refuse (with a reason). Confirm makes the person, the ID number and the card;
                  the phone shows the card by itself. Refuse deletes photo and face at once; the phone shows the reason, and the person may register again.
People whom the office entered itself (Add person, Import list) are confirmed already: they only bring the ID to the own phone.
"""
import os
from datetime import datetime, timedelta

import numpy as np

import activity
import classes
import database
import enroll
import faces
import gate
import twin

KEEP_DAYS = 7                # the answer "refused" stays readable on the phone
MOST = 100                   # registrations on one page


def add(db, new, vec, note, live, far):
    """-> number of the request. The caller commits."""
    clean(db)
    place = new["place"]
    return db.execute("INSERT INTO joins (kind, name, number, post, team, course, branch, year, phone, look, note, live, far, asked_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                      (new["kind"], new["name"], new["number"], new.get("post", ""), classes.title(new["kind"], *place), *place, new["phone"], vec.astype(np.float32).tobytes(), note,
                       1 if live else 0, 1 if far else 0, database.now())).lastrowid


def waiting(db):
    return db.execute("SELECT * FROM joins WHERE state = 'asked' ORDER BY id").fetchall()


def count(db):
    return db.execute("SELECT COUNT(*) FROM joins WHERE state = 'asked'").fetchone()[0]


def same_face(db, vec):
    """Somebody with this face waits already: one face makes one ID."""
    return any(float(np.frombuffer(r["look"], np.float32) @ vec) >= faces.SAME for r in db.execute("SELECT look FROM joins WHERE state = 'asked' AND look IS NOT NULL"))


def taken(db, kind, number, team, phone):
    """-> what is wrong, or None. The same number or phone waits for the office already."""
    if db.execute("SELECT 1 FROM joins WHERE state = 'asked' AND kind = ? AND number = ? COLLATE NOCASE AND team = ?", (kind, number, team)).fetchone():
        return f"The number {number} is registered already and waits for the college office. Open this page on the phone where you registered, or ask the office."
    if db.execute("SELECT 1 FROM joins WHERE state = 'asked' AND phone = ?", (phone,)).fetchone():
        return "This phone number is used in a registration that waits for the college office. Write the number of your own phone."
    return None


def clean(db):
    border = (datetime.now() - timedelta(days=KEEP_DAYS)).strftime(database.TIME_FORMAT)
    db.execute("DELETE FROM joins WHERE state = 'refused' AND answered_at < ?", (border,))


def register(app, db, admin, answer, setting, tools):
    from flask import abort, g, render_template, request, url_for

    def drop(photo):
        if photo:
            tools.remove_photo(photo)

    def confirm(row):
        """-> what is wrong, or None. The caller commits."""
        place = (row["course"], row["branch"], row["year"])
        old = db().execute("SELECT name, code FROM people WHERE kind = ? AND number = ? COLLATE NOCASE AND team = ?", (row["kind"], row["number"], row["team"])).fetchone()
        if old:
            return f"{row['name']}: the number {row['number']} belongs to {old['name']} ({old['code']}) already. Refuse this registration, or correct the other person first."
        vec = np.frombuffer(row["look"] or b"", np.float32)       # empty only in the copy: the numbers of the face are on the college computer (twin.take)
        if not len(vec) and not twin.COPY:
            return f"{row['name']}: the face of this registration is missing. Refuse it, then the person can register again."
        owner = enroll.owner(db(), vec) if len(vec) else None
        if owner:
            other = db().execute("SELECT name, code FROM people WHERE id = ?", (owner,)).fetchone()
            return f"{row['name']}: this face has an ID already, {other['name']} ({other['code']}). One person gets one ID."
        code = gate.add_person(db(), row["kind"], row["name"], row["number"], place, row["phone"], by=gate.OWN, post=row["post"])
        person = tools.find(code)
        if row["photo"]:
            twin.fetch(row["photo"])
            try:
                with open(os.path.join(database.MEDIA_DIR, row["photo"]), "rb") as file:
                    tools.save_photo(code, file.read(), own=True)
            except OSError:
                pass
        enroll.wait(db(), person["id"], vec, row["note"])
        look = bool(setting("join_check")) or not row["live"] or twin.COPY        # security compares the person with the college ID card at the first entry
        if not look:
            enroll.confirm(db(), person["id"], g.user["name"])
        db().execute("UPDATE people SET joined = ?, own_key = ?, far_key = ? WHERE id = ?", ("new" if look else "ok", row["own_key"], row["far_key"], person["id"]))
        db().execute("UPDATE joins SET state = 'given', person_id = ?, answered_by = ?, answered_at = ?, look = NULL, photo = NULL WHERE id = ?", (person["id"], g.user["name"], database.now(), row["id"]))
        drop(row["photo"])
        return None

    @app.get("/people/waiting")
    @admin
    def people_waiting():
        rows = waiting(db())
        return render_template("_waiting.html" if request.args.get("part") else "waiting.html", rows=rows[:MOST], more=max(0, len(rows) - MOST), KINDS=gate.KINDS)

    @app.post("/people/waiting")
    @admin
    def people_waiting_answer():
        numbers = [int(n) for n in request.form.getlist("id")[:MOST] if n.isdigit() and len(n) < 12]
        rows = [r for r in (db().execute("SELECT * FROM joins WHERE id = ? AND state = 'asked'", (n,)).fetchone() for n in dict.fromkeys(numbers)) if r]
        target, action = url_for("people_waiting"), request.form.get("action")
        if not rows:
            return answer(False, "Choose at least one person." if not numbers else "This registration was answered already. Reload the page.", target)
        if action == "refuse":
            reason = " ".join(request.form.get("reason", "").split())[:160]
            if len(reason) < 3:
                return answer(False, "Write the reason. The person reads it on the phone.", target)
            for row in rows:
                db().execute("UPDATE joins SET state = 'refused', reason = ?, answered_by = ?, answered_at = ?, look = NULL, photo = NULL WHERE id = ?", (reason, g.user["name"], database.now(), row["id"]))
                drop(row["photo"])
            activity.add(db(), g.user["name"], "People", f"Refused the registration of {', '.join(r['name'] for r in rows)[:200]}: {reason}")
            db().commit()
            return answer(True, f"{rows[0]['name']} is refused. The phone shows the reason." if len(rows) == 1 else f"{len(rows)} registrations are refused.", target)
        if action != "confirm":
            abort(404)
        problems, good = [], []
        for row in rows:
            problem = confirm(row)
            (problems if problem else good).append(problem or row["name"])
        if good:
            activity.add(db(), g.user["name"], "People", f"Confirmed the registration of {', '.join(good)[:240]}.")
            database.bump(db())
        db().commit()
        done = "" if not good else f"{good[0]} is confirmed. The ID card is on the phone now." if len(good) == 1 else f"{len(good)} people are confirmed. Their ID cards are on their phones now."
        return answer(not problems, " ".join([done, *problems]).strip(), target)
