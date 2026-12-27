"""
activity.py - who did what on the website, and when.

Written by itself: sign-in and wrong passwords, changes of cameras, rules, settings and users, reviews, deleted and
downloaded things, blocked alerts, and how long the system was switched off. Nobody can change or delete a line on
the website, also not an administrator. Lines older than 90 days are removed by the engine.
Passwords, Telegram tokens and camera addresses are never written here.
"""
import re
from datetime import date, datetime, timedelta

import database
import rules as rulebook

DAYS = 90
SAME = 600                # the same line again within 10 minutes: one line, "12 times"
PER_PAGE = 50

# endpoint -> area. When such an action worked, its message is written.
AREAS = {
    "account": "Sign-in", "user_new": "Users", "user_change": "Users",
    "camera_edit": "Cameras", "camera_place": "Cameras", "cameras_add_found": "Cameras", "camera_switch": "Cameras", "gate_camera": "Cameras", "phones_connect": "Cameras", "camera_delete": "Cameras",
    "rules": "Rules", "rules_copy": "Rules", "settings_save": "Settings",
    "incident_review": "Incidents", "incident_delete": "Incidents", "incidents_many": "Incidents", "incident_report": "Incidents", "incident_regular": "Incidents",
    "block": "Blocked alerts", "unblock": "Blocked alerts", "emergency_now": "Emergency", "phone_emergency": "Emergency",
    "device_remove": "Sign-in", "system_action": "System", "storage_free": "Storage", "recordings_delete": "Storage",
    "person_new": "People", "people_waiting_answer": "People", "people_photo": "People", "people_import": "People", "person_change": "People", "gate_exit": "People", "gate_unlock": "People", "gate_out": "People", "phone_let_out": "People", "gate_leave": "People", "class_teachers_change": "People", "home_answer": "People", "home_write": "People", "without_answer": "People", "gate_free": "People", "incident_person": "Incidents", "phone_unlock": "People", "mark_fine": "People", "gate_photo": "People", "phones_remove": "Phones",
}
ALL_AREAS = ("Sign-in", "Emergency", "Incidents", "Blocked alerts", "Cameras", "Rules", "Settings", "Users", "People", "Phones", "Storage", "Downloads", "System")

SETTINGS = {
    "app_name": "Name", "college": "College", "college_address": "College address", "branches": "Branches", "demo_mode": "Demo mode", "test_mode": "Test mode", "unattended_alert": "Alert for forgotten bags", "face_on": "Face recognition",
    "quality": "AI quality", "night_end": "End of all entries", "late_after": "Late after", "summary_at": "Daily message at", "quiet_seconds": "Incident ends after", "reopen_seconds": "Same incident within", "pre_seconds": "Clip before",
    "post_seconds": "Clip after", "max_clip_seconds": "Longest clip", "keep_days": "Days to keep files", "max_gb": "Most GB for clips", "record": "Recording", "record_days": "Days of recordings",
    "record_gb": "Most GB for recordings", "phone_on": "Phones", "join_on": "Registration by phone", "relay_on": "Links open everywhere", "copy_on": "Links work while the computer is off", "self_on": "Entry by phone", "join_check": "ID card check after registration",
    "exit_on": "Permission to leave", "exit_kinds": "Permission needed by", "exit_teacher": "Class teachers decide", "exit_from": "Permission from", "exit_until": "Permission until", "telegram_medium": "Telegram also for Medium",
}


def add(db, who, area, text, warn=False):
    """The caller commits."""
    since = (datetime.now() - timedelta(seconds=SAME)).strftime(database.TIME_FORMAT)
    last = db.execute("SELECT id, who, area, text, at FROM activity ORDER BY id DESC LIMIT 1").fetchone()
    if last and (last["who"], last["area"], last["text"]) == (who, area, text) and last["at"] >= since:
        db.execute("UPDATE activity SET times = times + 1, at = ? WHERE id = ?", (database.now(), last["id"]))
    else:
        db.execute("INSERT INTO activity (at, who, area, text, warn) VALUES (?, ?, ?, ?, ?)", (database.now(), who[:60], area, text[:300], 1 if warn else 0))


def word(value):
    return "; ".join(f"{k}: {', '.join(v) or 'none'}" for k, v in value.items()) if isinstance(value, dict) else ", ".join(value) if isinstance(value, list) else "on" if value is True else "off" if value is False else "empty" if value == "" else str(value)


def settings_changed(old, new):
    """"Demo mode on to off. AI quality 640 to 800." A Telegram token or chat is never shown."""
    parts = [f"{SETTINGS[k]}: {word(old.get(k))} to {word(v)}." for k, v in new.items() if k in SETTINGS and old.get(k) != v]
    if any(k in new and old.get(k) != new[k] for k in ("telegram_token", "telegram_chat")):
        parts.append("Telegram disconnected." if new.get("telegram_token") == "" else "Telegram connection changed.")
    return " ".join(parts)


def rules_changed(code, old, new):
    parts = []
    for key, rule in rulebook.RULES.items():
        if old[key] != new[key]:
            parts.append(f"{rule['title']} " + ("changed" if old[key]["on"] == new[key]["on"] else "on" if new[key]["on"] else "off"))
    return f"{code}: {', '.join(parts)}." if parts else ""


def started(db):
    """Called by the engine when it starts: says how long the cameras were not watched."""
    last = float(database.get_setting(db, "engine_at") or 0)
    gap = datetime.now().timestamp() - last
    if last and gap > 60:
        hours, minutes = int(gap // 3600), int(gap % 3600 // 60)
        words = f"{hours} h {minutes} min" if hours else f"{minutes} min"
        add(db, "System", "System", f"Started. It was off since {datetime.fromtimestamp(last):%d %b, %H:%M}, for {words}. No camera was watched in this time.", warn=gap > 600)
    elif not last:
        add(db, "System", "System", "Started for the first time.")
    db.commit()


def clean(db):
    db.execute("DELETE FROM activity WHERE at < ?", ((datetime.now() - timedelta(days=DAYS)).strftime(database.TIME_FORMAT),))
    db.commit()


def register(app, db, admin, sheet):
    from flask import g, render_template, request, url_for

    @app.after_request
    def downloads(response):
        """Every file that leaves the system: lists, clips, evidence."""
        found = re.search(r'filename="?([^";]+)', response.headers.get("Content-Disposition", ""))
        if found and response.status_code == 200 and g.get("user") and "attachment" in response.headers["Content-Disposition"]:
            add(db(), g.user["name"], "Downloads", f"Saved the file {found.group(1)}.")
            db().commit()
        return response

    def chosen():
        args, where, values = request.args, ["1"], []
        used = {k: args.get(k, "").strip()[:60] for k in ("area", "who", "find", "from", "to")}
        if used["area"] in ALL_AREAS:
            where.append("area = ?")
            values.append(used["area"])
        if used["who"]:
            where.append("who = ?")
            values.append(used["who"])
        if used["find"]:
            where.append("instr(lower(text), lower(?)) > 0")
            values.append(used["find"])
        for key, sign, more in (("from", ">=", 0), ("to", "<", 1)):
            try:
                day = date.fromisoformat(used[key]) + timedelta(days=more)
                where.append(f"at {sign} ?")
                values.append(str(day))
            except (ValueError, OverflowError):
                used[key] = ""
        return " AND ".join(where), values, {k: v for k, v in used.items() if v}

    @app.get("/activity")
    @admin
    def activity():
        where, values, used = chosen()
        total = db().execute(f"SELECT COUNT(*) FROM activity WHERE {where}", values).fetchone()[0]
        pages = max(1, -(-total // PER_PAGE))
        page = min(max(1, request.args.get("page", 1, type=int)), pages)
        rows = db().execute(f"SELECT * FROM activity WHERE {where} ORDER BY id DESC LIMIT ? OFFSET ?", (*values, PER_PAGE, (page - 1) * PER_PAGE)).fetchall()
        people = [r[0] for r in db().execute("SELECT DISTINCT who FROM activity ORDER BY who")]
        return render_template("activity.html", rows=rows, total=total, page=page, pages=pages, used=used, people=people, areas=ALL_AREAS, days=DAYS)

    @app.get("/activity.csv")
    @admin
    def activity_csv():
        where, values, _ = chosen()
        rows = [["Time", "Who", "Area", "What", "Times"]]
        rows += [[r["at"], r["who"], r["area"], r["text"], r["times"]] for r in db().execute(f"SELECT * FROM activity WHERE {where} ORDER BY id DESC", values)]
        return sheet(f"activity_{date.today()}", rows)
