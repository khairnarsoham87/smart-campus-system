"""
evidence.py - one ZIP file with everything about an incident, for the principal or the police.

report.html   what, where, when, who reviewed it, the whole history (opens in every browser, also without this system)
clip.mp4, snapshot.jpg, picture-1.jpg ...   exactly the saved files
SHA256.txt    a fingerprint of every file: when one bit of a file is changed later, the fingerprint is another one
Who saved it and when is written into the history of the incident.
"""
import hashlib
import io
import os
import zipfile
from datetime import datetime

import database


def pack(row, notes, render):
    """(bytes of the ZIP, fingerprint of the first file: the clip, or the report when there are no files)"""
    files, wanted = [], [("clip.mp4", row["clip"]), ("snapshot.jpg", row["snapshot"])]
    wanted += [(f"picture-{i}.jpg", n["photo"]) for i, n in enumerate([n for n in notes if n["photo"]], 1)]
    for name, path in wanted:
        if not path:
            continue
        try:
            with open(os.path.join(database.MEDIA_DIR, path), "rb") as file:
                files.append((name, file.read()))
        except OSError:                                            # deleted after the number of days in Settings
            continue
    prints = [(name, hashlib.sha256(data).hexdigest(), len(data)) for name, data in files]
    page = render(prints).encode("utf-8")
    prints.append(("report.html", hashlib.sha256(page).hexdigest(), len(page)))
    box = io.BytesIO()
    with zipfile.ZipFile(box, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr("report.html", page)
        for name, data in files:
            archive.writestr(name, data)
        archive.writestr("SHA256.txt", "".join(f"{code} *{name}\r\n" for name, code, _ in prints))
    return box.getvalue(), prints[0][1]


def register(app, db, find_incident):
    from flask import g, render_template, request, send_file

    @app.post("/incidents/<int:number_>/evidence")
    def incident_evidence(number_):
        row = find_incident(number_)
        notes = db().execute("SELECT * FROM notes WHERE incident_id = ? ORDER BY id", (number_,)).fetchall()
        why, now = " ".join(request.form.get("why", "").split())[:120], datetime.now().strftime(database.TIME_FORMAT)
        data, code = pack(row, notes, lambda prints: render_template("evidence.html", row=row, notes=notes, prints=prints, why=why, now=now))
        database.add_note(db(), number_, g.user["name"], "Saved the evidence file" + (f" for: {why}" if why else "") + f". Fingerprint {code[:16]}.")
        db().commit()
        return send_file(io.BytesIO(data), mimetype="application/zip", as_attachment=True, download_name=f"incident-{number_}-{row['started_at'][:10]}.zip")
