r"""
alive.py - is this a living person in front of the phone, or a photo, a screen with a photo, or an old video? Used by self_entry.py and own_id.py.

The student makes one short video of the own face (about 10 seconds) and turns the head slowly, two or three times, to the sides the page asks for, for example
left, left, right. The sides are new every time. The phone sends small pictures out of the video, and here they are checked:
    1. One face, and the same face, from the first to the last picture. No cut, no swipe to the next photo: a head moves, it does not jump.
    2. The head really turned. The nose stands out of the face, so it moves against the eyes, cheeks and mouth when a head turns. On paper and on a screen
       everything lies in one plane: all points of the face are laid back on the straight look (a homography), and the nose of a flat picture stays where it is.
    3. The turns are the ones that were asked for. An older video has other ones.
"live" = 1 and 2, "ok" = 1, 2 and 3. Left and right count only against each other: some phones save the video of the front camera mirrored, some do not.
Closing the eyes was a step until 25 Dec. On a real phone it was not seen again and again, so it is gone; more different turns took its place.
No picture is kept. data/phone_video.log gets the reason and some numbers of the last checks, without a name. Honest limit: a live video call with the friend,
held in front of the phone, moves like a real head and is only seen by a person.
"""
import os
import secrets
import time

import cv2
import numpy as np

import database
import enroll
import faces

FEWEST, MOST = 25, 130        # pictures of one video. The phone sends 10 per second, from a long video fewer
SIZE = 640                    # longest side of a picture
TURN = 0.06                   # so far the nose goes towards one eye (part of the distance between the eyes): the head is turned
WEAK = 0.35                   # a turn that is so much smaller than the largest one is only a movement back too far
SPARE = 0.4                   # with one turn too many: smaller than this, against the next one, it was only a movement back too far
DEPTH = 0.05                  # so far the nose moves against the plane of the face, same unit. Measured: photo and screen up to 0.02, a turned head 0.08 to 0.22
LEAP = 0.62                   # so much of a turn may happen between two pictures. More: a photo was changed for another photo
LOST = 12                     # pictures without a face in a row: more than a second is a cut
JUMP, GROW = 0.7, 1.5         # more than this between two pictures is a cut: place in widths of the face, size
SIDE = 0.33                   # so similar a look has to be to the straight face of the same video
ORDERS = ("LR", "LL", "LRL", "LLR", "LRR")                 # L = the side that comes first, R = the other side
WRONG = ("flat", "less", "order")                          # reasons that could be cheating. All others are a bad video
LOG, LINES = "phone_video.log", 200
FOLLOW = dict(winSize=(19, 19), maxLevel=3, criteria=(3, 20, 0.02))


def task():
    """Two or three turns, as shown to the student: "left", "right"."""
    order, sides = secrets.choice(ORDERS), secrets.choice((("left", "right"), ("right", "left")))
    return [sides["LR".index(k)] for k in order]


def order_of(moves):
    """The first side is L, whatever it was."""
    return "".join("L" if m == moves[0] else "R" for m in moves)


def nose_place(row):
    """Where is the nose between the eyes: 0.5 = in the middle. Measured along the line of the eyes, so a tilted head changes nothing."""
    a, b, nose, m1, m2 = row[4:14].reshape(5, 2).astype(float)
    sides = np.array([b - a, (m1 + m2) / 2 - (a + b) / 2]).T
    return float(np.linalg.solve(sides, nose - a)[0]) if abs(np.linalg.det(sides)) > 1 else 0.5


def open_eyes(grey, row):
    """How dark is the darkest round spot in the size of an iris, against the skin below the eyes? Closed eyes have none. For the photo on the ID card."""
    a, b = row[4:6].astype(float), row[6:8].astype(float)
    way, middle = b - a, (a + b) / 2
    m = cv2.getRotationMatrix2D((float(middle[0]), float(middle[1])), float(np.degrees(np.arctan2(way[1], way[0]))), 64 / max(1.0, float(np.hypot(*way))))
    m[:, 2] += np.array([64, 32]) - middle
    soft = cv2.GaussianBlur(cv2.warpAffine(grey, m, (128, 64), borderMode=cv2.BORDER_REPLICATE).astype(np.float32), (0, 0), 3)
    return max(1 - float(soft[23:42, x:y].min()) / max(1.0, float(np.median(soft[46:60, x:y]))) for x, y in ((14, 50), (78, 114)))


def depth(frames, rows, start, way):
    """Follows points of the face from the straight look `start` through the pictures `way` -> [(picture, how far the nose left the plane, left/right)]"""
    grey, row, result = frames[start], rows[start], []
    width, marks = float(row[2]), row[4:14].reshape(5, 2)
    eyes, nose = float(np.linalg.norm(marks[1] - marks[0])), marks[2]
    face, tip, around = (np.zeros_like(grey) for _ in range(3))
    cv2.ellipse(face, (int(row[0] + width / 2), int(row[1] + row[3] * 0.5)), (int(width * 0.42), int(row[3] * 0.4)), 0, 0, 360, 255, -1)
    cv2.ellipse(tip, (int(nose[0]), int(nose[1] - 0.05 * eyes)), (int(0.27 * eyes), int(0.24 * eyes)), 0, 0, 360, 255, -1)
    cv2.ellipse(around, (int(nose[0]), int(nose[1] - 0.05 * eyes)), (int(0.36 * eyes), int(0.33 * eyes)), 0, 0, 360, 255, -1)
    plane = cv2.goodFeaturesToTrack(grey, 120, 0.003, max(3, width * 0.03), mask=cv2.bitwise_and(face, cv2.bitwise_not(around)), blockSize=5)
    out = cv2.goodFeaturesToTrack(grey, 40, 0.002, max(2, width * 0.02), mask=tip, blockSize=5)
    if plane is None or out is None or len(plane) < 12 or len(out) < 5:
        return result
    first = np.vstack([plane, out]).astype(np.float32)
    is_nose, keep, now, before = np.arange(len(first)) >= len(plane), np.arange(len(first)), first, grey
    for i in way:
        there, ok1, _ = cv2.calcOpticalFlowPyrLK(before, frames[i], now, None, **FOLLOW)
        back, ok2, _ = cv2.calcOpticalFlowPyrLK(frames[i], before, there, None, **FOLLOW)
        good = (ok1.ravel() == 1) & (ok2.ravel() == 1) & (np.linalg.norm((back - now).reshape(-1, 2), axis=1) < 0.015 * width)
        now, keep, before = there[good], keep[good], frames[i]
        n = is_nose[keep]
        if (~n).sum() < 10 or n.sum() < 4:
            break
        was, here = first[keep].reshape(-1, 2), now.reshape(-1, 2)
        flat, _ = cv2.findHomography(here[~n], was[~n], cv2.RANSAC, 0.025 * width)
        if flat is not None:
            moved = cv2.perspectiveTransform(here[n][None], flat)[0] - was[n]
            result.append((i, float(np.median(moved[:, 0])) / eyes))
    return result


def steady(place, seen, count, start):
    """-> (where the nose is when this face looks straight, how far it is turned in every picture). start = where to look for the straight face."""
    near = place[np.abs(place - start) < 0.08]
    middle = float(np.median(near)) if len(near) >= 5 else float(np.median(place))
    turn = np.interp(np.arange(count), seen, place - middle)                    # far to the side the face is lost for a moment: it is still turned
    return middle, np.array([np.median(turn[max(0, i - 1):i + 2]) for i in range(count)])


def turns(soft):
    """Where the head was turned: [(first, last, side)], side = 1 or -1. Between two turns to the same side the head has to come at least half way back."""
    found = []
    for side in (1, -1):
        way = soft * side
        line, start = max(TURN, 0.45 * float(way.max())), None
        for i in range(len(way) + 1):
            if i < len(way) and way[i] > line:
                start = i if start is None else start
            elif start is not None:
                if i - start >= 2:
                    found.append((start, i - 1, side))
                start = None
    high = {t: float((soft[t[0]:t[1] + 1] * t[2]).max()) for t in found}
    return sorted(t for t in found if high[t] >= WEAK * max(high.values()))


def fit(found, asked, soft):
    """One movement too many, for example back too far: it is left out when it is clearly smaller than all others."""
    high = {t: float((soft[t[0]:t[1] + 1] * t[2]).max()) for t in found}
    while len(found) > asked:
        small, next_one = sorted(found, key=high.get)[:2]
        if high[small] > SPARE * high[next_one]:
            break
        found = [t for t in found if t != small]
    return found


def read_turns(place, seen, count, asked):
    """-> (middle, soft, turns, the turns as "LLR"). The video should start with a straight look. Who turns at once is read from the middle of the picture,
    but only when the face looked there at least as long."""
    first = float(np.median(place[:8]))
    answers = []
    for start in ([first] if abs(first - 0.5) < 0.2 else []) + [0.5]:
        middle, soft = steady(place, seen, count, start)
        found = turns(soft)
        done = order_of([t[2] for t in fit(found, len(asked), soft)]) if found else ""
        answers.append((middle, soft, found, done, int((np.abs(soft) < TURN).sum())))
    longest = max(a[4] for a in answers)
    answers = [a[:4] for a in answers if a[4] >= 0.8 * longest]
    return next((a for a in answers if a[3] == asked), answers[0])


def write_down(result):
    """The reason and the numbers, to see later why a phone had trouble. No name, no picture."""
    path = os.path.join(database.DATA_DIR, LOG)
    try:
        with open(path, encoding="utf-8") as file:
            old = file.readlines()[1 - LINES:]
    except OSError:
        old = []
    try:
        with open(path, "w", encoding="utf-8") as file:
            file.writelines(old + [f"{time.strftime('%Y-%m-%d %H:%M:%S')} {result['why'] or 'ok'} {result['numbers']}\n"])
    except OSError:
        pass


def check(pictures, moves):
    """pictures = list of JPG bytes, moves = task(). -> {"ok", "live", "why", "text", "vec", "picture", "numbers"}
    vec = the straight face, picture = a sharp straight picture with open eyes. Both are there as soon as it is one and the same face, also when the rest failed."""
    result = look(pictures, moves)
    write_down(result)
    return result


def look(pictures, moves):
    result = {"ok": False, "live": False, "why": "", "text": "", "vec": None, "picture": None, "numbers": {"pictures": len(pictures)}}

    def no(why, text):
        result.update(why=why, text=text)
        return result
    if len(pictures) < FEWEST:
        return no("short", "The video is too short. Make it about 10 seconds.")
    frames, rows, colour, crowd = [], [], [], 0
    for data in pictures[:MOST]:
        picture = enroll.open_picture(data, SIZE)
        if picture is None:
            return no("broken", "The video could not be read. Record it again.")
        with enroll.lock:
            found = sorted(faces.find(picture, SIZE), key=lambda f: -f["width"])
        found = [f for f in found if f["width"] >= faces.SAVE]
        crowd += len(found) > 1 and found[1]["width"] > 0.5 * found[0]["width"]
        colour.append(picture)
        frames.append(cv2.cvtColor(picture, cv2.COLOR_BGR2GRAY))
        rows.append(found[0] if found else None)
    if len({f.shape for f in frames}) > 1:
        return no("broken", "The video could not be read. Record it again.")
    seen = [i for i, r in enumerate(rows) if r]
    result["numbers"].update(face=len(seen), wide=int(np.median([rows[i]["width"] for i in seen])) if seen else 0)
    if len(seen) < 0.5 * len(rows):
        return no("face", "Your face was not visible most of the time. Hold the phone in front of your face, with light on it, and turn the head only a little.")
    if crowd > 0.2 * len(rows):
        return no("crowd", "More than one face is in the video. Only one person may be in it.")

    # 1. no cut
    boxes = [r and r["row"] for r in rows]
    for i, j in zip(seen, seen[1:]):
        a, b = boxes[i], boxes[j]
        step = float(np.linalg.norm(b[:2] + b[2:4] / 2 - a[:2] - a[2:4] / 2)) / float(min(a[2], b[2]))
        if j - i > LOST or step > JUMP * max(1, j - i) or not 1 / GROW < (b[2] * b[3] / (a[2] * a[3])) ** 0.5 < GROW:
            return no("cut", "The face jumped in the video. Record it in one go, hold the phone still and turn the head slowly.")
    place = np.clip([nose_place(boxes[i]) for i in seen], 0.1, 0.9)
    asked = order_of(moves)
    middle, soft, found, done = read_turns(place, seen, len(rows), asked)
    straight = [i for i in seen if abs(soft[i]) < TURN]
    result["numbers"].update(middle=round(middle, 2), straight=len(straight))
    if len(straight) < 5:
        return no("straight", "Look straight into the camera at the beginning, and again after every turn.")

    # who is it: sharp straight pictures with open eyes together
    with enroll.lock:
        clear = sorted(straight, key=lambda i: -faces.sharpness(colour[i], rows[i]["box"]))[:max(5, len(straight) // 3)]
        clear = sorted(clear, key=lambda i: -open_eyes(frames[i], boxes[i]))[:5]
        vec = faces.average([faces.read(colour[i], rows[i])["vec"] for i in clear])
        others = [float(faces.read(colour[i], rows[i])["vec"] @ vec) for i in straight[::max(1, len(straight) // 8)]]
    result["numbers"].update(same=round(min(others), 2))
    if sum(v < SIDE for v in others) >= 2:
        return no("other", "The face changed in the video. Only one person may be in it.")
    result["vec"], result["picture"] = vec, colour[clear[0]]

    # 2. the turns, and whether something with depth turned. One turn has to prove it
    numbers = []
    for a, b, sign in found:
        top = a + int(np.argmax(soft[a:b + 1] * sign))
        before = next((i for i in range(a - 1, max(-1, a - 16), -1) if rows[i] and abs(soft[i]) < TURN / 2), None)
        after = next((i for i in range(b + 1, min(len(rows), b + 16)) if rows[i] and abs(soft[i]) < TURN / 2), None)
        best, leap = 0.0, 1.0
        for start, way in ((before, range((before or 0) + 1, b + 1)), (after, range((after or 0) - 1, a - 1, -1))):
            far = [0.0] + [d * sign for _, d in depth(frames, boxes, start, way)] if start is not None else [0.0]
            if max(far) >= DEPTH:
                rise = max(np.diff(far[:int(np.argmax(far)) + 1])) / max(far)
                if rise < leap:
                    best, leap = max(far), float(rise)
            elif leap == 1.0:
                best = max(best, max(far))
        with enroll.lock:
            same = max([float(faces.read(colour[i], rows[i])["vec"] @ vec) for i in {a, top, b} if rows[i]] or [1.0])
        numbers.append((a, b, round(float(soft[top]), 2), round(best, 3), round(leap, 2), round(same, 2)))
        result["live"] = result["live"] or best >= DEPTH and leap < LEAP and same >= SIDE       # far to the side nobody looks like himself: such a turn proves nothing
    result["numbers"].update(turns=numbers, asked=asked, did=done)
    if not found:
        return no("less", "No turn of the head was seen. Turn your head slowly to the side, about half way to the shoulder, and look straight again.")
    if not result["live"]:
        return no("flat", "This did not move like a real face. Hold the phone still and turn your head slowly, not the phone. A photo or a screen is not accepted.")

    # 3. the turns that were asked for
    if len(done) < len(asked):
        return no("less", f"{len(done)} of {len(asked)} turns {'was' if len(done) == 1 else 'were'} seen. Look straight into the camera for a second after every turn.")
    if done != asked:
        return no("order", "The turns were not the ones on the screen. Do exactly these, one after the other.")
    return dict(result, ok=True)
