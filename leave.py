"""
leave.py - nobody leaves the campus without permission. Soham's wish, 25 Dec.

A student who wants to go early asks on the own phone (own_id.py), on the page /permission, or at the gate. The class teacher answers on the phone
(permission.py). A class without a teacher in the system: security or the office answers on the Main gate page.
With "Allow" the entry ends at once (Soham, 25 Dec). The person has one hour to walk out: in this time no camera takes them for a stranger, and the
gate camera makes no new entry when they pass it on the way out. Who comes back scans the code at the gate again. Who stays inside for longer
than the hour has no entry any more: red box, and a red mark in the attendance.
The permission is good for one exit within one hour. Who is seen by the exit camera without a permission is reported: one alert, a red mark in
the attendance (marks.py), and the exit is written with "Left without permission".
Settings say for whom this counts and between which times: outside these times everybody may go. Visitors may always go.
With "Everybody may leave today" on the Main gate page the college can close early without a single alert.
"""
from datetime import datetime, timedelta

import classes
import database

MINUTES = 60                                                 # so long is a permission good
LAST = "SELECT direction, how, at FROM gate_log WHERE person_id = ? AND direction IN ('in', 'out') ORDER BY id DESC LIMIT 1"
GROUPS = classes.GROUPS                                      # whom Settings can choose


def rules(db):
    """The settings of this page in one piece."""
    return {k: database.get_setting(db, "exit_" + k) for k in ("on", "kinds", "from", "until", "free")}


def closed(kind, rule, now=None):
    """Does somebody of this group need a permission now?"""
    now = now or datetime.now()
    if not rule["on"] or kind not in (rule["kinds"] or []) or rule["free"] == f"{now:%Y-%m-%d}":
        return False
    start, end, clock = rule["from"] or "", rule["until"] or "", f"{now:%H:%M}"
    if not start or not end or start == end:                  # no times = the whole day
        return True
    return start <= clock < end if start < end else clock >= start or clock < end


def current(db, person):
    """The newest request or permission of today, or None. A permission that is too old counts as none."""
    row = db.execute("SELECT * FROM leaves WHERE person_id = ? AND asked_at >= ? ORDER BY id DESC LIMIT 1", (person, database.now()[:10])).fetchone()
    if row is None or row["state"] == "used" or row["state"] == "given" and (row["until_at"] < database.now() or is_inside(db, person)):
        return None                                           # came in again after the permission: for the next exit a new one is needed
    return row


def is_inside(db, person):
    last = db.execute(LAST, (person,)).fetchone()
    return last is not None and last["direction"] == "in"


def going(db, person):
    """The permission of somebody who may walk out now: allowed, the entry has ended, not seen at the exit yet. Or None."""
    row = current(db, person)
    return row if row and row["state"] == "given" else None


def all_going(db):
    """{person: until} for the cameras (names.py): these people are no strangers."""
    rows = db.execute("SELECT person_id, until_at FROM leaves WHERE state = 'given' AND until_at >= ?", (database.now(),)).fetchall()
    return {r["person_id"]: r["until_at"] for r in rows if not is_inside(db, r["person_id"])}


def stayed(db, person):
    """The entry has ended with a permission today, but the person is still here."""
    last = db.execute(LAST, (person,)).fetchone()
    row = db.execute("SELECT state FROM leaves WHERE person_id = ? ORDER BY id DESC LIMIT 1", (person,)).fetchone()
    return last is not None and last["how"] == "allowed" and last["at"][:10] == database.now()[:10] and row is not None and row["state"] == "given"


def missing(db, person, rule=None):
    """True = this person (a row of the table people) may not go now."""
    if not closed(person["kind"], rule or rules(db)):
        return False
    row = current(db, person["id"])
    return row is None or row["state"] != "given"


def ask(db, person, reason, teacher_id=None, teacher=""):
    db.execute("DELETE FROM leaves WHERE person_id = ? AND state = 'asked'", (person,))
    db.execute("INSERT INTO leaves (person_id, reason, state, asked_at, teacher_id, teacher) VALUES (?, ?, 'asked', ?, ?, ?)", (person, reason[:120], database.now(), teacher_id, teacher[:60]))


def decide(db, person, allowed, by, reason=""):
    """Security says yes or no. Without a request (the person stands at the gate) a permission is made."""
    now = datetime.now()
    row = current(db, person)
    if row is None or row["state"] != "asked":
        db.execute("INSERT INTO leaves (person_id, reason, state, asked_at) VALUES (?, ?, 'asked', ?)", (person, reason[:120], database.now()))
        row = current(db, person)
    db.execute("UPDATE leaves SET state = ?, by_user = ?, decided_at = ?, until_at = ? WHERE id = ?",
               ("given" if allowed else "refused", by[:60], now.strftime(database.TIME_FORMAT), (now + timedelta(minutes=MINUTES)).strftime(database.TIME_FORMAT), row["id"]))


def let_go(db, person, by, reason=""):
    """Allowed: the entry ends in this moment. -> True when there was one"""
    decide(db, person, True, by, reason)
    if not is_inside(db, person):
        return False
    db.execute("INSERT INTO gate_log (person_id, direction, how, at, by_user) VALUES (?, 'out', 'allowed', ?, ?)", (person, database.now(), by[:60]))
    return True


def went(db, person):
    """The exit is written: the permission is used up, also an open question."""
    db.execute("UPDATE leaves SET state = 'used', used_at = ? WHERE person_id = ? AND state IN ('given', 'asked')", (database.now(), person))


def waiting(db):
    """Requests nobody has answered yet, for the Main gate page. Only of today."""
    return db.execute("SELECT l.*, p.name, p.code, p.team, p.photo, p.kind, p.course, p.branch, p.year FROM leaves l JOIN people p ON p.id = l.person_id WHERE l.state = 'asked' AND l.asked_at >= ? "
                      "ORDER BY l.id LIMIT 30", (database.now()[:10],)).fetchall()
