"""
incidents.py - turns rule hits into incidents.

A rule can hit 7 times a second for minutes. Staff must get ONE alert, ONE snapshot and ONE clip.
  - first hit                     -> a new incident (alert + snapshot + one phone message)
  - more hits                     -> the same incident continues; the snapshot is replaced only by a stronger moment
  - quiet for quiet_seconds       -> the incident ends and its one clip is saved (5 s before ... 5 s after)
  - again within reopen_seconds   -> still the same incident ("happened 2 times"), no new alert, no new clip
"""
import math
import os
import shutil
import subprocess
import threading
import time
from datetime import datetime

import cv2

import database
import mutes
import notify

LONGER = {"offline": 600, "moved": 600}      # a loose cable comes and goes: within 10 minutes it is the same incident


def clock(moment):
    return datetime.fromtimestamp(moment).strftime(database.TIME_FORMAT)


class Incidents:
    """The incidents of one camera."""
    mutes = ()                      # alerts that somebody blocked (mutes.py), set by the engine

    def __init__(self, db, camera_row, camera):
        self.db, self.row, self.camera = db, camera_row, camera
        self.items = {}                 # key -> the open (or just ended) incident
        self.settings = {}

    def hit(self, key, rule, title, severity, details, now, score=1.0, picture=None, place=None, photo=None):
        """place = where in the picture (0..1): used so the same bag is not reported twice."""
        s = self.settings
        item = self.items.get(key)
        if item is None and place is not None:
            for other in self.items.values():
                if other["rule"] == rule and other["place"] and math.dist(other["place"], place) < 0.12:
                    item = other
                    break
        if item is not None and item["ended"] and now - item["last"] > self._reopen(rule):
            self.items.pop(item["key"], None)
            item = None
        if item is None:
            return self._start(key, rule, title, severity, details, now, score, picture, place, photo)

        changed = title != item["title"] or severity == "High" and item["severity"] != "High"      # also: a stranger joins somebody who only forgot the scan
        if item["ended"]:                                           # it started again: the same incident goes on
            if not self.db.execute("UPDATE incidents SET state = 'active', ended_at = NULL, times = times + 1 WHERE id = ?", (item["id"],)).rowcount:
                self.items.pop(item["key"], None)                   # somebody deleted it on the website: this is a new one
                return self._start(key, rule, title, severity, details, now, score, picture, place, photo)
            item["ended"] = False
            database.add_note(self.db, item["id"], "AI", "Started again: " + details)
            item["wrote"] = 0
        item["last"] = now
        if place is not None:
            item["place"] = place
        if changed:                                                 # abandoned -> taken: one story, one incident
            item["title"], item["severity"], item["score"] = title, severity, 0
            database.add_note(self.db, item["id"], "AI", details, self._save(item["id"], "person.jpg", photo))
            self.db.execute("UPDATE incidents SET title = ?, severity = ?, review = 'New' WHERE id = ?", (title, severity, item["id"]))
            item["muted"] = None                                    # another type of alert: look again if it is blocked
            self._check_block(item, now)
        if picture is not None and score > item["score"] * 1.15:
            item["score"] = score
            self._save(item["id"], "snapshot.jpg", picture)
            self.db.execute("UPDATE incidents SET best_score = ?, details = ? WHERE id = ?", (score, details, item["id"]))
        if changed or now - item["wrote"] >= 1:
            item["wrote"] = now
            self.db.execute("UPDATE incidents SET last_seen = ? WHERE id = ?", (clock(now), item["id"]))
            self.db.commit()
        self._notify(item, details)
        return item["id"]

    def _start(self, key, rule, title, severity, details, now, score, picture, place, photo):
        test = 1 if self.settings["test_mode"] else 0
        muted = mutes.BLOCKED if mutes.find(self.mutes, self.row["id"], mutes.kind(rule, title), clock(now)) else \
            mutes.OFTEN if severity != "High" and mutes.too_often(self.db, self.row["id"], rule, title, clock(now)) else 0
        cursor = self.db.execute(
            "INSERT INTO incidents (camera_id, camera_code, place, rule, title, severity, details, started_at, last_seen, "
            "best_score, is_test, muted) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (self.row["id"], self.row["code"], self.row["place"], rule, title, severity, details, clock(now), clock(now), score, test, muted))
        number = cursor.lastrowid
        snapshot = self._save(number, "snapshot.jpg", picture)
        self.db.execute("UPDATE incidents SET snapshot = ? WHERE id = ?", (snapshot, number))
        database.add_note(self.db, number, "AI", details, self._save(number, "person.jpg", photo))
        if muted:
            database.add_note(self.db, number, "AI", "Only recorded, no alert: " + ("alerts of this type are blocked." if muted == mutes.BLOCKED else "this repeats too often."))
        self.db.commit()
        item = {"key": key, "id": number, "rule": rule, "title": title, "severity": severity, "start": now, "last": now,
                "wrote": now, "score": score, "ended": False, "clip": False, "place": place, "test": test, "sent": False, "muted": muted, "details": details}
        self.items[key] = item
        print(f"{clock(now)[11:]}  INCIDENT #{number}  {self.row['code']}  {title}: {details}", flush=True)
        self._notify(item, details)
        return number

    def _save(self, number, name, picture):
        if picture is None or picture.size == 0:
            return None
        folder = os.path.join(database.MEDIA_DIR, "incidents", str(number))
        os.makedirs(folder, exist_ok=True)
        cv2.imwrite(os.path.join(folder, name), picture, [cv2.IMWRITE_JPEG_QUALITY, 88])
        return f"incidents/{number}/{name}"

    def _notify(self, item, details):
        """One phone message per incident, sent when it first reaches the chosen severity."""
        s = self.settings
        if item["sent"] or item["test"] or item.get("muted") or not (item["severity"] == "High" or s["telegram_medium"]):
            return
        item["sent"] = True
        photo = os.path.join(database.MEDIA_DIR, "incidents", str(item["id"]), "snapshot.jpg")
        notify.send_later(s["telegram_token"], s["telegram_chat"],
                          notify.alert_text(item["title"], item["severity"], self.row["place"], self.row["code"], clock(item["last"]), details),
                          photo if os.path.exists(photo) else None)

    def _reopen(self, rule):
        return max(self.settings["reopen_seconds"], LONGER.get(rule, 0))

    def _check_block(self, item, now):
        """Somebody blocked or unblocked this type while the incident is still going on, or the hour is over."""
        if item.get("muted") == mutes.OFTEN:
            return
        muted = mutes.BLOCKED if mutes.find(self.mutes, self.row["id"], mutes.kind(item["rule"], item["title"]), clock(now)) else 0
        if muted != item.get("muted", 0):
            item["muted"] = muted
            self.db.execute("UPDATE incidents SET muted = ? WHERE id = ?", (muted, item["id"]))
            self.db.commit()
            self._notify(item, item.get("details", ""))

    def tick(self, now):
        """Ends quiet incidents and tells the camera how much video to remember."""
        s = self.settings
        needed = []
        for key, item in list(self.items.items()):
            if not item["ended"]:
                self._check_block(item, now)
            if not item["ended"] and now - item["last"] >= max(s["quiet_seconds"], s["post_seconds"] + 0.5):
                self._end(item)
            if item["ended"] and now - item["last"] > self._reopen(item["rule"]):
                del self.items[key]
            elif not item["ended"] and not item["clip"] and now - item["start"] < s["max_clip_seconds"] + 30:
                needed.append(item["start"] - s["pre_seconds"] - 0.5)
            if not item["ended"] and not item["clip"] and now - item["start"] >= s["max_clip_seconds"]:
                self._clip(item)                                    # a very long incident: save its clip now
        self.camera.keep_seconds = s["pre_seconds"] + 3
        self.camera.keep_from = min(needed) if needed else None

    def _end(self, item):
        item["ended"] = True
        self.db.execute("UPDATE incidents SET state = 'ended', ended_at = ? WHERE id = ?", (clock(item["last"]), item["id"]))
        self.db.commit()
        if not item["clip"]:
            self._clip(item)

    def _clip(self, item):
        s = self.settings
        item["clip"] = True
        start = item["start"] - s["pre_seconds"]
        frames = self.camera.frames(start, min(item["last"] + s["post_seconds"], start + s["max_clip_seconds"]))
        if len(frames) >= 5:
            threading.Thread(target=save_clip, args=(item["id"], frames)).start()

    def finish(self):
        """The camera is switched off or the program closes."""
        for item in self.items.values():
            if not item["ended"]:
                self._end(item)


def save_clip(number, frames):
    """JPEG pictures -> clip.mp4 (H.264: plays in every browser). The camera sends more or fewer pictures per second,
    so each moment of the clip gets the picture of that moment: the clip runs exactly as fast as reality."""
    path = os.path.join(database.MEDIA_DIR, "incidents", str(number), "clip.mp4")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    begin, fps, pictures, i = frames[0][0], 10, [], 0
    for step in range(int((frames[-1][0] - begin) * fps) + 1):
        while i + 1 < len(frames) and frames[i + 1][0] <= begin + step / fps + 0.02:
            i += 1
        pictures.append(frames[i][1])
    part = path[:-4] + ".part.mp4"                                # a clip that is half written never gets the final name
    try:
        import imageio_ffmpeg
        command = [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "image2pipe", "-c:v", "mjpeg",
                   "-framerate", str(fps), "-i", "-", "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-c:v", "libx264",
                   "-preset", "veryfast", "-crf", "28", "-pix_fmt", "yuv420p", "-movflags", "+faststart", part]
        subprocess.run(command, input=b"".join(pictures), check=True, timeout=180,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        os.replace(part, path)
    except Exception as error:
        print(f"Clip of incident #{number} could not be saved: {error}", flush=True)
        return
    db = database.connect()
    if not db.execute("UPDATE incidents SET clip = ?, clip_start = ? WHERE id = ?",
                      (f"incidents/{number}/clip.mp4", clock(frames[0][0]), number)).rowcount:
        shutil.rmtree(os.path.dirname(path), ignore_errors=True)      # deleted on the website while the clip was written
    db.commit()
    db.close()
