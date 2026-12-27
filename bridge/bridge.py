"""
bridge.py - the public address of Smart Campus. Runs on a small server in the internet (Render), not on the college computer.

Computer on:   a phone at home cannot reach a computer inside the college, and that is good. So the college computer opens the line itself: it asks here again
               and again "is there something for me?" (far.py), gets the request of a phone, makes the page and sends it back.
Computer off:  this program opens the website itself, with the copy of the register that the college computer has sent (twin.py). What people write is kept
               as batches of changes. The computer takes them when it is on again, before it answers anybody. So only one of the two works at a time.

The server forgets its disk when it sleeps, so copy, changes and photos lie in a box: a small database (Supabase) that gets only encrypted parts. The key is
made here while the server is built (KEY_FILE), nobody else has it: a new build cannot read the old box, so build only while the college computer is on.
Which pages open is decided by guard() in web.py. The college computer shows that it is the right one with the secret "relay_key"; here is only its SHA-256 (LINE_HASH).
"""
import base64
import hashlib
import hmac
import io
import json
import os
import queue
import re
import secrets
import select
import shutil
import struct
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import zipfile
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
WORK = os.environ.get("WORK_DIR", "/tmp/campus")
KEY_FILE = os.environ.get("KEY_FILE", os.path.join(HERE, "box.key"))
MODELS = os.environ.get("MODELS_DIR", os.path.join(HERE, "models"))
KEY_HASH = os.environ.get("LINE_HASH", "").strip().lower()
OPEN = re.compile(r"/(|join|permission|me|phone|enter|static|admin|login|logout|account|api|live|media|incidents|cameras|rules|reports|reports\.csv|settings|system|telegram|users|people|gate|"
                  r"attendance|attendance\.csv|recordings|activity|activity\.csv|storage|emergency|phones|devices)(/[A-Za-z0-9_./-]*)?")
MOST = 12 * 1024 * 1024 + 4096        # a video of the face as small pictures
WAIT, LINE, GONE = 80, 25, 32         # seconds for an answer; seconds a question of the college computer stays open; no question for so long = it is off
SKIP = {"connection", "transfer-encoding", "content-length", "server", "date", "keep-alive", "content-encoding"}
KEEP = {"accept", "accept-language", "content-type", "cookie", "range", "if-none-match", "if-modified-since", "user-agent", "x-token", "x-fetch", "origin", "referer"}

todo = queue.Queue(60)                # requests of phones that wait for the college computer
open_ = {}                            # id -> {"event", "meta", "body"}
line = {"at": 0.0, "round": 0}         # when the college computer was here last
cache, cache_size = {}, [0]           # style sheets, fonts, pictures of the college
rate, lock, places = {}, threading.Lock(), threading.Semaphore(150)
load, ROOM = [0], 100 * 1024 * 1024   # bytes of the requests that are here now: the small server has 512 MB, a video of a face has 5 to 8 MB

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Smart Campus</title>{again}
<style>body{{margin:0;background:#F4F6F7;color:#12212B;font:17px/1.5 system-ui,sans-serif}}main{{max-width:480px;margin:0 auto;padding:48px 24px}}h1{{font-size:24px;line-height:1.25;margin:0 0 12px}}p{{margin:0 0 16px;color:#51606E}}
a{{display:block;padding:14px;border-radius:6px;background:#0F5C6E;color:#fff;text-align:center;text-decoration:none;font-weight:600}}</style></head><body><main><h1>{title}</h1><p>{text}</p>{button}</main></body></html>"""


def pack(meta, body=b""):
    head = json.dumps(meta).encode()
    return struct.pack(">I", len(head)) + head + body


def unpack(data):
    size = struct.unpack(">I", data[:4])[0]
    return json.loads(data[4:4 + size]), data[4 + size:]


# ---------------------------------------------------------------- the box: only encrypted parts leave this program
class Box:
    PART = 1024 * 1024

    def __init__(self):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        with open(KEY_FILE, "rb") as file:
            key = file.read()
        self.secret = hmac.new(key, b"open the box", "sha256").hexdigest()
        self.cipher = AESGCM(hmac.new(key, b"read the parts", "sha256").digest())
        self.hide = hmac.new(key, b"names", "sha256").digest()
        self.url, self.key, self.folder = os.environ.get("BOX_URL", "").rstrip("/"), os.environ.get("BOX_KEY", ""), os.environ.get("BOX_FOLDER")      # a folder: only for tests
        self.fingerprint = hashlib.sha256(self.secret.encode()).hexdigest()      # goes into the lock of the box one time

    def ask(self, job, **what):
        if self.folder:
            return self.local(job, **what)
        call = urllib.request.Request(f"{self.url}/rest/v1/rpc/{job}", json.dumps({"secret": self.secret, **what}).encode(),
                                      {"apikey": self.key, "Content-Type": "application/json"})
        for left in (4, 3, 2, 1, 0):
            try:
                with urllib.request.urlopen(call, timeout=30) as reply:
                    return json.loads(reply.read() or b"null")
            except urllib.error.HTTPError as error:
                if error.code in (401, 403, 404) or not left:
                    raise OSError(f"the box answered {error.code}") from None
            except OSError:
                if not left:
                    raise
            time.sleep(1.5)

    def local(self, job, **what):
        path = lambda n, p: os.path.join(self.folder, f"{n}~{p}")
        os.makedirs(self.folder, exist_ok=True)
        if job == "box_put":
            with open(path(what["name"], what["part"]), "wb") as file:
                file.write(base64.b64decode(what["data"]))
        elif job == "box_get":
            try:
                with open(path(what["name"], what["part"]), "rb") as file:
                    return base64.b64encode(file.read()).decode()
            except OSError:
                return None
        elif job == "box_list":
            return {f.split("~")[0]: 1 for f in os.listdir(self.folder)}
        elif job == "box_drop":
            for f in os.listdir(self.folder):
                if f.split("~")[0] in what["names"]:
                    os.remove(os.path.join(self.folder, f))
        return None

    def name(self, text):
        return hmac.new(self.hide, text.encode(), "sha256").hexdigest()[:32]      # also the names say nothing: a photo has an ID number in its name

    def put(self, name, data):
        parts = max(1, -(-len(data) // self.PART))
        for n in range(parts):
            nonce = secrets.token_bytes(12)
            piece = nonce + self.cipher.encrypt(nonce, data[n * self.PART:(n + 1) * self.PART], f"{name}|{n}|{parts}".encode())
            self.ask("box_put", name=self.name(name), part=n, data=base64.b64encode(struct.pack(">I", parts) + piece).decode())

    def get(self, name):
        """-> bytes, or None when it is not there or was written with another key"""
        out, n, parts = [], 0, 1
        while n < parts:
            text = self.ask("box_get", name=self.name(name), part=n)
            if not text:
                return None
            raw = base64.b64decode(text)
            parts, nonce = struct.unpack(">I", raw[:4])[0], raw[4:16]
            try:
                out.append(self.cipher.decrypt(nonce, raw[16:], f"{name}|{n}|{parts}".encode()))
            except Exception:                                     # another key: an old box
                return None
            n += 1
        return b"".join(out)

    def drop(self, *names):
        if names:
            self.ask("box_drop", names=[self.name(n) for n in names])

    def clear(self):
        """Parts that nobody can read any more, after a new build made a new key."""
        old = list(self.ask("box_list") or {})
        for n in range(0, len(old), 200):
            self.ask("box_drop", names=old[n:n + 200])


# ---------------------------------------------------------------- the copy
class Copy:
    """state: empty (nothing was sent yet) / line (the college computer works) / open (this program works) / given (the computer takes the changes now)"""

    def __init__(self):
        self.box, self.state, self.problem = None, "empty", ""
        self.turn = threading.Condition()
        self.busy = 0                                             # requests that run on the copy now
        self.head = {"base": None, "code": None, "files": {}, "batches": []}      # what is in the box
        self.mark = None                                          # which copy of the college computer is here
        self.heading, self.loading = threading.RLock(), threading.Lock()
        self.base = None                                          # the newest copy of the college computer (compressed), maybe newer than in the box
        self.stored, self.dirty, self.web = None, False, None
        self.live = {"batch": None, "version": None, "db": None, "path": None, "before": None}
        self.given_at, self.saving, self.boxed_at, self.ready = 0.0, threading.Lock(), 0.0, threading.Event()

    # ---- start
    def begin(self):
        """In the background, so that the address answers at once after the server has slept."""
        try:
            if not self.box:
                self.box = Box()
                print("box", self.box.fingerprint, flush=True)
            raw = self.box.get("head")
            if not raw:
                self.box.clear()
            else:
                self.head = json.loads(zlib.decompress(raw))      # small, so it is one part: written completely or not at all
                if self.head["code"] and self.head["base"]:
                    self.unpack_code(self.box.get(f"code.{self.head['code']}"))
                    self.base = self.box.get(f"base.{self.head['base']}")
                    self.stored = self.mark = self.head["base"]
                    with self.turn:
                        self.state = "line"
                    self.load_web()
            self.problem = ""
        except Exception as error:
            if not self.problem:
                print("copy:", type(error).__name__, error, flush=True)
            self.problem = type(error).__name__
        self.ready.set()

    def unpack_code(self, data):
        shutil.rmtree(WORK, ignore_errors=True)
        os.makedirs(os.path.join(WORK, "data", "media"), exist_ok=True)
        with zipfile.ZipFile(io.BytesIO(data)) as files:
            files.extractall(WORK)
        with open(os.path.join(WORK, "times.json"), encoding="utf-8") as file:
            for name, at in json.load(file).items():
                os.utime(os.path.join(WORK, name), (at, at))
        try:
            os.symlink(MODELS, os.path.join(WORK, "models"), target_is_directory=True)
        except OSError:
            shutil.copytree(MODELS, os.path.join(WORK, "models"))

    def load_web(self):
        """Imports the website, with the copy as its database. One time, also when two ask for it."""
        with self.loading:
            if self.web or not self.base or not os.path.exists(os.path.join(WORK, "web.py")):
                return
            os.environ["SMART_CAMPUS_COPY"] = "1"
            sys.path.insert(0, WORK)
            os.chdir(WORK)
            self.write_base()
            import database
            database.DB_PATH = self.live["path"]
            import far
            import twin
            import web
            twin.hooks["fetch"] = self.photo
            self.far, self.twin, self.database, self.web = far, twin, database, web
            print("copy: ready", flush=True)

    def write_base(self):
        path = os.path.join(WORK, "data", f"copy-{secrets.token_hex(4)}.db")
        with open(path, "wb") as file:
            file.write(zlib.decompress(self.base))
        self.live["path"] = path

    # ---- the computer is off: this program works
    def open(self):
        """The caller has the turn. From the newest copy and the changes that nobody has taken yet."""
        if self.state != "line" or not self.web:
            return
        old = self.live["path"]
        self.write_base()
        path = self.live["path"]
        self.database.DB_PATH = path
        self.database.setup()
        for batch in self.head["batches"]:
            self.twin.replay(path, batch["changes"])
        db = self.database.connect()
        self.web.app.secret_key = self.database.get_setting(db, "secret_key")
        address = self.database.get_setting(db, "relay_url") or ""
        db.close()
        self.far.state.update(at=float("inf"), problem="", url=address.rstrip("/"))
        self.twin.since["at"] = line["at"] or self.head.get("seen", 0)
        self.new_batch()
        self.state = "open"
        if old and old != path:
            self.remove(old)
        print("copy: open", flush=True)

    def new_batch(self):
        """Everything until now is closed, the next change begins a new batch."""
        path, before = self.live["path"], self.live["path"] + ".before"
        if self.live["db"]:
            self.live["db"].close()
        self.twin.watch(path, before)
        import sqlite3
        db = sqlite3.connect(path, timeout=15, check_same_thread=False, isolation_level=None)
        last = self.head["batches"][-1]["id"] if self.head["batches"] else 0
        self.live.update(before=before, db=db, version=db.execute("PRAGMA data_version").fetchone()[0], batch=max(last + 1, int(time.time() * 1000)), began=time.time())

    def remove(self, path):
        for end in ("", "-wal", "-shm", ".before"):
            try:
                os.remove(path + end)
            except OSError:
                pass

    def save(self):
        """The changes of the open batch go into the box, before the phone gets its answer. -> False when the box does not answer"""
        with self.saving:
            version = self.live["db"].execute("PRAGMA data_version").fetchone()[0]
            if version == self.live["version"] and not self.dirty:
                return True
            self.dirty = True
            changes, number = self.twin.changes(self.live["path"], self.live["before"]), self.live["batch"]
            files, media = [], self.database.MEDIA_DIR
            for name in {c["row"]["photo"] for c in changes if c.get("row", {}).get("photo")}:
                path = os.path.join(media, name)
                if self.twin.PHOTO.fullmatch(name) and os.path.exists(path) and name not in self.head["files"]:
                    files.append(name)
            old = next((b for b in self.head["batches"] if b["id"] == number), None)
            batches = [b for b in self.head["batches"] if b["id"] != number] + ([{"id": number, "changes": changes, "files": files}] if changes else [])
            try:
                for name in files:
                    if not old or name not in old["files"]:
                        with open(os.path.join(media, name), "rb") as file:
                            self.box.put("new." + name, file.read())
                self.head["batches"] = batches
                self.write_head()
            except Exception as error:
                print("copy: not saved:", type(error).__name__, flush=True)
                return False
            self.live["version"], self.dirty = version, False
            return True

    def write_head(self):
        with self.heading:
            self.box.put("head", zlib.compress(json.dumps({**self.head, "seen": line["at"] or self.head.get("seen", 0)}).encode(), 6))

    def photo(self, name):
        """A photo is fetched from the box only when somebody looks at it."""
        path = os.path.join(self.database.MEDIA_DIR, name)
        if ".." in name or os.path.exists(path):
            return
        data = self.box.get("file." + name) if name in self.head["files"] else self.box.get("new." + name) if any(name in b["files"] for b in self.head["batches"]) else None
        if data:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path + ".part", "wb") as file:
                file.write(data)
            os.replace(path + ".part", path)

    def run(self, meta, body):
        """One request on the copy -> (status, headers, body), or None: the college computer is here again."""
        with self.turn:
            self.open()
            if self.state != "open":
                return None
            self.busy += 1
        try:
            reply = self.far.run(self.web.app, meta, body)
            if meta["method"] == "POST":
                if not self.save():
                    return 503, [("Content-Type", "text/html; charset=utf-8")], None
            elif time.time() - self.live["began"] > 60:           # small things that a look at a page writes: not worth waiting for
                self.live["began"] = time.time()
                self.save()
            return reply
        finally:
            with self.turn:
                self.busy -= 1
                self.turn.notify_all()

    # ---- the computer is on again
    def give(self):
        """Closes the batch and hands all of them out. Until the answer "taken" nobody writes here. -> the batches"""
        with self.turn:
            if self.state == "open":
                self.state = "given"
                self.turn.wait_for(lambda: self.busy == 0, 60)
                self.save()
            if self.state == "line" and self.head["batches"]:
                self.state = "given"
            self.given_at = time.time()
            return self.head["batches"] if self.state == "given" else []

    def taken(self, last):
        with self.turn:
            done = [b for b in self.head["batches"] if b["id"] <= last]
            self.head["batches"] = [b for b in self.head["batches"] if b["id"] > last]
            if self.state in ("given", "open") and not self.head["batches"]:
                self.state = "line"
            self.turn.notify_all()
        if done:
            self.write_head()
            self.box.drop(*["new." + f for b in done for f in b["files"]])

    def back(self):
        """The computer asked for the changes, but never said that it has them: this program goes on, with a new batch."""
        with self.turn:
            if self.state == "given" and time.time() - self.given_at > 120:
                self.state = "open" if self.live["db"] else "line"
                if self.live["db"]:
                    self.new_batch()
                self.turn.notify_all()

    # ---- what the computer sends
    def put(self, kind, name, data, mark=None):
        """-> True when the program has to start again: the website has a new version"""
        if kind == "file":
            if not re.fullmatch(r"(people|incidents)/[A-Za-z0-9_./-]{1,120}\.(jpg|png)", name) or ".." in name:
                raise ValueError("name")
            self.box.put("file." + name, data)
            self.head["files"][name] = len(data)
            if self.web:
                self.remove(os.path.join(self.database.MEDIA_DIR, name))
        elif kind == "code":
            mark = hashlib.sha256(data).hexdigest()[:24]
            if mark != self.head["code"]:
                self.box.put(f"code.{mark}", data)
                self.box_base()
                old, self.head["code"] = self.head["code"], mark
                self.write_head()
                if old:
                    self.box.drop(f"code.{old}")
                if self.web:
                    return True
                self.unpack_code(data)
        elif kind == "base":
            with self.turn:
                if self.state in ("open", "given"):
                    raise BlockingIOError
                self.base, self.mark, self.state = data, mark, "line"
            if not self.stored or time.time() - self.boxed_at > 60:
                self.box_base()
            threading.Thread(target=self.load_quietly, daemon=True).start()
        elif kind == "done":                                      # all photos are here: remember them, forget those that are not needed any more
            wanted = set(json.loads(data))
            gone = [f for f in self.head["files"] if f not in wanted]
            for f in gone:
                self.head["files"].pop(f)
            self.write_head()
            self.box.drop(*["file." + f for f in gone])
        return False

    def load_quietly(self):
        with self.saving:
            try:
                self.load_web()
            except Exception:
                traceback.print_exc()

    def box_base(self):
        """The newest copy goes into the box: at most once a minute, and when the computer says goodbye."""
        with self.heading:
            data, mark = self.base, self.mark
            if not data or not mark or mark == self.stored:
                return
            self.box.put(f"base.{mark}", data)
            old, self.head["base"], self.stored, self.boxed_at = self.head["base"], mark, mark, time.time()
            self.write_head()
            if old:
                self.box.drop(f"base.{old}")

    def forget(self):
        """The college has switched the copy off: everything in the box is deleted."""
        with self.turn:
            self.state, self.base, self.mark, self.stored = "empty", None, None, None
        with self.heading:
            self.head = {"base": None, "code": None, "files": {}, "batches": []}
            self.box.drop("head")
            self.box.clear()

    def care(self):
        while True:
            time.sleep(10)
            try:
                if self.problem and self.ready.is_set() and not self.web:
                    self.begin()                                  # the box did not answer: until it was read nothing is written into it
                self.back()
                if self.state == "line" and time.time() - self.boxed_at > 60:
                    self.box_base()
                if self.state == "open" and self.dirty:
                    self.save()
            except Exception as error:
                print("copy:", type(error).__name__, flush=True)


copy = Copy()


def allowed(who, post):
    """1200 requests a minute from one address, 300 of them with data. In one Wi-Fi a whole class has the same address."""
    now = int(time.time() // 60)
    with lock:
        if len(rate) > 5000:
            rate.clear()
        minute, all_, posts = rate.get(who, (now, 0, 0))
        if minute != now:
            all_ = posts = 0
        rate[who] = (now, all_ + 1, posts + post)
        return all_ < 1200 and posts < 300


def room(size, wait=40):
    """Waits until there is memory for this request. The phone waits with sending, too."""
    until = time.time() + wait
    while True:
        with lock:
            if load[0] + size <= ROOM:
                load[0] += size
                return True
        if time.time() > until:
            return False
        time.sleep(.2)


def here():
    """The college computer is on: it asked a moment ago."""
    return time.time() - line["at"] < GONE


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 100

    def log_message(self, *_):
        pass                                                      # addresses may have ID numbers in them

    def who(self):
        """The address of the phone. An IPv6 phone has many addresses, the first half is always the same."""
        text = self.headers.get("CF-Connecting-IP") or self.headers.get("X-Forwarded-For", "").split(",")[0].strip() or self.client_address[0]
        return ":".join(text.split(":")[:4]) + "::" if text.count(":") > 1 else text[:45]

    def send(self, status, headers, body):
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD" and status not in (204, 304):
            self.wfile.write(body)

    def page(self, status, title, text, again=0):
        if self.headers.get("X-Fetch"):
            return self.send(status, [("Content-Type", "application/json"), ("Cache-Control", "no-store")], json.dumps({"ok": False, "message": f"{title}. {text}"}).encode())
        button = '<a href="">Try again</a>' if again else ""
        self.send(status, [("Content-Type", "text/html; charset=utf-8"), ("Cache-Control", "no-store"), ("X-Frame-Options", "DENY"), ("X-Content-Type-Options", "nosniff")],
                  PAGE.format(title=title, text=text, button=button, again=f'<meta http-equiv="refresh" content="{again}">' if again and self.command == "GET" else "").encode())

    def read(self, most):
        try:
            size = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            size = -1
        if size < 0 or size > most or self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            return None
        if not room(size):
            self.close_connection = True
            return None
        self.held += size
        return self.rfile.read(size)

    # ------------------------------------------------------------ the college computer
    def college(self):
        sent = self.headers.get("Authorization", "").removeprefix("Bearer ")
        if len(KEY_HASH) != 64 or not hmac.compare_digest(hashlib.sha256(sent.encode()).hexdigest(), KEY_HASH):
            self.close_connection = True
            return self.send(403, [], b"")
        body = self.read(40 * 1024 * 1024)
        if body is None:
            return self.send(413, [], b"")
        path, data = self.path, [("Content-Type", "application/octet-stream")]
        if path == "/_line/answer":
            line["at"] = time.time()
            meta, page = unpack(body)
            waiting = open_.get(meta["id"])
            if waiting:
                waiting.update(meta=meta, body=zlib.decompress(page) if meta.get("z") else page)
                waiting["event"].set()
            return self.send(204, [], b"")
        if path != "/_line/next":
            if not copy.ready.wait(60):
                return self.send(503, [], b"")
            if not copy.box:                                      # no place for a copy: the line alone must work
                if path == "/_line/bye":
                    line["at"] = min(line["at"], time.time() - GONE)
                    line["round"] += 1
                empty = {"/_line/take": b"[]", "/_line/have": json.dumps({"code": None, "base": None, "files": {}, "box": False}).encode()}.get(path)
                return self.send(503 if path in ("/_line/put", "/_line/photo") else 200 if empty else 204, data, empty or b"")
            if path == "/_line/forget":
                copy.forget()
                return self.send(204, [], b"")
            if path == "/_line/have":                             # what is here already
                return self.send(200, data, json.dumps({"code": copy.head["code"], "base": copy.mark, "files": copy.head["files"], "box": not copy.problem}).encode())
            if path == "/_line/take":
                return self.send(200, data, json.dumps(copy.give()).encode())
            if path == "/_line/photo":
                return self.send(200, data, copy.box.get("new." + body.decode()) or b"")
            if path == "/_line/taken":
                copy.taken(int(body))
                line["at"] = time.time()
                return self.send(204, [], b"")
            if path == "/_line/put":
                meta, page = unpack(body)
                try:
                    again = copy.put(meta["kind"], meta.get("name", ""), page, meta.get("mark"))
                except BlockingIOError:
                    return self.send(409, [], b"")
                self.send(204, [], b"")
                if again:
                    print("copy: new version of the website, starting again", flush=True)
                    self.wfile.flush()
                    quote = '"{}"' if os.name == "nt" else "{}"      # Windows only for tests
                    threading.Timer(1, os.execv, [sys.executable, [quote.format(sys.executable), quote.format(os.path.join(HERE, "bridge.py"))]]).start()
                return None
            if path == "/_line/bye":                              # the program on the college computer was closed: no need to wait
                line["at"] = min(line["at"], time.time() - GONE)
                line["round"] += 1
                self.send(204, [], b"")
                return copy.box_base()
            return self.send(404, [], b"")
        if copy.ready.is_set() and (copy.state in ("open", "given") or copy.head["batches"]):
            return self.send(409, [], b"")                        # first take the changes
        until, turn = time.time() + LINE, line["round"]
        line["at"] = time.time()
        while time.time() < until and turn == line["round"]:
            try:
                number, data_ = todo.get(timeout=1)
            except queue.Empty:
                continue
            waiting = open_.get(number)
            if waiting and select.select([self.connection], [], [], 0)[0]:      # the computer was closed in the meantime: another line, or the copy
                todo.put((number, data_))
                self.close_connection = True
                return None
            if waiting:                                           # the phone is still there
                waiting["picked"].set()
                line["at"] = time.time()
                return self.send(200, data, data_)
        self.send(204, [], b"")

    # ------------------------------------------------------------ the phones
    def phone(self):
        path, _, query = self.path.partition("?")
        if not OPEN.fullmatch(path) or ".." in path:
            self.close_connection = self.command == "POST"
            return self.page(404, "Not found", "Open the link that the college has sent you.")
        if not allowed(self.who(), self.command == "POST"):
            self.close_connection = self.command == "POST"
            return self.page(429, "Too many requests", "Wait a minute, then try again.")
        body = self.read(MOST)
        if body is None:
            return self.page(413, "Not possible now", "The file is too large, or many people send a video at the same time. Try again in a minute.")
        still = path.startswith("/static/") and self.command in ("GET", "HEAD")
        kept = cache.get(self.path) if still else None
        if kept and kept[0] > time.time():
            return self.send(200, kept[1], kept[2])
        number = secrets.token_hex(8)
        headers = {k: v for k, v in self.headers.items() if k.lower() in KEEP and not (still and k.lower() in ("range", "if-none-match", "if-modified-since", "cookie"))}
        meta = {"id": number, "method": self.command, "path": path, "query": query, "headers": headers, "from": self.who(), "host": self.headers.get("Host", "")}
        reply = self.on_the_line(number, meta, body) if here() and copy.state != "open" else None
        if reply == "late":
            return self.page(504, "The college computer did not answer", "Many people may be using it now. Try again in a moment.", again=20 * (self.command == "GET"))
        reply = reply or self.on_the_copy(meta, body)
        if reply is None:
            return None
        status, headers, data = reply
        if data is None:
            return self.page(503, "Not saved safely yet", "Wait a minute and look at the page again, before you repeat it.")
        headers = [(k, v) for k, v in headers if k.lower() not in SKIP]
        if still and status == 200 and self.command == "GET" and len(data) < 1024 * 1024:
            fixed = "v=" in query
            headers = [(k, v) for k, v in headers if k.lower() not in ("cache-control", "set-cookie", "vary", "etag", "last-modified", "expires")]
            headers.append(("Cache-Control", "public, max-age=2592000, immutable" if fixed else "public, max-age=3600"))
            with lock:
                if cache_size[0] + len(data) > 24 * 1024 * 1024 or len(cache) > 300:
                    cache.clear()
                    cache_size[0] = 0
                cache[self.path] = (time.time() + (30 * 86400 if fixed else 3600), headers, data)
                cache_size[0] += len(data)
        self.send(status, headers, data)

    def on_the_line(self, number, meta, body):
        """-> the answer of the college computer, "late", or None: it is not there."""
        waiting = open_[number] = {"event": threading.Event(), "picked": threading.Event()}
        try:
            todo.put_nowait((number, pack(meta, body)))
            begin = time.time()
            while not waiting["picked"].wait(1):                  # all lines are busy, or the computer was closed a moment ago
                if not here() or time.time() - begin > WAIT:
                    return None if not here() else "late"
            while not waiting["event"].wait(1):
                if time.time() - begin > WAIT:
                    return "late"
                if not here() and self.command != "POST" and time.time() - begin > 5:      # it took the question and was gone. What a phone has sent is never done twice
                    return None
            return waiting["meta"]["status"], waiting["meta"]["headers"], waiting["body"]
        except queue.Full:
            return "late"
        finally:
            open_.pop(number, None)

    def on_the_copy(self, meta, body):
        """The college computer is off. -> the answer of the copy, or None when a page was sent already"""
        if not copy.ready.is_set() or copy.state == "line" and not copy.web and not copy.problem:
            if self.command == "POST" or self.headers.get("X-Fetch"):
                copy.ready.wait(75)
            if not copy.ready.is_set() or copy.state == "line" and not copy.web:
                return self.page(503, "Opening Smart Campus", "One moment. This page opens by itself in a few seconds.", again=4)
        if copy.state == "empty" or copy.problem and not copy.web:
            return self.page(503, "The college computer is off now", "This page works when the Smart Campus computer in the college is running. This page tries again by itself.", again=20)
        for _ in range(2):
            reply = copy.run(meta, body)
            if reply:
                return reply
            with copy.turn:                                       # the computer takes the changes in this moment
                copy.turn.wait_for(lambda: copy.state != "given", 40)
            if here() and copy.state == "line":
                reply = self.on_the_line(meta["id"], meta, body)
                if reply and reply != "late":
                    return reply
        return self.page(503, "The college computer is starting", "Try again in a few seconds.", again=5)

    def serve(self):
        self.held = 0
        with places:
            try:
                if self.path == "/_line/health":
                    self.send(200, [("Content-Type", "text/plain")], b"ok")
                elif self.path.startswith("/_line/") and self.command == "POST":
                    self.college()
                else:
                    self.phone()
            except (BrokenPipeError, ConnectionError, TimeoutError):
                self.close_connection = True
            except Exception as error:
                print("error:", type(error).__name__, error, flush=True)
                self.close_connection = True
                try:
                    self.page(500, "This did not work", "Go back and try again.")
                except OSError:
                    pass
            finally:
                with lock:
                    load[0] -= self.held

    do_GET = do_HEAD = do_POST = serve


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128

    def handle_error(self, request, client_address):
        pass                                                      # a phone was gone in the middle; its address does not belong into a log


ZOO = "https://github.com/opencv/opencv_zoo/raw/main/models/"      # the two models for faces, the same files as on the college computer
FILES = {"face_detection_yunet/face_detection_yunet_2023mar.onnx": "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
         "face_recognition_sface/face_recognition_sface_2021dec.onnx": "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79"}


def build():
    """Runs one time while the server is built: the key of the box and the models."""
    kept = os.path.join(os.environ.get("XDG_CACHE_HOME", HERE), "box.key")      # a later build finds the old key again, when the cache is still there
    if not os.path.exists(kept) or os.path.getsize(kept) != 32:
        os.makedirs(os.path.dirname(kept), exist_ok=True)
        with open(kept, "wb") as file:
            file.write(secrets.token_bytes(32))
        print("a new key for the box")
    if os.path.abspath(kept) != os.path.abspath(KEY_FILE):
        shutil.copyfile(kept, KEY_FILE)
    os.makedirs(MODELS, exist_ok=True)
    for name, mark in FILES.items():
        with urllib.request.urlopen(ZOO + name, timeout=120) as reply:
            data = reply.read()
        if hashlib.sha256(data).hexdigest() != mark:
            sys.exit("not the tested model: " + name)
        with open(os.path.join(MODELS, name.split("/")[1]), "wb") as file:
            file.write(data)
    print("box", Box().fingerprint)


if __name__ == "__main__" and sys.argv[1:] == ["build"]:
    build()
elif __name__ == "__main__":
    os.environ["TZ"] = os.environ.get("CAMPUS_TZ", "IST-5:30")          # the times on the pages are the times of the college
    if hasattr(time, "tzset"):
        time.tzset()
    port = int(os.environ.get("PORT", "10000"))
    print("Smart Campus bridge on port", port, flush=True)
    threading.Thread(target=copy.begin, daemon=True).start()
    threading.Thread(target=copy.care, daemon=True).start()
    Server(("0.0.0.0", port), Handler).serve_forever()
