r"""
twin.py - the copy of the register in the internet, so that the links and the pages of the administrator open while the college computer is off.
Soham's wish, 26 Dec.

Computer on:   every request of a phone runs on the college computer, as before (far.py). A few seconds after each change a small copy goes to the bridge.
Computer off:  the bridge (bridge/bridge.py) starts the same website with this copy (COPY = True). What people write there is kept as a batch of changes.
On again:      the first thing the computer does is to take the batches (take) and write them into its own database. Only then it answers again. So there
               is always one place that writes, and nothing is lost.

Never in the copy (pack): the 128 numbers of saved faces, passwords of cameras, the key of the Telegram bot, the Wi-Fi password, the recordings, the clips,
where people were seen. The bridge encrypts the copy before it is stored. A face that registers while the computer is off is compared here afterwards (take).

Only the standard library: the bridge uses this file, too.
"""
import base64
import hashlib
import json
import os
import re
import shutil
import sqlite3
from datetime import datetime, timedelta

COPY = os.environ.get("SMART_CAMPUS_COPY") == "1"      # True only on the bridge
hooks = {"fetch": None}                # on the bridge: gets one photo out of the box
since = {"at": 0.0}                    # on the bridge: when the college computer was there last

EMPTY = {"films", "gate_seen", "gate_clothes", "incident_clothes", "seen"}      # these tables stay in the college
SECRETS = ("relay_key", "telegram_token", "wifi_password")
MOVING = ("engine_at", "engine_speed", "engine_text", "config_version", "copy_taken", "copy_moved", "night_done", "summary_done")      # settings that are no change of a person
KEYS = {"settings": ("key",), "incident_people": ("incident_id", "person_id"), "traffic": ("camera_id", "hour")}      # all other tables have an id
REFS = {"person_id": "people", "other_id": "people", "teacher_id": "people", "incident_id": "incidents", "user_id": "users", "camera_id": "cameras"}
FIRST = ("people", "users", "cameras", "incidents", "joins")      # in this order, because the others point to them
DAYS, LINES = 120, 3000                # entries of the gate, lines of the activity log
PHOTO = re.compile(r"people/[A-Za-z0-9_.-]{1,80}\.jpg")

# buttons that need the college computer: its cameras, its files, its loudspeaker, or the saved faces
NEEDS = {**dict.fromkeys(("emergency_now", "phone_emergency"), "The college computer is off, so no alarm can sound. Call security by phone, or 112."),
         **dict.fromkeys(("camera_test", "cameras_search", "cameras_add_found", "phones_connect", "gate_camera", "camera_edit", "gate_look"), "Cameras can be connected only while the college computer is on."),
         **dict.fromkeys(("gate_face", "gate_photo", "gate_photo_check", "phone_face"), "Faces can be saved only while the college computer is on."),
         **dict.fromkeys(("recordings_delete", "recordings_clip", "incident_evidence", "storage_free"), "Videos and files are on the college computer. This works while it is on."),
         **dict.fromkeys(("system_action", "telegram", "incident_report"), "This works only while the college computer is on.")}
FACE = "Your face can be compared only while the college computer is on. Try again in the college hours, or use the phone where your ID is."


def fetch(name):
    """The bridge has only the photos somebody looks at."""
    if hooks["fetch"] and name:
        hooks["fetch"](name)


def tables(db, where="main"):
    return [r[0] for r in db.execute(f"SELECT name FROM {where}.sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' AND name != 'touched_' ORDER BY name")]


def columns(db, table):
    return [r[1] for r in db.execute(f"PRAGMA table_info([{table}])")]


def key_of(table):
    return KEYS.get(table, ("id",))


# ---------------------------------------------------------------- the college computer: make the copy
def pack(source, target):
    """A small database without everything that must stay in the college. -> SHA-256 of the file: the same as last time = nothing has changed."""
    for end in ("", "-journal"):
        if os.path.exists(target + end):
            os.remove(target + end)
    db = sqlite3.connect(target, timeout=15, isolation_level=None)
    try:
        db.execute("PRAGMA journal_mode = OFF")
        db.execute("ATTACH ? AS full", (source,))
        db.execute("BEGIN")                                       # one moment of the big database, also while the engine writes
        for (text,) in db.execute("SELECT sql FROM full.sqlite_master WHERE type = 'table' AND sql IS NOT NULL AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall():
            db.execute(text)
        border = (datetime.now() - timedelta(days=DAYS)).strftime("%Y-%m-%d")
        only = {"gate_log": f"WHERE at >= '{border}'", "activity": f"WHERE id > (SELECT COALESCE(MAX(id), 0) - {LINES} FROM full.activity)",
                "settings": "WHERE key NOT IN ({})".format(", ".join(f"'{k}'" for k in SECRETS + ("copy_taken", "copy_moved"))), "joins": "WHERE state != 'given' OR answered_at >= date('now', '-2 days')"}
        for table in tables(db, "full"):
            if table not in EMPTY:
                names = ", ".join(f"[{c}]" for c in columns(db, table))
                db.execute(f"INSERT INTO main.[{table}] ({names}) SELECT {names} FROM full.[{table}] {only.get(table, '')} ORDER BY rowid")
        db.execute("DELETE FROM main.sqlite_sequence")
        db.execute("INSERT INTO main.sqlite_sequence SELECT * FROM full.sqlite_sequence WHERE name NOT IN ({}) ORDER BY name".format(", ".join(f"'{t}'" for t in EMPTY)))
        db.execute("UPDATE faces SET look = x''")                 # that a face is saved is known, the numbers are not
        db.execute("UPDATE faces_waiting SET look = x''")
        db.execute("UPDATE joins SET look = NULL, own_key = CASE WHEN own_key IS NULL THEN NULL ELSE 'college' END")
        db.execute("UPDATE people SET own_key = CASE WHEN own_key IS NULL THEN NULL ELSE 'college' END")
        for number, link in db.execute("SELECT id, link FROM cameras").fetchall():
            db.execute("UPDATE cameras SET link = ? WHERE id = ?", (link if str(link).isdigit() else "camera in the college", number))
        db.execute("UPDATE cameras SET status = 'off', fps = 0, persons = 0, no_entry = 0, blurred = 0, seen_at = NULL")
        db.execute("UPDATE incidents SET clip = NULL")
        db.execute("DELETE FROM devices WHERE active = 0")
        db.execute("UPDATE phones SET used_at = SUBSTR(used_at, 1, 10)")
        db.execute("UPDATE settings SET value = '0' WHERE key IN ('engine_at', 'engine_speed', 'config_version')")
        for (text,) in db.execute("SELECT sql FROM full.sqlite_master WHERE type = 'index' AND sql IS NOT NULL ORDER BY name").fetchall():
            db.execute(text)
        db.execute("COMMIT")
        db.execute("DETACH full")
    finally:
        db.close()
    with open(target, "rb") as file:
        return hashlib.sha256(file.read()).hexdigest()


def pictures(target):
    """The photos the copy needs, the most important ones first: people, registrations that wait, snapshots of incidents. Never a clip."""
    db = sqlite3.connect(target)
    try:
        rows = db.execute("SELECT photo FROM joins WHERE photo IS NOT NULL AND state = 'asked' UNION ALL SELECT photo FROM people WHERE photo IS NOT NULL "
                          "UNION ALL SELECT * FROM (SELECT snapshot FROM incidents WHERE snapshot IS NOT NULL ORDER BY id DESC LIMIT 400) "
                          "UNION ALL SELECT * FROM (SELECT photo FROM notes WHERE photo IS NOT NULL ORDER BY id DESC LIMIT 200)").fetchall()
    finally:
        db.close()
    return list(dict.fromkeys(r[0].replace("\\", "/") for r in rows))


# ---------------------------------------------------------------- the bridge: open the copy, note the changes
def watch(path, base):
    """`path` is the open copy. From now on every change is noted, `base` is how it was before."""
    db = sqlite3.connect(path, timeout=15, isolation_level=None)
    try:
        for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'trigger' AND name LIKE 'touch\\_%' ESCAPE '\\'").fetchall():
            db.execute(f"DROP TRIGGER [{name}]")
        db.execute("DROP TABLE IF EXISTS touched_")
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        shutil.copyfile(path, base)
        db.execute("CREATE TABLE touched_ (tab TEXT NOT NULL, key TEXT NOT NULL, PRIMARY KEY (tab, key))")
        for table in tables(db):
            if table in EMPTY:
                continue
            for when, sides in (("INSERT", ("NEW",)), ("UPDATE", ("OLD", "NEW")), ("DELETE", ("OLD",))):
                keys = (" || '|' || ".join(f"{side}.[{k}]" for k in key_of(table)) for side in sides)
                # not "INSERT OR IGNORE": inside a trigger the rule of the outer statement counts, and an upsert would fail
                body = " ".join(f"INSERT INTO touched_ SELECT '{table}', {key} WHERE NOT EXISTS (SELECT 1 FROM touched_ WHERE tab = '{table}' AND key = CAST({key} AS TEXT));" for key in keys)
                db.execute(f"CREATE TRIGGER [touch_{table}_{when}] AFTER {when} ON [{table}] BEGIN {body} END")
    finally:
        db.close()


def plain(value):
    return {"b64": base64.b64encode(value).decode()} if isinstance(value, bytes) else value


def value_of(value):
    return base64.b64decode(value["b64"]) if isinstance(value, dict) else value


def changes(path, base):
    """What is different from `base`, as a list: add = a new row, set = the changed columns, del = a deleted row."""
    now, old = sqlite3.connect(path, timeout=15), sqlite3.connect(f"file:{base.replace(os.sep, '/')}?mode=ro&immutable=1", uri=True)
    result = []
    try:
        now.execute("BEGIN")
        names = {t: columns(now, t) for t in tables(now)}
        touched = sorted(now.execute("SELECT tab, key FROM touched_").fetchall(), key=lambda r: (FIRST.index(r[0]) if r[0] in FIRST else 9, r[0], int(r[1]) if r[1].isdigit() else 0, r[1]))
        for table, key in touched:
            where = " AND ".join(f"[{k}] = ?" for k in key_of(table))
            parts = [key] if len(key_of(table)) == 1 else key.split("|", 1)
            if table == "settings" and key in MOVING:
                continue
            query = f"SELECT {', '.join(f'[{c}]' for c in names[table])} FROM [{table}] WHERE {where}"
            new, was = now.execute(query, parts).fetchone(), old.execute(query, parts).fetchone()
            if new == was:
                continue
            if new is None:
                result.append({"t": table, "op": "del", "key": parts})
            elif was is None:
                result.append({"t": table, "op": "add", "key": parts, "row": {c: plain(v) for c, v in zip(names[table], new)}})
            else:
                result.append({"t": table, "op": "set", "key": parts, "row": {c: plain(v) for c, v, w in zip(names[table], new, was) if v != w}})
    finally:
        now.close()
        old.close()
    return result


def replay(path, batch):
    """The bridge has started again: its own changes once more into the copy. The numbers are free, so nothing moves."""
    db = sqlite3.connect(path, timeout=15)
    try:
        for c in batch:
            write(db, c, c["key"], {k: value_of(v) for k, v in c.get("row", {}).items()})
        db.commit()
    finally:
        db.close()


def write(db, change, key, row):
    table, where = change["t"], " AND ".join(f"[{k}] = ?" for k in key_of(change["t"]))
    if change["op"] == "del":
        db.execute(f"DELETE FROM [{table}] WHERE {where}", key)
    elif change["op"] == "set" and table != "settings":
        if row:
            db.execute(f"UPDATE [{table}] SET {', '.join(f'[{c}] = ?' for c in row)} WHERE {where}", (*row.values(), *key))
    else:
        row = {**row, "key": key[0]} if table == "settings" else row
        return db.execute(f"INSERT {'OR REPLACE ' if table == 'settings' else ''}INTO [{table}] ({', '.join(f'[{c}]' for c in row)}) VALUES ({', '.join('?' * len(row))})", tuple(row.values())).lastrowid
    return None


# ---------------------------------------------------------------- the college computer: take the changes
def take(db, number, batch, photos):
    """Writes one batch into the database of the college. -> how many changes. The caller has saved the photos: {name in the copy: name here}.
    Batches come in order, and the number of the last one is saved in the same moment as its changes. So a batch is never written twice."""
    import numpy as np

    import activity
    import database
    import enroll
    import gate

    if int(database.get_setting(db, "copy_taken") or 0) >= number:
        return 0
    moved = {tuple(k.split("|", 1)): v for k, v in (database.get_setting(db, "copy_moved") or {}).items()}      # a number was used here in the meantime: people|12 -> 15
    have = {t: set(columns(db, t)) for t in tables(db)}
    old_photos, twice = [], []

    def here(table, value):
        return moved.get((table, str(value)), value)

    def number_of(table, key):
        return [here(REFS.get(k, table if k == "id" else ""), v) for k, v in zip(key_of(table), key)]

    def saved_look(person, there):
        """The copy knows only that there is a face. Its numbers never left this computer: they wait in one of these two tables."""
        found = db.execute("SELECT look FROM faces_waiting WHERE person_id = ? AND LENGTH(look) > 0 ORDER BY id DESC LIMIT 1", (person,)).fetchone() or \
            db.execute("SELECT look FROM joins WHERE id = ? AND LENGTH(look) > 0", (here("joins", given.get(there, 0)),)).fetchone()
        return found[0] if found else None

    batch = [c for c in batch if c["t"] in have and c["t"] not in EMPTY and not (c["t"] == "settings" and c["key"][0] in SECRETS[:1] + MOVING)]
    given = {c["row"]["person_id"]: c["key"][0] for c in batch if c["t"] == "joins" and c.get("row", {}).get("person_id")}      # person -> registration that was confirmed in the internet
    done = 0
    for op in ("add", "set", "del"):
        for c in (c for c in batch if c["op"] == op):
            table = c["t"]
            row = {k: value_of(v) for k, v in c.get("row", {}).items() if k in have[table]}
            for column, other in REFS.items():
                if row.get(column) is not None:
                    row[column] = here(other, row[column])
            if row.get("photo"):
                row["photo"] = photos.get(row["photo"], row["photo"])
            key = number_of(table, c["key"])
            try:
                if op == "add":
                    if table == "people" and db.execute("SELECT 1 FROM people WHERE code = ?", (row["code"],)).fetchone():
                        row["code"] = gate.new_code(db, row["kind"])
                    if "id" in row and db.execute(f"SELECT 1 FROM [{table}] WHERE id = ?", (row["id"],)).fetchone():
                        row.pop("id")
                    if table in ("faces", "faces_waiting"):
                        look = row["look"] or saved_look(row["person_id"], c["row"]["person_id"])
                        if not look:
                            continue
                        owner = enroll.owner(db, np.frombuffer(look, np.float32))
                        if owner and owner != row["person_id"]:
                            twice.append((row["person_id"], owner))
                        row["look"] = look
                    new = write(db, c, key, row)
                    if "id" in have[table] and str(new) != str(c["key"][0]):
                        moved[(table, str(c["key"][0]))] = new
                else:
                    if table in ("people", "joins") and ("photo" in row or op == "del"):
                        was = db.execute(f"SELECT photo FROM [{table}] WHERE id = ?", key).fetchone()
                        old_photos += [was[0]] if was and was[0] and was[0] != row.get("photo") else []
                    if op == "del" and table == "incidents":
                        database.delete_incident(db, int(key[0]))
                    if op == "del" and table == "people":
                        for other in ("faces", "faces_waiting", "seen", "gate_seen", "gate_clothes"):
                            db.execute(f"DELETE FROM {other} WHERE person_id = ?", key)
                    write(db, c, key, row)
                done += 1
            except sqlite3.IntegrityError:                        # the same red mark, teacher or account was made here, too: this one stays
                continue
    db.execute("UPDATE joins SET look = NULL WHERE state != 'asked'")
    for person, owner in twice:
        new, first = (db.execute("SELECT name, code FROM people WHERE id = ?", (p,)).fetchone() for p in (person, owner))
        if new and first:
            db.execute("UPDATE people SET active = 0 WHERE id = ?", (person,))
            db.execute("DELETE FROM faces WHERE person_id = ?", (person,))
            activity.add(db, "Smart Campus", "People", f"{new[0]} ({new[1]}) is blocked: this face has an ID already, {first[0]} ({first[1]}). It registered while the college computer was off.", warn=True)
    if done:
        activity.add(db, "Smart Campus", "System", f"{done} change{'' if done == 1 else 's'} from the internet, made while this computer was off.")
        database.bump(db)
    database.set_setting(db, "copy_taken", number)
    database.set_setting(db, "copy_moved", {f"{t}|{k}": v for (t, k), v in moved.items()})
    db.commit()
    for photo in old_photos:
        if PHOTO.fullmatch(photo) and not db.execute("SELECT 1 FROM people WHERE photo = ? UNION ALL SELECT 1 FROM joins WHERE photo = ?", (photo, photo)).fetchone():
            try:
                os.remove(os.path.join(database.MEDIA_DIR, photo))
            except OSError:
                pass
    return done


def settled(db):
    """The bridge knows that everything was taken: the numbers of the copy are the numbers of the college again."""
    import database
    if database.get_setting(db, "copy_moved"):
        database.set_setting(db, "copy_moved", {})
        db.commit()


# ---------------------------------------------------------------- the program itself
def code(folder):
    """The files of the website as a ZIP, for the bridge: the copy always runs the same version. -> (bytes, SHA-256)"""
    import io
    import zipfile
    names = [n for n in sorted(os.listdir(folder)) if n.endswith(".py")]
    for top in ("templates", "static"):
        for base, _, files in sorted(os.walk(os.path.join(folder, top))):
            names += [os.path.relpath(os.path.join(base, f), folder).replace(os.sep, "/") for f in sorted(files)]
    out, times = io.BytesIO(), {}
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as pack_:
        for name in names:
            times[name] = os.path.getmtime(os.path.join(folder, name))
            with open(os.path.join(folder, name), "rb") as file:
                pack_.writestr(zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0)), file.read(), zipfile.ZIP_DEFLATED)
        pack_.writestr(zipfile.ZipInfo("times.json", (2026, 1, 1, 0, 0, 0)), json.dumps(times, sort_keys=True))      # static_url() has the time in the address: both must have the same
    data = out.getvalue()
    return data, hashlib.sha256(data).hexdigest()


def day_text():
    """For the note on every page of the copy: since when the college computer is off."""
    if not since["at"]:
        return ""
    at = datetime.fromtimestamp(since["at"])
    return f"since {at:%H:%M}" if at.date() == datetime.now().date() else f"since {at.day} {at:%b}, {at:%H:%M}"
