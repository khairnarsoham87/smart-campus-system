"""
mutes.py - "Block these alerts": one type of alert on one camera (or on all cameras) stays silent for a while.

A blocked alert is still recorded with snapshot and clip. It only makes no sound, no message on the screen and no phone message.
So nobody at the desk is disturbed, and nothing is lost. The engine and the website both read the table "mutes".
"""
from datetime import datetime, timedelta

import database
import rules as rulebook

REPEATS, WITHIN = 3, 15 * 60      # the same Medium alert more than 3 times in 15 minutes: the next ones are only recorded
BLOCKED, OFTEN = 1, 2             # incidents.muted: a person blocked it / it repeats too often


def kind(rule, title):
    """A stolen thing must not be silent because somebody blocked the alerts for forgotten bags."""
    return "taken" if title == rulebook.TAKEN_TITLE else rule


def name(key):
    return rulebook.TAKEN_TITLE if key == "taken" else rulebook.RULES[key]["title"] if key in rulebook.RULES else key


def in_danger(key):
    """People in danger: these alerts can be blocked for a short time, never for good."""
    return key in rulebook.RULES and rulebook.RULES[key]["group"] == "danger"


def load(db):
    return [dict(r) for r in db.execute("SELECT * FROM mutes WHERE until IS NULL OR until > ? ORDER BY id DESC", (database.now(),))]


def find(mutes, camera_id, key, moment):
    """moment = "2026-12-24 10:00:00" """
    return next((m for m in mutes if m["kind"] == key and m["camera_id"] in (None, camera_id) and (not m["until"] or m["until"] > moment)), None)


def too_often(db, camera_id, rule, title, moment):
    since = (datetime.strptime(moment, database.TIME_FORMAT) - timedelta(seconds=WITHIN)).strftime(database.TIME_FORMAT)
    return db.execute("SELECT COUNT(*) FROM incidents WHERE camera_id = ? AND rule = ? AND title = ? AND muted = 0 AND by_user IS NULL AND started_at >= ?",
                      (camera_id, rule, title, since)).fetchone()[0] >= REPEATS


def noisy(db, test):
    """The same type was a false alarm 3 times in 24 hours: the dashboard suggests to block it or to change the rule."""
    found = db.execute("SELECT camera_id, camera_code, place, rule, title, COUNT(*) AS n, MAX(id) AS last FROM incidents WHERE review = 'False alarm' AND muted = 0 AND by_user IS NULL "
                       "AND started_at >= ? AND is_test <= ? GROUP BY camera_id, rule, title HAVING n >= 3 ORDER BY n DESC LIMIT 3", (str(datetime.now() - timedelta(hours=24))[:19], test)).fetchall()
    blocked = load(db)
    return [r for r in found if not find(blocked, r["camera_id"], kind(r["rule"], r["title"]), database.now())]


def register(app, db, admin, answer, changed):
    from flask import abort, g, render_template, request, url_for

    def allowed_open(key):
        return g.user["role"] == "admin" and not in_danger(key)

    app.jinja_env.globals.update(mute_name=name, mute_open=allowed_open, mute_kind=kind)

    @app.get("/incidents/blocked")
    def blocked():
        return render_template("blocked.html", mutes=load(db()), cameras=db().execute("SELECT id, code, place FROM cameras ORDER BY code").fetchall(),
                               kinds=[(k, r["title"]) for k, r in rulebook.RULES.items()] + [("taken", rulebook.TAKEN_TITLE)],
                               often=db().execute("SELECT camera_code, title, COUNT(*) AS n, MAX(id) AS last FROM incidents WHERE muted = ? AND started_at >= ? "
                                                  "GROUP BY camera_id, title ORDER BY n DESC LIMIT 10", (OFTEN, database.now()[:10])).fetchall())

    @app.post("/incidents/blocked")
    def block():
        form, now = request.form, datetime.now()
        row = db().execute("SELECT * FROM incidents WHERE id = ?", (form.get("incident", type=int),)).fetchone() if form.get("incident") else None
        key = kind(row["rule"], row["title"]) if row else form.get("kind", "")
        camera = row["camera_id"] if row and form.get("camera") != "all" else form.get("camera", type=int)
        if key != "taken" and key not in rulebook.RULES:
            abort(404)
        if camera is not None and not db().execute("SELECT 1 FROM cameras WHERE id = ?", (camera,)).fetchone():
            return answer(False, "This camera does not exist any more.", url_for("blocked"))
        length = form.get("time")
        if length == "open" and not allowed_open(key):
            return answer(False, "Alerts about people in danger can be blocked until the end of the day, not longer." if in_danger(key)
                          else "Only an administrator can block alerts without an end.", url_for("blocked"))
        until = None if length == "open" else f"{now:%Y-%m-%d} 23:59:59" if length == "today" else (now + timedelta(hours=1)).strftime(database.TIME_FORMAT)
        db().execute("DELETE FROM mutes WHERE kind = ? AND camera_id IS ?", (key, camera))
        db().execute("INSERT INTO mutes (camera_id, kind, until, by_user, created_at) VALUES (?, ?, ?, ?, ?)", (camera, key, until, g.user["name"], database.now()))
        title = "title = ?" if key == "taken" else "title != ?"
        db().execute(f"UPDATE incidents SET muted = ? WHERE state = 'active' AND rule = ? AND {title} AND (? IS NULL OR camera_id = ?)",
                     (BLOCKED, "bag" if key == "taken" else key, rulebook.TAKEN_TITLE, camera, camera))
        code = db().execute("SELECT code FROM cameras WHERE id = ?", (camera,)).fetchone()["code"] if camera else "all cameras"
        words = "until somebody unblocks it" if not until else "until the end of the day" if length == "today" else f"until {until[11:16]}"
        if row:
            database.add_note(db(), row["id"], g.user["name"], f"Blocked alerts of this type on {code} {words}.")
        changed()
        return answer(True, f"{name(key)} on {code}: no alert {words}. It is still recorded.", url_for("blocked"))

    @app.post("/incidents/blocked/<int:number_>/remove")
    def unblock(number_):
        row = db().execute("SELECT * FROM mutes WHERE id = ?", (number_,)).fetchone()
        db().execute("DELETE FROM mutes WHERE id = ?", (number_,))
        changed()
        return answer(True, f"{name(row['kind'])}: alerts work again." if row else "This block has ended already.", url_for("blocked"))
