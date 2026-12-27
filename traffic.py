"""
traffic.py - when is it full, and where. The engine writes for every camera and every hour how many people were in the picture.

It is the number of people at the same time, not the number of different people: one person who walks past
three times is not three persons. Only numbers are saved, no pictures and no names.
"""
from datetime import date, datetime, timedelta

DAYS = 400
WRITE_EVERY = 60


class Counter:
    """Lives in the engine. add() every 2 seconds for every camera that is online."""

    def __init__(self):
        self.now, self.last, self.written = {}, {}, 0.0

    def add(self, camera_id, count, moment):
        sure = min(count, self.last.get(camera_id, 0))             # seen two times in a row: one wrong picture does not count
        self.last[camera_id] = count
        key = camera_id, datetime.fromtimestamp(moment).strftime("%Y-%m-%d %H")
        most, total, looks = self.now.get(key, (0, 0, 0))
        self.now[key] = max(most, sure), total + sure, looks + 1

    def write(self, db, moment, now=False):
        if not now and moment - self.written < WRITE_EVERY or not self.now:
            return
        self.written = moment
        for (camera_id, hour), (most, total, looks) in self.now.items():
            db.execute("INSERT INTO traffic (camera_id, hour, most, total, looks) VALUES (?, ?, ?, ?, ?) ON CONFLICT (camera_id, hour) DO UPDATE SET "
                       "most = MAX(most, excluded.most), total = total + excluded.total, looks = looks + excluded.looks", (camera_id, hour, most, total, looks))
        db.commit()
        self.now = {}


def clean(db):
    db.execute("DELETE FROM traffic WHERE hour < ?", (str(date.today() - timedelta(days=DAYS)),))
    db.commit()


def table(db, first, last):
    """One row per camera with 24 hours: {"most", "usual", "step"} or None when the camera was not running in this hour."""
    rows = {}
    for r in db.execute("SELECT c.id, c.code, c.place, CAST(SUBSTR(t.hour, 12, 2) AS INTEGER) AS h, MAX(t.most) AS most, SUM(t.total) * 1.0 / SUM(t.looks) AS usual "
                        "FROM traffic t JOIN cameras c ON c.id = t.camera_id WHERE t.hour >= ? AND t.hour < ? GROUP BY c.id, h ORDER BY c.code", (str(first), str(last + timedelta(days=1)))):
        rows.setdefault(r["id"], {"code": r["code"], "place": r["place"], "hours": [None] * 24})["hours"][r["h"]] = {"most": r["most"], "usual": round(r["usual"], 1)}
    top = max((h["most"] for row in rows.values() for h in row["hours"] if h), default=0)
    for row in rows.values():
        for h in filter(None, row["hours"]):
            h["step"] = 0 if not h["most"] else max(1, min(5, -(-5 * h["most"] // top)))
    return {"rows": list(rows.values()), "top": top}


def entries(db, first, last):
    """People who came in at the main gate, per hour of the day, all days of the period together."""
    found = {r["h"]: r["n"] for r in db.execute("SELECT CAST(SUBSTR(at, 12, 2) AS INTEGER) AS h, COUNT(*) AS n FROM gate_log WHERE direction = 'in' AND at >= ? AND at < ? GROUP BY h",
                                                (str(first), str(last + timedelta(days=1))))}
    return [found.get(h, 0) for h in range(24)]
