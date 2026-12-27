"""
storage.py - how much space snapshots and clips need, and how to make space again.

Three rules: an incident that is still active is never touched. Confirmed incidents are evidence and stay, only one by one they can be deleted.
"Delete files" removes snapshot and clip, the record (what, where, when, who reviewed it) stays for the reports.
"""
import os
import shutil
from datetime import datetime, timedelta

import database
import recorder

KEEP_COPIES = 7
TIDY = "state = 'ended' AND review != 'Real'"


def folder_sizes():
    """{incident number: (bytes of the clip, bytes of the pictures)}"""
    result, root = {}, os.path.join(database.MEDIA_DIR, "incidents")
    if not os.path.isdir(root):
        return result
    for folder in os.scandir(root):
        if folder.is_dir() and folder.name.isdigit():
            clip = pictures = 0
            try:
                for file in os.scandir(folder.path):
                    size = file.stat().st_size
                    if file.name.endswith(".mp4"):
                        clip += size
                    else:
                        pictures += size
            except OSError:
                pass                                              # deleted at this moment
            result[int(folder.name)] = (clip, pictures)
    return result


def drop_files(db, number):
    shutil.rmtree(os.path.join(database.MEDIA_DIR, "incidents", str(int(number))), ignore_errors=True)
    db.execute("UPDATE incidents SET snapshot = NULL, clip = NULL WHERE id = ?", (number,))
    db.execute("UPDATE notes SET photo = NULL WHERE incident_id = ?", (number,))


def many(db, numbers, action):
    """Many incidents one after the other. Short transactions, so the AI engine can write in between."""
    for i, number in enumerate(numbers):
        action(db, number)
        if i % 20 == 19:
            db.commit()
    db.commit()
    return len(numbers)


def limit(db, gigabytes):
    """Too much is stored: the oldest files go first. Called by the engine once an hour."""
    known = {r["id"] for r in db.execute("SELECT id FROM incidents")}
    sizes = {k: v for k, v in folder_sizes().items() if k in known}
    extra = sum(a + b for a, b in sizes.values()) - gigabytes * 1024 ** 3
    if extra <= 0:
        return 0
    chosen = []
    for row in db.execute(f"SELECT id FROM incidents WHERE {TIDY} AND (snapshot IS NOT NULL OR clip IS NOT NULL) ORDER BY id"):
        if extra <= 0:
            break
        chosen.append(row["id"])
        extra -= sum(sizes.get(row["id"], (0, 0)))
    return many(db, chosen, drop_files)


def backup():
    """A copy of the database (register, entries, incidents) once a day, for the case that the file breaks. The last 7 stay.
    So a deleted person or face is gone from the copies after 7 days."""
    folder, name = os.path.join(database.DATA_DIR, "backup"), f"campus-{datetime.now():%Y-%m-%d}.db"
    path = os.path.join(folder, name)
    if os.path.exists(path):
        return False
    os.makedirs(folder, exist_ok=True)
    if os.path.exists(path + ".part"):
        os.remove(path + ".part")
    db = database.connect()
    db.execute("VACUUM INTO ?", (path + ".part",))
    db.close()
    os.replace(path + ".part", path)
    for old in sorted(n for n in os.listdir(folder) if n.startswith("campus-") and n.endswith(".db"))[:-KEEP_COPIES]:
        os.remove(os.path.join(folder, old))
    return True


def last_backup():
    try:
        names = sorted(n for n in os.listdir(os.path.join(database.DATA_DIR, "backup")) if n.endswith(".db"))
    except OSError:
        names = []
    return names[-1][7:17] if names else None


def overview(db, days):
    sizes = folder_sizes()
    border = (datetime.now() - timedelta(days=days)).strftime(database.TIME_FORMAT)
    rows = db.execute("SELECT id, review, is_test, state, started_at, snapshot IS NOT NULL OR clip IS NOT NULL AS files FROM incidents").fetchall()
    weigh = lambda chosen: {"count": len(chosen), "bytes": sum(sum(sizes.get(r["id"], (0, 0))) for r in chosen)}
    free = [r for r in rows if r["state"] == "ended" and r["review"] != "Real"]
    return {"clips": sum(a for a, _ in sizes.values()), "pictures": sum(b for _, b in sizes.values()), "incidents": len(rows),
            "test": weigh([r for r in rows if r["is_test"] and r["state"] == "ended"]),
            "false": weigh([r for r in free if r["review"] == "False alarm" and r["files"]]),
            "old": weigh([r for r in free if r["started_at"] < border and r["files"]]),
            "real": weigh([r for r in rows if r["review"] == "Real" and not r["is_test"]])}


def register(app, db, admin, answer, setting, number, incident_filter):
    from flask import abort, g, render_template, request, url_for

    @app.get("/storage")
    @admin
    def storage():
        days = number(request.args.get("days"), 1, 365, 30)
        return render_template("storage.html", days=days, use=overview(db(), days), tape=recorder.used(db()), tape_most=setting("record_gb"), tape_days=setting("record_days"), copy=last_backup(), limit=setting("max_gb"), keep=setting("keep_days"),
                               free=shutil.disk_usage(database.DATA_DIR).free)

    @app.post("/storage/free")
    @admin
    def storage_free():
        what, days = request.form.get("what"), number(request.form.get("days"), 1, 365, 30)
        border = (datetime.now() - timedelta(days=days)).strftime(database.TIME_FORMAT)
        where, values = {"test": ("is_test = 1 AND state = 'ended'", ()), "false": (f"{TIDY} AND review = 'False alarm' AND (snapshot IS NOT NULL OR clip IS NOT NULL)", ()),
                         "old": (f"{TIDY} AND started_at < ? AND (snapshot IS NOT NULL OR clip IS NOT NULL)", (border,))}.get(what) or abort(404)
        chosen = [r["id"] for r in db().execute(f"SELECT id FROM incidents WHERE {where}", values)]
        done = many(db(), chosen, database.delete_incident if what == "test" else drop_files)
        text = f"{done} test incident{'s' if done != 1 else ''} deleted." if what == "test" else f"Files of {done} incident{'s' if done != 1 else ''} deleted. The records stay."
        return answer(True, text, url_for("storage"))

    @app.post("/incidents/many")
    def incidents_many():
        """The bar under the incident list: work on all selected rows, or on everything that matches the filters."""
        action = request.form.get("action")
        if action not in ("false", "files", "delete"):
            abort(404)
        if action != "false" and g.user["role"] != "admin":
            return answer(False, "Only an administrator can delete.", url_for("incidents"))
        if request.form.get("all") == "1":
            where, values, _ = incident_filter(request.form)
            rows = db().execute(f"SELECT id, state, review FROM incidents WHERE {where}", values).fetchall()
        else:
            ids = [i for i in request.form.getlist("id", type=int)][:500]
            rows = db().execute(f"SELECT id, state, review FROM incidents WHERE id IN ({','.join('?' * len(ids))})", ids).fetchall()
        if not rows:
            return answer(False, "Select at least one incident.", url_for("incidents"))
        kept = [r for r in rows if r["review"] == "Real" or action != "false" and r["state"] == "active"]
        chosen = [r["id"] for r in rows if r not in kept]
        if action == "false":
            who = g.user["name"]

            def mark(d, i):
                if d.execute("UPDATE incidents SET review = 'False alarm', reviewed_by = ? WHERE id = ? AND review != 'False alarm'", (who, i)).rowcount:
                    database.add_note(d, i, who, "Marked as False alarm.")
            many(db(), chosen, mark)
        else:
            many(db(), chosen, drop_files if action == "files" else database.delete_incident)
        done = len(chosen)
        things = f"{done} incident{'s' if done != 1 else ''}"
        text = {"false": f"{things} marked as false alarm.", "files": f"Snapshots and clips of {things} deleted. The records stay.", "delete": f"{things} deleted."}[action]
        if kept:
            text += f" {len(kept)} confirmed or active {'ones were' if len(kept) != 1 else 'one was'} kept."
        return answer(True, text, url_for("incidents"))
