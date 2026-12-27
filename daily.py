"""
daily.py - one message a day on Telegram for the principal: what happened today, in numbers. No names, no pictures.

The time is set in Settings. Empty = no message. If there is no internet at that time, it is tried again every 10 minutes
until midnight. If the computer is switched off then, the message comes when it starts again on the same day.
"""
import shutil
import threading
import time
from datetime import date

import classes
import database
import notify

AGAIN = 600
tried = {"at": 0.0, "busy": False}


def many(number, one, more=None):
    return f"{number} {one if number == 1 else more or one + 's'}"


def text(db, day=None):
    day = day or date.today()
    settings, like = database.all_settings(db), f"{day}%"
    lines = [f"{settings['college'] or settings['app_name']}, {day.day} {day:%B %Y}", ""]
    rows = db.execute("SELECT * FROM incidents WHERE is_test = 0 AND started_at LIKE ?", (like,)).fetchall()
    if rows:
        real, false = sum(r["review"] == "Real" for r in rows), sum(r["review"] == "False alarm" for r in rows)
        lines.append(f"{many(len(rows), 'incident')}: {real} confirmed, {many(false, 'false alarm')}, {len(rows) - real - false} not reviewed yet.")
        kinds = {}
        for r in rows:
            if r["review"] != "False alarm":
                kinds[r["title"]] = kinds.get(r["title"], 0) + 1
        lines += [f"  {title}: {n}" for title, n in sorted(kinds.items(), key=lambda x: (-x[1], x[0]))[:8]]
    else:
        lines.append("No incidents.")
    came = {r["kind"]: r["n"] for r in db.execute("SELECT p.kind, COUNT(DISTINCT g.person_id) AS n FROM gate_log g JOIN people p ON p.id = g.person_id "
                                                  "WHERE g.direction = 'in' AND g.at LIKE ? GROUP BY p.kind", (like,))}
    if db.execute("SELECT 1 FROM people LIMIT 1").fetchone():
        lines += ["", f"Came in at the main gate: {many(came.get('student', 0), 'student')}, {sum(came.get(k, 0) for k in classes.STAFF)} staff, {many(came.get('visitor', 0), 'visitor')}."]
        if settings["late_after"]:
            late = db.execute("SELECT COUNT(*) FROM (SELECT MIN(g.at) AS first FROM gate_log g JOIN people p ON p.id = g.person_id WHERE g.direction = 'in' AND p.kind != 'visitor' "
                              "AND g.at LIKE ? GROUP BY g.person_id) WHERE SUBSTR(first, 12, 5) > ?", (like, settings["late_after"])).fetchone()[0]
            lines.append(f"Late, after {settings['late_after']}: {late}.")
    cameras = db.execute("SELECT code, is_on, status FROM cameras ORDER BY code").fetchall()
    on = [c for c in cameras if c["is_on"]]
    away = [c["code"] for c in on if c["status"] != "online"]
    lines += ["", f"Cameras: {len(on) - len(away)} of {len(on)} online." + (f" Not online: {', '.join(away[:10])}." if away else "")]
    lines.append(f"Free space: {shutil.disk_usage(database.DATA_DIR).free / 1024 ** 3:.0f} GB.")
    return "\n".join(lines)


def tick(db, settings):
    """Called by the engine every 2 seconds. Sends in the background, so the cameras never wait for the internet."""
    now, today = database.now(), str(date.today())
    if not settings["summary_at"] or now[11:16] < settings["summary_at"] or settings["summary_done"] == today:
        return
    if not settings["telegram_token"] or not settings["telegram_chat"] or tried["busy"] or time.time() - tried["at"] < AGAIN:
        return
    tried.update(at=time.time(), busy=True)
    threading.Thread(target=send, args=(settings["telegram_token"], settings["telegram_chat"], text(db), today), daemon=True).start()


def send(token, chat, message, today):
    try:
        ok, _ = notify.send_now(token, chat, message)
        if ok:
            db = database.connect()
            database.set_setting(db, "summary_done", today)
            db.commit()
            db.close()
    finally:
        tried["busy"] = False
