"""
engine.py - the AI engine. START.bat starts it automatically; you do not run it yourself.

Loop:  newest picture of each camera -> AI finds persons and objects -> rules -> incidents.py (alert, snapshot, clip)
It reads cameras, rules and settings from the database. A change on the website is used within 2 seconds.
"""
import json
import math
import os
import sys
import threading
import time
import traceback
from collections import deque

import cv2
import numpy as np

import activity
import daily
import database
import faces
import follow
import hidden
import mutes
import names
import photos
import recorder
import rules as rulebook
import speed
import storage
import strangers
import traffic
from appearance import area_fingerprint, person_fingerprint, same_person
from bag_rules import BagWatch
from camera import Camera, shrink
from detector import BAGS, POINT_LIMIT, VEHICLES, Detector, draw_body, draw_label, zoom
from incidents import Incidents, clock
from places import PlaceRules

OBJECT_EVERY = 0.4        # look for bags and vehicles about twice a second (they move slowly)
OBJECT_SHARE = 0.35       # on a slow computer: not more than this part of the time for bags and vehicles, the rest is for persons
OBJECT_SLOWEST = 1.8      # but at least once in this many seconds
OBJECT_MOST = 4.0         # with very many busy cameras the time can grow up to this
CALM, SITTING = 2.0, 0.5  # seconds between two AI looks when nothing moves: empty place / people who sit still
CLEAR, PROOF = 0.6, 4      # the AI is this sure = a person at once. Less sure: must be there in 4 looks, a bag on the wall looks like a person for a moment
WATCHED = 4               # somebody looked at the live picture within the last seconds: write it often
LIVE_PICTURES = 12        # live pictures per second and camera while somebody looks. The browser asks as often (static/app.js)
KEEP_BOX = 5             # seconds a box stays at most when the AI did not look again
SCREEN_SHARE = 0.5        # not more than this part of one processor core for drawing live pictures: with 16 cameras each one gets fewer
MOST_PICTURES = 8         # pictures per second and camera. More does not help the rules, it only heats the laptop
GATE_BEFORE = 60          # a card scanned this many seconds before walking in still counts
SETTLE_SECONDS = 10       # after connecting, a camera is often still in somebody's hand: no "view blocked" alert yet
MANY_CAMERAS_SIZE = 480   # AI picture size when two or more cameras share the processor
SLOW_LOOK = 0.14          # one look at persons takes longer than this for 10 seconds: the picture size is too much for this computer, take the next smaller one
FIGHT_NEAR = 0.7          # "close together" = shoulders closer than this many body heights
RUN_SPEED = 1.2           # moving forward faster than this (body heights per second) = running
FALL_ANGLE = 60           # body leaning more than this from upright = lying
ARMS = (7, 8, 9, 10)      # elbows and wrists
NOT_ARMS = (0, 1, 2, 3, 4, 5, 6, 11, 12, 13, 14, 15, 16)      # head, shoulders, hips and legs
GREEN, RED, AMBER, PINK = (110, 200, 70), (70, 70, 235), (40, 165, 245), (220, 80, 220)      # colours are B, G, R

CLOTHES_WAIT = 5          # ... and this much longer when only the clothes speak against the person, the face may still show who it is
MARK_AFTER = 2            # seconds until somebody without a gate entry becomes red (the check itself needs some seconds as well)
DIM = 45                  # average brightness (0 to 255) below this: too dark to compare clothes colours
TOGETHER = 15             # people without a gate entry who appear within 15 seconds are one incident
MANY_STRANGERS = 3        # after this many incidents within 10 minutes on one camera, more unknown people join the last one: no storm of alerts
wanted = []               # people who took somebody's object: every camera looks for the same clothes colours


class Hold:
    """True when a condition was true most of the time during the last N seconds (one bad frame does not matter)."""
    def __init__(self, share=0.6):
        self.share, self.history = share, deque()

    def update(self, now, value, seconds):
        self.history.append((now, bool(value)))
        while len(self.history) > 1 and now - self.history[1][0] >= seconds:
            self.history.popleft()
        if len(self.history) < 3 or now - self.history[0][0] < 0.9 * seconds:
            return False
        return value and sum(v for _, v in self.history) / len(self.history) >= self.share


def overlap(a, b):
    """Two boxes: 0 = apart, 1 = exactly the same."""
    both = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))
    return both / max(1, (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - both)


class Tracker:
    """Gives every person / object a number and remembers since when it stays at one spot."""
    def __init__(self, forget):
        self.items, self.next_id, self.forget = {}, 1, forget

    def update(self, found, now, width):
        """found = [(label, box, (x, y))] -> the tracked items, in the same order"""
        def distance_to(item, box, point):
            """Close to a webcam the shoulders come and go, so the point jumps. Two boxes that lie on each other are the same person too."""
            same = overlap(item["box"], box)
            distance = math.dist(point, (item["x"], item["y"]))
            return min(distance, 0.2 * width * (1 - same)) if same >= 0.5 else distance

        options = sorted((distance_to(item, box, point), i, item["id"]) for i, (label, box, point) in enumerate(found)
                         for item in self.items.values() if item["label"] == label)
        match, used = {}, set()
        for distance, i, number in options:
            if distance < 0.2 * width and i not in match and number not in used:
                match[i] = number
                used.add(number)
        result = []
        for i, (label, box, (x, y)) in enumerate(found):
            if i not in match:
                match[i] = self.next_id
                self.items[self.next_id] = {"id": self.next_id, "label": label, "spot": (x, y), "since": now}
                self.next_id += 1
            item = self.items[match[i]]
            item.update(x=x, y=y, box=box, seen=now)
            if math.dist(item["spot"], (x, y)) > 0.08 * width:
                item["spot"], item["since"] = (x, y), now
            result.append(item)
        for number in [n for n, item in self.items.items() if now - item["seen"] > self.forget]:
            del self.items[number]
        return result


def middle(body, a, b):
    if body[a][2] < POINT_LIMIT or body[b][2] < POINT_LIMIT:
        return None
    return (body[a][0] + body[b][0]) / 2, (body[a][1] + body[b][1]) / 2


def shoulders(body, box):
    return middle(body, 5, 6) or ((box[0] + box[2]) / 2, box[1] + 0.2 * (box[3] - box[1]))


def measure_motion(item, body, box, now):
    """Arm speed and walking speed in body heights per second (so distance to the camera does not matter)."""
    height = max(1.0, float(box[3] - box[1]))
    x, y = shoulders(body, box)
    arms = {k: ((body[k][0] - x) / height, (body[k][1] - y) / height) for k in ARMS if body[k][2] >= POINT_LIMIT}
    trail = item.setdefault("trail", deque())
    trail.append((now, x, y, arms))
    while now - trail[0][0] > 1.0:
        trail.popleft()
    speeds = []
    for k in ARMS:
        points = [(t, a[k]) for t, _, _, a in trail if k in a]
        if len(points) >= 3 and points[-1][0] - points[0][0] >= 0.5:
            path = sum(max(0.0, math.dist(p, q) - 0.03) for (_, p), (_, q) in zip(points, points[1:]))   # 0.03 = AI jitter
            speeds.append(path / (points[-1][0] - points[0][0]))
    item["arms"] = sum(sorted(speeds)[-2:]) / min(2, len(speeds)) if speeds else 0.0
    item["reference"], item["height"] = (x, y), height
    span = now - trail[0][0]
    item["walk"] = math.dist((x, y), trail[0][1:3]) / height / span if span >= 0.5 else 0.0


def only_an_arm(body):
    """An own hand held up close to the camera looks like a second person. Measured: head and shoulders below 0.25, hips and legs 0.0."""
    return max(body[k][2] for k in NOT_ARMS) < POINT_LIMIT


def is_lying(body, box):
    """Needs shoulders AND hips. So a person sitting close to a webcam is never called "fallen"."""
    top, hips = middle(body, 5, 6), middle(body, 11, 12)
    if not top or not hips or math.dist(top, hips) < 8:
        return False
    angle = math.degrees(math.atan2(abs(top[0] - hips[0]), abs(top[1] - hips[1])))
    return angle >= FALL_ANGLE and (box[2] - box[0]) > 0.9 * (box[3] - box[1])


class Watcher:
    """Everything the engine knows about one camera."""
    hold_at = 0.0                    # when a rule last saw something that may become an incident
    close = False                    # two people close together, or somebody lies down: look more often
    objects_at, last_found = 0.0, ()         # last real look for bags and vehicles
    overlay, shown = None, 0.0       # boxes for the live picture, and the time of the picture that was written last
    clean_at = 0.0                   # when the picture without boxes was written, 0 = there is none
    said = frozenset()               # visitors with an expired pass who were reported already
    tape = None                      # writes the recording of this camera (recorder.py)
    places = None                    # the rules that belong to a place or a time (places.py)

    def __init__(self, db, row, detector):
        self.db, self.detector, self.link = db, detector, row["link"]
        self.camera = Camera(row["link"])
        self.incidents = Incidents(db, row, self.camera)
        self.tape = recorder.Tape(self.camera, row["id"])
        self.tape.start()
        self.persons, self.things = Tracker(3), Tracker(20)
        self.bags = BagWatch()
        self.holds = {}
        self.asked = {}                  # "want" / "photo" -> (when we looked, when the website asked)
        self.pair = None
        self.normal_detail = None        # how much detail (edges) this camera normally shows
        self.last_objects = self.last_live = 0.0
        self.object_every = OBJECT_EVERY
        self.last_tick, self.fps, self.count, self.reds = None, 0.0, 0, 0
        self.connected_at = None         # when the first picture came (again)
        self.names = names.Names(row["id"])
        self.everybody = lambda: self.persons.items.values()     # the engine puts in the people of all cameras
        self.groups = []                 # people without a gate entry: one group = one incident
        self.said = set()
        self.noted = set()               # (incident, person): the name is in the incident already
        self.entries = []                # people who walked in at the main gate and still need an ID check

    def configure(self, row, settings):
        self.row, self.incidents.row = row, row
        self.rules = rulebook.clean(json.loads(row["rules"] or "{}"))
        s = dict(settings)
        if s["demo_mode"]:                                       # presentation: short waiting times
            for key, rule in self.rules.items():
                rule["seconds"] = min(rule["seconds"], rulebook.RULES[key]["demo"])
            s["quiet_seconds"], s["reopen_seconds"] = min(8, s["quiet_seconds"]), min(30, s["reopen_seconds"])
        self.incidents.settings = s
        if self.tape:
            self.tape.mode = s["record"] if row["record"] and s["record"] in recorder.MODES else "off"
        self.bags.s["UNATTENDED_SECONDS"] = self.rules["bag"]["seconds"]
        self.bags.s["COMPANY_SECONDS"] = 6 if s["demo_mode"] else 20
        self.code = row["code"]
        self.names.role, self.names.code, self.names.place = row["role"], row["code"], row["place"]

    def active(self, key):
        return self.rules[key]["on"] and rulebook.in_hours(self.rules[key])

    def hold(self, key, now, value, share=0.6):
        if value:
            self.hold_at = now
        return self.holds.setdefault(key, Hold(share)).update(now, value, self.rules[key]["seconds"])

    # ------------------------------------------------------------------
    def urgency(self, now):
        """How much this camera needs the AI now: 0 = not yet. Where nothing moves the AI looks rarely, so the busy cameras get the time."""
        if not self.last_tick or now < self.last_tick:
            return 1000.0
        late = now - self.last_tick
        if now - self.hold_at < 2 or self.close:
            wait, weight = 1 / MOST_PICTURES, 10
        elif now - self.camera.moved_at < 2:
            wait, weight = 1 / MOST_PICTURES, 8 if self.row["role"] != "inside" else 4 if self.count else 2      # nobody waits at the gate
        else:
            wait, weight = (SITTING, 2) if self.count else (CALM, 1)
        return late * weight if late >= wait else 0.0

    def step(self):
        """Works on the newest picture. Returns False if there was nothing new."""
        if self.last_tick and 0 <= time.time() - self.last_tick < 1 / MOST_PICTURES:
            return False
        picture, now = self.camera.read()
        if picture is None:
            self._check_offline(time.time())
            self.incidents.tick(time.time())
            return False
        self.process(picture, now)
        return True

    def _check_offline(self, now):
        lost = self.camera.offline_for()
        self.count, self.reds = (0, 0) if lost else (self.count, self.reds)
        if self.active("offline") and lost >= self.rules["offline"]["seconds"]:
            self._hit("offline", "offline", f"No picture for {lost:.0f} s. Check power, cable and network.", now)

    def _hit(self, key, rule, details, now, **more):
        info = rulebook.RULES[rule]
        return self.incidents.hit(key, rule, more.pop("title", info["title"]), more.pop("severity", info["severity"]), details, now, **more)

    def process(self, picture, now):
        height, width = picture.shape[:2]
        if self.last_tick and now - self.last_tick > max(5, 4 / max(0.1, self.fps)):      # camera was away or the laptop slept: everybody gets a new number,
            self.persons, self.things, self.holds = Tracker(3), Tracker(20), {}      # so an owner would look like a stranger. Start fresh
            self.bags.bags.clear()
            self.places = None
            self.last_tick, self.fps, self.connected_at = None, 0.0, None
        if self.last_tick:
            speed = 1 / max(now - self.last_tick, 0.001)
            self.fps = 0.85 * self.fps + 0.15 * speed if self.fps else speed
        self.last_tick = now
        hits = []                                                # (key, rule, details, extra) of this picture
        self.connected_at = self.connected_at or now
        blocked = self._blocked(picture)
        settling = now - self.connected_at < SETTLE_SECONDS
        if settling:
            self.normal_detail = None                            # learn the normal view only when the camera stands still
        if self.active("tamper") and not settling and self.hold("tamper", now, blocked, 0.8):
            hits.append(("tamper", "tamper", "The lens is covered or the picture is dark.", {}))

        persons = [] if blocked else self._find_persons(picture, now, width)
        if blocked:
            self.persons.update([], now, width)                  # who is in front after a covered lens can be somebody else
        if not blocked and now - self.last_objects >= self.object_every:
            self.last_objects = now
            self._find_objects(picture, now, width)
            fresh = True
        else:
            fresh = False
        self.count = len(persons)
        self.names.update(self.db, now, persons, width, height, list(self.everybody()), picture)

        def inside(key):
            zone = self.rules[key]["zone"]
            return [p for p in persons if rulebook.in_zone(zone, p["x"] / width, p["box"][3] / height)]

        hot = set()

        def run(rule, *what):
            """Every rule has its own list of people, so the incident can say who was there (_keep_people)."""
            mine, before = set(), len(hits)
            rule(*what, hits, mine)
            hot.update(mine)
            for hit in hits[before:]:
                hit[3].setdefault("who", mine)
        run(self._fight, now, inside)
        run(self._fall, now, inside)
        run(self._people, now, inside)
        run(self._gate, now, persons, width, height)
        run(self._unverified, now, inside, picture)
        run(self._known_people, now, persons, picture)
        run(self._leaves, now, persons, picture)
        run(self._hidden, now, persons, inside, picture)
        run(self._vehicles, now, width, height)
        run(self._bags, now, persons, fresh, picture)
        self.places = self.places or PlaceRules()
        if blocked:
            self.places.forget()
        else:
            run(self.places.check, self, now, persons, inside, fresh, picture)
        self._follow(now, persons, picture)
        self.reds = sum(p["id"] in hot for p in persons if p.get("red"))

        self.close = any("lying" in p for p in persons) or any(math.dist(a["reference"], b["reference"]) <= FIGHT_NEAR * max(a["height"], b["height"])
                                                               for i, a in enumerate(persons) for b in persons[i + 1:])
        overlay = self._overlay(persons, hot, now)
        if persons and self.is_watched(time.time()):
            overlay["grey"] = follow.small(picture)               # so the boxes can move with the people until the next look
        self.overlay = overlay
        view = self._paint(picture.copy(), overlay)
        for key, rule, details, extra in hits:
            clothes, who = extra.pop("clothes", None), extra.pop("who", ())
            number = self._hit(key, rule, details, now, picture=view, **extra)
            if clothes:
                self._keep_clothes(key, clothes, now)
            if number and who:
                self._keep_people(number, [p for p in persons if p["id"] in who])
        self.incidents.tick(now)
        self._save_live(view, now)
        self._save_clean(picture, now)
        self._save_gate(persons)

    # ---------------- what the AI sees ----------------
    def _blocked(self, picture):
        """Covered or dark lens: very dark, or almost all the detail that is normally visible is gone."""
        grey = cv2.GaussianBlur(cv2.cvtColor(shrink(picture, 320), cv2.COLOR_BGR2GRAY), (5, 5), 0)
        detail = float(cv2.Canny(grey, 30, 80).mean()) / 255
        if grey.mean() < 18 or grey.std() < 6:
            return True
        if self.normal_detail and self.normal_detail > 0.02 and detail < 0.1 * self.normal_detail:
            return True
        self.normal_detail = detail if self.normal_detail is None else 0.99 * self.normal_detail + 0.01 * detail
        return False

    def _find_persons(self, picture, now, width):
        found = [p for p in self.detector.persons(picture) if not only_an_arm(p["points"])]
        items = self.persons.update([("person", p["box"], shoulders(p["points"], p["box"])) for p in found], now, width)
        dim, sure = bool(found) and shrink(picture, 160).mean() < DIM, []
        for item, person in zip(items, found):
            item["dim"] = dim
            item["body"] = person["points"]
            measure_motion(item, person["points"], person["box"], now)
            if is_lying(person["points"], person["box"]):
                item.setdefault("lying", now)
                item["lying_seen"] = now
            elif now - item.get("lying_seen", 0) > 1:
                item.pop("lying", None)
            if now - item.get("sig_time", 0) >= 1:               # clothes colours, once a second
                item["sig_time"] = now
                item["sig"] = person_fingerprint(picture, person["box"], person["points"]) or item.get("sig")
            item["proof"] = min(PROOF, item.get("proof", 0) + (PROOF if person["sure"] >= CLEAR else 1))
            if not photos.is_photo(item, picture, now) and item["proof"] == PROOF:
                sure.append(item)
        for item in self.persons.items.values():
            if item["seen"] != now and item["proof"] < PROOF:
                item["proof"] = max(0, item["proof"] - 1)
        return sure

    def _look_for_objects(self, picture, now):
        """Nothing moved since the last look: the same things are still there, the AI does not need to look again."""
        moved = getattr(self.camera, "moved_at", now)
        if now - self.objects_at < 10 and moved < self.objects_at - 0.5:
            return self.last_found
        self.objects_at, self.last_found = now, self.detector.objects(picture)
        return self.last_found

    def _find_objects(self, picture, now, width):
        if not any(self.rules[k]["on"] for k in ("bag", "vehicle", "triple", "phone", "animal", "weapon")):
            self.things.items.clear()
            self.last_found = ()
            return
        found = []
        for thing in self._look_for_objects(picture, now):
            if thing["label"] not in BAGS | VEHICLES:
                continue                                          # animals and weapons need no number, see places.py
            x1, y1, x2, y2 = thing["box"]
            label = "bag" if thing["label"] in ("backpack", "handbag", "suitcase") else thing["label"]
            found.append((label, thing["box"], ((x1 + x2) / 2, (y1 + y2) / 2)))
        for item in self.things.update(found, now, width):
            if item["label"] == "bag" or item["label"] in BAGS:
                item["sig"] = area_fingerprint(picture, item["box"])

    # ---------------- the rules ----------------
    def _fight(self, now, inside, hits, hot):
        if not self.active("fight"):
            return
        limit, best = rulebook.FIGHT_SPEED[self.rules["fight"]["sensitivity"]], None
        people = inside("fight")
        for i, a in enumerate(people):
            for b in people[i + 1:]:
                gap = math.dist(a["reference"], b["reference"]) / max(a["height"], b["height"])
                score = (a["arms"] + b["arms"]) / 2
                fighting = gap <= FIGHT_NEAR and score >= limit and min(a["arms"], b["arms"]) >= 0.4 * limit \
                    and max(a["walk"], b["walk"]) <= RUN_SPEED
                if fighting and (best is None or score > best[0]):
                    best = (score, a["id"], b["id"])
        if best:
            hot.update(best[1:])
        if self.hold("fight", now, best is not None):
            hits.append(("fight", "fight", f"Two people close together with fast arm movement (score {best[0]:.1f}, limit {limit}).",
                         {"score": best[0]}))

    def _fall(self, now, inside, hits, hot):
        if not self.active("fall"):
            return
        lying = [now - p["lying"] for p in inside("fall") if "lying" in p and now - p["lying"] >= self.rules["fall"]["seconds"]]
        hot.update(p["id"] for p in inside("fall") if now - p.get("lying", now) >= 1)
        if lying:
            hits.append(("fall", "fall", f"A person is lying on the ground for {max(lying):.0f} s.", {"score": len(lying)}))

    def _people(self, now, inside, hits, hot):
        crowd, running = self.rules["crowd"], self.rules["running"]
        if self.active("crowd"):
            count = len(inside("crowd"))
            if self.hold("crowd", now, count >= crowd["limit"], 0.7):
                hits.append(("crowd", "crowd", f"{count} {'person' if count == 1 else 'people'} in the area (limit {crowd['limit']}).", {"score": count}))
        if self.active("running"):
            count = sum(p["walk"] > RUN_SPEED for p in inside("running"))
            if self.hold("running", now, count >= running["limit"]):
                hits.append(("running", "running", f"{count} people running at the same time.", {"score": count}))
        if self.active("restricted"):
            people = inside("restricted")
            ids = {p["id"] for p in people}
            since = self.holds.setdefault("restricted_since", {})
            for number in [n for n, (_, seen) in since.items() if now - seen > 1]:
                del since[number]
            for number in ids:
                since[number] = (since.get(number, (now, now))[0], now)
            entered = [n for n in ids if now - since[n][0] >= self.rules["restricted"]["seconds"]]
            if entered:
                hot.update(entered)
                hits.append(("restricted", "restricted", f"{len(entered)} person(s) inside the restricted zone.", {"score": len(entered)}))
        if self.active("loitering"):
            stay = [(now - p["since"], p["id"]) for p in inside("loitering") if now - p["since"] >= self.rules["loitering"]["seconds"]]
            if stay:
                hot.update(number for _, number in stay)
                hits.append(("loitering", "loitering", f"A person stayed at one spot for {max(stay)[0]:.0f} s.", {"score": len(stay)}))

    def _vehicles(self, now, width, height, hits, hot):
        if not self.active("vehicle"):
            return
        zone = self.rules["vehicle"]["zone"]
        cars = [t for t in self.things.items.values() if t["label"] in VEHICLES and now - t["seen"] < max(1.5, 2.5 * self.object_every)
                and rulebook.in_zone(zone, t["x"] / width, t["y"] / height)]
        if self.hold("vehicle", now, bool(cars), 0.7):
            hot.update(("thing", c["id"]) for c in cars)
            hits.append(("vehicle", "vehicle", f"{cars[0]['label'].capitalize()} inside the no-vehicle zone.", {"score": len(cars)}))

    def _bags(self, now, persons, fresh, picture, hits, hot):
        if not self.active("bag"):
            self.bags.bags.clear()
            return
        height, width = picture.shape[:2]
        zone = self.rules["bag"]["zone"]
        people = [{"id": p["id"], "box": p["box"], "x": p["x"], "y": p["y"], "sig": p.get("sig")} for p in persons]
        bags = [dict(t, seen_now=fresh and t["seen"] == now) for t in self.things.items.values() if t["label"] not in VEHICLES
                and rulebook.in_zone(zone, t["x"] / width, t["y"] / height)]
        for event in self.bags.update(now, people, bags, width):
            bag = event["bag"]
            if event["kind"] == "taken":
                carrier = next((p for p in persons if p["id"] == event["carrier"]), None)
                photo = self._cut(picture, carrier["box"]) if carrier else None
                self.incidents.hit(f"bag-{bag['id']}", "bag", rulebook.TAKEN_TITLE, "High", self._tidy(event["detail"]), now, score=2,
                                   picture=self._draw(picture.copy(), persons, {event["carrier"]}, now),
                                   place=(bag["anchor"][0] / width, bag["anchor"][1] / height), photo=photo)
                taken = self.incidents.items.get(f"bag-{bag['id']}")
                if taken and carrier:
                    self._keep_people(taken["id"], [carrier])
                number = self.incidents.items.get(f"bag-{bag['id']}") or next(
                    (i for i in self.incidents.items.values() if i["title"] == rulebook.TAKEN_TITLE), None)
                if number and bag.get("owner_photo") is not None:
                    database.add_note(self.db, number["id"], "AI", "This person brought the object (probably the owner).",
                                      self.incidents._save(number["id"], "owner.jpg", bag["owner_photo"]))
                    self.db.commit()
                if number and carrier and carrier.get("who") in names.known:
                    who = names.known[carrier["who"]]
                    database.add_note(self.db, number["id"], "AI", f"The ID card scan points to {who['name']} ({who['code']})"
                                      + ("." if carrier.get("sure") else ", but only by clothes colours.") + " Please compare the pictures.")
                    self.db.commit()
                if number and event.get("carrier_sig"):
                    wanted.append({"incident": number["id"], "sig": event["carrier_sig"], "camera": self.row["id"], "until": now + 3600})
        for bag in self.bags.bags.values():
            if bag["owner"] is not None and bag.get("owner_photo") is None:      # to show later who brought it
                owner = next((p for p in persons if p["id"] == bag["owner"]), None)
                if owner:
                    bag["owner_photo"] = self._cut(picture, owner["box"])
        if not self.incidents.settings["unattended_alert"]:       # a forgotten bag is normal in a college: only watch it
            return
        for bag in self.bags.bags.values():                       # an abandoned bag keeps its incident open
            if bag["abandoned"] and bag["alone_since"] and now - bag["seen"] < 3:
                hot.add(("thing", bag["id"]))
                hits.append((f"bag-{bag['id']}", "bag", f"{bag['label'].capitalize()} left alone for {now - bag['alone_since']:.0f} s.",
                             {"place": (bag["x"] / width, bag["y"] / height)}))

    @staticmethod
    def _tidy(text):
        return text[:1].upper() + text[1:] + "."

    def _gate(self, now, persons, width, height, hits, hot):
        """Main gate: everybody who walks INTO the drawn area needs one accepted ID scan or visitor pass.
        Somebody who comes from inside the campus is first seen in the area, so people who leave are not counted."""
        if not self.active("gate"):
            self.entries = []
            return
        for p in persons:
            if not rulebook.in_zone(self.rules["gate"]["zone"], p["x"] / width, p["box"][3] / height):
                p["outside"] = p.get("outside", 0) + 1
                if p["outside"] == 3:                             # turned back: nothing to check any more
                    self.entries = [e for e in self.entries if e["person"] != p["id"]]
            else:
                if p.get("outside", 0) >= 3:
                    self.entries.append({"person": p["id"], "at": now})
                p["outside"] = 0
        here = {p["id"]: p for p in persons}
        for entry in list(self.entries):
            person = here.get(entry["person"], {})
            if person.get("sure") and person.get("who") in names.known and not names.known[person["who"]]["left"]:
                self.entries.remove(entry)                        # known by face or card: this entry is fine
                continue
            if now - entry.get("asked", 0) < 1:
                continue
            entry["asked"] = now
            row = self.db.execute("SELECT id FROM gate_log WHERE direction = 'in' AND how NOT IN ('face', 'seen') AND used = 0 AND at BETWEEN ? AND ? ORDER BY id LIMIT 1",
                                  (clock(entry["at"] - GATE_BEFORE), clock(now + 1))).fetchone()
            if row:
                self.db.execute("UPDATE gate_log SET used = 1 WHERE id = ?", (row["id"],))
                self.db.commit()
                self.entries.remove(entry)
            elif now - entry["at"] >= self.rules["gate"]["seconds"]:
                self.entries.remove(entry)
                hot.add(entry["person"])
                hits.append(("gate", "gate", f"A person walked in at {clock(entry['at'])[11:]}, but no ID was checked.", {}))

    def _unverified(self, now, inside, picture, hits, hot):
        """A camera inside the campus: everybody here must look like somebody who came in through the gate.
        Who did not gets a red box after two seconds, is followed (strangers.py) and gives a direct alert (Soham, 25 Dec). One person = one number = one alert,
        also when the person walks past five cameras. The alert can be switched off in Rules, then there is only the red box."""
        if not self.active("unverified") or self.row["role"] != "inside" or not names.gate["used"]:
            return
        rule, unknown = self.rules["unverified"], []
        alert = rule["alert"] and not self.active("closed")       # closed: one alert for this person is enough
        red = min(MARK_AFTER, rule["seconds"])
        strangers.look(self.db, now)
        for p in inside("unverified"):
            stranger = names.is_stranger(p)                       # also somebody from the register: without an entry at the gate nobody is let in here
            if stranger is False:
                p.pop("stranger", None)
                if names.entered(p):
                    strangers.cleared(self.db, p)
            elif stranger:
                p.setdefault("stranger", now - red if (p.get("unknown") or {}).get("red") else now)      # was red a moment ago: red again at once
            slow = CLOTHES_WAIT if names.only_clothes(p) else 0
            if "stranger" not in p or now - p["stranger"] < red + slow:
                continue
            strangers.number(self.db, p, now, self.row["id"], self.code, self.row["place"])
            entry = p["red"]
            if entry.get("fine"):                                 # somebody looked at this person and said: it is fine
                continue
            hot.add(p["id"])
            told = entry.get("told")
            if not alert or told is None and now - min(p["stranger"], entry["first"]) < rule["seconds"] + slow:
                continue
            if told and (told["camera"] != self.row["id"] or told["key"] not in self.incidents.items):      # the alert was given already, no second one
                if self.row["id"] not in told["shown"] and told["incident"]:
                    told["shown"].add(self.row["id"])
                    database.add_note(self.db, told["incident"], "AI", f"{strangers.words(self.db, entry)} is now on {self.code}, {self.row['place']}.",
                                      self.incidents._save(told["incident"], f"seen-{self.code}-{int(now)}.jpg", self._cut(picture, p["box"])))
                    self.db.commit()
                continue
            unknown.append(p)
        self.groups = [g for g in self.groups if g["last"] == g["start"] or g["key"] in self.incidents.items]
        together = {}
        for p in unknown:
            group = self._stranger_group(p, now)
            together.setdefault(group["key"], (group, []))[1].append(p)
        for group, people in together.values():
            self._report_strangers(group, people, now, picture, hits)

    def _known_people(self, now, persons, picture, hits, hot):
        """Two short lists: people whose ID is blocked, and visitors who stayed after the end of their pass."""
        for key, test in (("blocked", lambda p: p.get("banned")), ("expired", names.expired)):
            if not self.active(key):
                continue
            for p in persons:
                if not test(p):
                    p.pop(key, None)
                    continue
                who = p["face_who"] if key == "blocked" else p["who"]
                since = p.setdefault(key, now)
                if now - since < self.rules[key]["seconds"] or key == "expired" and names.told.get(who, self.row["id"]) != self.row["id"]:
                    continue
                hot.add(p["id"])
                if key == "expired":                              # one alert for each pass, not one on every camera
                    names.told[who] = self.row["id"]
                    if f"expired-{who}" not in self.incidents.items and who in self.said:
                        continue
                    self.said = self.said | {who}
                    text = f"{names.known[who]['name']} ({names.known[who]['code']}) is still here. The visitor pass ended at {names.known[who]['until'][11:16]}."
                else:
                    row = self.db.execute("SELECT name, code FROM people WHERE id = ?", (who,)).fetchone()
                    text = f"The face looks like {row['name']} ({row['code']}), whose ID is blocked. Compare the pictures." if row else "The ID of this person is blocked."
                hits.append((f"{key}-{who}", key, text, {"photo": self._cut(picture, p["box"])}))

    def _leaves(self, now, persons, picture, hits, hot):
        """Exit camera: names.py has just written the exit of somebody without a permission. One alert with the photo."""
        if self.row["role"] != "exit" or not self.active("left"):
            return
        for p in persons:
            who = p.get("left_who")
            if not who or who != p.get("face_who") or now - p.get("pass_at", 0) > 15:
                continue
            hot.add(p["id"])
            if "left_text" not in p:
                row = self.db.execute("SELECT * FROM people WHERE id = ?", (who,)).fetchone()
                if not row:
                    continue
                asked = self.db.execute("SELECT * FROM leaves WHERE person_id = ? AND asked_at >= ? ORDER BY id DESC LIMIT 1", (who, database.now()[:10])).fetchone()
                p["left_text"] = (f"{row['name']} ({row['code']}{', ' + row['team'] if row['team'] else ''}) went out without permission. " +
                                  ("No permission was asked for." if not asked else f"Asked at {asked['asked_at'][11:16]}: " + ("refused." if asked["state"] == "refused" else "the permission of one hour was over." if asked["decided_at"] else "nobody has answered.")))
            hits.append((f"left-{who}", "left", p["left_text"], {"photo": self._cut(picture, p["box"])}))

    def _hidden(self, now, persons, inside, picture, hits, hot):
        """Somebody stands towards the camera and covers the face (hidden.py)."""
        for p in persons:
            p["hiding"] = False
        if not self.active("hidden") or not names.gate["used"]:
            return
        leaving = self.row["role"] == "exit"
        wait = min(self.rules["hidden"]["seconds"], hidden.AT_THE_EXIT) if leaving else self.rules["hidden"]["seconds"]
        people = [p for p in inside("hidden") if hidden.is_hiding(p, now, wait)]
        for p in people:
            p["hiding"] = True
        if not people or not (leaving or self.rules["hidden"]["alert"]):
            return
        hot.update(p["id"] for p in people)
        p = max(people, key=lambda p: p["height"])
        looks = f" ({p['sig']['text']})" if p.get("sig") else ""
        hits.append(("hidden", "hidden", f"{len(people)} {'person hides' if len(people) == 1 else 'people hide'} the face{looks}" + (" at the exit." if leaving else "."),
                     {"score": len(people), "photo": self._cut(picture, p["box"]), "clothes": p["sig"] if names.dressed(p) else None}))

    def _keep_people(self, number, people):
        """Who was there, for the incident page: only people with a name for sure. The camera does not know who did what, a person decides."""
        for p in people:
            who = p["who"] if p.get("sure") and p.get("who") in names.known else p.get("face_who")
            if who and (number, who) not in self.noted:
                self.noted.add((number, who))
                self.db.execute("INSERT OR IGNORE INTO incident_people (incident_id, person_id, at) SELECT ?, id, ? FROM people WHERE id = ?", (number, database.now(), who))
                self.db.commit()

    def _keep_clothes(self, key, sig, now):
        """The colours of the clothes for one day, so the incident page can compare them (hidden.py)."""
        item = self.incidents.items.get(key)
        if item and not item.get("clothes"):
            item["clothes"] = True
            self.db.execute("DELETE FROM incident_clothes WHERE at < ?", (now - 86400,))
            self.db.execute("INSERT OR REPLACE INTO incident_clothes (incident_id, sig, at) VALUES (?, ?, ?)", (item["id"], json.dumps(sig), now))
            self.db.commit()

    def _stranger_group(self, p, now):
        """Another person is another incident with its own alert. The same person, and people who arrive together, stay one incident."""
        sig = p["sig"] if names.dressed(p) else None
        mine = next((g for g in self.groups if g["key"] == p.get("group")), None)
        if mine and sig and p.get("guess") and not mine["sigs"]:     # was put here without seeing any clothes: now they are visible
            mine = None
        scores = [(self._like_group(g, p, sig), g["key"], g) for g in self.groups if sig and g["sigs"]]
        best = max(scores, key=lambda s: s[:2], default=None)
        match = best[2] if best and best[0] >= names.OTHER else None
        if mine and sig and mine["sigs"] and match is not mine:      # the same number, but other clothes: sure after 3 looks
            if p.get("other_time") != p["sig_time"]:
                p["other_time"], p["other"] = p["sig_time"], p.get("other", 0) + 1
            if p["other"] < 3:
                return mine
            mine = None
        elif mine:
            match = mine
        p["other"] = 0
        group = next((g for g in self.groups if g["key"] == (p["red"].get("told") or {}).get("key")), None) or match      # the same person as before: the number says so
        if group is None and self.groups and (not sig or now - self.groups[-1]["start"] < TOGETHER):
            group = self.groups[-1]
        recent = [g for g in self.groups if now - g["start"] < 600]
        if group is None and len(recent) >= MANY_STRANGERS and recent[-1]["key"] in self.incidents.items:
            group = recent[-1]
        if group is None:
            group = {"key": f"unverified-{now:.1f}-{p['id']}", "start": now, "last": now, "sigs": [], "faces": []}
            self.groups.append(group)
        p["guess"] = group is not mine and not sig and group["start"] < now - TOGETHER or bool(p.get("guess") and not sig)
        p["group"] = group["key"]
        if p.get("face_vec") is not None and len(group["faces"]) < 8:
            group["faces"].append(p["face_vec"])
        if sig and len(group["sigs"]) < 8 and all(names.alike(s, sig) < 0.8 for s in group["sigs"]):
            group["sigs"].append(sig)
        return group

    @staticmethod
    def _like_group(group, p, sig):
        """How similar this person is to the people of an incident. Two strangers in the same uniform: the face decides."""
        if p.get("face_vec") is not None and group["faces"]:
            face = max(float(f @ p["face_vec"]) for f in group["faces"])
            if face >= faces.SAME or face < faces.OTHER:
                return 1.0 if face >= faces.SAME else 0.0
        return max(names.alike(s, sig) for s in group["sigs"])

    def _report_strangers(self, group, people, now, picture, hits):
        key, item = group["key"], self.incidents.items.get(group["key"])
        group["last"] = now
        for p in people:
            told = p["red"].setdefault("told", {"camera": self.row["id"], "key": key, "incident": None, "shown": {self.row["id"]}})
            if item and told["incident"] is None:
                strangers.link(self.db, p["red"], item["id"])
        if item and group["sigs"] and not group.get("stored"):      # so staff can say on the website: this is one of our students
            group["stored"] = True
            self.db.execute("DELETE FROM incident_clothes WHERE at < ?", (now - 86400,))
            self.db.execute("INSERT OR REPLACE INTO incident_clothes (incident_id, sig, at) VALUES (?, ?, ?)", (item["id"], json.dumps(group["sigs"][0]), now))
            self.db.commit()
        p = max(people, key=lambda p: p["height"])
        looks = f" ({p['sig']['text']})" if p.get("sig") and not p["red"].get("person") else ""
        who = [strangers.words(self.db, q["red"]) for q in people]
        if len(people) > 1:
            text = f"{len(people)} people here without a gate entry: {', '.join(who)}."
        elif p["red"].get("person"):
            text = f"{who[0]} is inside without a gate entry."
        else:
            text = f"{who[0]}{looks} is here without a gate entry. " + ("The face is not in the register." if p.get("face_stranger") else "No ID card or visitor pass was scanned.")
        known = all(q["red"].get("person") for q in people)       # an ID card, but no entry today: a message, no alarm sound
        hits.append((key, "unverified", text, {"score": len(people), "photo": self._cut(picture, p["box"]), "severity": "Medium" if known else "High"}))

    def _follow(self, now, persons, picture):
        """Somebody took an object on another camera: report a person with the same clothes colours as a POSSIBLE match."""
        wanted[:] = [w for w in wanted if w["until"] > now]
        for w in wanted:
            if w["camera"] == self.row["id"]:
                continue
            for person in persons:
                if not person.get("sig") or person.get(("checked", w["incident"])) == person["sig_time"]:
                    continue
                person[("checked", w["incident"])] = person["sig_time"]
                score = same_person(w["sig"], person["sig"])
                streak = person.get(("streak", w["incident"]), 0) + 1 if score >= 0.75 else 0
                person[("streak", w["incident"])] = streak
                if streak == 3 and now - w.get(self.row["id"], 0) > 30:
                    w[self.row["id"]] = now
                    name = f"match-{self.code}-{int(now)}.jpg"
                    saved = self.incidents._save(w["incident"], name, self._cut(picture, person["box"]))
                    database.add_note(self.db, w["incident"], "AI", f"Possible match on {self.code} ({self.row['place']}): "
                                      f"clothes colours {score * 100:.0f}% similar. Please compare the pictures.", saved)
                    self.db.commit()

    @staticmethod
    def _cut(picture, box):
        x1, y1, x2, y2 = box
        pad = int(0.1 * (x2 - x1))
        return picture[max(0, y1 - pad):y2 + pad, max(0, x1 - pad):x2 + pad].copy()

    # ---------------- picture for the screen ----------------
    def _draw(self, view, persons, hot, now):
        return self._paint(view, self._overlay(persons, hot, now))

    def _overlay(self, persons, hot, now):
        """Everything that is drawn on the picture: areas, people with their names, things."""
        zones = [(rulebook.RULES[key].get("area", rulebook.RULES[key]["title"]), rule["zone"]) for key, rule in self.rules.items()
                 if rule["zone"] and self.active(key)]
        nameless = not names.gate["used"] or self.row["role"] == "inside" and not self.rules["unverified"]["on"]      # nobody asks who it is here
        people = [(p["box"], p["body"], "Person" if nameless and not p.get("who") else names.label(p),
                   RED if p["id"] in hot else GREEN if nameless or names.entered(p) else AMBER) for p in persons]
        things = []
        for t in self.things.items.values():
            state = self.bags.bags.get(t["id"])
            stands = ("thing", t["id"]) in hot or state and state["alone_since"]      # a thing in somebody's hand is somewhere else a moment later: no old box
            if now - t["seen"] < max(1, (2.5 if stands else 1.2) * self.object_every):
                color, text = RED if ("thing", t["id"]) in hot else AMBER, t["label"].capitalize()
                if state and state["alone_since"] and now - state["alone_since"] >= 2:
                    text += f"  alone {now - state['alone_since']:.0f} s"
                things.append((t["box"], text, color))
        if self.places and now - self.places.marks_at < max(1, 2.5 * self.object_every):
            things += self.places.marks
        return {"at": now, "zones": zones, "people": people, "things": things, "grey": None}

    @staticmethod
    def _paint(view, overlay):
        height, width = view.shape[:2]
        thick = round(2 * zoom(view))
        for title, zone in overlay["zones"]:
            points = np.array([[x * width, y * height] for x, y in zone], np.int32)
            cv2.polylines(view, [points], True, AMBER, thick, cv2.LINE_AA)
            draw_label(view, title, int(points[0][0]), int(points[0][1]), AMBER)
        for box, body, text, color in overlay["people"]:
            draw_body(view, body, color)
            cv2.rectangle(view, box[:2], box[2:], color, thick)
            draw_label(view, text, box[0], box[1], color)
        for box, text, color in overlay["things"]:
            cv2.rectangle(view, box[:2], box[2:], color, thick)
            draw_label(view, text, box[0], box[3] + round(18 * zoom(view)), color)
        return view

    def is_watched(self, now, what="want"):
        """The website touches data/live/<id>.want while somebody looks at this camera, <id>.photo while somebody takes a photo of a person,
        <id>.gate while the page Main gate is open."""
        looked, asked = self.asked.get(what, (0.0, 0.0))
        if now - looked > 0.5:
            try:
                asked = os.path.getmtime(os.path.join(database.LIVE_DIR, f"{self.row['id']}.{what}"))
            except OSError:
                asked = 0.0
            self.asked[what] = (now, asked)
        return now - asked < WATCHED

    def show(self, now, pace):
        """Called by the Screen thread: when the AI is busy with other cameras, the live picture still moves."""
        if now - self.last_live < (pace if self.is_watched(now) else CALM):
            return False
        picture, at = self.camera.newest()
        overlay = self.overlay
        if picture is None or at <= self.shown or self.camera.status != "online":
            return False
        # the drawing stays until the next look of the AI (many cameras or a busy computer: later). follow.py moves it and takes away who left
        old = at - overlay["at"] if overlay else 99
        if old < KEEP_BOX:
            drawing = follow.move(overlay, picture)
            if old > 2:
                drawing = dict(drawing, things=[])                # things are not followed: rather no box than one in the wrong place
            self._save_live(self._paint(picture.copy(), drawing), at)
        else:
            self._save_live(picture, at)
        self._save_clean(picture, at)
        return True

    def _save_live(self, view, at):
        """at = when the camera made this picture. An older picture never replaces a newer one."""
        now = time.time()
        if at <= self.shown or now - self.last_live < (0.9 / LIVE_PICTURES if self.is_watched(now) else 1.0):
            return
        self.last_live, self.shown = now, at
        self._write(shrink(view, 960), 72, f"{self.row['id']}.jpg")

    def _save_clean(self, picture, at):
        """The picture without boxes and names, for the photo in the register. It exists only while somebody takes one."""
        now = time.time()
        if self.is_watched(now, "photo"):
            if at > self.clean_at and now - self.clean_at >= 0.15:
                self.clean_at = now
                self._write(shrink(picture, 1600), 92, f"{self.row['id']}.clean.jpg")
        elif self.clean_at:
            self.clean_at = 0.0
            self._remove(f"{self.row['id']}.clean.jpg")

    def _save_gate(self, persons):
        """Who stands in front of the gate camera now, for the face scan on the page Main gate. No picture, only ID numbers and a word."""
        if self.names.role == "inside" or not self.is_watched(time.time(), "gate"):
            return
        text = json.dumps({"at": time.time(), "people": [self.names.at_gate(p) for p in persons]})
        path = os.path.join(database.LIVE_DIR, f"{self.row['id']}.gate.json")
        try:
            with open(path + ".part", "w", encoding="utf-8") as file:
                file.write(text)
            os.replace(path + ".part", path)
        except OSError:
            pass                                                  # the website reads it right now: next picture then

    @staticmethod
    def _remove(name):
        try:
            os.remove(os.path.join(database.LIVE_DIR, name))
        except OSError:
            pass

    @staticmethod
    def _write(view, quality, name):
        ok, jpeg = cv2.imencode(".jpg", view, [cv2.IMWRITE_JPEG_QUALITY, quality])
        path = os.path.join(database.LIVE_DIR, name)
        part = f"{path}.{threading.get_ident()}"
        try:
            with open(part, "wb") as file:
                file.write(jpeg.tobytes())
            os.replace(part, path)
        except OSError:
            pass                                                  # the website reads it right now: next picture then

    def stop(self):
        self.incidents.finish()
        if self.tape:
            self.tape.stop()
        self.camera.stop()
        self.shown = self.clean_at = math.inf
        self._remove(f"{self.row['id']}.jpg")
        self._remove(f"{self.row['id']}.clean.jpg")
        self._remove(f"{self.row['id']}.gate.json")


class Screen(threading.Thread):
    """Writes the live pictures between two AI looks, so 16 cameras on the Live page still move smoothly."""
    def __init__(self, engine):
        super().__init__(daemon=True)
        self.engine = engine

    def run(self):
        cost, pace = 0.01, 1 / LIVE_PICTURES                      # seconds for one picture / between two pictures of a camera
        while True:
            for watcher in list(self.engine.watchers.values()):
                try:
                    begin = time.thread_time()
                    if watcher.show(time.time(), pace):
                        cost = 0.95 * cost + 0.05 * (time.thread_time() - begin)
                except Exception:
                    traceback.print_exc()
                    time.sleep(1)
            seen = sum(w.is_watched(time.time()) for w in list(self.engine.watchers.values()))
            pace = max(1 / LIVE_PICTURES, seen * cost / SCREEN_SHARE)
            time.sleep(0.01)


def be_gentle():
    """The AI uses only a part of the processor (detector.py measures how much is good), so the laptop does not hang.
    Its priority stays normal: with a lower one the AI stops completely when another program is busy."""
    cv2.setNumThreads(2)


class Engine:
    def __init__(self, detector=None):
        database.setup()
        self.db = database.connect()
        self.db.execute("UPDATE incidents SET state = 'ended', ended_at = last_seen WHERE state = 'active' AND by_user IS NULL")
        self.db.execute("UPDATE cameras SET status = 'off', persons = 0, fps = 0")
        self.db.commit()
        for name in os.listdir(database.LIVE_DIR):                # old live pictures
            os.remove(os.path.join(database.LIVE_DIR, name))
        self.watchers, self.version, self.checked, self.cleaned, self.taped = {}, None, 0.0, 0.0, 0.0
        activity.started(self.db)
        self.say("Loading the AI models")
        self.detector = detector or Detector()
        be_gentle()
        names.load(self.db)
        self.traffic = traffic.Counter()
        self.quality, self.most, self.slow_for = None, 640, 0     # wished size, the size this computer can do, how often it was too slow
        self.looks, self.looks_at = 0, time.time()                # to measure how many pictures per second the AI checks
        Screen(self).start()

    def say(self, text):
        database.set_setting(self.db, "engine_at", time.time())
        database.set_setting(self.db, "engine_text", text)
        self.db.commit()

    def reload(self):
        settings = database.all_settings(self.db)
        if settings["config_version"] == self.version:
            return
        self.version = settings["config_version"]
        names.renamed(self.db)
        rows = {row["id"]: row for row in self.db.execute("SELECT * FROM cameras WHERE is_on = 1")}
        size, blocked = int(settings["quality"]), mutes.load(self.db)
        if size != self.quality:                                  # a new wish from the Settings page: try it
            self.quality, self.most, self.slow_for = size, size, 0
        self.detector.size = min(self.most, MANY_CAMERAS_SIZE) if len(rows) > 1 else self.most
        for number, watcher in list(self.watchers.items()):
            if number not in rows or rows[number]["link"] != watcher.link:
                watcher.stop()
                del self.watchers[number]
                self.db.execute("UPDATE cameras SET status = 'off', persons = 0, fps = 0 WHERE id = ?", (number,))
        for number, row in rows.items():
            if number not in self.watchers:
                self.watchers[number] = Watcher(self.db, row, self.detector)
                self.watchers[number].everybody = lambda: [p for w in self.watchers.values() for p in w.persons.items.values()]
            self.watchers[number].configure(row, settings)
            self.watchers[number].incidents.mutes = blocked
        self.db.commit()

    def housekeeping(self):
        """Every 2 seconds: reload changes, write the status of every camera."""
        if time.time() - self.checked < 2:
            return
        if self.checked and time.time() - self.checked > 120:     # the laptop was closed, the program went on afterwards
            activity.add(self.db, "System", "System", f"The computer was asleep for {round((time.time() - self.checked) / 60)} min. No camera was watched in this time.", warn=True)
        self.checked = time.time()
        self.reload()
        self.not_too_sharp()
        self.share_time()
        names.sync(self.db)
        names.count_waiting(self.db)
        for number, w in self.watchers.items():
            online = w.camera.status == "online"
            self.db.execute("UPDATE cameras SET status = ?, fps = ?, persons = ?, no_entry = ?, blurred = ?, seen_at = CASE WHEN ? THEN ? ELSE seen_at END "
                            "WHERE id = ?", (w.camera.status, round(min(60, w.camera.speed), 1) if online else 0, w.count if online else 0, w.reds if online else 0,
                                             online and w.names.unsharp >= 15, online, database.now(), number))
            if online:
                self.traffic.add(number, w.count, self.checked)
        self.traffic.write(self.db, self.checked)
        now = time.time()
        if now - self.looks_at >= 6:
            database.set_setting(self.db, "engine_speed", round(self.looks / (now - self.looks_at), 1))
            self.looks, self.looks_at = 0, now
        self.say("Running")
        settings = database.all_settings(self.db)
        names.end_of_day(self.db, settings)
        daily.tick(self.db, settings)
        if time.time() - self.taped > 600:
            self.taped = time.time()
            settings = database.all_settings(self.db)
            recorder.tidy(self.db, settings["record_days"], settings["record_gb"])
        if time.time() - self.cleaned > 3600:
            self.cleaned = time.time()
            old = database.clean_old_files(self.db)
            if old:
                activity.add(self.db, "System", "Storage", f"Files of {old} old incident{'s' if old != 1 else ''} deleted, they were older than the days in Settings.")
            activity.clean(self.db)
            traffic.clean(self.db)
            storage.limit(self.db, float(database.get_setting(self.db, "max_gb")))
            threading.Thread(target=storage.backup, daemon=True).start()

    def not_too_sharp(self):
        """"Sharp" on a slow computer means a late picture. Every 2 seconds: is one look too slow? Then the next smaller size, until the setting is changed."""
        self.slow_for = self.slow_for + 1 if self.detector.size > MANY_CAMERAS_SIZE and self.detector.person_seconds > SLOW_LOOK else 0
        if self.slow_for >= 5:
            self.most = self.detector.size = 640 if self.detector.size > 640 else MANY_CAMERAS_SIZE
            self.slow_for, self.detector.person_seconds = 0, 0.1

    def share_time(self):
        """The bigger model (bags, vehicles) takes the most time. Slow computer or many cameras: use it less often."""
        moving = sum(time.time() - w.camera.moved_at < 5 for w in self.watchers.values())
        every = max(OBJECT_EVERY, self.detector.object_seconds * max(1, moving) / OBJECT_SHARE)
        every = min(OBJECT_SLOWEST if moving <= 4 else OBJECT_MOST, every)
        for w in self.watchers.values():
            w.object_every = every
            w.bags.s["GONE_SECONDS"] = max(1.5, 2.5 * every)     # a bag is gone only when it was missed twice

    def run(self, keep_going=lambda: True):
        while keep_going():
            self.housekeeping()
            now, busy = time.time(), False
            for watcher in sorted(self.watchers.values(), key=lambda w: -w.urgency(now)):      # who needs the AI most
                if not watcher.urgency(now):
                    break
                try:
                    busy = watcher.step()
                except Exception:
                    traceback.print_exc()                         # one bad picture must not stop the other cameras
                    self.db.rollback()
                    time.sleep(0.2)
                if busy:                                          # one picture, then ask again who needs it most
                    self.looks += 1
                    break
            if not busy:
                time.sleep(0.01)
        for watcher in self.watchers.values():
            watcher.stop()
        for watcher in self.watchers.values():                    # the last minute of the recordings
            watcher.tape.join(timeout=10)


def parent_alive():
    """If the START window is closed, the engine closes too."""
    if len(sys.argv) < 2:
        return True
    import psutil
    return psutil.pid_exists(int(sys.argv[1]))


if __name__ == "__main__":
    speed.full_speed()                                        # before the models are loaded: detector.py measures how fast they are
    print("AI engine: loading...", flush=True)
    engine = Engine()
    print("AI engine: running.", flush=True)
    state = {"at": time.time(), "ok": True}

    def keep_going():
        if time.time() - state["at"] > 3:
            state.update(at=time.time(), ok=parent_alive())
        return state["ok"]
    try:
        engine.run(keep_going)
    except KeyboardInterrupt:
        pass
