"""
places.py - rules that belong to a place or a time: exam hall, wall, terrace, parking, emergency exit, security post...

engine.py calls PlaceRules.check() for every picture, after it found the persons and the objects.
A rule here only says "this is true now". incidents.py makes ONE incident out of it, however long it lasts.
"""
import math
from collections import deque

import cv2
import numpy as np

import names
import rules as rulebook
from detector import ANIMALS, POINT_LIMIT, WEAPONS

RED = (70, 70, 235)
LEARN = 4                 # seconds without a change until a view counts as the normal one
GAP = 0.7                 # one missed look does not end something that is going on


def point(body, k):
    return (float(body[k][0]), float(body[k][1])) if body[k][2] >= POINT_LIMIT else None


def arms_up(body):
    """Both hands clearly above the head."""
    left, right = point(body, 9), point(body, 10)
    head = [p for p in (point(body, k) for k in (0, 1, 2, 3, 4)) if p]
    a, b = point(body, 5), point(body, 6)
    if not (left and right and head and a and b):
        return False
    size = max(8.0, math.dist(a, b), abs((a[1] + b[1]) / 2 - head[0][1]))       # shoulder width, or the neck when seen from the side
    top = min(p[1] for p in head)
    return max(left[1], right[1]) < top - 0.2 * size


def near_hand(body, box, height):
    """Is the thing in (or at) a hand?"""
    for k in (9, 10):
        hand = point(body, k)
        if hand:
            dx = max(box[0] - hand[0], 0, hand[0] - box[2])
            dy = max(box[1] - hand[1], 0, hand[1] - box[3])
            if math.hypot(dx, dy) < 0.18 * height:
                return True
    return False


def is_staff(p):
    who = names.known.get(p.get("who"))
    return bool(p.get("sure") and who and not who["left"] and who["code"].startswith("SF-"))


def is_grey(picture):
    """The night picture of a camera has no colours."""
    small = cv2.resize(picture, (64, 48), interpolation=cv2.INTER_AREA).astype(np.int16)
    return float((small.max(axis=2) - small.min(axis=2)).mean()) < 6


class View:
    """Remembers how a place normally looks. So it sees that a thing is gone, that something new stands there, or that the camera was turned."""

    def __init__(self):
        self.areas, self.whole, self.grey = {}, None, None
        self.orb = self.turned = None
        self.moved_at = 0.0

    @staticmethod
    def difference(old, new, mask=None):
        """Which part of the pixels looks different (0 to 1). More or less light alone is no difference."""
        old, new = old.astype(np.float32), new.astype(np.float32)
        part = slice(None) if mask is None else mask
        ratio = min(2.0, max(0.5, (new[part].mean() + 1) / (old[part].mean() + 1)))
        return float((np.abs(new - np.clip(old * ratio, 0, 255)).max(axis=2) > 32)[part].mean())

    def light_changed(self, picture, now):
        """Lamp on, lamp off, night view: everything looks different at once. Then all views are learned again, without an alert."""
        small = cv2.GaussianBlur(cv2.resize(picture, (64, 48), interpolation=cv2.INTER_AREA), (3, 3), 0)
        if self.whole is None or is_grey(picture) != self.grey or self.difference(self.whole, small) > 0.55:
            self.whole, self.grey, self.areas = small, is_grey(picture), {}
            return True
        self.whole = cv2.addWeighted(self.whole, 0.9, small, 0.1, 0)
        return False

    def changed(self, key, zone, picture, boxes, now, limit):
        """-> True / False, or None when it cannot be said now (somebody stands in front, still learning)."""
        height, width = picture.shape[:2]
        points = np.array([[x * width, y * height] for x, y in zone])
        x1, y1 = np.maximum(points.min(axis=0), 0).astype(int)
        x2, y2 = np.ceil(points.max(axis=0)).astype(int)
        if x2 - x1 < 6 or y2 - y1 < 6 or any(b[0] < x2 and b[2] > x1 and b[1] < y2 and b[3] > y1 for b in boxes):
            return None
        crop = cv2.GaussianBlur(cv2.resize(picture[y1:y2, x1:x2], (64, 64), interpolation=cv2.INTER_AREA), (5, 5), 0)
        state = self.areas.get(key)
        if state is None or state["zone"] != zone:
            mask = np.zeros((64, 64), np.uint8)
            cv2.fillPoly(mask, [((points - (x1, y1)) / (x2 - x1, y2 - y1) * 64).astype(np.int32)], 1)
            state = self.areas[key] = {"zone": zone, "mask": mask > 0, "normal": None, "last": crop, "calm": now, "earlier": []}
            return None
        if state["normal"] is None:
            if self.difference(state["last"], crop, state["mask"]) > 0.1:
                state["calm"] = now
            state["last"] = crop
            if now - state["calm"] >= LEARN:
                state["normal"] = crop
            return None
        share = self.difference(state["normal"], crop, state["mask"])
        if share < 0.15:
            state["normal"] = cv2.addWeighted(state["normal"], 0.97, crop, 0.03, 0)
        if share >= limit:
            for old in state["earlier"]:                          # the thing is back at its place: normal again
                if self.difference(old, crop, state["mask"]) < 0.15:
                    state["earlier"].append(state["normal"])
                    state["normal"] = crop
                    return False
        state["last"] = crop
        return share >= limit

    def accept(self, key):
        """It was reported. From now on this is the normal view, so the incident can end."""
        state = self.areas.get(key)
        if state and state["normal"] is not None:
            state["earlier"] = (state["earlier"] + [state["normal"]])[-3:]
            state["normal"] = state["last"]

    def camera_turned(self, picture, boxes, now):
        """Compares clear points (corners) with the learned view. All of them shifted, or none found again = the camera was turned."""
        if now - self.moved_at < 1:
            return None
        self.moved_at = now
        self.orb = self.orb or cv2.ORB_create(500)
        grey = cv2.cvtColor(picture, cv2.COLOR_BGR2GRAY)
        grey = cv2.resize(grey, (320, max(1, int(320 * grey.shape[0] / grey.shape[1]))), interpolation=cv2.INTER_AREA)
        free = np.full(grey.shape, 255, np.uint8)
        for x1, y1, x2, y2 in ([int(v * 320 / picture.shape[1]) for v in b] for b in boxes):
            free[max(0, y1):y2 + 1, max(0, x1):x2 + 1] = 0
        if free.mean() < 140:
            return None                                           # people in front of nearly everything
        points, marks = self.orb.detectAndCompute(grey, free)
        if marks is None or len(points) < 60:
            return None                                           # an empty wall or a dark place: nothing to compare
        where, night = np.array([p.pt for p in points]), is_grey(picture)
        if self.turned is None or self.turned[3] != night:
            self.turned = (where, marks, now, night)
            return False
        pairs = [m for m in cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True).match(self.turned[1], marks) if m.distance < 45]
        if len(pairs) < 8:
            return True
        shift = np.array([where[m.trainIdx] - self.turned[0][m.queryIdx] for m in pairs])
        middle = np.median(shift, axis=0)
        same = np.abs(shift - middle).max(axis=1) < 6
        if same.sum() < 8:
            return True                                           # hardly any point of the old view was found again
        together = same.mean()
        moved = together >= 0.4 and math.hypot(*middle) > 0.05 * 320
        if not moved and now - self.turned[2] > 60 and together >= 0.4:
            self.turned = (where, marks, now, night)              # the light of the day changes slowly
        return moved

    def accept_turn(self):
        self.turned, self.areas = None, {}


class Flames:
    """Fire is bright, yellow to red, flickers all the time and stays at one place. Clothes and signs do not flicker, lamps have no colour."""

    def __init__(self):
        self.masks = deque()

    def look(self, picture, boxes, now):
        """-> part of the picture that burns, and the box around it. (0, None) if there is none."""
        scale = 240 / picture.shape[1]
        small = cv2.resize(picture, (240, max(1, int(picture.shape[0] * scale))), interpolation=cv2.INTER_AREA)
        hue, strong, bright = cv2.split(cv2.cvtColor(small, cv2.COLOR_BGR2HSV))
        blue, green, red = (c.astype(np.int16) for c in cv2.split(small))
        mask = ((hue <= 32) & (strong >= 90) & (bright >= 205) & (red >= green) & (green - blue >= 25)).astype(np.uint8)
        for x1, y1, x2, y2 in boxes:                              # skin and clothes of people
            mask[max(0, int(y1 * scale)):int(y2 * scale) + 1, max(0, int(x1 * scale)):int(x2 * scale) + 1] = 0
        self.masks.append((now, mask))
        while now - self.masks[0][0] > 1.5:
            self.masks.popleft()
        if len(self.masks) < 5 or now - self.masks[0][0] < 0.7:
            return 0.0, None
        every = np.stack([m for _, m in self.masks])
        count, labels, stats, _ = cv2.connectedComponentsWithStats(cv2.dilate(every.max(axis=0), np.ones((5, 5), np.uint8)))
        best = (0.0, None)
        for i in range(1, count):
            x, y, w, h, _ = stats[i]
            inside = every[:, y:y + h, x:x + w] * (labels[y:y + h, x:x + w] == i)
            sizes = inside.reshape(len(every), -1).sum(axis=1)
            mean = sizes.mean()
            if mean < 0.0015 * mask.size or sizes.min() < 0.25 * mean:
                continue
            changes = (inside[1:] != inside[:-1]).reshape(len(every) - 1, -1).sum(axis=1) / np.maximum(1, sizes[1:])
            middles = np.array([[np.average(np.arange(w), weights=m.sum(axis=0)), np.average(np.arange(h), weights=m.sum(axis=1))] for m in inside])
            drift = math.dist(middles[0], middles[-1]) / max(w, h)
            if (changes > 0.12).mean() >= 0.8 and changes.mean() < 1.4 and drift < 0.25 and mean / mask.size > best[0]:
                best = (mean / mask.size, tuple(int(v / scale) for v in (x, y, x + w, y + h)))
        return best


class PlaceRules:
    """The state of these rules for one camera."""

    def __init__(self):
        self.since, self.view, self.flames = {}, View(), Flames()
        self.marks = []                                           # (box, text, color) for the live picture
        self.checked = self.marks_at = 0.0

    def lasts(self, key, value, now, gap=GAP):
        """For how many seconds something is true already, and how often it was seen."""
        begin, last, times = self.since.get(key, (now, now, 0))
        if value:
            self.since[key] = (begin, now, times + 1)
            return now - begin, times + 1
        if now - last > gap:
            self.since.pop(key, None)
        return 0.0, 0

    def forget(self):
        """The lens is covered or the camera was away."""
        self.since.clear()
        self.marks, self.flames = [], Flames()

    def check(self, w, now, persons, inside, fresh, picture, hits, hot):
        """w = the Watcher (engine.py) of this camera, fresh = the AI looked for objects in this picture."""
        for number in [k for k in self.since if isinstance(k, tuple) and now - self.since[k][1] > 5]:
            del self.since[number]
        self._help(w, now, inside, picture, hits, hot)
        self._closed(w, now, inside, picture, hits, hot)
        self._climb(w, now, persons, picture, hits, hot)
        self._post(w, now, inside, hits)
        if fresh:
            self._objects(w, now, persons, picture, hits, hot)
        if w.active("fire"):
            self._fire(w, now, persons, picture, hits)
        if now - self.checked >= 1:
            self.checked = now
            self._views(w, now, persons, picture, hits)

    # ---------------- people ----------------
    def _help(self, w, now, inside, picture, hits, hot):
        if not w.active("help"):
            return
        for p in inside("help"):
            up = "lying" not in p and arms_up(p["body"])
            if up:
                w.hold_at = now
            seconds, times = self.lasts(("help", p["id"]), up, now)
            if seconds >= w.rules["help"]["seconds"] and times >= 3:
                hot.add(p["id"])
                hits.append(("help", "help", f"A person holds both hands above the head for {seconds:.0f} s.", {"photo": w._cut(picture, p["box"])}))

    def _closed(self, w, now, inside, picture, hits, hot):
        if not w.active("closed"):
            return
        late = []
        for p in inside("closed"):
            seconds, times = self.lasts(("closed", p["id"]), not is_staff(p), now, 2)
            if seconds >= w.rules["closed"]["seconds"] and times >= 3:
                late.append(p)
        if late:
            hot.update(p["id"] for p in late)
            rule, who = w.rules["closed"], [names.known[p["who"]]["name"] for p in late if p.get("sure") and p.get("who") in names.known]
            hours = f" between {rule['from']} and {rule['to']}" if rule["from"] else ""
            text = f"{len(late)} person(s) here. This place is closed{hours}." + (f" Known: {', '.join(who[:3])}." if who else "")
            hits.append(("closed", "closed", text, {"score": len(late), "photo": w._cut(picture, max(late, key=lambda p: p["height"])["box"])}))

    def _climb(self, w, now, persons, picture, hits, hot):
        if not w.active("climb"):
            return
        height, width = picture.shape[:2]
        zone = w.rules["climb"]["zone"]
        lowest = max(y for _, y in zone) * height
        for p in persons:
            x1, y1, x2, y2 = p["box"]
            a, b = point(p["body"], 11), point(p["body"], 12)
            x, y = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2) if a and b else ((x1 + x2) / 2, (y1 + y2) / 2)
            feet = p.setdefault("feet", deque())
            feet.append((now, y2))
            while now - feet[0][0] > 8:
                feet.popleft()
            went = max(f for _, f in feet) - min(f for _, f in feet) > 0.3 * (y2 - y1)       # went up or came down: not somebody who walks behind the wall
            sits = rulebook.in_zone(zone, x / width, y / height) and y2 < lowest + 0.5 * (y2 - y1)        # one leg over the wall; the feet of people in front are much lower
            stands = rulebook.in_zone(zone, (x1 + x2) / 2 / width, y2 / height)
            up = sits or stands
            if up and went:
                w.hold_at = now
            seconds, times = self.lasts(("climb", p["id"]), up, now)
            if went and seconds >= w.rules["climb"]["seconds"] and times >= 2:
                hot.add(p["id"])
                hits.append(("climb", "climb", "A person is on top of the wall.", {"photo": w._cut(picture, p["box"])}))

    def _post(self, w, now, inside, hits):
        if not w.active("post"):
            self.since.pop("post", None)
            return
        seconds, times = self.lasts("post", not inside("post"), now, 1.5)
        if seconds >= w.rules["post"]["seconds"] and times >= 3:
            hits.append(("post", "post", f"Nobody is at the post for {seconds / 60:.0f} min." if seconds >= 90 else f"Nobody is at the post for {seconds:.0f} s.", {}))

    # ---------------- objects ----------------
    def _objects(self, w, now, persons, picture, hits, hot):
        height, width = picture.shape[:2]
        gap, marks = 2.5 * w.object_every, []

        def seen(key, labels):
            zone = w.rules[key]["zone"]
            return [t for t in w.last_found if t["label"] in labels
                    and rulebook.in_zone(zone, (t["box"][0] + t["box"][2]) / 2 / width, (t["box"][1] + t["box"][3]) / 2 / height)]

        def report(key, things, text, **extra):
            if things:
                w.hold_at = now
            seconds, times = self.lasts(key, bool(things), now, gap)
            if seconds >= w.rules[key]["seconds"] and times >= 3:
                marks.extend((t["box"], t["label"].capitalize(), RED) for t in things)
                hits.append((key, key, text(things), dict(extra, score=len(things))))
                return True

        if w.active("weapon"):
            holders = [(t, p) for t in seen("weapon", WEAPONS) for p in persons if near_hand(p["body"], t["box"], p["height"])]
            if report("weapon", [t for t, _ in holders], lambda things: f"Something that looks like a {things[0]['label']} in the hand of a person ({things[0]['sure'] * 100:.0f}% sure).",
                      photo=w._cut(picture, holders[0][1]["box"]) if holders else None):
                hot.update(p["id"] for _, p in holders)
        if w.active("phone"):
            report("phone", seen("phone", {"cell phone"}), lambda things: f"{len(things)} mobile phone(s) visible.")
        if w.active("animal"):
            report("animal", seen("animal", ANIMALS), lambda things: f"{things[0]['label'].capitalize()} seen" + (f", {len(things)} animals together." if len(things) > 1 else "."))
        if w.active("triple"):
            full = []
            for bike in [t for t in w.things.items.values() if t["label"] == "motorcycle" and t["seen"] == now]:
                path = bike.setdefault("path", deque())
                path.append((now, bike["x"], bike["y"], bike["box"][2] - bike["box"][0]))
                while now - path[0][0] > max(3, 3 * gap):
                    path.popleft()
                x1, y1, x2, y2 = bike["box"]
                wide, tall = x2 - x1, y2 - y1
                drives = any(math.dist((bike["x"], bike["y"]), old[1:3]) > 0.35 * wide or not 0.8 < wide / max(1, old[3]) < 1.25 for old in path)
                riders = [p for p in persons if x1 - 0.1 * wide < (p["box"][0] + p["box"][2]) / 2 < x2 + 0.1 * wide
                          and p["box"][1] < y1 + 0.3 * tall and y1 < p["box"][3] < y2 + 0.05 * tall]
                if drives and len(riders) >= 3 and rulebook.in_zone(w.rules["triple"]["zone"], bike["x"] / width, bike["y"] / height):
                    full.append({"label": "motorcycle", "box": bike["box"], "riders": riders})
            if report("triple", full, lambda things: f"{len(things[0]['riders'])} people on one motorcycle."):
                hot.update(p["id"] for t in full for p in t["riders"])
        self.marks, self.marks_at = marks, now

    # ---------------- the place itself ----------------
    def _views(self, w, now, persons, picture, hits):
        areas = [k for k in ("missing", "exit") if w.active(k)]
        if areas and picture.mean() >= 30 and not self.view.light_changed(picture, now):
            boxes = [p["box"] for p in persons]
            for key in areas:
                other = self.view.changed(key, w.rules[key]["zone"], picture, boxes, now, 0.35 if key == "missing" else 0.25)
                if other is None:
                    continue
                seconds, times = self.lasts(key, other, now, 3)
                if seconds >= w.rules[key]["seconds"] and times >= 3:
                    hits.append((key, key, "The place of the watched thing looks different. It was taken, moved or covered." if key == "missing"
                                 else f"Something stands in the way for {seconds:.0f} s.", {}))
                    if seconds >= w.rules[key]["seconds"] + (5 if key == "missing" else 60):
                        self.view.accept(key)
                        self.since.pop(key, None)
        if w.active("moved") and picture.mean() >= 30:
            turned = self.view.camera_turned(picture, [p["box"] for p in persons], now)
            seconds, times = self.lasts("moved", turned, now, 3) if turned is not None else (0, 0)
            if turned and seconds >= w.rules["moved"]["seconds"] and times >= 3:
                hits.append(("moved", "moved", "The camera looks at another place than before.", {}))
                if seconds >= w.rules["moved"]["seconds"] + 5:
                    self.view.accept_turn()
                    self.since.pop("moved", None)

    def _fire(self, w, now, persons, picture, hits):
        share, box = self.flames.look(picture, [p["box"] for p in persons], now)
        if box:
            w.hold_at = now
        seconds, times = self.lasts("fire", box is not None and rulebook.in_zone(
            w.rules["fire"]["zone"], (box[0] + box[2]) / 2 / picture.shape[1], (box[1] + box[3]) / 2 / picture.shape[0]), now, 1.5)
        if seconds >= w.rules["fire"]["seconds"] and times >= 5:
            self.marks, self.marks_at = [(box, "Possible fire", RED)], now
            hits.append(("fire", "fire", f"Bright flickering light in the colours of fire for {seconds:.0f} s.", {"score": 100 * share}))
