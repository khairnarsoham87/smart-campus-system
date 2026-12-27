r"""
far.py - the link that opens on every phone, also at home on mobile data (Soham's wish, 25 Dec).

The college computer is behind a router, nobody in the internet can reach it, and that stays so. This program opens the line from the inside: it asks
the bridge (bridge/bridge.py, a small server in the internet) for requests of phones, lets the website answer them, and sends the page back.

For everybody only registration, own ID, permission, the page of the class teacher and a connected phone of security: PAGES, checked in guard() of web.py.
The other pages open only on a device that an administrator has connected (remote.py). The entry with the own phone at the gate never: nobody can enter from home.

Keeper: with the setting "copy_on" the bridge gets a small copy of the register after each change (twin.py), and answers with it while this computer is off.
The first thing after the start is to take what was changed in the internet, then the lines open.

Settings: relay_url and relay_key (written once, when the bridge was made), relay_on and copy_on (the switches on the page Settings).
"""
import http.client
import io
import json
import os
import ssl
import struct
import threading
import time
import zlib
from datetime import datetime
from urllib.parse import urlsplit

from flask import g

import database
import twin

LINES = 12                        # so many phones at the same time
PAGES = {"static", "phone_admin", "phone_join", "phone_join_face", "phone_me", "phone_me_now", "phone_me_photo", "phone_me_edit", "phone_me_leave", "phone_me_phone", "phone_me_class",
         "phone_me_class_answer", "phone_me_class_missing", "phone_me_carry", "phone_permission", "phone_permission_now", "phone_permission_ask",
         "phone_waiting", "phone_emergency", "phone_sign_in", "phone_home", "phone_leave", "phone_check", "phone_unlock", "phone_let_out", "phone_face"}
state = {"at": 0.0, "problem": "", "url": "", "copy": ""}      # copy: "" = switched off, else a time or a problem
keeper = {"now": None}
ROOM = 200 * 1024 * 1024          # bytes of photos in the copy, the newest incidents last
WORDS = ("text/", "application/json", "application/javascript", "image/svg")


def online():
    return time.time() - state["at"] < 60


def public(path):
    """The address that opens everywhere, or None when there is no line now."""
    return state["url"] + path if state["url"] and online() else None


def many(most):
    """Limits against guessing count per address. Through the link a whole class, or a mobile network, has one address, so the limit is higher there."""
    return most * 6 if g.get("far") else most


def pack(meta, body=b""):
    head = json.dumps(meta).encode()
    return struct.pack(">I", len(head)) + head + body


def unpack(data):
    size = struct.unpack(">I", data[:4])[0]
    return json.loads(data[4:4 + size]), data[4 + size:]


def copy_text():
    """For the page Settings."""
    if twin.COPY:
        return "You see the copy in the internet. The college computer takes your changes when it is on."
    return {"": "The links open only while this computer is on. Switch on the copy under Phones.", "wait": "The copy for the time when this computer is off is being sent."}.get(state["copy"], state["copy"])


def run(app, meta, body):
    """The website makes the page, exactly as for a phone in the college. "campus.far" is set only here: no header of a phone can write it or take it away."""
    host = meta["host"][:200]
    environ = {"REQUEST_METHOD": meta["method"], "SCRIPT_NAME": "", "PATH_INFO": meta["path"], "QUERY_STRING": meta["query"], "CONTENT_LENGTH": str(len(body)),
               "SERVER_NAME": host.split(":")[0] or "bridge", "SERVER_PORT": "443", "SERVER_PROTOCOL": "HTTP/1.1", "REMOTE_ADDR": meta["from"][:45], "wsgi.version": (1, 0), "wsgi.url_scheme": "https",
               "wsgi.input": io.BytesIO(body), "wsgi.errors": io.StringIO(), "wsgi.multithread": True, "wsgi.multiprocess": False, "wsgi.run_once": False, "campus.far": True}
    for name, value in meta["headers"].items():
        name = name.upper().replace("-", "_")
        environ["CONTENT_TYPE" if name == "CONTENT_TYPE" else f"HTTP_{name}"] = value
    environ["HTTP_HOST"] = host
    said = {}

    def start(status, headers, _error=None):
        said.update(status=int(status.split()[0]), headers=headers)
        return lambda data: None
    parts = app(environ, start)
    try:
        data = b"".join(parts)
    finally:
        if hasattr(parts, "close"):
            parts.close()
    return said["status"], said["headers"], data


def answer(app, meta, body):
    """For the bridge: text is sent small."""
    status, headers, data = run(app, meta, body)
    kind = dict((k.lower(), v) for k, v in headers).get("content-type", "")
    small = len(data) > 900 and kind.startswith(WORDS)
    return pack({"id": meta["id"], "status": status, "headers": headers, "z": small}, zlib.compress(data, 6) if small else data)


class Lost(OSError):
    """The bridge does not answer as it should."""


class Talk:
    """One connection to the bridge."""

    def __init__(self, url, key):
        self.url, self.key, self.line = urlsplit(url), key, None

    def ask(self, path, body=b"", good=(200, 204)):
        if self.line is None:
            kind = http.client.HTTPSConnection if self.url.scheme == "https" else http.client.HTTPConnection
            self.line = kind(self.url.hostname, self.url.port, timeout=95, **({"context": ssl.create_default_context()} if self.url.scheme == "https" else {}))
        self.line.request("POST", path, body, {"Authorization": f"Bearer {self.key}", "Content-Type": "application/octet-stream"})
        reply = self.line.getresponse()
        data = reply.read()
        if reply.status not in good:
            raise Lost("the bridge does not know this computer" if reply.status == 403 else f"the bridge answered {reply.status}")
        return reply.status, data

    def close(self):
        if self.line:
            self.line.close()
        self.line = None


class Line(threading.Thread):
    """Asks for requests of phones and answers them. LINES of them work at the same time."""

    def __init__(self, app, url, key, must):
        super().__init__(daemon=True)
        self.app, self.talk, self.must, self.on = app, Talk(url, key), must, True

    def run(self):
        pause = 2
        while self.on:
            try:
                status, data = self.talk.ask("/_line/next", good=(200, 204, 409))
                if status == 409:                                 # phones have used the copy: first take their changes
                    self.must.set()
                    time.sleep(1)
                    continue
                if self.on:
                    state.update(at=time.time(), problem="")
                pause = 2
                if status == 204:
                    continue
                meta, body = unpack(data)
                try:
                    page = answer(self.app, meta, body)
                except Exception as error:                        # one broken page must not close the line
                    print("Link for everybody:", type(error).__name__, error, flush=True)
                    page = pack({"id": meta["id"], "status": 500, "headers": [("Content-Type", "text/plain")]}, b"The page could not be made. Try again.")
                self.talk.ask("/_line/answer", page)
            except (OSError, http.client.HTTPException, ValueError, struct.error) as error:
                self.talk.close()
                if self.on:
                    state["problem"] = f"Not possible: {error}." if isinstance(error, Lost) else "No internet, or the bridge does not answer."
                for _ in range(pause):
                    if self.on:
                        time.sleep(1)
                pause = min(30, pause * 2)
        self.talk.close()


class Keeper(threading.Thread):
    """Takes the changes from the internet, opens the lines, and keeps the copy fresh."""

    def __init__(self, app, url, key):
        super().__init__(daemon=True)
        self.app, self.url, self.key, self.on, self.must = app, url, key, True, threading.Event()
        self.talk, self.lines, self.sent, self.have, self.looked = Talk(url, key), [], None, None, 0.0
        self.version, self.next, self.turn, self.old, self.empty = None, 0.0, threading.Lock(), False, False

    def run(self):
        pause = 2
        while self.on:
            try:
                with self.turn:
                    if not self.lines or self.must.is_set() or self.old and time.time() - self.looked > 30:
                        self.take()
                    if not self.lines:
                        self.lines = [Line(self.app, self.url, self.key, self.must) for _ in range(LINES)]
                        for one in self.lines:
                            one.start()
                    self.send()
                pause = 2
            except (OSError, http.client.HTTPException, ValueError, struct.error) as error:
                self.talk.close()
                self.have = None
                if not self.lines:
                    state["problem"] = f"Not possible: {error}." if isinstance(error, Lost) else "No internet, or the bridge does not answer."
                time.sleep(pause)
                pause = min(30, pause * 2)
                continue
            except Exception as error:                            # the main website and the lines must go on
                print("Copy in the internet:", type(error).__name__, error, flush=True)
                state["copy"] = "The copy could not be sent. It is tried again."
                time.sleep(30)
            self.must.wait(2)
        for one in self.lines:
            one.on = False
        self.talk.close()

    def take(self):
        status, data = self.talk.ask("/_line/take", good=(200, 404))
        self.looked = time.time()
        self.old = status == 404                                  # a bridge from before 26 Dec: it has no copy
        if self.old:
            return self.must.clear()
        batches, last = json.loads(data), 0
        db = database.connect()
        try:
            for batch in batches:
                photos = {}
                for name in batch["files"]:
                    _, picture = self.talk.ask("/_line/photo", name.encode())
                    if picture and twin.PHOTO.fullmatch(name):
                        path = os.path.join(database.MEDIA_DIR, name)
                        os.makedirs(os.path.dirname(path), exist_ok=True)
                        if os.path.exists(path):                  # made here with the same number
                            with open(path, "rb") as file:
                                if file.read() != picture:
                                    photos[name] = name[:-4] + f"-{batch['id'] % 100000}.jpg"
                                    path = os.path.join(database.MEDIA_DIR, photos[name])
                        with open(path, "wb") as file:
                            file.write(picture)
                done, last = twin.take(db, batch["id"], batch["changes"], photos), batch["id"]
                if done:
                    print(f"Link for everybody: {done} changes from the internet are saved.", flush=True)
            self.talk.ask("/_line/taken", str(last).encode())
            twin.settled(db)
        finally:
            db.close()
        self.must.clear()
        self.version = None

    def send(self, last=False):
        """The program files, the small database, the photos: only what the bridge does not have yet."""
        if self.old:
            return
        db = self.db = getattr(self, "db", None) or database.connect()
        if not database.get_setting(db, "copy_on"):
            if state["copy"] or not self.empty:                   # also one time after a start: the switch may have been changed just before a stop
                self.talk.ask("/_line/forget")
                state["copy"], self.sent, self.have, self.empty = "", None, None, True
            return
        self.empty = False
        now = time.time()
        state["copy"] = state["copy"] or "wait"
        if self.have is None or now - self.looked > 60:
            self.have, self.looked = json.loads(self.talk.ask("/_line/have")[1]), now
            if not self.have["box"]:
                state["copy"] = "The server cannot store the copy now. The links open only while this computer is on."
                return
            if self.have["base"] != self.sent:
                self.version = self.sent = None                   # it has started again, or there is another copy
        data, mark = program()
        if self.have["code"] != mark:
            self.talk.ask("/_line/put", pack({"kind": "code"}, data))
            self.have = None                                      # it starts again with the new version
            self.talk.close()
            time.sleep(0 if last else 4)
            return
        version = db.execute("PRAGMA data_version").fetchone()[0]
        if version == self.version or now < self.next and not last:
            return
        folder = os.path.join(database.DATA_DIR, "copy")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "small.db")
        mark = twin.pack(database.DB_PATH, path)
        self.version, self.next = version, now + max(4, 40 * (time.time() - now))      # a big register is not packed again and again
        if mark != self.sent:
            with open(path, "rb") as file:
                status, _ = self.talk.ask("/_line/put", pack({"kind": "base", "mark": mark}, zlib.compress(file.read(), 6)), good=(200, 204, 409))
            if status == 409:
                return self.must.set()
            self.sent = self.have["base"] = mark
            if not last:
                self.send_pictures(twin.pictures(path))
        state["copy"] = f"The links also work while this computer is off. Newest copy: {datetime.now():%H:%M}."

    def send_pictures(self, names):
        total, wanted, new = 0, [], False
        for name in names:
            try:
                size = os.path.getsize(os.path.join(database.MEDIA_DIR, name))
            except OSError:
                continue
            total += size
            if total > ROOM or size > 3 * 1024 * 1024:
                continue
            wanted.append(name)
            if self.have["files"].get(name) != size:
                with open(os.path.join(database.MEDIA_DIR, name), "rb") as file:
                    self.talk.ask("/_line/put", pack({"kind": "file", "name": name}, file.read()))
                self.have["files"][name], new = size, True
        if new or set(wanted) != set(self.have["files"]):
            self.talk.ask("/_line/put", pack({"kind": "done"}, json.dumps(wanted).encode()))
            self.have["files"] = {n: self.have["files"][n] for n in wanted}

    def bye(self, quick=False):
        """The system stops: the newest copy, then the bridge goes on alone at once. quick: the window was closed, there are only 4 seconds."""
        self.on = False
        if quick:
            late = threading.Timer(2.5, lambda: Talk(self.url, self.key).ask("/_line/bye", good=(200, 204, 404)))
            late.daemon = True
            late.start()                                          # does no harm when it is said two times
        for one in self.lines:
            one.on = False
        if self.turn.acquire(timeout=3):
            try:
                self.send(last=True)
                self.talk.ask("/_line/bye", good=(200, 204, 404))
            finally:
                self.turn.release()


def program():
    """The website as a ZIP, made one time: the files this program was started with."""
    if not hasattr(program, "made"):
        data, mark = twin.code(database.HERE)
        program.made = data, mark[:24]
    return program.made


def bye(quick=False):
    one = keeper["now"]
    if one:
        try:
            one.bye(quick)
        except Exception as error:                                # no internet: the bridge sees after half a minute that nobody asks any more
            print("Link for everybody:", type(error).__name__, flush=True)


def keep_open(app):
    """Runs as a thread of start.py: opens and closes the line when the switches in Settings change."""
    now = None
    while True:
        try:
            db = database.connect()
            url, key = (str(database.get_setting(db, k) or "").strip().rstrip("/") for k in ("relay_url", "relay_key"))
            wanted = (url, key) if url and key and database.get_setting(db, "phone_on") and database.get_setting(db, "relay_on") else None
            db.close()
            if wanted != now:
                if keeper["now"]:
                    keeper["now"].on = False
                    for old in keeper["now"].lines:
                        old.on = False
                state.update(at=0.0, problem="", url=url if wanted else "")
                keeper["now"] = Keeper(app, *wanted) if wanted else None
                if wanted:
                    keeper["now"].start()
                now = wanted
        except Exception as error:                                # the main website must go on
            print("Link for everybody:", error, flush=True)
        time.sleep(2)
