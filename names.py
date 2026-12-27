r"""
names.py - the name above a person's head on the live picture.

The name comes from the ID card:
1. Somebody holds the card in front of a camera on the Main gate page. The website writes in "gate_seen" which ID it was,
   on which camera, and where in the picture the QR code was.
2. The person at that spot gets the name, and keeps it as long as the camera follows the same person.
3. After that (back in the picture, or on another camera) only the face gives a name, if the person allowed to save it (faces.py).
   Clothes never give a name: everybody wears the same uniform. (25 Dec: one person got the name of another, because the colours were similar
   and because she stood where he had stood a moment before.)
4. A name is taken away at once when it could be somebody else: the person was away, two people crossed, other clothes, or a face that does
   not fit. Two good looks at the face bring it back. No name is better than a wrong one.
Face and colours answer a second question for the cameras inside the campus: did this person come in through the gate at all?
See is_stranger(). Colours of the people inside are kept in the table gate_clothes.
"""
import json
import time

import cv2
import numpy as np

import database
import faces
import hidden
import leave
import marks
from appearance import same_colours
from camera import shrink

SCAN_AGE = 4             # a scan older than this many seconds is not connected with somebody any more
SAME = 0.6               # clothes colours at least this similar = could be the same person (numbers of strangers.py, never a name)
STRANGER = 0.4           # less similar than this to everybody who came in = has no gate entry
OTHER = 0.5              # less similar than this = it is somebody else now
GAP = 1.5                # not seen for longer than this: could be somebody else, look at the face again
COVERED = 0.5            # this much of a person lies behind or in front of somebody else: afterwards nobody can say who is who without the faces
PROOF = 8                # seconds a name stays without a new look at the face when the clothes prove nothing (blurred, dark, only the head visible)
FRESH = 1.0              # the clothes belong to this name only when the face was recognised just now
JUMP = 0.25              # the box shares less than this with the box of a moment ago: maybe another person
WRONG_FACE = 0.15        # one clear look this far away from the saved face is enough to take the name away
MOST_KNOWN = 30000       # newest people that are looked for
CLOTHES = 300            # with more people than this inside, clothes colours say nothing any more: only the face counts
FACES_AT_ONCE = 4        # faces read in one look: a big group must not stop the other cameras
AT_THE_GATE = 10         # at the gate many people walk past at the same time
BACK_AGAIN = 300         # after an exit the face counts as a new entry only when the person was away for 5 minutes
BACK_DEMO = 20           # ... in Demo mode, so an entry can be shown again and again
SOON, SOON_DEMO = 60, 20 # seconds after an entry in which the exit camera writes no exit: the person is still walking in
NO_ENTRY = "No gate entry"      # above the head of somebody who did not come in through the gate (strangers.py)
BLURRED = 0.35           # less fine detail than this: the camera is out of focus. Measured on 25 Dec: out of focus 0.12 to 0.30, normal 0.55 to 2.8
SEEN_EVERY, SEEN_GAP = 10, 120     # seconds: how often "last seen here" is written / away longer than this is a new stay
WAIT = 12 * 3600         # an entry whose clothes were never seen holds back the alerts for this long

SCAN_FACE = 120          # after a scan the face is saved or compared for this long
FACE_WAIT = 5            # seconds to look for the face before the clothes alone say that somebody is a stranger
FACE_EVERY, FACE_AGAIN = 0.6, 2.0      # look for faces this often: people we do not know yet / people we know

WAITING = """SELECT COUNT(*) FROM gate_log l WHERE l.direction = 'in' AND l.how NOT IN ('forgot', 'face', 'seen') AND l.at >= ?
    AND l.id = (SELECT MAX(id) FROM gate_log WHERE person_id = l.person_id AND direction IN ('in', 'out'))
    AND NOT EXISTS (SELECT 1 FROM gate_clothes c WHERE c.person_id = l.person_id)
    AND (NOT EXISTS (SELECT 1 FROM faces f WHERE f.person_id = l.person_id) OR (SELECT value FROM settings WHERE key = 'face_on') = 'false')"""

waiting = {"people": 0}
unknown = []             # faces of the last half hour that belong to nobody in the register: [{"look", "at"}], never saved
told = {}                # visitor id -> camera that reported the expired pass
gate = {"camera": False,      # is there a gate camera that enters people by face? Then nobody has to scan a card every day
        "used": True,          # nobody in the register and no gate camera: the gate is not used, so nobody can be "without entry"
        "back": BACK_AGAIN, "soon": SOON}


def waiting_since():
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - WAIT))


leaving = {}             # person id -> until when: allowed to leave a moment ago (leave.py), the entry has ended, but this is no stranger
known = {}               # person id -> {"name", "code", "sig", "saved", "left"}: shared by all cameras


def dressed(p):
    """The shoulders and some of the shirt are visible, so the colours really are the clothes and not a face close to the camera."""
    return bool(p.get("sig") and p["sig"]["upper"] and min(p["body"][5][2], p["body"][6][2]) >= 0.4)


def alike(a, b):
    """0 ... 1. Measured on 23 Dec: the same shirt on the laptop webcam and the USB webcam 0.70, other people mostly below 0.35."""
    up, low = same_colours(a["upper"], b["upper"]), same_colours(a["lower"], b["lower"])
    if up is None:
        return low or 0.0
    return up if low is None else 0.6 * up + 0.4 * low


def holder(persons, x, y):
    """The person who holds the card at (x, y), or None when that is not clear."""
    near = []
    for p in persons:
        x1, y1, x2, y2 = p["box"]
        side = 0.25 * (x2 - x1)
        if x1 - side <= x <= x2 + side and y1 <= y <= y2 + 0.1 * (y2 - y1):
            near.append((abs(x - (x1 + x2) / 2) / max(1, x2 - x1), p))
    near.sort(key=lambda n: n[0])
    if not near or (len(near) > 1 and near[1][0] - near[0][0] < 0.2):
        return None
    return near[0][1]


def out_of_focus(picture):
    """A blurred picture changes faces and colours so much that they prove nothing."""
    grey = cv2.cvtColor(shrink(picture, 640), cv2.COLOR_BGR2GRAY)
    return float(np.percentile(np.abs(cv2.Laplacian(grey, cv2.CV_64F)), 99.5)) / max(1.0, float(grey.std())) < BLURRED


def drop(p):
    for key in ("who", "sure", "who_sig", "who_bad", "scan"):
        p.pop(key, None)


def unknown_again(vec, now):
    """Is this one of the unknown faces of the last half hour, on any camera? Then nobody has to watch it again for ten looks. Only in memory."""
    unknown[:] = [u for u in unknown if now - u["at"] < 1800]
    found = max(unknown, key=lambda u: float(u["look"] @ vec), default=None)
    return found if found and float(found["look"] @ vec) >= faces.AGAIN else None


def remember_unknown(p, now):
    """A face that belongs to nobody in the register: remembered, so the red box stays when the person walks fast, turns or changes the camera."""
    looks = [t[0] for t in p.get("face_ten") or []]
    if len(looks) < 3:
        return
    look = faces.average(looks)
    old = unknown_again(look, now)
    if old is None:
        old = {"look": look}
        unknown.append(old)
        del unknown[:-50]
    old["look"], old["at"] = faces.average([old["look"], look]), now
    p["unknown"] = old


def forget(p, now):
    """Could be somebody else now: no name until the face says it again, and nothing that was found out about the person before.
    Only "face_ten" stays: it can never give a name, and one look at somebody from the register is enough to make it worthless."""
    drop(p)
    for key in ("passed", "banned", "face_who", "face_best", "face_yes", "face_no", "face_stranger", "unknown", "face_vec", "face_sharp", "face_sum", "face_far", "face_side", "face_at", "proved_at", "against", "stranger", "red", "hides", "hiding", "left_who"):
        p.pop(key, None)
    p["born"] = now


def covered(a, b):
    """0 ... 1: how much of the smaller box lies in the other one."""
    width, height = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
    return max(0, width) * max(0, height) / max(1, min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1])))


def shared(a, b):
    """0 ... 1: how much two boxes have in common."""
    width, height = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
    both = max(0, width) * max(0, height)
    return both / max(1, (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - both)


class Names:
    """The names on one camera."""
    role, code, place = "inside", "", ""

    def __init__(self, camera):
        self.camera, self.last, self.asked, self.picture_at, self.gap = camera, None, 0.0, None, GAP
        self.face_at = self.focus_at = 0.0
        self.blurred, self.unsharp = False, 0                     # the lens is out of focus / so many checks one after the other
        self.stays = {}                                           # person id -> [row in "seen", written at]

    def update(self, db, now, persons, width, height, everybody, picture=None):
        """everybody = the people of all cameras. Without a visible face one ID can be in one place only."""
        self.gap = GAP + min(3, now - (self.picture_at or now))   # no new picture for a moment does not mean that the person left
        self.picture_at = now
        if picture is not None and now - self.focus_at >= 2:
            self.focus_at, self.blurred = now, out_of_focus(picture)
            self.unsharp = self.unsharp + 1 if self.blurred and not any(p.get("dim") or p.get("face_sharp") for p in persons) else 0
        for p in persons:
            p["cam"], p["role"], p["blur"] = self.camera, self.role, self.blurred
            self._still_the_same(p, now, persons)
        self._scans(db, now, persons, width, height, everybody)
        self._faces(db, now, persons, picture, everybody)
        if self.role != "inside":
            self._pass_by(db, now, persons)
        self._learn(db, now, persons)
        self._write_seen(db, now, persons)

    def _still_the_same(self, p, now, persons):
        """The camera follows boxes, not people. So everything that could be a change of the person takes the name away."""
        gap, p["who_at"] = now - p.get("who_at", now), now
        p.setdefault("born", now)
        old, p["who_box"] = p.get("who_box", p["box"]), p["box"]
        mixed, p["mixed"] = p.get("mixed"), any(q is not p and covered(p["box"], q["box"]) >= COVERED for q in persons)
        jumped = shared(old, p["box"]) < JUMP and (len(persons) > 1 or p.get("face_who") or p.get("who"))      # alone in the picture and without a name: just fast
        if gap > self.gap or jumped or mixed and not p["mixed"]:
            forget(p, now)
        proof = now - p.setdefault("proved_at", now)
        if (p.get("face_who") or p.get("who")) and not p.get("scan") and proof > PROOF and (p.get("blur") or p.get("dim") or not dressed(p) or not p.get("who_sig")):
            forget(p, now)
        if "who" not in p:
            return
        if p["who"] not in known or known[p["who"]]["left"] and not p.get("scan") and self.role == "inside":
            return drop(p)                                        # the entry was cancelled: no green name any more
        if proof < FRESH and dressed(p):                          # never learn the clothes of somebody who stands there instead
            p["who_sig"] = p.get("who_sig") or p["sig"]
        if not p.get("sig") or not p.get("who_sig") or (gap <= self.gap and p.get("who_time") == p["sig_time"]):
            return
        p["who_time"] = p["sig_time"]
        score = alike(p["who_sig"], p["sig"])
        p["who_bad"] = p.get("who_bad", 0) + 1 if score < OTHER else 0
        if p["who_bad"] >= (3 if p.get("blur") or p.get("dim") else 2):
            forget(p, now)
        elif score >= 0.75:
            p["who_sig"] = p["sig"]                               # the light changes slowly

    def _scans(self, db, now, persons, width, height, everybody):
        if now - self.asked < 0.4:
            return
        self.asked = now
        if self.last is None:
            self.last = db.execute("SELECT COALESCE(MAX(id), 0) FROM gate_seen WHERE at < ?", (now - SCAN_AGE,)).fetchone()[0]
        for row in db.execute("SELECT s.*, p.name, p.code, CASE WHEN p.kind = 'visitor' THEN p.valid_until END AS until, (SELECT direction FROM gate_log WHERE person_id = p.id ORDER BY id DESC LIMIT 1) AS direction FROM gate_seen s JOIN people p ON p.id = s.person_id "
                              "WHERE s.id > ? AND s.camera_id = ? ORDER BY s.id", (self.last, self.camera)).fetchall():
            self.last = row["id"]
            if now - row["at"] > SCAN_AGE:
                continue
            p = holder(persons, row["x"] * width, row["y"] * height)
            if p is None:
                continue
            for other in everybody:
                if other is not p and other.get("who") == row["person_id"]:
                    drop(other)
            if p.get("who") != row["person_id"]:
                drop(p)
            old = known.pop(row["person_id"], None)               # new at the end of the list = newest
            old = old["sig"] if old and p.get("who") == row["person_id"] else None
            known[row["person_id"]] = {"name": row["name"], "code": row["code"], "sig": old, "saved": 0.0,
                                        "until": row["until"], "left": row["direction"] != "in"}        # after the exit only the person at the gate keeps the name
            if not old or row["direction"] != "in":
                db.execute("DELETE FROM gate_clothes WHERE person_id = ?", (row["person_id"],))
                db.commit()
            p.update(who=row["person_id"], sure=True, who_sig=p["sig"] if dressed(p) else None, who_bad=0, scan=row["id"], scan_new=row["person_id"] not in faces.known, scan_bad=0)
            p.pop("face_at", None)
            p["scan_wait"] = row["face"] == "wait"                # the entry is still missing: it needs the face (gate.py)
            p["scan_at"] = p["proved_at"] = now
            while len(known) > MOST_KNOWN:
                del known[next(iter(known))]

    def _faces(self, db, now, persons, picture, everybody):
        """Look for faces, but only when somebody needs it: it costs about 0.05 s."""
        every = FACE_EVERY if self.role == "inside" else FACE_EVERY / 3       # people walk past the gate camera, there is little time
        if picture is None or not faces.state["on"] or now - self.face_at < every or not persons:
            return
        for p in persons:
            if p.get("scan") and now - p["scan_at"] > SCAN_FACE:
                del p["scan"]
        if not faces.known and not any(p.get("scan") and p.get("who") in faces.allowed for p in persons):
            return
        due = [p for p in persons if now - p.get("face_at", 0) >= (FACE_AGAIN if p.get("face_who") and not p.get("scan") and not p.get("against") else every)]
        if not due:
            return
        self.face_at = now
        for p in due:
            p["face_at"] = now
        found = faces.find(picture, 1280 if self.role != "inside" else faces.PICTURE)
        pairs = [pair for pair in faces.match(persons, found) if any(pair[0] is p for p in due)]
        for p in due:
            hidden.look(p, found, now)
        pairs.sort(key=lambda pair: (not pair[0].get("scan"), bool(pair[0].get("face_who")), pair[0].get("read_at", 0)))
        for p, f in pairs[:AT_THE_GATE if self.role != "inside" else FACES_AT_ONCE]:      # who scanned a card first, then who is not known yet
            p["read_at"] = now
            faces.read(picture, f)
            if p.get("scan") and p.get("who"):
                self._card_and_face(db, now, p, f)
            self._who_is_it(p, f, everybody, now)

    def _card_and_face(self, db, now, p, f):
        """Somebody just scanned a card: save the face (with permission), or compare it with the saved one."""
        who, result = p["who"], None
        like = faces.score(who, f["vec"])
        clear = f["front"] and f["sure"] >= 0.88 and f["width"] >= faces.SAVE and not p.get("dim")
        owner, alike_owner, _ = faces.best(f["vec"])
        if like is None and owner is not None and alike_owner >= faces.SAME:
            like = 0.0                                            # this face is already saved for another ID
        if like is None or like >= faces.SAME:
            result = "same" if like is not None and not p["scan_new"] else None
            if clear and who in faces.allowed and (like is None or like < 0.9 and len(faces.known[who]) < faces.MOST):
                faces.save(db, who, f["vec"], now)
            if p["scan_new"] and who in faces.known:
                result = "saved"
            if p.get("scan_wait") and like is not None:
                p["scan_wait"] = False
                enter(db, dict(p, face_who=who), self.code, card=True)
        elif like < faces.OTHER and clear:
            p["scan_bad"] += 1
            result = "other" if p["scan_bad"] >= 3 else None
        if result:
            db.execute("UPDATE gate_seen SET face = ? WHERE id = ?", (result, p["scan"]))
            db.commit()
        if result == "other":                                     # the card of somebody else: no name, no entry, security sees a warning
            if p.get("scan_wait"):
                marks.add(db, who, "face", self.code, owner if owner != who and alike_owner >= faces.limit() else None)
                db.commit()
            drop(p)

    def _who_is_it(self, p, f, everybody, now):
        who, like, second = faces.best(f["vec"])
        if who is None:
            return
        if f["front"]:
            p["face_vec"], p["face_sharp"] = f["vec"], f["sharp"] >= faces.SHARP
        if self._not_the_same_face(p, f):
            forget(p, now)
            p["face_vec"], p["face_sharp"], p["face_at"] = f["vec"], f["sharp"] >= faces.SHARP, now - FACE_EVERY
        looks = p["face_sum"] = (p.get("face_sum") or [])[1 - faces.LOOKS:] + ([f["vec"]] if f["width"] >= faces.SMALL else [])
        if like >= faces.FAR:
            p["face_far"], p["face_side"] = [], 0
        elif f["width"] >= faces.SMALL and not p.get("dim"):
            p["face_far"] = (p.get("face_far") or [])[1 - faces.FAR_SIDE:] + [f["vec"]]
            p["face_side"] = p.get("face_side", 0) + (not f["front"])
        far = len(p.get("face_far") or []) >= (faces.FAR_SIDE if p.get("face_side") else faces.FAR_LOOKS) and faces.best(faces.average(p["face_far"]))[1] < faces.FAR_AVERAGE
        if f["width"] >= faces.SMALL and not p.get("dim"):
            ten = p["face_ten"] = (p.get("face_ten") or [])[1 - faces.TEN:] + [(f["vec"], like)]
            far = far or len(ten) >= faces.TEN and len(looks) >= 3 and max(t[1] for t in ten) < faces.TEN_BEST and faces.best(faces.average([t[0] for t in ten]))[1] < faces.TEN_AVERAGE
            if like < faces.OTHER and not p.get("face_stranger"):
                p["unknown"] = unknown_again(f["vec"], now)
                far = far or p["unknown"] is not None
        if like < faces.limit() and len(looks) >= faces.LOOKS and not p.get("face_stranger"):
            who_, like_, second_ = faces.best(faces.average(looks))      # a blurred camera: no single look is clear, all together are
            # this look must fit as well: 7 old looks at the person before and 1 at somebody else are still alike (that was the mistake of 25 Dec)
            if like_ >= faces.limit() - faces.AVERAGE and like_ - second_ >= faces.CLEARER and faces.score(who_, f["vec"]) >= faces.OTHER:
                who, like, second, p["face_yes"] = who_, max(like_, faces.limit()), second_, max(1, p.get("face_yes", 0) if p.get("face_best") == who_ else 1)
                p["face_best"] = who_
        if like >= faces.limit() and like - second >= faces.CLEARER:
            p["face_yes"] = p.get("face_yes", 0) + 1 if p.get("face_best") == who else 1
            p["face_best"], p["face_no"] = who, 0
            p["face_like"] = like if f["front"] and f["sure"] >= 0.88 and f["width"] >= faces.SAVE and not p.get("dim") else 1.0
            if p["face_yes"] >= 2:
                p["proved_at"] = now
                p["face_who"], p["face_stranger"], p["banned"] = who, False, who in faces.blocked
                self._name_by_face(p, who, everybody)
        elif like < faces.OTHER and f["width"] >= faces.SMALL and (f["front"] and f["sharp"] >= faces.SHARP or far) and not p.get("dim"):
            p["face_no"], p["face_yes"] = p.get("face_no", 0) + 1, 0
            if far or p["face_no"] >= 3 and (not looks or faces.best(faces.average(looks))[1] < faces.OTHER):
                p["face_stranger"] = True
                remember_unknown(p, now)
                p.pop("face_who", None)
                if p.get("who") in faces.known and not p.get("scan"):                   # the same uniform, but another person
                    drop(p)
        else:
            p["face_no"] = 0

    def _not_the_same_face(self, p, f):
        """Somebody has a name, and now there is a face that does not belong to it. A clear picture: one or two looks, blurred or from the side: three.
        Measured on 25 Dec: Soham from the front 0.39 to 0.78, turned 0.34 to 0.71; another person from the side 0.08 to 0.33, mostly 0.19."""
        who = p.get("face_who") or (p.get("who") if not p.get("scan") else None)
        like = faces.score(who, f["vec"]) if who else None
        if like is None or f["width"] < faces.SMALL or p.get("dim"):
            return False
        sharp = f["front"] and f["sharp"] >= faces.SHARP
        if like >= (faces.OTHER if sharp else faces.FAR):
            p["against"] = 0
            return False
        p["against"] = p.get("against", 0) + 1
        return p["against"] >= (3 if not sharp else 1 if like < WRONG_FACE else 2)

    def _name_by_face(self, p, who, everybody):
        if p.get("scan") and p.get("who") not in (None, who):
            return                                                # just scanned another card: see _card_and_face
        if who not in known or known[who]["left"]:
            if p.get("who") not in (None, who):
                drop(p)
            return
        if p.get("who") == who:
            p["sure"] = True
            return
        others = [o for o in everybody if o is not p and o.get("who") == who]
        if any(o.get("face_who") == who and o.get("cam") == self.camera for o in others):      # two people in one picture cannot be the same person: keep the first one
            return
        for o in others:
            if o.get("face_who") != who:                          # two cameras can see the same place: a face that was recognised there keeps its name
                drop(o)
        drop(p)
        p.update(who=who, sure=True, who_sig=p["sig"] if dressed(p) else None, who_bad=0)

    def _pass_by(self, db, now, persons):
        """Gate camera: who is known by face is entered while walking past, many people at once. Exit camera: the same for the exit."""
        for p in persons:
            who = p.get("face_who")
            again = self.role == "gate" and who in known and known[who]["left"] and now - p.get("pass_at", 0) > 2      # went out and stands here again
            if not who or p.get("scan") or p.get("passed") == who and not again or now - p.get("pass_try", 0) < 2:
                continue
            p["passed"], p["pass_at"] = who, now
            if self.role == "gate" and 0.6 <= p.get("face_like", 1.0) < 0.85 and who in faces.allowed and who in faces.known and len(faces.known[who]) < faces.MOST:
                faces.save(db, who, p["face_vec"], now)           # saved from an old card photo: learn how the person looks on this camera
            result = enter(db, p, self.code, self.role) if not p.get("banned") or self.role == "exit" else None
            if result == "soon":                                  # came in a moment ago: ask again
                p["pass_try"] = now
                p.pop("passed")
            elif result == "nopass":
                p["left_who"] = who                               # engine.py makes the alert
                marks.add(db, who, "left", f"{self.code}, {self.place}")
                db.commit()

    def at_gate(self, p):
        """One person in front of the gate camera -> what the page Main gate says about them."""
        who = p.get("face_who") or (p.get("who") if p.get("sure") else None)
        if who and p.get("banned"):
            return {"who": who, "state": "blocked"}
        if who and self.role == "exit":
            return {"who": who, "state": "out"}
        if who:                                                   # known, but not entered: security cancelled the entry today, or the visitor pass is over
            return {"who": who, "state": "in" if who in known and not known[who]["left"] else "card", "face": bool(p.get("face_who")), "saved": who in faces.known}
        return {"who": None, "state": "unknown" if p.get("face_stranger") else "dark" if p.get("dim") else "look"}

    def _write_seen(self, db, now, persons):
        """Where was this person last? Only people who are known for sure: by card or face, not by clothes."""
        for p in persons:
            who = p["who"] if p.get("sure") and p.get("who") in known else None
            if who is None or now - self.stays.get(who, (0, 0))[1] < SEEN_EVERY:
                continue
            row, last = self.stays.get(who, (None, 0))
            moment = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now))
            if row is None or now - last > SEEN_GAP:
                row = db.execute("INSERT INTO seen (person_id, camera_id, camera_code, place, from_at, to_at) VALUES (?, ?, ?, ?, ?, ?)",
                                 (who, self.camera, self.code, self.place, moment, moment)).lastrowid
            else:
                db.execute("UPDATE seen SET to_at = ? WHERE id = ?", (moment, row))
            db.commit()
            self.stays[who] = (row, now)

    def _learn(self, db, now, persons):
        for p in persons:
            if p.get("sure") and p["who"] in known and p.get("who_sig") and p.get("sig") and not p.get("who_bad") and dressed(p) and not p.get("dim") and alike(p["who_sig"], p["sig"]) >= SAME:
                who = known[p["who"]]
                who["sig"] = p["sig"]
                if now - who["saved"] >= 2 and not who["left"]:   # the gate page waits for this; also used after a restart
                    who["saved"] = now
                    db.execute("INSERT OR REPLACE INTO gate_clothes (person_id, sig, at) VALUES (?, ?, ?)", (p["who"], json.dumps(p["sig"]), now))
                    db.commit()


INSIDE = """SELECT p.id AS person_id, p.name, p.code, p.active, p.kind, p.valid_until, c.sig, c.at,
    (SELECT direction FROM gate_log WHERE person_id = p.id AND direction IN ('in', 'out') ORDER BY id DESC LIMIT 1) AS direction
    FROM people p LEFT JOIN gate_clothes c ON c.person_id = p.id
    WHERE c.person_id IS NOT NULL OR p.id IN (SELECT person_id FROM faces) ORDER BY c.at"""


def load(db):
    """After a restart: the people who came in and did not leave. An entry stays valid until security writes the exit."""
    faces.load(db)
    rows = [row for row in db.execute(INSIDE).fetchall() if row["active"] and row["direction"] == "in"]
    for row in rows[-MOST_KNOWN:]:
        remember(row)


def renamed(db):
    """A name was corrected on the People page: show the new one on the pictures, too."""
    for who, person in known.items():
        row = db.execute("SELECT name FROM people WHERE id = ?", (who,)).fetchone()
        person["name"] = row["name"] if row else person["name"]
    faces.read_names(db)


def remember(row):
    known[row["person_id"]] = {"name": row["name"], "code": row["code"], "sig": json.loads(row["sig"]) if row["sig"] else None,
                               "saved": row["at"] or 0.0, "left": False, "until": row["valid_until"] if row["kind"] == "visitor" else None}


def expired(p):
    """A visitor whose pass is over, but who is still on the campus."""
    until = known[p["who"]].get("until") if p.get("sure") and p.get("who") in known else None
    return bool(until and until < database.now())


def sync(db):
    """The website changes entries too: an ID typed for the exit, or staff who recognised a regular person without a scan."""
    faces.load(db)
    scans = db.execute("SELECT 1 FROM cameras WHERE role = 'gate' AND is_on = 1").fetchone() is not None
    gate["camera"] = faces.state["on"] and scans
    gate["used"] = scans or db.execute("SELECT 1 FROM people WHERE active = 1").fetchone() is not None
    leaving.clear()
    leaving.update(leave.all_going(db))
    demo = database.get_setting(db, "demo_mode")
    gate["back"], gate["soon"] = (BACK_DEMO, SOON_DEMO) if demo else (BACK_AGAIN, SOON)
    for row in db.execute(INSIDE).fetchall():
        who = known.get(row["person_id"])
        if row["direction"] != "in" or not row["active"]:
            if who:
                who["left"] = True
            if row["sig"]:
                db.execute("DELETE FROM gate_clothes WHERE person_id = ?", (row["person_id"],))
                db.commit()
        elif who is None or who["left"] or (row["sig"] and row["at"] > who["saved"] and not who["sig"]):
            remember(row)


LAST = leave.LAST


def seconds_ago(text):
    return time.time() - time.mktime(time.strptime(text, "%Y-%m-%d %H:%M:%S"))


def enter(db, p, camera, role="gate", card=False):
    """Somebody whose face is known walks past the gate (or the exit) camera. One entry per day is written, so this is the attendance list too.
    A visitor needs a pass that is still valid. After "Cancel entry" the person must scan the card again on this day (card=True: just done).
    When somebody else tried to use this ID, only security can make the entry (marks.py)."""
    who, today = p["face_who"], database.now()[:10]
    person = db.execute("SELECT * FROM people WHERE id = ? AND active = 1", (who,)).fetchone()
    if not person:
        return
    last = db.execute(LAST, (who,)).fetchone()
    is_in = last is not None and last["direction"] == "in"
    if role == "exit":
        if not is_in:
            if leave.going(db, who):                              # went out with permission: from now on the gate camera may enter this person again
                leave.went(db, who)
                db.commit()
            return None
        if seconds_ago(last["at"]) <= gate["soon"]:
            return "soon"
        result = "nopass" if leave.missing(db, person) else "face"
        write(db, who, "out", result, camera)
        leave.went(db, who)
        db.commit()
        known.setdefault(who, {"name": person["name"], "code": person["code"], "sig": None, "saved": 0.0})["left"] = True
        return result
    if person["kind"] == "visitor" and (not person["valid_until"] or person["valid_until"] < database.now()):
        return
    if marks.locked(db, who):
        return
    if not card and last and last["direction"] == "out" and (last["how"] == "cancel" and last["at"][:10] == today or seconds_ago(last["at"]) < gate["back"]):
        return
    if not card and leave.going(db, who):                         # allowed to leave: only walks past this camera on the way out
        return
    if not is_in or last["at"][:10] != today:
        write(db, who, "in", "card" if card else "face", camera)
    old = known.get(who)
    known[who] = {"name": person["name"], "code": person["code"], "sig": p.get("sig") if dressed(p) else old["sig"] if old and not old["left"] else None,
                  "saved": 0.0, "left": False, "until": person["valid_until"] if person["kind"] == "visitor" else None}
    p.update(who=who, sure=True, who_sig=p["sig"] if dressed(p) else None, who_bad=0)


def write(db, person, direction, how, camera):
    db.execute("INSERT INTO gate_log (person_id, direction, how, at, by_user) VALUES (?, ?, ?, ?, ?)", (person, direction, how, database.now(), f"Face, {camera}"))
    db.commit()


def end_of_day(db, settings):
    """Settings: "all entries end at 01:00". Off by default: an entry stays valid until security cancels it."""
    at, today = settings.get("night_end"), database.now()
    if not at or settings.get("night_done") == today[:10] or not at <= today[11:16] < "23:59":
        return 0
    database.set_setting(db, "night_done", today[:10])
    hour = int(at[:2]) * 60 + int(at[3:])
    late = int(today[11:13]) * 60 + int(today[14:16]) - hour > 60          # the computer was off at that time: do not send people away in the morning
    rows = [] if late else db.execute("SELECT person_id FROM gate_log l WHERE direction = 'in' AND id = (SELECT MAX(id) FROM gate_log "
                                      "WHERE person_id = l.person_id AND direction IN ('in', 'out'))").fetchall()
    db.executemany("INSERT INTO gate_log (person_id, direction, how, at, by_user) VALUES (?, 'out', 'night', ?, 'System')", [(r["person_id"], today) for r in rows])
    db.commit()
    return len(rows)


def count_waiting(db):
    """People who are inside, but step 2 (sit or stand back, show the clothes) is still missing."""
    waiting["people"] = db.execute(WAITING, (waiting_since(),)).fetchone()[0]


def is_stranger(p):
    """True = nobody who came in through the gate, False = could be one of them, None = cannot say (yet)."""
    if "who" in p:
        return False if entered(p) or p.get("scan") else None
    if p.get("banned"):
        return False                                              # has an own alert: "Blocked person seen"
    if p.get("face_who") in leaving:
        return False                                              # security has allowed it: on the way out
    if p.get("face_who"):
        return p["face_who"] not in known or known[p["face_who"]]["left"]      # in the register, but the entry was cancelled today
    if not p.get("face_stranger") and sum(point[2] >= 0.5 for point in p["body"]) < 3:
        return None                                               # clothes on a chair and shadows look like a person too
    if waiting["people"]:
        return None                                               # somebody was checked, but the clothes were not seen: it could be them
    if faces.known and not p.get("face_stranger") and p.get("who_at", 0) - p.get("born", 0) < FACE_WAIT:
        return None                                               # first try to see the face
    inside = {n: k for n, k in known.items() if not k["left"] or n in leaving}
    if p.get("face_stranger"):                                    # it is none of the people with a saved face: only the others are left
        inside = {n: k for n, k in inside.items() if n not in faces.known}
    if not inside:
        return True                                               # nobody is inside
    if any(not k["sig"] and n in faces.known for n, k in inside.items()):
        return None                                               # somebody is inside, only the face is known, and no face is visible here
    clothes = [k["sig"] for k in inside.values() if k["sig"]]
    if not clothes:
        return True
    if len(clothes) > CLOTHES:
        return None
    if p.get("dim") or p.get("blur") or not dressed(p):           # in a dark picture every shirt is black, a lens out of focus changes the colours
        return None
    return max(alike(c, p["sig"]) for c in clothes) < STRANGER


def only_clothes(p):
    """No face was seen yet, and somebody inside could be known by the face: other clothes alone are a weak proof (light, a jacket taken off)."""
    return not p.get("face_stranger") and not p.get("face_who") and any((not k["left"] or n in leaving) and n in faces.known for n, k in known.items())


def entered(p):
    """The person has a name for sure and came in through the gate."""
    return bool(p.get("sure") and p.get("who") in known and not known[p["who"]]["left"])


def label(p):
    """The text above the head. A name needs the face or the card, never the clothes."""
    if p.get("banned"):
        return "Blocked person"
    if p.get("scan_wait"):
        return "Look into the camera"                             # holds a card, the face is not compared yet
    who = known.get(p.get("who")) if p.get("sure") else None
    if who:
        name = who["name"] if who["name"].isascii() else who["code"]      # the picture can only show English letters
        return f"{name[:28]}  {who['code']}" if name != who["code"] else name[:28]
    inside = p.get("face_who") in known and not known[p["face_who"]]["left"]      # the name is above somebody else in this picture already
    if p.get("face_who") in faces.names and not inside:           # in the register, but did not come in through the gate today
        name, code = faces.names[p["face_who"]]
        text = f"{name[:24]}  {code}" if name.isascii() else code
        return text if p.get("role") == "exit" else f"{text}  may leave" if p["face_who"] in leaving else f"{text}  no entry"
    if p.get("red") and p["red"].get("fine"):
        return f"Checked  #{p['red']['number']}"                  # security has looked at this person
    if p.get("red"):
        return f"{NO_ENTRY}  #{p['red']['number']}"
    if p.get("hiding"):
        return "Face hidden"
    if not gate["used"]:
        return "Person"
    return "Not registered" if p.get("face_stranger") else "Not identified"
