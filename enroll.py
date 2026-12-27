r"""
enroll.py - saves a face from a photo. This is how thousands of people get into the register without a queue at the gate:
    1. the college has photos of its ID cards already: "Faces from photos" on the People page reads a whole folder
    2. students take a photo of themselves on their own phone (phone.py, page /join); it waits until security has seen the ID card once
    3. security takes the photo with a phone, or the camera at the gate does it (names.py)
The photo itself is never kept for this, only the 128 numbers of faces.py, and only after the person agreed.
"""
import os
import threading
import time

import cv2
import numpy as np

import database
import faces
import twin

lock = threading.Lock()         # the two face models are not made for two threads at the same time
DARK, BLUR = 14, 18             # mean brightness and sharpness of the face. Measured: a photo with brightness 12 still matches with 0.83


def open_picture(data, most=1600):
    """Bytes of a JPG or PNG -> picture, turned the right way up, not larger than needed. None = not a picture."""
    try:
        picture = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR) if data else None
    except cv2.error:
        picture = None
    if picture is None or min(picture.shape[:2]) < 32:
        return None
    scale = most / max(picture.shape[:2])
    return cv2.resize(picture, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else picture


def ready():
    return os.path.exists(faces.FIND) and os.path.exists(faces.READ)


def face_of(picture):
    """-> (the 128 numbers, None) or (None, what to do better)"""
    if picture is None:
        return None, "This is not a photo the system can read. Use a JPG or PNG picture."
    with lock:
        found = sorted(faces.find(picture), key=lambda f: -f["width"])
        if not found:
            return None, "No face found. Look straight into the camera, with light on the face and without mask or cap."
        f = found[0]
        if len(found) > 1 and found[1]["width"] > 0.5 * f["width"]:
            return None, "More than one face is in the photo. Only one person may be in it."
        if f["width"] < faces.SAVE:
            return None, "The face is too small in the photo. Go closer."
        if not f["front"]:
            return None, "The face is turned to the side. Look straight into the camera."
        x1, y1, x2, y2 = (int(max(0, v)) for v in f["box"])
        gray = cv2.resize(cv2.cvtColor(picture[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY), (112, 112), interpolation=cv2.INTER_AREA)
        if gray.mean() < DARK:
            return None, "The photo is too dark. Stand where light falls on the face."
        if cv2.Laplacian(gray, cv2.CV_64F).var() < BLUR:
            return None, "The photo is not sharp. Hold the camera still and try again."
        if f["sure"] < 0.85:
            return None, "The face is not clear. Take off mask, cap or dark glasses."
        return faces.read(picture, f)["vec"], None


def face_box(picture):
    """Where the largest face is, or None: to cut the photo for the register."""
    if not ready():
        return None
    with lock:
        found = faces.find(picture)
    return max(found, key=lambda f: f["width"])["box"] if found else None


def owner(db, vec):
    """Is this face saved for somebody already? -> person id or None"""
    with lock:
        faces.load(db)
        person, like, second = faces.best(vec)
    return person if person is not None and like >= faces.limit() and like - second >= faces.CLEARER else None


def store(db, person, vec, agreed):
    """The person agreed: save the numbers. `agreed` says how, for example "At the gate, Security"."""
    db.execute("INSERT INTO faces (person_id, look, at) VALUES (?, ?, ?)", (person, vec.astype(np.float32).tobytes(), time.time()))
    db.execute("UPDATE people SET face_ok = 1, face_note = ? WHERE id = ?", (f"{database.now()[:10]}, {agreed}"[:160], person))


def wait(db, person, vec, agreed):
    """From the person's own phone: not used by any camera until security has compared it with the ID card."""
    db.execute("INSERT INTO faces_waiting (person_id, look, at, agreed) VALUES (?, ?, ?, ?)", (person, vec.astype(np.float32).tobytes(), time.time(), agreed[:120]))


def confirm(db, person, by):
    rows = db.execute("SELECT * FROM faces_waiting WHERE person_id = ? ORDER BY id", (person,)).fetchall()
    for row in rows:
        store(db, person, np.frombuffer(row["look"], np.float32), f"{row['agreed']}, checked by {by}")
    db.execute("DELETE FROM faces_waiting WHERE person_id = ?", (person,))
    return len(rows)


def reject(db, person):
    db.execute("DELETE FROM faces_waiting WHERE person_id = ?", (person,))


def forget(db, person):
    """Delete everything that was saved about the face."""
    db.execute("DELETE FROM faces WHERE person_id = ?", (person,))
    db.execute("DELETE FROM faces_waiting WHERE person_id = ?", (person,))
    db.execute("UPDATE people SET face_ok = 0, face_note = NULL WHERE id = ?", (person,))


def status(db, person):
    """saved / waiting / none"""
    if db.execute("SELECT 1 FROM faces WHERE person_id = ?", (person,)).fetchone():
        return "saved"
    return "waiting" if db.execute("SELECT 1 FROM faces_waiting WHERE person_id = ?", (person,)).fetchone() else "none"


def like_photo(db, person, vec):
    """How similar is this face to the photo in the register? None = there is no photo with a clear face."""
    row = db.execute("SELECT photo FROM people WHERE id = ?", (person,)).fetchone()
    twin.fetch(row["photo"] or "")
    try:
        with open(os.path.join(database.MEDIA_DIR, row["photo"] or "-"), "rb") as file:
            known, _ = face_of(open_picture(file.read()))
    except OSError:
        return None
    return None if known is None else float(known @ vec)


def read_qr(picture):
    """The text of a QR code in a photo, also when the card is a little turned, small or dark."""
    reader = cv2.QRCodeDetector()
    gray = cv2.cvtColor(picture, cv2.COLOR_BGR2GRAY)
    big = max(gray.shape)
    for size in (1000, 1600, 640):
        small = cv2.resize(gray, None, fx=size / big, fy=size / big, interpolation=cv2.INTER_AREA) if size < big else gray
        for view in (small, cv2.equalizeHist(small)):
            try:
                text = reader.detectAndDecode(view)[0]
            except cv2.error:                                     # OpenCV fails on some half visible codes
                text = ""
            if text:
                return text
        if size >= big:
            break
    return ""
