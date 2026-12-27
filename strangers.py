"""
strangers.py - people without a gate entry: shown in red, followed, and reported.

Soham's decision, late on 25 Dec: somebody who did not come in through the gate gives a direct alert, one for each person (engine._unverified). Before, there was
only the red box. The person has a red box and the words "No gate entry" above the head, on every camera, as long as the person is there.
(Rules has a switch: without the alert there is only the red box.) Somebody with an ID card who only did not scan it gives a message without the alarm sound.
Everybody gets a number (#1, #2 ...), new every day. The same person keeps it on the next camera: the face decides, without a face the clothes.
The table "no_entry" says where each number was: camera, from, to. No picture and no face is saved. It is kept for 7 days, like "seen".
"""
import time

import database
import faces
import leave
import marks
import names

FORGET = 1800            # not seen for half an hour: a new number
WRITE_EVERY = 3          # seconds between two writes of "still here"
STAY_GAP = 60            # away from a camera for longer than this: a new line in the list
HERE = 8                 # written within the last seconds: the person is in front of this camera now
BY_CLOTHES = 300         # known again only by the clothes: not longer than this. Later it can be somebody else in the same colours, and that needs an own alert
NEAR = 90                # no clothes and no face visible: the person who was here this many seconds ago
LOOK_EVERY = 1.5         # seconds between two looks whether somebody on the website said "this person is fine"
now_here = []            # [{"number", "day", "first", "sigs", "faces", "last", "stays": {camera: [row, from, written]}, "shown": {camera: time}, "told": the alert}]
looked = {"at": 0.0}


def moment(at):
    return time.strftime(database.TIME_FORMAT, time.localtime(at))


def likeness(entry, p):
    """0 ... 1, or None = nothing to compare."""
    if p.get("unknown") and entry.get("unknown"):                 # the same face as before, also a blurred one (names.py)
        return 1.0 if p["unknown"] is entry["unknown"] else 0.0
    if p.get("face_vec") is not None and p.get("face_sharp") and entry["faces"]:
        like = max(float(f @ p["face_vec"]) for f in entry["faces"])
        if like >= faces.SAME or like < faces.OTHER:
            return 1.0 if like >= faces.SAME else 0.0
    if p.get("sig") and names.dressed(p) and entry["sigs"]:
        return max(names.alike(s, p["sig"]) for s in entry["sigs"])
    return None


def by_face(entry, p):
    return bool(p.get("unknown") and entry.get("unknown") or p.get("face_vec") is not None and p.get("face_sharp") and entry["faces"])


def number(db, p, now, camera, code, place):
    """Called for every red person in every picture -> the number of this person."""
    now_here[:] = [e for e in now_here if now - e["last"] < FORGET]
    entry = p.get("red")
    if entry is None or entry not in now_here:
        free = [e for e in now_here if now - e["shown"].get(camera, 0) > 0.001]      # two people in one picture are never the same person
        scores = [(likeness(e, p), e["last"], e) for e in free if now - e["last"] < BY_CLOTHES or by_face(e, p)]
        sure = max((s for s in scores if s[0] is not None and s[0] >= names.SAME), key=lambda s: s[:2], default=None)
        maybe = [s for s in scores if s[0] is None and now - s[1] < NEAR and camera in s[2]["stays"]]
        entry = sure[2] if sure else maybe[0][2] if len(maybe) == 1 else None
        if entry is None:
            day = moment(now)[:10]
            last = db.execute("SELECT COALESCE(MAX(number), 0) FROM no_entry WHERE from_at >= ?", (day,)).fetchone()[0]
            last = max([last] + [e["number"] for e in now_here if e["day"] == day])
            entry = {"number": last + 1, "day": day, "first": now, "sigs": [], "faces": [], "last": now, "stays": {}, "shown": {}}
            now_here.append(entry)
        p["red"] = entry
    if p.get("face_who") and entry.get("person") != p["face_who"]:      # from the register, but without an entry: the list and the attendance say who
        entry["person"] = p["face_who"]
    entry["unknown"] = p.get("unknown") or entry.get("unknown")
    if entry["unknown"]:
        entry["unknown"]["red"] = True
    entry["last"] = entry["shown"][camera] = now
    if p.get("face_vec") is not None and p.get("face_sharp") and len(entry["faces"]) < 5 and (not entry["faces"] or likeness(entry, p) != 1.0 or len(entry["faces"]) < 2):
        entry["faces"].append(p["face_vec"])
    if p.get("sig") and names.dressed(p) and len(entry["sigs"]) < 6 and all(names.alike(s, p["sig"]) < 0.8 for s in entry["sigs"]):
        entry["sigs"].append(p["sig"])
    if entry.get("person") and entry.get("marked") != entry["person"]:
        entry["marked"] = entry["person"]
        marks.add(db, entry["person"], "stayed" if leave.stayed(db, entry["person"]) else "inside", f"{code}, {place}")
    row, start, written = entry["stays"].get(camera, (None, 0, 0))
    if row is None or now - written > STAY_GAP:
        row = db.execute("INSERT INTO no_entry (number, camera_id, camera_code, place, from_at, to_at, person_id, cleared, incident_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (entry["number"], camera, code, place, moment(now), moment(now), entry.get("person"), 0 if entry.get("fine") else None, (entry.get("told") or {}).get("incident"))).lastrowid
    elif now - written < WRITE_EVERY:
        return entry["number"]
    else:
        db.execute("UPDATE no_entry SET to_at = ?, person_id = COALESCE(?, person_id) WHERE id = ?", (moment(now), entry.get("person"), row))
    db.commit()
    entry["stays"][camera] = (row, start or now, now)
    return entry["number"]


def look(db, now):
    """Somebody pressed "Mark as fine" or "False alarm" on the website: no red box and no alert for this person any more. Taken back: red again."""
    if now_here and abs(now - looked["at"]) >= LOOK_EVERY:
        looked["at"] = now
        for entry in now_here:
            row = db.execute("SELECT cleared FROM no_entry WHERE number = ? AND from_at >= ? AND from_at < ? ORDER BY id DESC LIMIT 1", (entry["number"], entry["day"], entry["day"] + "~")).fetchone()
            entry["fine"] = bool(row and row["cleared"] is not None)


def words(db, entry):
    """"Person #3", or the name and the ID of somebody from the register."""
    if entry.get("person") and entry.get("named") != entry["person"]:
        row = db.execute("SELECT name, code FROM people WHERE id = ?", (entry["person"],)).fetchone()
        entry["named"], entry["words"] = entry["person"], f"{row['name']} ({row['code']})" if row else ""
    return entry.get("words") or f"Person #{entry['number']}"


def link(db, entry, incident):
    """The alert of this person: the incident page shows all places where the person was."""
    entry["told"]["incident"] = incident
    db.execute("UPDATE no_entry SET incident_id = ? WHERE number = ? AND from_at >= ? AND from_at < ?", (incident, entry["number"], entry["day"], entry["day"] + "~"))
    db.commit()


def of_incident(db, incident):
    """For the incident page -> [(number, person, [where the person was])]."""
    people = {}
    for r in db.execute("SELECT * FROM no_entry WHERE incident_id = ? ORDER BY id", (incident,)):
        people.setdefault(r["number"], []).append(r)
    return sorted(people.items())


def cleared(db, p):
    """The person has a name or an entry now: not red any more. The list keeps where the person was before."""
    entry = p.pop("red", None)
    if entry is None and p.get("face_who") and p.get("face_vec") is not None and p.get("face_sharp"):      # was red a moment ago, somewhere else
        entry = next((e for e in now_here if any(float(f @ p["face_vec"]) >= faces.SAME for f in e["faces"])), None)
    if entry is None:
        return
    db.execute("UPDATE no_entry SET cleared = ? WHERE number = ? AND from_at >= ?", (p.get("who") or 0, entry["number"], entry["day"]))
    db.commit()
    if entry in now_here:
        now_here.remove(entry)


def gate_used(db):
    """Is there anything to compare with? Without a register and without a gate camera nobody can be "without entry"."""
    return db.execute("SELECT 1 FROM people WHERE active = 1").fetchone() is not None or db.execute("SELECT 1 FROM cameras WHERE role = 'gate' AND is_on = 1").fetchone() is not None


def mark(db):
    """A short text that changes when the list changes, so an open page loads it again."""
    now = time.time()
    here = db.execute("SELECT GROUP_CONCAT(id) FROM no_entry WHERE to_at >= ? AND cleared IS NULL", (moment(now - HERE),)).fetchone()[0]
    marks_ = db.execute("SELECT COALESCE(SUM(times), 0) || '.' || COUNT(cleared_at) || '.' || COUNT(*) FROM red_marks").fetchone()[0]
    return "{}-{}-{}-{}".format(*db.execute("SELECT COALESCE(MAX(id), 0), COUNT(cleared) FROM no_entry").fetchone(), here or "", marks_)


def rows(db, day=None):
    """For the pages Live and Without permission: the people without an entry on this day, the newest first, each with the places in the right order."""
    now = time.time()
    people, day = {}, day or moment(now)[:10]
    for r in db.execute("SELECT * FROM no_entry WHERE from_at >= ? AND from_at < ? ORDER BY id", (day, day + "~")):
        one = people.setdefault(r["number"], {"number": r["number"], "stays": [], "here": [], "cleared": r["cleared"], "last": "", "name": "", "person": None, "incident": None})
        one["incident"] = r["incident_id"] or one["incident"]
        one["person"] = r["person_id"] or one["person"]
        here = r["to_at"] >= moment(now - HERE) and r["cleared"] is None
        one["stays"].append({"code": r["camera_code"], "place": r["place"], "from": r["from_at"][11:16], "to": r["to_at"][11:16], "here": here})
        one["last"], one["cleared"] = max(one["last"], r["to_at"]), r["cleared"]
        if here:
            one["here"].append(r["camera_code"])
    for one in people.values():
        one["person"] = db.execute("SELECT * FROM people WHERE id = ?", (one["person"],)).fetchone() if one["person"] else None
        if one["cleared"]:
            person = db.execute("SELECT name, code FROM people WHERE id = ?", (one["cleared"],)).fetchone()
            one["name"] = f"{person['name']}, {person['code']}" if person else ""
    return sorted(people.values(), key=lambda o: (bool(o["here"]), o["last"]), reverse=True)
