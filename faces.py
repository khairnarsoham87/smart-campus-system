r"""
faces.py - knows a face again. Needed because everybody wears the same uniform, so clothes colours cannot tell people apart.

Two small models from the OpenCV model zoo (in the models folder, they work without internet):
    face_detection_yunet_2023mar.onnx      finds faces in a picture
    face_recognition_sface_2021dec.onnx    turns a face into 128 numbers; the same person gives similar numbers
Only these numbers are saved (table "faces"), only after the person agreed at the main gate, and they never leave this computer.
Measured on our own clips, 24 Dec: the same person on two different cameras 0.66 to 0.76, another person never above 0.41.
A face that is not clear gives no answer. The program only shows a name or an alert; a person decides.
"""
import os

import cv2
import numpy as np

MODELS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models")
FIND = os.path.join(MODELS, "face_detection_yunet_2023mar.onnx")
READ = os.path.join(MODELS, "face_recognition_sface_2021dec.onnx")
SAME = 0.5               # at least this similar = the same person (two looks are needed)
CLEARER = 0.1            # and this much better than the second best person
OTHER = 0.3              # less similar than this to everybody = none of them (three looks are needed)
SMALL = 40               # pixels: a smaller face is not sharp enough to say "I do not know this person"
SHARP = 2.0              # a blurred face looks like nobody. Measured on 25 Dec: a USB webcam out of focus 0.5 to 1.2, clear faces 3.3 to 12
LOOKS, AVERAGE = 8, 0.07  # the average of 8 looks is steadier than one look, so it may be this much below the limit (other people: never above 0.22)
FAR, FAR_LOOKS, FAR_AVERAGE = 0.25, 6, 0.2      # blurred camera: 6 looks in a row below 0.25 and together below 0.2 = none of the saved faces.
                         # Real clips of 25 Dec: the owner of the face never (0 of 170 times), another person always (17 of 17)
FAR_SIDE = 10            # ... and this many looks when the face is turned to the side
TEN, TEN_AVERAGE, TEN_BEST = 10, 0.31, 0.36     # a small face from the side: 10 looks in a row, together below 0.31 and no single one above 0.36 = none of them.
                         # Real clips of 25 Dec: another person together 0.16 to 0.27, best look 0.34. The owner, made as small (40 pixels): never below 0.37
AGAIN = 0.5              # an unknown face of a moment ago, seen again. Real clips: the same person 0.52 to 0.8 (also in another clip), other people up to 0.31
SAVE = 70                # pixels: a face must be this wide to be saved
MOST = 5                 # saved looks of one person
PICTURE = 960            # wider pictures are made smaller before faces are searched
CROWD = 0.03             # with 10 times more than 100 people in the register, SAME rises by this much: more people, more look-alikes

known = {}               # person id -> its saved looks, one row each
names = {}               # person id -> (name, code) of everybody with a saved face
blocked = set()          # people who may not come in: their face is known, but it never opens anything
allowed = set()          # people who agreed
state = {"on": True, "mark": None, "models": None}
table = {"looks": None, "starts": None, "who": None}      # all looks of all people below each other: one multiplication compares everybody


def load(db):
    """Called every 2 seconds: the website changes the switch, the permission and deletes faces."""
    row = db.execute("SELECT value FROM settings WHERE key = 'face_on'").fetchone()
    state["on"] = (row is None or row["value"] == "true") and os.path.exists(FIND) and os.path.exists(READ)
    allowed.clear()
    allowed.update(r["id"] for r in db.execute("SELECT id FROM people WHERE face_ok = 1"))
    blocked.clear()
    blocked.update(r["id"] for r in db.execute("SELECT id FROM people WHERE active = 0"))
    mark = (state["on"], *db.execute("SELECT COUNT(*), MAX(id) FROM faces").fetchone())
    if mark != state["mark"]:
        state["mark"] = mark
        known.clear()
        read_names(db)
        if state["on"]:
            looks = {}
            for r in db.execute("SELECT f.person_id, f.look FROM faces f JOIN people p ON p.id = f.person_id WHERE LENGTH(f.look) = 512 ORDER BY f.id"):
                looks.setdefault(r["person_id"], []).append(np.frombuffer(r["look"], np.float32))
            known.update({n: np.array(rows) for n, rows in looks.items()})
        table["looks"] = None


def read_names(db):
    names.clear()
    names.update({r["id"]: (r["name"], r["code"]) for r in db.execute("SELECT id, name, code FROM people WHERE id IN (SELECT person_id FROM faces)")})


def limit():
    """How similar a face must be to say "this is ..." when everybody in the register is a candidate."""
    return SAME + CROWD * float(np.log10(max(1.0, len(known) / 100)))


def find(picture, most=PICTURE):
    """-> [{"box", "nose", "width", "front", "sure", "row"}] of all faces in the picture. About 15 ms, also for many faces."""
    if state["models"] is None:
        state["models"] = (cv2.FaceDetectorYN.create(FIND, "", (320, 320), 0.8), cv2.FaceRecognizerSF.create(READ, ""))
    finder = state["models"][0]
    scale = min(1.0, most / picture.shape[1])
    small = cv2.resize(picture, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else picture
    finder.setInputSize((small.shape[1], small.shape[0]))
    rows, result = finder.detect(small)[1], []
    for row in [] if rows is None else rows:
        row = row.copy()
        row[:14] /= scale
        x, y, w, h = row[:4]
        eye_a, eye_b, nose = row[4:6], row[6:8], row[8:10]
        eyes = float(eye_b[0] - eye_a[0])
        turn = float(nose[0] - eye_a[0]) / eyes if eyes > 1 else 0.0
        result.append({"box": (x, y, x + w, y + h), "nose": (float(nose[0]), float(nose[1])), "width": float(w), "sure": float(row[14]),
                       "turn": turn, "front": eyes >= 0.3 * w and 0.2 <= turn <= 0.8, "row": row})      # from the side a face looks different
    return result


def read(picture, face):
    """The 128 numbers of one found face. About 15 ms for each face, so it is done only for people who are not known yet."""
    reader = state["models"][1]
    vec = reader.feature(reader.alignCrop(picture, face["row"])).ravel()
    face["vec"] = (vec / max(1e-6, float(np.linalg.norm(vec)))).astype(np.float32)
    face["sharp"] = sharpness(picture, face["box"])
    return face


def sharpness(picture, box):
    """How much fine detail the face shows. The light does not matter."""
    x1, y1, x2, y2 = (int(max(0, v)) for v in box)
    part = picture[y1:y2, x1:x2]
    if part.shape[0] < 8 or part.shape[1] < 8:
        return 0.0
    grey = cv2.resize(cv2.cvtColor(part, cv2.COLOR_BGR2GRAY), (112, 112), interpolation=cv2.INTER_AREA)
    return float(cv2.Laplacian(grey, cv2.CV_64F).var() / max(1.0, float(grey.var())) * 100)


def average(looks):
    """Several looks of the same person in one: the mistakes of a blurred camera go in all directions and cancel each other."""
    middle = np.mean(looks, axis=0)
    return (middle / max(1e-6, float(np.linalg.norm(middle)))).astype(np.float32)


def look(picture):
    """All faces of a picture with their numbers."""
    return [read(picture, face) for face in find(picture)]


def score(person, vec):
    return float((known[person] @ vec).max()) if person in known else None


def best(vec):
    """-> (person, how similar, how similar the second best is). 10,000 people with 3 looks each: less than 1 ms."""
    if not known:
        return None, 0.0, 0.0
    if table["looks"] is None:
        table["who"] = list(known)
        table["looks"] = np.vstack([known[n] for n in table["who"]])
        table["starts"] = np.cumsum([0] + [len(known[n]) for n in table["who"][:-1]])
    scores = np.maximum.reduceat(table["looks"] @ vec, table["starts"])
    first = int(scores.argmax())
    like, scores[first] = float(scores[first]), -1.0
    return table["who"][first], like, max(0.0, float(scores.max()))


def save(db, person, vec, at):
    db.execute("INSERT INTO faces (person_id, look, at) VALUES (?, ?, ?)", (person, vec.tobytes(), at))
    db.commit()
    known[person] = np.vstack([known[person], vec]) if person in known else vec[None]
    table["looks"] = None


def match(persons, found):
    """Which face belongs to which person: the nose must lie in the upper part of the box."""
    pairs = []
    for f in found:
        x, y = f["nose"]
        near = []
        for p in persons:
            x1, y1, x2, y2 = p["box"]
            if x1 <= x <= x2 and y1 - 0.1 * (y2 - y1) <= y <= y1 + 0.75 * (y2 - y1):
                nose = p["body"][0]
                far = float(np.hypot(nose[0] - x, nose[1] - y)) if nose[2] >= 0.3 else abs(x - (x1 + x2) / 2) + f["width"]
                near.append((far, id(p), p))
        if near and min(near)[0] <= 2 * f["width"]:
            pairs.append((min(near)[2], f))
    result = []
    for p in {id(p): p for p, _ in pairs}.values():
        mine = [f for q, f in pairs if q is p]
        if len(mine) > 1:                                         # a second face in the same box: a photo on the wall behind, or somebody close
            nose = p["body"][0]
            mine.sort(key=lambda f: float(np.hypot(nose[0] - f["nose"][0], nose[1] - f["nose"][1])))
            far = [float(np.hypot(nose[0] - f["nose"][0], nose[1] - f["nose"][1])) for f in mine[:2]]
            if nose[2] < 0.5 or far[0] > 0.5 * mine[0]["width"] or far[1] < 1.2 * mine[0]["width"]:
                continue                                          # not clear whose face it is
        result.append((p, mine[0]))
    return result
