r"""
database.py - the memory of the system: one file, data\campus.db (SQLite).

Tables:
    users       who can sign in (admin / security), passwords are stored only as a "hash" (never readable)
    settings    small settings (key -> value), changed from the Settings page
    cameras     every camera: code, place, link, on/off, rules
    incidents   every incident: ONE row per incident, updated while it continues
    notes       what the security staff wrote / decided about an incident
    people      students, staff and visitors with an ID;  gate_log = their entries and exits;  faces = only with permission
The website writes cameras and settings. The engine reads them and writes incidents.
"""
import json
import os
import re
import secrets
import shutil
import sqlite3
import time
from datetime import datetime, timedelta

from werkzeug.security import generate_password_hash

import classes

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "data")
DB_PATH = os.path.join(DATA_DIR, "campus.db")
MEDIA_DIR = os.path.join(DATA_DIR, "media")       # snapshots and clips
LIVE_DIR = os.path.join(DATA_DIR, "live")         # the newest picture of each camera (Live page)
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"

SEEN_DAYS = 7                  # where a person was seen: private, so it is not kept long

TABLES = """
CREATE TABLE IF NOT EXISTS users (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,
    email      TEXT NOT NULL UNIQUE,
    password   TEXT NOT NULL,                       -- a hash, not the real password
    role       TEXT NOT NULL DEFAULT 'security',    -- admin / security
    active     INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL                              -- stored as JSON text
);
CREATE TABLE IF NOT EXISTS cameras (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    code       TEXT NOT NULL UNIQUE,                 -- CAM-01
    place      TEXT NOT NULL,                        -- Main Gate
    link       TEXT NOT NULL,                        -- 0 / rtsp://... / http://.../video
    role       TEXT NOT NULL DEFAULT 'inside',       -- gate = people walk in here, a known face is an entry / exit = people walk out / inside
    is_on      INTEGER NOT NULL DEFAULT 1,
    rules      TEXT NOT NULL DEFAULT '{}',           -- JSON
    status     TEXT NOT NULL DEFAULT 'off',          -- written by the engine: starting / online / offline / off
    fps        REAL NOT NULL DEFAULT 0,
    persons    INTEGER NOT NULL DEFAULT 0,
    seen_at    TEXT,                                 -- last picture time
    record     INTEGER NOT NULL DEFAULT 1,           -- 0 = the recorder leaves this camera out
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS incidents (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    camera_id   INTEGER,
    camera_code TEXT,
    place       TEXT,
    rule        TEXT NOT NULL,                       -- fight / crowd / fall / bag / tamper / offline ...
    title       TEXT NOT NULL,                       -- "Possible fight"
    severity    TEXT NOT NULL,                       -- High / Medium
    details     TEXT,
    state       TEXT NOT NULL DEFAULT 'active',      -- active = still happening, ended = over
    started_at  TEXT NOT NULL,
    last_seen   TEXT NOT NULL,
    ended_at    TEXT,
    times       INTEGER NOT NULL DEFAULT 1,          -- happened again soon after = counted here, NO new alert
    best_score  REAL NOT NULL DEFAULT 0,
    snapshot    TEXT,                                -- media/incidents/<id>/snapshot.jpg
    clip        TEXT,                                -- media/incidents/<id>/clip.mp4
    clip_start  TEXT,
    review      TEXT NOT NULL DEFAULT 'New',         -- New / Checking / Real / False alarm
    reviewed_by TEXT,
    is_test     INTEGER NOT NULL DEFAULT 0,
    by_user     TEXT,                                -- reported by a person, not by the AI (reports.py)
    person_id   INTEGER,                             -- a hidden face: who it was, chosen by security (hidden.py)
    muted       INTEGER NOT NULL DEFAULT 0           -- 1 = alerts of this type are blocked, 2 = repeats too often: only recorded, see mutes.py
);
CREATE TABLE IF NOT EXISTS mutes (                   -- alerts that stay silent for a while
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    camera_id   INTEGER,                             -- empty = all cameras
    kind        TEXT NOT NULL,                       -- a rule, or "taken"
    until       TEXT,                                -- empty = until somebody unblocks it
    by_user     TEXT NOT NULL,
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS notes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    incident_id INTEGER NOT NULL,
    who         TEXT NOT NULL,                       -- a user name, or "AI"
    text        TEXT NOT NULL,
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS people (                  -- who may come in through the main gate
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    code        TEXT NOT NULL UNIQUE,                -- ST-00001 student, SF teaching, NT non-teaching, OF office, SV security and services, VS visitor
    kind        TEXT NOT NULL,
    name        TEXT NOT NULL,
    number      TEXT NOT NULL DEFAULT '',            -- roll number / employee number
    post        TEXT NOT NULL DEFAULT '',            -- staff: Assistant professor, Lab assistant, Peon, Accountant ...
    team        TEXT NOT NULL DEFAULT '',            -- class or department as one text, see classes.py
    course      TEXT NOT NULL DEFAULT '',            -- Diploma / Degree / Pharmacy
    branch      TEXT NOT NULL DEFAULT '',            -- Computer, Civil ... (staff: the department)
    year        INTEGER NOT NULL DEFAULT 0,
    phone       TEXT NOT NULL DEFAULT '',
    meets       TEXT NOT NULL DEFAULT '',            -- visitor: whom and why
    valid_until TEXT,                                -- visitor pass
    photo       TEXT,
    active      INTEGER NOT NULL DEFAULT 1,
    face_ok     INTEGER NOT NULL DEFAULT 0,          -- 1 = the person agreed that the face is saved
    face_note   TEXT,                                -- when and how the person agreed
    card        TEXT NOT NULL DEFAULT '',            -- number of an RFID card, when the college uses such cards
    joined      TEXT,                                -- registered with the own phone (own_id.py): new = ID card not checked yet / ok = checked
    own_key     TEXT,                                -- the phone that shows this ID
    edited_at   TEXT,                                -- the person has used the one own correction
    edit_note   TEXT,                                -- what was corrected, old and new
    far_key     TEXT,                                -- the same for the public link: another address, so another cookie (far.py)
    edit_ok     INTEGER NOT NULL DEFAULT 0,          -- 1 = the office allows one own correction on the phone
    created_by  TEXT,
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS leaves (                  -- permission to leave the campus (leave.py)
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id   INTEGER NOT NULL,
    reason      TEXT NOT NULL DEFAULT '',
    state       TEXT NOT NULL,                       -- asked / given / refused / used
    asked_at    TEXT NOT NULL,
    by_user     TEXT,
    decided_at  TEXT,
    until_at    TEXT,
    used_at     TEXT,
    teacher_id  INTEGER,                             -- the class teacher who has to answer, when in the register (permission.py)
    teacher     TEXT NOT NULL DEFAULT ''             -- the name of the teacher
);
CREATE TABLE IF NOT EXISTS class_teachers (          -- who decides for a class (permission.py)
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    course      TEXT NOT NULL,
    branch      TEXT NOT NULL,
    year        INTEGER NOT NULL,
    person_id   INTEGER NOT NULL,
    UNIQUE (course, branch, year, person_id)
);
CREATE TABLE IF NOT EXISTS absences (                -- permission to stay at home (permission.py): green in the attendance
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id   INTEGER NOT NULL,
    from_day    TEXT NOT NULL,
    to_day      TEXT NOT NULL,
    reason      TEXT NOT NULL DEFAULT '',
    teacher_id  INTEGER,
    teacher     TEXT NOT NULL DEFAULT '',
    state       TEXT NOT NULL,                       -- asked / given / refused
    asked_at    TEXT NOT NULL,
    by_user     TEXT,
    decided_at  TEXT
);
CREATE INDEX IF NOT EXISTS absences_person ON absences (person_id);
CREATE INDEX IF NOT EXISTS absences_day ON absences (from_day, to_day);
CREATE INDEX IF NOT EXISTS leaves_person ON leaves (person_id);
CREATE TABLE IF NOT EXISTS gate_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id   INTEGER NOT NULL,
    direction   TEXT NOT NULL,                       -- in / out / refused
    how         TEXT NOT NULL,                       -- scan / typed / pass / face (known at the gate camera) / seen (known by face inside) / forgot (no scan) / cancel / night
    at          TEXT NOT NULL,
    by_user     TEXT,
    used        INTEGER NOT NULL DEFAULT 0           -- the engine matched this check with a person who walked in
);
CREATE TABLE IF NOT EXISTS gate_seen (               -- a card was read by a camera: the engine puts the name on the person at x, y
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id   INTEGER NOT NULL,
    camera_id   INTEGER NOT NULL,
    x           REAL NOT NULL,                       -- 0 to 1, middle of the QR code
    y           REAL NOT NULL,
    at          REAL NOT NULL,                       -- epoch seconds
    face        TEXT                                 -- written by the engine: saved / same / other (another person holds this card)
);
CREATE TABLE IF NOT EXISTS faces (                   -- 128 numbers per saved look of a face, see faces.py. Only with permission
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id   INTEGER NOT NULL,
    look        BLOB NOT NULL,
    at          REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS gate_clothes (            -- clothes colours of the people who came in today, for the other cameras
    person_id   INTEGER PRIMARY KEY,
    sig         TEXT NOT NULL,                       -- JSON, see appearance.py
    at          REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS incident_clothes (        -- clothes colours of the person in a "no gate entry" incident: staff may know who it is
    incident_id INTEGER PRIMARY KEY,
    sig         TEXT NOT NULL,
    at          REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS faces_waiting (           -- sent from the own phone; no camera uses it until security has seen the ID card
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id   INTEGER NOT NULL,
    look        BLOB NOT NULL,
    at          REAL NOT NULL,
    agreed      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS phones (                  -- phones of security that may scan cards (phone.py)
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    key         TEXT NOT NULL,
    user_id     INTEGER NOT NULL,
    active      INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL,
    used_at     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS seen (                    -- where a known person was: one row per stay in front of one camera
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id   INTEGER NOT NULL,
    camera_id   INTEGER NOT NULL,
    camera_code TEXT NOT NULL,
    place       TEXT NOT NULL,
    from_at     TEXT NOT NULL,
    to_at       TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS joins (                   -- new registrations that wait for an administrator (joining.py). A person is made only after Confirm
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT NOT NULL,
    name        TEXT NOT NULL,
    number      TEXT NOT NULL,
    post        TEXT NOT NULL DEFAULT '',
    team        TEXT NOT NULL DEFAULT '',
    course      TEXT NOT NULL DEFAULT '',
    branch      TEXT NOT NULL DEFAULT '',
    year        INTEGER NOT NULL DEFAULT 0,
    phone       TEXT NOT NULL,
    look        BLOB,                                -- 128 numbers of the face, deleted with the answer
    note        TEXT NOT NULL DEFAULT '',            -- how the person agreed
    photo       TEXT,
    live        INTEGER NOT NULL DEFAULT 0,          -- 1 = a living face in a video, 0 = only a photo
    far         INTEGER NOT NULL DEFAULT 0,          -- 1 = through the public link
    asked_at    TEXT NOT NULL,
    state       TEXT NOT NULL DEFAULT 'asked',       -- asked / given / refused
    answered_by TEXT,
    answered_at TEXT,
    reason      TEXT NOT NULL DEFAULT '',
    person_id   INTEGER,
    own_key     TEXT,                                -- the keys of the phone, as in people
    far_key     TEXT
);
CREATE TABLE IF NOT EXISTS devices (                 -- phones and computers that may open the pages of the administrator through the public link (remote.py)
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    code        TEXT,                                -- SHA-256 of the code that connects it, good for some minutes
    code_until  REAL NOT NULL DEFAULT 0,
    key         TEXT,                                -- SHA-256 of the secret of the device
    by_user     TEXT NOT NULL,
    active      INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL,
    used_at     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS incident_people (         -- people with a name who were in the picture of an incident. It does not say who did what
    incident_id INTEGER NOT NULL,
    person_id   INTEGER NOT NULL,
    at          TEXT NOT NULL,
    PRIMARY KEY (incident_id, person_id)
);
CREATE TABLE IF NOT EXISTS no_entry (                -- people without a gate entry (strangers.py): where each number was. No picture, no face
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    number      INTEGER NOT NULL,                    -- #1, #2 ... new every day
    camera_id   INTEGER NOT NULL,
    camera_code TEXT NOT NULL,
    place       TEXT NOT NULL,
    from_at     TEXT NOT NULL,
    to_at       TEXT NOT NULL,
    cleared     INTEGER,                             -- person id, or 0: turned out to be somebody with an entry
    person_id   INTEGER                              -- somebody from the register who did not come in through the gate (known by the face)
);
CREATE INDEX IF NOT EXISTS no_entry_time ON no_entry (from_at);
CREATE TABLE IF NOT EXISTS red_marks (               -- red marks in the attendance (marks.py), one per person, day and kind
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id   INTEGER NOT NULL,
    day         TEXT NOT NULL,
    kind        TEXT NOT NULL,                       -- inside: seen without an entry / missing: not in the class, says the teacher / face: somebody else used this ID / left: went without permission / stayed: allowed to leave, but seen inside later / hidden: hid the face / ok: was inside without an entry, an administrator allowed it: yellow
    at          TEXT NOT NULL,
    place       TEXT NOT NULL,
    other_id    INTEGER,                             -- whose face it was, when it is in the register
    times       INTEGER NOT NULL DEFAULT 1,
    cleared_at  TEXT,                                -- kind face: checked by security, the ID is not locked any more
    cleared_by  TEXT,
    reason      TEXT NOT NULL DEFAULT '',            -- what the person said to the administrator
    answered_by TEXT,                                -- the administrator did not accept it: stays red
    answered_at TEXT,
    UNIQUE (person_id, day, kind)
);
CREATE TABLE IF NOT EXISTS films (                   -- the recorder: one row per minute of video (recorder.py)
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    camera_id   INTEGER NOT NULL,
    start_at    REAL NOT NULL,                       -- epoch seconds
    end_at      REAL NOT NULL,
    path        TEXT NOT NULL,                       -- below data/recordings
    bytes       INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS film_time ON films (camera_id, start_at);
CREATE TABLE IF NOT EXISTS activity (                -- who did what on the website (activity.py)
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    at          TEXT NOT NULL,
    who         TEXT NOT NULL,
    area        TEXT NOT NULL,
    text        TEXT NOT NULL,
    warn        INTEGER NOT NULL DEFAULT 0,          -- 1 = an administrator should look at it (wrong passwords, system was off)
    times       INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS activity_at ON activity (at);
CREATE TABLE IF NOT EXISTS traffic (                 -- how many people a camera saw at the same time, per hour (traffic.py)
    camera_id   INTEGER NOT NULL,
    hour        TEXT NOT NULL,                       -- 2026-12-25 09
    most        INTEGER NOT NULL,
    total       INTEGER NOT NULL,                    -- total / looks = the usual number
    looks       INTEGER NOT NULL,
    PRIMARY KEY (camera_id, hour)
);
CREATE INDEX IF NOT EXISTS film_end ON films (end_at);
CREATE INDEX IF NOT EXISTS seen_person ON seen (person_id, id);
CREATE INDEX IF NOT EXISTS seen_time ON seen (to_at);
CREATE INDEX IF NOT EXISTS gate_person ON gate_log (person_id, id);
CREATE INDEX IF NOT EXISTS gate_time ON gate_log (at);
CREATE INDEX IF NOT EXISTS face_person ON faces (person_id);
"""

DEFAULT_SETTINGS = {
    "app_name": "Smart Campus",
    "college": "",
    "college_address": "",       # under the sign in form, on ID cards and on printed reports
    "branches": classes.BRANCHES,      # {course: [branches]}, classes.py
    "test_mode": False,          # incidents are marked TEST, not counted and not sent to phones
    "demo_mode": True,           # short waiting times for a presentation (Settings page)
    "face_on": True,             # know people by their face, but only those who agreed (faces.py)
    "phone_on": False,           # phones in the college network may open the pages of phone.py
    "join_on": False,            # students may register their face with their own phone
    "self_on": True,             # students may make their own entry with their phone at the gate, with a face check (self_entry.py). Needs phone_on
    "join_check": True,          # who registers with the own phone shows the college ID card to security one time. Off: the ID counts at once
    "wifi_name": "",             # the Wi-Fi for phones: with a name the pages show a QR code that connects the phone (phone.py)
    "wifi_password": "",
    "relay_on": True,            # registration, permission and the phone of security also work from the internet (far.py), when there is a bridge:
    "relay_url": "",             # its address, https://...
    "relay_key": "",             # its secret. Never shown on a page
    "copy_on": False,            # an encrypted copy in the internet, so that the links work while this computer is off (twin.py). Personal data: the college decides
    "exit_on": True,             # nobody leaves without permission (leave.py)
    "exit_kinds": ["student"],   # for whom: student / staff / support
    "exit_from": "",             # between these times; empty = the whole day
    "exit_until": "",
    "exit_teacher": True,        # the class teacher answers for the own class, security cannot (an administrator can)
    "exit_free": "",             # "2026-12-25" = on this day everybody may leave
    "night_end": "",             # "01:00" = every entry ends at this time; empty = an entry stays valid until security cancels it
    "late_after": "",            # "09:15" = students and staff who come later are marked late; empty = nobody is late
    "summary_at": "",            # "18:00" = one Telegram message a day with the numbers of the day; empty = none (daily.py)
    "summary_done": "",          # written by the engine: the last day it was sent
    "night_done": "",            # written by the engine: the last day on which this was done
    "unattended_alert": False,   # False = a forgotten bag gives no alert, only a bag taken by somebody else
    "quality": 640,              # picture size for the AI: 480 fast / 640 balanced / 800 accurate
    "quiet_seconds": 20,         # nothing seen this long = the incident is over, its clip is saved
    "reopen_seconds": 120,       # the same thing again within this time = still the SAME incident
    "max_clip_seconds": 120,
    "pre_seconds": 5,
    "post_seconds": 5,
    "keep_days": 30,             # snapshots and clips older than this are deleted (confirmed incidents are kept)
    "max_gb": 20,                 # snapshots and clips together: above this the oldest files are deleted
    "record": "motion",          # the recorder: off / motion (only while something moves) / always
    "record_days": 3,
    "record_gb": 20,
    "telegram_token": "",
    "telegram_chat": "",
    "telegram_medium": False,    # False = only High severity goes to the phone
    "engine_at": 0,              # written by the engine every 2 seconds ("I am alive")
    "engine_text": "",
    "engine_speed": 0,           # pictures per second that the AI checks, all cameras together
    "config_version": 1,     # raised on every change: the engine sees it and reloads
}

FIRST_USERS = [("Admin", "admin@campus.local", "admin123", "admin"),
               ("Security Officer", "security@campus.local", "security123", "security")]


def now():
    return datetime.now().strftime(TIME_FORMAT)


def roll_key(text):
    """Roll numbers in their order: 2 before 10, CO-9 before CO-10. Who has no number comes last."""
    return re.sub(r"[0-9]+", lambda found: found[0].zfill(12), (text or "").strip().upper()) or "~"


def connect():
    """Open the database. timeout: wait (instead of failing) while the engine is writing."""
    connection = sqlite3.connect(DB_PATH, timeout=15, check_same_thread=False)
    connection.row_factory = sqlite3.Row             # rows work like dictionaries: row["place"]
    connection.create_function("roll_key", 1, roll_key, deterministic=True)      # ORDER BY roll_key(number): 2 before 10
    return connection


def setup():
    """Website and engine start at the same moment, and both come here. While one of them works, the other waits and tries again."""
    for left in range(19, -1, -1):
        try:
            return _setup()
        except sqlite3.OperationalError as error:
            if "locked" not in str(error) or not left:
                raise
            time.sleep(0.25)


def _setup():
    """Make the folders, the tables, the first two users and the default settings (only if missing)."""
    for folder in (DATA_DIR, MEDIA_DIR, LIVE_DIR):
        os.makedirs(folder, exist_ok=True)
    db = connect()
    db.execute("PRAGMA journal_mode = WAL")          # the website and the engine can use it at the same time
    db.executescript(TABLES)
    db.execute("BEGIN IMMEDIATE")                    # from here on only one program changes the tables
    if "photo" not in [row["name"] for row in db.execute("PRAGMA table_info(notes)")]:
        db.execute("ALTER TABLE notes ADD COLUMN photo TEXT")      # a picture that belongs to a note
    for table, column in (("people", "face_ok INTEGER NOT NULL DEFAULT 0"), ("people", "face_note TEXT"), ("people", "course TEXT NOT NULL DEFAULT ''"), ("people", "branch TEXT NOT NULL DEFAULT ''"), ("people", "year INTEGER NOT NULL DEFAULT 0"), ("gate_seen", "face TEXT"),
                          ("incidents", "muted INTEGER NOT NULL DEFAULT 0"), ("incidents", "by_user TEXT"), ("cameras", "record INTEGER NOT NULL DEFAULT 1"), ("cameras", "no_entry INTEGER NOT NULL DEFAULT 0"),
                          ("cameras", "blurred INTEGER NOT NULL DEFAULT 0"), ("no_entry", "person_id INTEGER"), ("people", "card TEXT NOT NULL DEFAULT ''"),
                          ("people", "joined TEXT"), ("people", "own_key TEXT"), ("people", "edited_at TEXT"), ("people", "edit_note TEXT"), ("people", "post TEXT NOT NULL DEFAULT ''"), ("people", "edit_ok INTEGER NOT NULL DEFAULT 0"), ("people", "far_key TEXT"),
                          ("leaves", "teacher_id INTEGER"), ("leaves", "teacher TEXT NOT NULL DEFAULT ''"), ("red_marks", "reason TEXT NOT NULL DEFAULT ''"), ("red_marks", "answered_by TEXT"), ("red_marks", "answered_at TEXT"),
                          ("incidents", "person_id INTEGER"), ("users", "person_id INTEGER"), ("users", "device TEXT"), ("users", "device_name TEXT"), ("users", "device_at TEXT"), ("no_entry", "incident_id INTEGER")):      # an older database
        if column.split()[0] not in [row["name"] for row in db.execute(f"PRAGMA table_info({table})")]:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {column}")
    if "role" not in [row["name"] for row in db.execute("PRAGMA table_info(cameras)")]:
        db.execute("ALTER TABLE cameras ADD COLUMN role TEXT NOT NULL DEFAULT 'inside'")
        db.execute("UPDATE cameras SET role = 'gate' WHERE id IN (SELECT camera_id FROM gate_seen)")      # cards were scanned here: it is the gate camera
    first_start = db.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
    if first_start and db.execute("SELECT COUNT(*) FROM cameras").fetchone()[0] == 0:
        db.execute("INSERT INTO cameras (code, place, link, created_at) VALUES ('CAM-01', 'Laptop webcam', '0', ?)", (now(),))
    if db.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
        for name, email, password, role in FIRST_USERS:
            db.execute("INSERT INTO users (name, email, password, role, created_at) VALUES (?, ?, ?, ?, ?)",
                       (name, email, generate_password_hash(password), role, now()))
    if not db.execute("SELECT 1 FROM settings WHERE key = 'direct_alert'").fetchone():      # one time, wish of 25 Dec: people without an entry give an alert
        for row in db.execute("SELECT id, rules FROM cameras WHERE rules LIKE '%unverified%'").fetchall():
            saved = json.loads(row["rules"])
            if isinstance(saved.get("unverified"), dict):
                saved["unverified"]["alert"] = True
                db.execute("UPDATE cameras SET rules = ? WHERE id = ?", (json.dumps(saved), row["id"]))
        db.execute("INSERT INTO settings (key, value) VALUES ('direct_alert', 'true')")
    for key, value in DEFAULT_SETTINGS.items():
        db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (key, json.dumps(value)))
    if not isinstance(get_setting(db, "branches"), dict):      # until 25 Dec one list for all courses
        set_setting(db, "branches", classes.table(get_setting(db, "branches")))
    db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('secret_key', ?)",
               (json.dumps(secrets.token_hex(32)),))  # a random secret for the sign-in cookie, made once
    db.commit()
    db.close()


def parse(text):
    return datetime.strptime(text, TIME_FORMAT)


def add_note(db, incident_id, who, text, photo=None):
    db.execute("INSERT INTO notes (incident_id, who, text, photo, created_at) VALUES (?, ?, ?, ?, ?)",
               (incident_id, who, text, photo, now()))


def delete_incident(db, incident_id):
    shutil.rmtree(os.path.join(MEDIA_DIR, "incidents", str(int(incident_id))), ignore_errors=True)
    db.execute("DELETE FROM notes WHERE incident_id = ?", (incident_id,))
    db.execute("DELETE FROM incident_clothes WHERE incident_id = ?", (incident_id,))
    db.execute("DELETE FROM incident_people WHERE incident_id = ?", (incident_id,))
    db.execute("DELETE FROM incidents WHERE id = ?", (incident_id,))


def clean_old_files(db):
    """Delete snapshots and clips of old incidents. The record stays. Confirmed ("Real") incidents keep their files."""
    days = max(1, int(get_setting(db, "keep_days")))
    border = (datetime.now() - timedelta(days=days)).strftime(TIME_FORMAT)
    old = db.execute("SELECT id FROM incidents WHERE state = 'ended' AND review != 'Real' AND started_at < ? "
                     "AND (snapshot IS NOT NULL OR clip IS NOT NULL)", (border,)).fetchall()
    for row in old:
        shutil.rmtree(os.path.join(MEDIA_DIR, "incidents", str(row["id"])), ignore_errors=True)
        db.execute("UPDATE incidents SET snapshot = NULL, clip = NULL WHERE id = ?", (row["id"],))
        db.execute("UPDATE notes SET photo = NULL WHERE incident_id = ?", (row["id"],))
    week = (datetime.now() - timedelta(days=SEEN_DAYS)).strftime(TIME_FORMAT)
    db.execute("DELETE FROM seen WHERE to_at < ?", (max(border, week),))
    db.execute("DELETE FROM no_entry WHERE to_at < ?", (max(border, week),))
    db.execute("DELETE FROM mutes WHERE until < ?", (now(),))
    db.commit()
    return len(old)


def get_setting(db, key):
    row = db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return json.loads(row["value"]) if row else DEFAULT_SETTINGS.get(key)


def all_settings(db):
    values = dict(DEFAULT_SETTINGS)
    values.update({row["key"]: json.loads(row["value"]) for row in db.execute("SELECT key, value FROM settings")})
    return values


def bump(db):
    """Tell the engine that something changed: it reloads within 2 seconds."""
    set_setting(db, "config_version", int(get_setting(db, "config_version") or 0) + 1)


def set_setting(db, key, value):
    db.execute("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
               (key, json.dumps(value)))

