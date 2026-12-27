"""
marks.py - red marks in the attendance. Soham's decision, 25 Dec: nobody can cheat, and it must be visible.

    "inside"  a person from the register was seen by a camera inside the campus without an entry at the gate (strangers.py, by the face).
              The day counts as present, in red and with this reason
    "ok"      the same, but an administrator allowed it: present, yellow, with the reason. Not allowed, or no answer yet: it stays red
    "missing" the class teacher says: inside by the entry, but not in the class (permission.py)
    "face"    somebody tried to enter with this ID, but the face belongs to another person (self_entry.py, or a card at the gate camera).
              The entry of this ID is then locked: no phone and no camera can enter it, until security has checked the person.
    "left"    went out past the exit camera without permission (names.py)
    "stayed"  had permission to leave, so the entry was ended, but a camera saw the person inside more than an hour later
    "hidden"  hid the face from a camera, and security found out who it was (incident page, never by the AI)
One line per person, day and kind. It stays in the attendance, also when the person came in later. No picture and no face is saved.
The other person is noted only when the face is in the register.
"""
import database

TEXT = {"inside": "Came without an entry at the gate", "face": "Another face used this ID", "left": "Left without permission", "missing": "Not in the class, says the class teacher", "stayed": "Allowed to leave, but stayed inside", "hidden": "Hid the face from a camera"}
RED = "kind != 'ok'"         # part of the SQL: only marks that are still red
# Attendance = entries at the gate, and who was seen inside without one. That person is there too, so the day counts, but in red (Soham, 25 Dec)
CAME = """(SELECT person_id, at, direction, how FROM gate_log
           UNION ALL SELECT person_id, at, 'in', CASE kind WHEN 'inside' THEN 'mark' ELSE 'fine' END FROM red_marks WHERE kind IN ('inside', 'ok'))"""


def add(db, person, kind, place, other=None, at=None):
    """-> True when this is new. The caller commits. at = another moment than now"""
    now = at or database.now()
    old = db.execute("SELECT id, cleared_at FROM red_marks WHERE person_id = ? AND day = ? AND kind = ?", (person, now[:10], kind)).fetchone()
    if kind == "inside" and db.execute("SELECT 1 FROM red_marks WHERE person_id = ? AND day = ? AND kind = 'ok'", (person, now[:10])).fetchone():
        return False                                          # an administrator has said it is fine today
    if old:
        db.execute("UPDATE red_marks SET times = times + 1, cleared_at = NULL, cleared_by = NULL, other_id = COALESCE(?, other_id) WHERE id = ?", (other, old["id"]))
        return old["cleared_at"] is not None
    db.execute("INSERT INTO red_marks (person_id, day, kind, at, place, other_id) VALUES (?, ?, ?, ?, ?, ?)", (person, now[:10], kind, now, place, other))
    return True


def locked(db, person):
    """The newest try with a wrong face that security has not checked yet, or None."""
    return db.execute("SELECT m.*, o.name AS other_name, o.code AS other_code FROM red_marks m LEFT JOIN people o ON o.id = m.other_id "
                      "WHERE m.person_id = ? AND m.kind = 'face' AND m.cleared_at IS NULL ORDER BY m.id DESC LIMIT 1", (person,)).fetchone()


def all_locked(db):
    return db.execute("SELECT m.*, p.name, p.code, p.team, p.photo, o.name AS other_name, o.code AS other_code FROM red_marks m JOIN people p ON p.id = m.person_id "
                      "LEFT JOIN people o ON o.id = m.other_id WHERE m.kind = 'face' AND m.cleared_at IS NULL ORDER BY m.id DESC LIMIT 20").fetchall()


def fine(db, person, day, by):
    """An administrator says it is fine. The red marks of this day go; who was inside without an entry stays present."""
    if db.execute("SELECT 1 FROM red_marks WHERE person_id = ? AND day = ? AND kind = 'ok'", (person, day)).fetchone():
        db.execute("DELETE FROM red_marks WHERE person_id = ? AND day = ? AND kind = 'inside'", (person, day))
    else:
        db.execute("UPDATE red_marks SET kind = 'ok', cleared_at = ?, cleared_by = ? WHERE person_id = ? AND day = ? AND kind = 'inside'", (database.now(), by[:60], person, day))
    db.execute("DELETE FROM red_marks WHERE person_id = ? AND day = ? AND kind != 'ok'", (person, day))


def allow(db, person, day, by, reason=""):
    """An administrator accepts the reason: inside without an entry becomes yellow. Other red marks of this day stay. -> False when there is nothing to allow"""
    row = db.execute("SELECT id FROM red_marks WHERE person_id = ? AND day = ? AND kind IN ('inside', 'stayed') ORDER BY kind", (person, day)).fetchone()
    if not row:
        return False
    if not db.execute("SELECT 1 FROM red_marks WHERE person_id = ? AND day = ? AND kind = 'ok'", (person, day)).fetchone():
        db.execute("UPDATE red_marks SET kind = 'ok', cleared_at = ?, cleared_by = ?, reason = ? WHERE id = ?", (database.now(), by[:60], reason[:120], row["id"]))
    db.execute("DELETE FROM red_marks WHERE person_id = ? AND day = ? AND kind IN ('inside', 'stayed')", (person, day))
    return True


def reject(db, person, day, by, reason=""):
    """The administrator does not accept it, or the person gave no reason: it stays red, and the attendance says who looked at it."""
    return db.execute("UPDATE red_marks SET answered_by = ?, answered_at = ?, reason = ? WHERE person_id = ? AND day = ? AND kind IN ('inside', 'stayed')",
                      (by[:60], database.now(), reason[:120], person, day)).rowcount > 0


def unlock(db, person, by):
    """Security has checked the person. The mark stays in the attendance."""
    db.execute("UPDATE red_marks SET cleared_at = ?, cleared_by = ? WHERE person_id = ? AND kind = 'face' AND cleared_at IS NULL", (database.now(), by[:60], person))


def why(row):
    """One sentence for security."""
    when = row["at"][11:16] if row["at"][:10] == database.now()[:10] else row["at"][:16]
    who = f"the face of {row['other_name']} ({row['other_code']})" if row["other_name"] else "another face"
    return f"At {when} somebody tried to enter with this ID and {who}{', ' + str(row['times']) + ' times' if row['times'] > 1 else ''}."
