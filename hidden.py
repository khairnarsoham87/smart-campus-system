"""
hidden.py - somebody hides the face from a camera, for example to leave the campus without being known. Soham's wish, 25 Dec.

The camera finds the person (shoulders, arms, body), but no face where a face must be. That counts only when the person stands towards the
camera, near enough, in good light, with the head inside the picture and not bent down over a phone. Backs are ignored, otherwise everybody
who walks away would be an alert.
    Inside the campus: the words "Face hidden" on the live picture. An alert only when it is switched on in Rules.
    Exit camera:       always one alert, because here somebody could leave without being known.
Who was it? The computer cannot see a covered face, and clothes are no proof. So the incident page shows who was inside at that moment and what
speaks for each of them, and security decides. Only then the person gets the red mark in the attendance. No picture is changed, nobody is
named by the AI.
"""
import json
from datetime import timedelta

import numpy as np

import database
import faces
import names

LOOKS = 5                    # so many looks without a face, one bad picture is nothing
NEAR = 2.5 * faces.SMALL     # pixels from shoulder to shoulder. Nearer than this a free face is found nearly always (62 of 63 looks, 25 Dec)
BENT = 0.22                  # nose this much lower than the ears (in shoulder widths): the person looks down, for example at a phone
LOST = 3                     # seconds without an answer: start again
AT_THE_EXIT = 2.0            # people walk past the exit camera, there is no time for more
SIMILAR = 0.6                # clothes colours that speak for a person on the incident page
MOST = 5                     # so many people are suggested


def must_show(p):
    """The person stands in front of the camera so that a face must be visible."""
    body, (x1, y1, x2, y2) = p["body"], p["box"]
    left, right = body[5], body[6]
    wide = float(left[0] - right[0])                              # from behind the left shoulder is on the left side, so this is below zero
    if min(left[2], right[2]) < 0.5 or wide < NEAR or wide < 0.4 * (x2 - x1):
        return False
    if p.get("dim") or p.get("blur") or p.get("mixed") or "lying" in p or y1 <= 2 or (left[1] + right[1]) / 2 - y1 < 0.5 * wide:
        return False                                              # dark, out of focus, behind somebody else, or the head is outside the picture
    ears = [body[k][1] for k in (3, 4) if body[k][2] >= 0.5]
    return not ears or body[0][2] < 0.5 or float(body[0][1] - np.mean(ears)) < BENT * wide


def look(p, found, now):
    """Called after every search for faces. found = all faces of the picture."""
    x1, y1, x2, y2 = p["box"]
    high = y2 - y1
    if p.get("who") or p.get("face_who") or any(x1 <= f["nose"][0] <= x2 and y1 - 0.1 * high <= f["nose"][1] <= y1 + 0.75 * high for f in found):
        p.pop("hides", None)
        return
    hides = p.get("hides")
    if hides and now - hides["last"] > LOST:
        hides = p.pop("hides") and None
    if must_show(p):
        hides = hides or p.setdefault("hides", {"since": now, "looks": 0, "last": now})
        hides["looks"] += 1
        hides["last"] = now


def is_hiding(p, now, seconds):
    hides = p.get("hides")
    return bool(hides and hides["looks"] >= LOOKS and hides["last"] - hides["since"] >= seconds and now - hides["last"] <= LOST)


# ---------------------------------------------------------------- the incident page: who could it be?
INSIDE = """SELECT p.*, (SELECT direction FROM gate_log WHERE person_id = p.id AND direction IN ('in', 'out') AND at >= :day AND at <= :start ORDER BY id DESC LIMIT 1) AS last,
    (SELECT 1 FROM red_marks WHERE person_id = p.id AND day = :day AND kind IN ('inside', 'ok') AND at <= :start) AS marked
    FROM people p WHERE p.id IN (SELECT person_id FROM gate_log WHERE at >= :day AND at <= :start UNION SELECT person_id FROM red_marks WHERE day = :day)"""


def could_be(db, row):
    """-> (how many people were inside and not seen somewhere else, the best of them with the reasons). Reasons, no proof."""
    start, end = row["started_at"], row["ended_at"] or row["last_seen"]
    day, at = start[:10], database.parse(start)
    camera = db.execute("SELECT role FROM cameras WHERE id = ?", (row["camera_id"],)).fetchone()
    leaving = camera is not None and camera["role"] == "exit"
    people = {p["id"]: p for p in db.execute(INSIDE, {"day": day, "start": start}) if p["last"] == "in" or p["last"] is None and p["marked"]}
    stays = {}
    for s in db.execute("SELECT * FROM seen WHERE from_at >= ? AND from_at < ? ORDER BY from_at", (day, str(at.date() + timedelta(days=1)))):
        stays.setdefault(s["person_id"], []).append(s)
    asked = {r["person_id"]: r for r in db.execute("SELECT * FROM leaves WHERE asked_at >= ? AND asked_at <= ? ORDER BY id", (day, start))}
    back = {r[0] for r in db.execute("SELECT person_id FROM gate_log WHERE direction = 'in' AND at > ? AND at < ?", (end, day + "~"))}
    clothes = db.execute("SELECT sig FROM incident_clothes WHERE incident_id = ?", (row["id"],)).fetchone()
    worn = {r["person_id"]: json.loads(r["sig"]) for r in db.execute("SELECT person_id, sig FROM gate_clothes") if r["sig"]} if clothes else {}
    sure = str(at + timedelta(seconds=5))[:19]
    result = []
    for who, person in people.items():
        mine, points, why = stays.get(who, []), 0.0, []
        if any(s["from_at"] <= end and s["to_at"] >= start and (s["camera_id"] != row["camera_id"] or s["from_at"] < start and s["to_at"] > sure) for s in mine):
            continue                                              # the face was seen by a camera at the same moment: it was somebody else
        later = next((s for s in mine if s["from_at"] > end), None)
        if leaving and later and who not in back:
            continue                                              # still on the campus afterwards
        before = max((s for s in mine if s["to_at"] <= sure), key=lambda s: s["to_at"], default=None)
        if before:
            minutes = max(0, int((at - database.parse(before["to_at"])).total_seconds() // 60))
            if minutes <= 30:
                points += (2 if minutes <= 5 else 1) + (0.5 if before["camera_id"] == row["camera_id"] else 0)
                why.append(f"Seen {'a moment' if not minutes else f'{minutes} min'} before by {before['camera_code']}, {before['place']}")
        request = asked.get(who)
        if request and request["state"] in ("refused", "asked"):
            points += 2 if request["state"] == "refused" else 1.5
            why.append(f"Asked to leave at {request['asked_at'][11:16]}, " + ("refused" if request["state"] == "refused" else "nobody answered"))
        if who in worn:
            like = names.alike(json.loads(clothes["sig"]), worn[who])
            if like >= SIMILAR:
                points += 3 * like
                why.append(f"Similar clothes colours, {like * 100:.0f}%")
        if leaving and points and not later and who not in back:
            points += 1
            why.append("Not seen on the campus since then")
        result.append({"person": person, "points": points, "why": why})
    result.sort(key=lambda r: (-r["points"], r["person"]["name"]))
    return len(result), [r for r in result if r["points"]][:MOST]
