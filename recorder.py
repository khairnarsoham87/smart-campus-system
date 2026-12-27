"""
recorder.py - the CCTV recorder: keeps the video of every camera for some days, so staff can look back at any moment,
also when the AI noticed nothing ("My bag was gone at 3 o'clock").

Engine side:   one Tape per camera. It takes the pictures the camera keeps in memory anyway and writes films of one minute.
               "motion" = only while something moves (and 5 seconds before): an empty corridor needs no space.
Website side:  /recordings, one row per camera for a whole day, and "Make an incident from this moment".

Files: data/recordings/<camera id>/<day>/<HHMMSS>.mp4   Table: films
The oldest films are deleted first. Nothing is recorded when the disk is nearly full.
"""
import io
import os
import secrets
import shutil
import subprocess
import threading
import time
from datetime import datetime, timedelta

import database

FPS = 5                      # pictures per second in a recording
WIDTH = 854
FILM_SECONDS = 60            # a power cut costs one minute at most
BEFORE, AFTER = 5, 12        # seconds recorded before something moves / after it stopped
DISK_RESERVE = 3 * 1024 ** 3 # below this free space nothing is recorded: Windows and the database need it
MODES = ("off", "motion", "always")
cutting = threading.Lock()   # one clip after the other: cutting needs the processor
QUIET = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)


def folder():
    return os.path.join(database.DATA_DIR, "recordings")


def disk_free():
    return shutil.disk_usage(database.DATA_DIR).free


class Film:
    """One minute of video. The pictures go straight into ffmpeg, so nothing piles up in memory."""
    def __init__(self, camera_id, start):
        import imageio_ffmpeg
        moment = datetime.fromtimestamp(start)
        self.name = f"{camera_id}/{moment:%Y-%m-%d}/{moment:%H%M%S}.mp4"
        self.path = os.path.join(folder(), *self.name.split("/"))
        self.part = self.path[:-4] + ".part.mp4"
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self.camera_id, self.start, self.count = camera_id, start, 0
        self.program = subprocess.Popen(
            [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "image2pipe", "-c:v", "mjpeg", "-framerate", str(FPS), "-i", "-",
             "-vf", f"scale='trunc(min({WIDTH},iw)/2)*2':-2", "-c:v", "libx264", "-preset", "superfast", "-crf", "30", "-g", str(FPS * 4),
             "-threads", "1", "-pix_fmt", "yuv420p", "-movflags", "+faststart", self.part],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=QUIET)

    def add(self, jpeg):
        self.program.stdin.write(jpeg)
        self.count += 1

    def end(self):
        return self.start + self.count / FPS

    def close(self):
        """Finishes the file and writes it into the database."""
        try:
            self.program.stdin.close()
            done = self.program.wait(timeout=30) == 0
        except Exception:
            self.program.kill()
            self.program.wait()
            done = False
        if not done or self.count < FPS or not os.path.exists(self.part):
            try:
                os.remove(self.part)
            except OSError:
                pass
            return False
        os.replace(self.part, self.path)
        db = database.connect()
        db.execute("INSERT INTO films (camera_id, start_at, end_at, path, bytes) VALUES (?, ?, ?, ?, ?)",
                   (self.camera_id, self.start, self.end(), self.name, os.path.getsize(self.path)))
        db.commit()
        db.close()
        return True


class Tape(threading.Thread):
    """Records one camera."""
    def __init__(self, camera, camera_id):
        super().__init__(daemon=True)
        self.camera, self.camera_id = camera, camera_id
        self.mode, self.running, self.film = "off", True, None
        self.cursor = 0.0                 # up to this time the pictures were used
        self.last = None                  # the newest picture that was used
        self.pause_until = 0.0

    def run(self):
        while self.running:
            time.sleep(1.0)
            try:
                self.step(time.time())
            except Exception as error:    # a full disk or a killed ffmpeg must never stop the camera
                print(f"Recording of camera {self.camera_id} stopped for a minute: {error}", flush=True)
                self._drop()
                self.pause_until = time.time() + 60
        self._close()

    def step(self, now):
        wanted = self.mode == "always" or self.mode == "motion" and now - self.camera.moved_at < AFTER
        if self.mode == "off" or not wanted or self.camera.status != "online":
            return self._close()
        if now < self.pause_until:
            return None
        if self.film is None:
            if disk_free() < DISK_RESERVE:
                self.pause_until = now + 60
                return None
            pictures = self.camera.frames(max(self.cursor, now - BEFORE - 1), now)
            if not pictures:
                return None
            self.film, self.last = Film(self.camera_id, pictures[0][0]), pictures[0]
        pictures = self.camera.frames(self.last[0], now)
        if pictures and pictures[0][0] - self.film.end() > 3:      # the camera was away: a new film, so the clock stays right
            self._close()
            return None
        for moment, jpeg in pictures:                              # every 1/5 second the picture of that moment
            while self.film.end() < moment:
                self.film.add(self.last[1])
            self.last = moment, jpeg
        self.cursor = self.film.end()
        if self.film.count >= FILM_SECONDS * FPS:
            self._close()
        return None

    def _close(self):
        film, self.film = self.film, None
        if film:
            film.close()

    def _drop(self):
        film, self.film = self.film, None
        if film:
            try:
                film.program.kill()
                film.program.wait(timeout=5)
                os.remove(film.part)
            except (OSError, subprocess.SubprocessError):
                pass

    def stop(self):
        self.running = False


def erase(db, rows):
    for i, row in enumerate(rows):
        try:
            os.remove(os.path.join(folder(), *row["path"].split("/")))
        except FileNotFoundError:
            pass
        except OSError:                   # somebody is watching it now: next time
            continue
        db.execute("DELETE FROM films WHERE id = ?", (row["id"],))
        if i % 200 == 199:
            db.commit()
    db.commit()


def tidy(db, days, gigabytes):
    """Called by the engine every 10 minutes: the oldest films go first."""
    erase(db, db.execute("SELECT id, path FROM films WHERE end_at < ?", (time.time() - days * 86400,)).fetchall())
    extra = (db.execute("SELECT COALESCE(SUM(bytes), 0) FROM films").fetchone()[0]) - gigabytes * 1024 ** 3
    extra = max(extra, DISK_RESERVE - disk_free())
    chosen = []
    if extra > 0:
        for row in db.execute("SELECT id, path, bytes FROM films ORDER BY start_at"):
            if extra <= 0:
                break
            chosen.append(row)
            extra -= row["bytes"]
        erase(db, chosen)
    known = {r["path"] for r in db.execute("SELECT path FROM films")}
    for base, folders, files in os.walk(folder(), topdown=False):        # rests of a power cut, empty days
        for name in files:
            path = os.path.join(base, name)
            if os.path.relpath(path, folder()).replace(os.sep, "/") not in known and time.time() - os.path.getmtime(path) > 600:
                os.remove(path)
        if base != folder() and not os.listdir(base) and time.time() - os.path.getmtime(base) > 600:
            os.rmdir(base)
    return len(chosen)


def cut(db, camera_id, start, end, target):
    """One clip out of the films between two times. Gives the real start time, or None when nothing was recorded."""
    import imageio_ffmpeg
    films = db.execute("SELECT * FROM films WHERE camera_id = ? AND end_at > ? AND start_at < ? ORDER BY start_at", (camera_id, start, end)).fetchall()
    films = [f for f in films if os.path.exists(os.path.join(folder(), *f["path"].split("/")))]
    if not films:
        return None
    command = [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error"]
    for film in films:
        first, last = max(0.0, start - film["start_at"]), min(film["end_at"], end) - film["start_at"]
        command += ["-ss", f"{first:.2f}", "-t", f"{max(0.2, last - first):.2f}", "-i", os.path.join(folder(), *film["path"].split("/"))]
    size = "scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1"
    joined = "".join(f"[{i}:v]scale=w={WIDTH}:h=480:force_original_aspect_ratio=decrease,pad={WIDTH}:480:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=10[v{i}];" for i in range(len(films)))
    joined = f"[0:v]{size},fps=10[v]" if len(films) == 1 else joined + "".join(f"[v{i}]" for i in range(len(films))) + f"concat=n={len(films)}:v=1[v]"
    command += ["-filter_complex", joined, "-map", "[v]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "27", "-pix_fmt", "yuv420p", "-movflags", "+faststart", target]
    os.makedirs(os.path.dirname(target), exist_ok=True)
    subprocess.run(command, check=True, timeout=120, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return max(start, films[0]["start_at"])


def picture_at(path, seconds):
    """The picture of one moment of a clip, for the snapshot."""
    import cv2
    video = cv2.VideoCapture(path)
    try:
        video.set(cv2.CAP_PROP_POS_MSEC, max(0, seconds) * 1000)
        ok, picture = video.read()
        if not ok:
            video.set(cv2.CAP_PROP_POS_FRAMES, 0)
            ok, picture = video.read()
        return picture if ok else None
    finally:
        video.release()


def used(db):
    row = db.execute("SELECT COALESCE(SUM(bytes), 0) AS bytes, MIN(start_at) AS first, MAX(end_at) AS last, COUNT(*) AS films FROM films").fetchone()
    hours = db.execute("SELECT COALESCE(SUM(end_at - start_at), 0) FROM films").fetchone()[0] / 3600
    return {"bytes": row["bytes"], "first": row["first"], "last": row["last"], "films": row["films"], "hours": hours,
            "per_hour": row["bytes"] / hours if hours > 0.05 else None}


def register(app, db, setting, camera_rows, admin, answer):
    from flask import abort, flash, jsonify, redirect, render_template, request, send_file, send_from_directory, url_for

    def chosen_day():
        try:
            return min(datetime.now().date(), datetime.strptime(request.args.get("day", ""), "%Y-%m-%d").date())
        except ValueError:
            return datetime.now().date()

    @app.get("/recordings")
    def recordings():
        day = chosen_day()
        start = datetime.combine(day, datetime.min.time())
        rows = db().execute("SELECT DISTINCT date(start_at, 'unixepoch', 'localtime') AS day FROM films ORDER BY 1 DESC").fetchall()
        return render_template("recordings.html", day=day, start=int(start.timestamp()), today=datetime.now().date(), yesterday=day - timedelta(days=1),
                               tomorrow=day + timedelta(days=1), days=[r["day"] for r in rows], mode=setting("record"), keep=setting("record_days"),
                               cameras=camera_rows(), full=disk_free() < DISK_RESERVE)

    @app.get("/recordings/data")
    def recordings_data():
        """Films and incidents of one day. since = only newer films, so the page can ask every few seconds."""
        start = datetime.combine(chosen_day(), datetime.min.time())
        begin, end = start.timestamp(), (start + timedelta(days=1)).timestamp()
        films = db().execute("SELECT id, camera_id, start_at, end_at FROM films WHERE end_at > ? AND start_at < ? AND id > ? ORDER BY start_at",
                             (begin, end, request.args.get("since", 0, type=int))).fetchall()
        marks = db().execute("SELECT id, camera_id, title, started_at, severity, review, muted FROM incidents WHERE is_test <= ? AND started_at >= ? AND started_at < ? ORDER BY id",
                             (1 if setting("test_mode") else 0, start.strftime(database.TIME_FORMAT), (start + timedelta(days=1)).strftime(database.TIME_FORMAT))).fetchall()
        at = lambda text: datetime.strptime(text, database.TIME_FORMAT).timestamp()
        return jsonify(films=[[f["id"], f["camera_id"], round(f["start_at"] - begin, 2), round(f["end_at"] - f["start_at"], 2)] for f in films],
                       marks=[[m["id"], m["camera_id"], int(at(m["started_at"]) - begin), m["title"],
                               "false" if m["review"] == "False alarm" or m["muted"] and m["review"] != "Real" else "real" if m["review"] == "Real" else "wait"] for m in marks])

    @app.get("/recordings/<int:number_>.mp4")
    def recording(number_):
        row = db().execute("SELECT path FROM films WHERE id = ?", (number_,)).fetchone() or abort(404)
        return send_from_directory(folder(), row["path"], conditional=True, max_age=3600)

    @app.get("/recordings/clip")
    def recordings_clip():
        """One MP4 out of the recordings, to save on a USB stick."""
        row = db().execute("SELECT id, code FROM cameras WHERE id = ?", (request.args.get("camera", 0, type=int),)).fetchone() or abort(404)
        start, length = request.args.get("at", 0.0, type=float), max(5, min(600, request.args.get("seconds", 60, type=int)))
        name = os.path.join(folder(), f"{secrets.token_hex(8)}.clip.mp4")
        try:
            with cutting:
                real = cut(db(), row["id"], start, start + length, name)
            if real is None:
                flash("Nothing was recorded at this time.", "error")
                return redirect(url_for("recordings"))
            with open(name, "rb") as file:
                data = io.BytesIO(file.read())
        except (subprocess.SubprocessError, OSError):
            flash("The clip could not be made. Try a shorter one.", "error")
            return redirect(url_for("recordings"))
        finally:
            if os.path.exists(name):
                os.remove(name)
        return send_file(data, mimetype="video/mp4", as_attachment=True, download_name=f"{row['code']}_{datetime.fromtimestamp(real):%Y-%m-%d_%H-%M-%S}.mp4")

    @app.post("/recordings/delete")
    @admin
    def recordings_delete():
        """Everything (page Storage), or one camera and one part of a day (page Recordings)."""
        if "day" not in request.form:
            rows = db().execute("SELECT id, path FROM films").fetchall()
            return done(rows, "all cameras", url_for("storage"))
        try:
            day = datetime.strptime(request.form["day"], "%Y-%m-%d")
            first, last = (datetime.strptime(request.form.get(k, ""), "%H:%M") for k in ("from", "to"))
        except ValueError:
            return answer(False, "Write both times, for example 09:00 and 10:30.", url_for("recordings"))
        begin, end = ((day + timedelta(hours=t.hour, minutes=t.minute + more)).timestamp() for t, more in ((first, 0), (last, 1)))
        if begin >= end:
            return answer(False, "The first time has to be before the last one.", url_for("recordings", day=day.date()))
        camera = request.form.get("camera", "")
        where, values, name = "end_at > ? AND start_at < ?", [begin, end], "all cameras"
        if camera != "all":
            row = db().execute("SELECT id, code FROM cameras WHERE id = ?", (camera if camera.isdigit() else 0,)).fetchone()
            if not row:
                return answer(False, "Choose a camera.", url_for("recordings", day=day.date()))
            where, name = where + " AND camera_id = ?", row["code"]
            values.append(row["id"])
        rows = db().execute(f"SELECT id, path FROM films WHERE {where}", values).fetchall()
        if not rows:
            return answer(False, "Nothing is recorded in this time.", url_for("recordings", day=day.date()))
        return done(rows, f"{name}, {day.day} {day:%b}, {first:%H:%M} to {last:%H:%M}", url_for("recordings", day=day.date()))

    def done(rows, what, back):
        erase(db(), rows)
        ids = [r["id"] for r in rows]
        left = sum(db().execute(f"SELECT COUNT(*) FROM films WHERE id IN ({','.join('?' * len(part))})", part).fetchone()[0] for part in (ids[i:i + 500] for i in range(0, len(ids), 500)))
        gone = len(ids) - left
        text = f"{gone} recording{'s' if gone != 1 else ''} deleted ({what})."
        return answer(gone > 0 or not ids, text + (f" {left} could not be deleted, because somebody is watching. Try again." if left else ""), back)
