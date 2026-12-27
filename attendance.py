"""
attendance.py - who came today, who did not, and where a person was seen last.

Nothing is asked twice: the entries of the main gate (gate_log) are the attendance. First entry of the day = came, last exit = left.
Who was inside without an entry counts as present too, but in red and with the reason (marks.py), until an administrator allows it: then yellow.
Who did not come is green with permission to stay at home (permission.py) and blue without asking. Soham's colours, 25 Dec. Every colour has a word.
Every group of people has an own tab. Every list is in the order of the classes and inside a class in the order of the roll numbers.
"Seen by cameras" comes from the table "seen": only people known by card or face, never by clothes. It is kept for 7 days.
"""
import csv
import io
import re
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import classes
import database
import leave
import marks
import rules as rulebook
import strangers

PAGE_SIZE = 50
MOST_ROWS = 300               # people on the page of the month; the file has all
MOST_DAYS = 62                # the monthly register: at most two months in one file

# one row per person: first and last entry, last exit. The computer writes an "exit" at night for everybody, that is not a real exit
DAY = f"""(SELECT person_id, MIN(CASE WHEN direction = 'in' THEN at END) AS first_in, MIN(CASE WHEN direction = 'in' AND how != 'mark' THEN at END) AS gate_in, MAX(CASE WHEN direction = 'in' THEN at END) AS last_in,
          MAX(CASE WHEN direction = 'out' AND how != 'night' THEN at END) AS last_out FROM {marks.CAME} WHERE at >= ? AND at < ? GROUP BY person_id)"""
ORDER = "CASE p.kind " + " ".join(f"WHEN '{k}' THEN {i}" for i, k in enumerate(classes.GROUPS)) + " ELSE 9 END, p.branch = '', p.branch, p.course, p.year, p.team, roll_key(p.number), p.name"


# what a person is on one day -> (word, letter in the month register, icon)
STATES = {"came": ("Came", "P", "check"), "allowed": ("Came without an entry, allowed", "Y", "check"), "red": ("Red mark", "R", "incident"),
          "home": ("Absent with permission", "H", "calendar"), "away": ("Absent without asking", "A", "cross"), "closed": ("No entries on this day", "", "clock")}
LETTERS = {"P": "Came", "L": "Came late", "Y": "Came without an entry, allowed by the office", "R": "Red mark, for example inside without an entry", "H": "Absent with permission", "A": "Absent without asking"}


def next_month(day):
    """The first day of the month after this day."""
    return (day.replace(day=28) + timedelta(days=4)).replace(day=1)


def state_sql(day):
    """One of STATES for every person p on this day. day comes from a date, never from the address."""
    marked = "p.id IN (SELECT person_id FROM red_marks WHERE day = '{}' AND kind {} 'ok')"
    return (f"CASE WHEN {marked.format(day, '!=')} THEN 'red' WHEN {marked.format(day, '=')} THEN 'allowed' WHEN d.first_in IS NOT NULL THEN 'came' "
            f"WHEN p.id IN (SELECT person_id FROM absences WHERE state = 'given' AND from_day <= '{day}' AND to_day >= '{day}') THEN 'home' ELSE 'away' END")


def known(db, day):
    """Everything about this day besides the entries: red marks, allowed ones, permissions to stay at home, exits, and if the college was open."""
    red, allowed, home, out = {}, {}, {}, {}
    for r in db.execute("SELECT m.*, o.name AS other_name, o.code AS other_code FROM red_marks m LEFT JOIN people o ON o.id = m.other_id WHERE m.day = ? ORDER BY m.at", (str(day),)):
        if r["kind"] == "ok":
            allowed[r["person_id"]] = dict(r)
        else:
            red.setdefault(r["person_id"], []).append(dict(r, text=marks.TEXT[r["kind"]]))
    for r in db.execute("SELECT * FROM absences WHERE from_day <= ? AND to_day >= ? ORDER BY state = 'given', id", (str(day), str(day))):
        home[r["person_id"]] = dict(r)
    for r in db.execute("SELECT person_id, how, by_user, at FROM gate_log WHERE direction = 'out' AND how IN ('allowed', 'nopass') AND at >= ? AND at < ? ORDER BY id", (str(day), str(day + timedelta(days=1)))):
        out[r["person_id"]] = f"allowed by {r['by_user']}" if r["how"] == "allowed" else "without permission"
    came = db.execute("SELECT 1 FROM " + marks.CAME + " WHERE direction = 'in' AND at >= ? AND at < ? LIMIT 1", (str(day), str(day + timedelta(days=1)))).fetchone()
    return SimpleNamespace(red=red, allowed=allowed, home=home, out=out, open=came is not None)


def left(row, today):
    """-> what stands in the column "Left" """
    if not row["first_in"]:
        return ""
    if row["last_out"] and row["last_out"] >= row["last_in"]:
        return row["last_out"][11:16]
    return "Inside" if today else "No exit"


def note(row, seen):
    """One sentence below the state: who allowed it, and the reason."""
    if row["state"] == "allowed":
        mark = seen.allowed[row["id"]]
        return f"Allowed by {mark['cleared_by']}" + (f": {mark['reason']}" if mark["reason"] else "")
    home = seen.home.get(row["id"])
    if row["state"] == "home":
        return f"{home['reason']}, allowed by {home['by_user']}"
    if row["state"] == "away" and home:
        return f"Asked {home['teacher'] or 'the office'}, no answer yet" if home["state"] == "asked" else f"Asked, but {home['by_user']} refused it"
    return ""


def dressed(row, day, seen):
    """A row of the query below with everything the pages show."""
    row = dict(row)
    if row["state"] == "away" and not seen.open:
        row["state"] = "closed"
    row.update(red=seen.red.get(row["id"], []), left=left(row, day == date.today()))
    return dict(row, note=note(row, seen), out=seen.out.get(row["id"], "") if ":" in row["left"] else "")


def listed(db, day, where="1", values=(), more="", limit=-1, offset=0):
    """The people of one day with their state -> (rows, known(day)). where and more are written by us, values come from the user."""
    seen = known(db, day)
    rows = db.execute(f"SELECT * FROM (SELECT p.*, d.first_in, d.gate_in, d.last_in, d.last_out, {state_sql(day)} AS state FROM people p LEFT JOIN {DAY} d ON d.person_id = p.id "
                      f"WHERE (d.first_in IS NOT NULL OR (p.active = 1 AND p.kind != 'visitor' AND p.created_at < ?)) AND {where}) p WHERE 1 {more} ORDER BY {ORDER} LIMIT ? OFFSET ?",
                      (str(day), str(day + timedelta(days=1)), str(day + timedelta(days=1)), *values, limit, offset)).fetchall()
    return [dressed(r, day, seen) for r in rows], seen


def counted(rows):
    """{state: how many}"""
    found = {}
    for r in rows:
        found[r["state"]] = found.get(r["state"], 0) + 1
    return found


def safe(value):
    """A text like =1+1 must not run as a formula in Excel."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def sheet(name, rows):
    from flask import Response
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerows([safe(v) for v in row] for row in rows)
    return Response("\ufeff" + out.getvalue(), mimetype="text/csv", headers={"Content-Disposition": f'attachment; filename="{name}.csv"'})


def register(app, db, admin, answer, setting, number, kinds, how):
    from flask import abort, g, render_template, request, url_for

    import permission

    def chosen(name="day", default=None):
        try:
            day = date.fromisoformat(request.args.get(name, ""))
        except ValueError:
            day = default or date.today()
        return min(day, date.today())

    def limit():
        """"09:15" or "" when nobody is late."""
        return setting("late_after") if rulebook.is_time(setting("late_after")) else ""

    def late(first_in, kind):
        """Minutes after the time in Settings, 0 = in time."""
        if not first_in or not limit() or kind == "visitor":
            return 0
        came, border = (int(t[:2]) * 60 + int(t[3:5]) for t in (first_in[11:16], limit()))
        return max(0, came - border)

    def day_query():
        """The filters of the page -> day, where, values, the filters in use, and the part of the SQL for "Show"."""
        day = chosen()
        kind, text, place = request.args.get("kind"), request.args.get("find", "").strip()[:60], classes.chosen(request.args)
        kind, show = kind if kind in kinds else "", request.args.get("show", "")
        shows = {"came": " AND first_in IS NOT NULL", "absent": " AND first_in IS NULL", "late": f" AND kind != 'visitor' AND SUBSTR(first_in, 12, 5) > '{limit() or '99'}'",
                 "gate": " AND state = 'came'", **{k: f" AND state = '{k}'" for k in ("allowed", "red", "home", "away")}}
        where, values = ["1"], []
        for part, value in zip(*classes.where(place | ({"kind": kind} if kind else {}))):
            where.append(part)
            values.append(value)
        if text:
            where.append("(p.name LIKE ? OR p.code LIKE ? OR p.number LIKE ? OR p.team LIKE ? OR p.post LIKE ?)")
            values += [f"%{text}%"] * 5
        filters = {"day": str(day), "kind": kind, **place, "find": text, "show": show if show in shows else ""}
        return day, " AND ".join(where), values, {k: v for k, v in filters.items() if v}, shows.get(show, "")

    def count_red(day):
        """How many people are on the list Without permission: numbers without a name, and people from the register."""
        return db().execute("SELECT (SELECT COUNT(DISTINCT number) FROM no_entry WHERE from_at >= ? AND from_at < ? AND person_id IS NULL AND cleared IS NULL) + "
                            "(SELECT COUNT(DISTINCT person_id) FROM red_marks WHERE day = ? AND kind != 'ok')", (str(day), str(day + timedelta(days=1)), str(day))).fetchone()[0]

    @app.get("/attendance/without")
    def without_permission():
        """Soham's wish of 25 Dec: an own list of everybody who was inside without permission, or used the ID of somebody else. Shown, without an alarm."""
        day = chosen()
        found, seen = strangers.rows(db(), str(day)), known(db(), day)
        by_name = seen.red
        faces_ = [dict(m, person=db().execute("SELECT * FROM people WHERE id = ?", (who,)).fetchone()) for who, rows in by_name.items() for m in rows if m["kind"] == "face"]
        listed = {o["person"]["id"] for o in found if o["person"]}
        older = [dict(m, person=db().execute("SELECT * FROM people WHERE id = ?", (who,)).fetchone()) for who, rows in by_name.items() if who not in listed for m in rows if m["kind"] in ("inside", "stayed")]
        others = [dict(m, person=db().execute("SELECT * FROM people WHERE id = ?", (who,)).fetchone()) for who, rows in by_name.items() for m in rows if m["kind"] in ("left", "hidden", "missing")]
        allowed = [dict(m, person=db().execute("SELECT * FROM people WHERE id = ?", (who,)).fetchone()) for who, m in seen.allowed.items()]
        return render_template("_without.html" if request.args.get("part") else "without.html", day=day, today=date.today(), before=day - timedelta(days=1), after=day + timedelta(days=1), found=found,
                               wrong=[f for f in faces_ if f["person"]], older=[o for o in older if o["person"]], others=[o for o in others if o["person"]], allowed=[o for o in allowed if o["person"]], known=by_name, total=count_red(day), gate_used=strangers.gate_used(db()), kept=(date.today() - day).days <= database.SEEN_DAYS)

    @app.post("/attendance/without/fine")
    def mark_fine():
        """Security asked the person and it is fine. The number is taken off the list; the red mark of somebody from the register only by an administrator."""
        day, number_ = chosen_form(), request.form.get("number", "")
        where = url_for("without_permission", day=day)
        if number_.isdigit():
            row = db().execute("SELECT MAX(person_id) AS who FROM no_entry WHERE number = ? AND from_at >= ? AND from_at < ?", (int(number_), str(day), str(day + timedelta(days=1)))).fetchone()
            if row["who"] and g.user["role"] != "admin":
                return answer(False, "Only an administrator can remove a red mark from the attendance.", where)
            db().execute("UPDATE no_entry SET cleared = 0 WHERE number = ? AND from_at >= ? AND from_at < ?", (int(number_), str(day), str(day + timedelta(days=1))))
            if row["who"]:
                marks.fine(db(), row["who"], str(day), g.user["name"])
            db().commit()
            return answer(True, f"Number {number_} of {day} is marked as fine.", where)
        if g.user["role"] != "admin":
            return answer(False, "Only an administrator can remove a red mark from the attendance.", where)
        person = db().execute("SELECT * FROM people WHERE code = ?", (request.form.get("code"),)).fetchone() or abort(404)
        marks.fine(db(), person["id"], str(day), g.user["name"])
        db().commit()
        return answer(True, f"The red mark of {person['name']} on {day} is removed.", where)

    @app.post("/attendance/without/answer")
    @admin
    def without_answer():
        """Somebody of the register was inside without an entry and tells the reason. Allow: the entry is made and the attendance is yellow. Reject: it stays red."""
        day, allowed, reason = chosen_form(), request.form.get("allow") == "1", " ".join(request.form.get("reason", "").split())[:120]
        where = url_for("without_permission", day=day)
        person = db().execute("SELECT * FROM people WHERE code = ?", (request.form.get("code"),)).fetchone() or abort(404)
        if allowed and len(reason) < 3:
            return answer(False, "Write the reason first, for example: forgot the ID card.", where)
        if not (marks.allow if allowed else marks.reject)(db(), person["id"], str(day), g.user["name"], reason):
            return answer(False, f"{person['name']} has no open mark on this day.", where)
        if not allowed:
            db().commit()
            return answer(True, f"{person['name']} is not allowed. The attendance stays red until an administrator accepts a reason.", where)
        entered = day == date.today() and person["active"] and not leave.is_inside(db(), person["id"])
        if entered:
            db().execute("INSERT INTO gate_log (person_id, direction, how, at, by_user) VALUES (?, 'in', 'office', ?, ?)", (person["id"], database.now(), g.user["name"]))
        db().execute("UPDATE no_entry SET cleared = ? WHERE person_id = ? AND cleared IS NULL AND from_at >= ? AND from_at < ?", (person["id"], person["id"], str(day), str(day + timedelta(days=1))))
        database.bump(db())
        db().commit()
        return answer(True, f"{person['name']} is allowed{' and entered now' if entered else ''}. The attendance is yellow: {reason}.", where)

    def chosen_form():
        try:
            return min(date.fromisoformat(request.form.get("day", "")), date.today())
        except ValueError:
            return date.today()

    @app.get("/attendance")
    def attendance():
        day, where, values, used, show = day_query()
        start, end = str(day), str(day + timedelta(days=1))
        everybody = f"FROM people p LEFT JOIN {DAY} d ON d.person_id = p.id WHERE (d.first_in IS NOT NULL OR (p.active = 1 AND p.kind != 'visitor' AND p.created_at < ?))"
        counts, came, slow = {}, 0, 0
        for r in db().execute(f"SELECT {state_sql(day)} AS state, COUNT(*) AS n, COUNT(d.first_in) AS came, COUNT(CASE WHEN p.kind != 'visitor' AND SUBSTR(d.first_in, 12, 5) > '{limit() or '99'}' THEN 1 END) AS slow "
                              f"{everybody} AND {where} GROUP BY 1", [start, end, end, *values]):
            counts[r["state"]], came, slow = r["n"], came + r["came"], slow + r["slow"]
        total = sum(counts.values())
        count = db().execute(f"SELECT COUNT(*) FROM (SELECT p.kind, d.first_in, {state_sql(day)} AS state {everybody} AND {where}) WHERE 1 {show}", [start, end, end, *values]).fetchone()[0]
        pages = max(1, -(-count // PAGE_SIZE))
        page = number(request.args.get("page"), 1, pages, 1)
        rows, seen = listed(db(), day, where, values, show, PAGE_SIZE, (page - 1) * PAGE_SIZE)
        # the tabs: every group with its own numbers, whatever class is chosen
        tabs = {k: {} for k in (*classes.GROUPS, "visitor")}
        for r in db().execute(f"SELECT p.kind, {state_sql(day)} AS state, COUNT(*) AS n, COUNT(d.first_in) AS came {everybody} GROUP BY 1, 2", (start, end, end)):
            tabs[r["kind"]][r["state"]] = r["n"]
            tabs[r["kind"]]["n"] = tabs[r["kind"]].get("n", 0) + r["n"]
            tabs[r["kind"]]["in"] = tabs[r["kind"]].get("in", 0) + r["came"]
        table, without = classes.overview(db().execute(f"SELECT p.kind, p.course, p.branch, p.year, COUNT(*) AS n, COUNT(d.first_in) AS came {everybody} AND p.kind = 'student' GROUP BY p.kind, p.course, p.branch, p.year",
                                                       (start, end, end)).fetchall(), setting("branches"))
        return render_template("_attendance.html" if request.args.get("part") else "attendance.html", rows=[dict(r, late=late(r["first_in"], r["kind"])) for r in rows], day=day, today=date.today(), total=total, came=came, slow=slow,
                               counts=counts, tabs=tabs, open=seen.open, STATES=STATES, red=count_red(day), limit=limit(), count=count, page=page, asks=permission.waiting_home(db()), days_text=permission.days_text, decides=lambda r: permission.decides(db(), r),
                               pages=pages, used=used, table=table, without=without, COURSES=classes.COURSES, YEARS=classes.YEARS, branches=setting("branches"), offices=classes.OFFICES, KINDS=kinds, before=day - timedelta(days=1), after=day + timedelta(days=1),
                               register=db().execute("SELECT COUNT(*) FROM people").fetchone()[0])

    def class_name():
        """The chosen class as a part of a file name."""
        return "".join("_" + re.sub(r"[^A-Za-z0-9]+", "-", str(v)) for v in classes.chosen(request.args).values())

    @app.get("/attendance.csv")
    @admin
    def attendance_csv():
        """The list of one day, with the filters of the page."""
        day, where, values, _, show = day_query()
        words = {**{k: v[0] for k, v in STATES.items()}, "came": "Present", "allowed": "Present (allowed)", "home": "Absent with permission", "away": "Absent without asking", "closed": "No entries on this day"}
        rows = [["Date", "ID", "Name", "Group", "Roll or employee number", "Course", "Branch", "Year", "Class or department", "Status", "Came", "Late by minutes", "Left", "Reason for red", "Note", "Post"]]
        for r in listed(db(), day, where, values, show)[0]:
            word = ("Present (red)" if r["first_in"] else "Absent (red)") if r["state"] == "red" else words[r["state"]]
            rows.append([day, r["code"], r["name"], kinds[r["kind"]][0], r["number"], r["course"], r["branch"], r["year"] or "", r["team"], word, (r["first_in"] or "")[11:16], late(r["first_in"], r["kind"]) or "",
                         " ".join(x for x in (r["left"], r["out"]) if x), "; ".join(f"{m['text']} {m['at'][11:16]}, {m['place']}" for m in r["red"]), r["note"], r["post"]])
        return sheet(f"attendance_{day}{class_name()}", rows)

    def month():
        """The register of a month: one row per person, one letter per day (LETTERS). Days on which nobody came (Sunday, holiday) are left out."""
        last = chosen("to")
        first = max(chosen("from", last.replace(day=1)), last - timedelta(days=MOST_DAYS - 1))
        came = {}                                                  # day -> person -> first entry
        for r in db().execute("SELECT person_id, SUBSTR(at, 1, 10) AS day, MIN(at) AS first_in FROM " + marks.CAME + " WHERE direction = 'in' AND at >= ? AND at < ? GROUP BY person_id, day",
                              (str(first), str(last + timedelta(days=1)))):
            came.setdefault(r["day"], {})[r["person_id"]] = r["first_in"]
        days, red, allowed, home = sorted(came), set(), set(), {}
        for r in db().execute("SELECT person_id, day, kind FROM red_marks WHERE day >= ? AND day <= ?", (str(first), str(last))):
            (allowed if r["kind"] == "ok" else red).add((r["person_id"], r["day"]))
        for r in db().execute("SELECT person_id, from_day, to_day FROM absences WHERE state = 'given' AND to_day >= ? AND from_day <= ?", (str(first), str(last))):
            home.setdefault(r["person_id"], []).append((r["from_day"], r["to_day"]))

        def letter(p, day):
            key, at = (p["id"], day), came[day].get(p["id"])
            if at is None and p["created_at"][:10] > day:
                return ""                                          # not in the register yet
            if key in red and at is not None:
                return "R"
            if key in allowed:
                return "Y"
            if at is not None:
                return "L" if late(at, p["kind"]) else "P"
            return "H" if any(a <= day <= b for a, b in home.get(p["id"], ())) else "A"

        limits, values = classes.where(classes.chosen(request.args) | ({"kind": request.args["kind"]} if request.args.get("kind") in kinds else {}))
        rows = []
        for p in db().execute(f"SELECT p.* FROM people p WHERE {' AND '.join(['p.active = 1', *limits])} AND p.kind != 'visitor' ORDER BY {ORDER}", values):
            letters = [letter(p, d) for d in days]
            open_, present = sum(x != "" for x in letters), sum(x in ("P", "L", "Y", "R") for x in letters)
            rows.append({"person": p, "letters": letters, "present": present, "late": letters.count("L"), "open": open_, "percent": round(100 * present / open_) if open_ else "", "red": sum((p["id"], d) in red for d in days),
                         "home": letters.count("H"), "away": letters.count("A")})
        return first, last, days, rows

    @app.get("/attendance/month")
    def attendance_month_page():
        """The register on the screen, every day in its colour."""
        first, last, days, rows = month()
        used = {**classes.chosen(request.args), **({"kind": request.args["kind"]} if request.args.get("kind") in kinds else {})}
        return render_template("month.html", first=first, last=last, days=[date.fromisoformat(d) for d in days], rows=rows[:MOST_ROWS], more=len(rows) - MOST_ROWS, used=used, LETTERS=LETTERS, COURSES=classes.COURSES, YEARS=classes.YEARS,
                               branches=setting("branches"), KINDS=kinds, today=date.today(), before=first - timedelta(days=1), after=min(date.today(), next_month(next_month(last)) - timedelta(days=1)))

    @app.get("/attendance/month.csv")
    @admin
    def attendance_month():
        first, last, days, rows = month()
        table = [["ID", "Name", "Group", "Roll or employee number", "Course", "Branch", "Year", "Class or department", *days, "Days present", "Days late", "Days open", "Percent", "Days with a red mark", "Absent with permission", "Absent without asking"]]
        for r in rows:
            p = r["person"]
            table.append([p["code"], p["name"], kinds[p["kind"]][0], p["number"], p["course"], p["branch"], p["year"] or "", p["team"], *r["letters"], r["present"], r["late"], r["open"], r["percent"], r["red"] or "", r["home"] or "", r["away"] or ""])
        return sheet(f"register_{first}_to_{last}{class_name()}", table)

    @app.get("/attendance/<code>")
    def person_days(code):
        """One person: inside or not, where the cameras saw them last, and the last 30 days."""
        person = db().execute("SELECT * FROM people WHERE code = ?", (code,)).fetchone() or abort(404)
        start = date.today() - timedelta(days=29)
        days = db().execute("SELECT SUBSTR(at, 1, 10) AS day, MIN(CASE WHEN direction = 'in' THEN at END) AS first_in, MAX(CASE WHEN direction = 'in' THEN at END) AS last_in, "
                            "MAX(CASE WHEN direction = 'out' AND how != 'night' THEN at END) AS last_out, MIN(CASE WHEN direction = 'in' THEN how END) AS how, MIN(CASE WHEN direction = 'in' AND how != 'mark' THEN at END) AS gate_in FROM " + marks.CAME + " "
                            "WHERE person_id = ? AND at >= ? GROUP BY day HAVING first_in IS NOT NULL ORDER BY day DESC", (person["id"], str(start))).fetchall()
        open_days = {r[0] for r in db().execute("SELECT DISTINCT SUBSTR(at, 1, 10) FROM " + marks.CAME + " WHERE direction = 'in' AND at >= ? AND SUBSTR(at, 1, 10) >= ?",
                                                (str(start), person["created_at"][:10]))}
        now = db().execute("SELECT direction, at FROM gate_log WHERE person_id = ? AND direction IN ('in', 'out') ORDER BY id DESC LIMIT 1", (person["id"],)).fetchone()
        came = {d["day"]: d for d in days}
        red = {r[0] for r in db().execute(f"SELECT DISTINCT day FROM red_marks WHERE person_id = ? AND day >= ? AND {marks.RED}", (person["id"], str(start)))}
        fine = {r[0] for r in db().execute("SELECT DISTINCT day FROM red_marks WHERE person_id = ? AND day >= ? AND kind = 'ok'", (person["id"], str(start)))}
        home = db().execute("SELECT * FROM absences WHERE person_id = ? ORDER BY from_day DESC, id DESC LIMIT 20", (person["id"],)).fetchall()
        strip = []
        for i in range(30):
            day = str(start + timedelta(days=i))
            state = "red" if day in red else "allowed" if day in fine else "came" if day in came else "closed" if day not in open_days else "home" if any(h["state"] == "given" and h["from_day"] <= day <= h["to_day"] for h in home) else "away"
            strip.append({"day": start + timedelta(days=i), "row": came.get(day), "state": state})
        return render_template("person.html", COURSES=classes.COURSES, YEARS=classes.YEARS, branches=setting("branches"), offices=classes.OFFICES, person=person, now=now, days=[dict(d, left=left(d, d["day"] == str(date.today())), late=late(d["first_in"], person["kind"])) for d in days], limit=limit(), strip=strip, STATES=STATES, home=home, days_text=permission.days_text, today=date.today(), teachers=permission.teachers(db(), person), leaves=db().execute("SELECT * FROM leaves WHERE person_id = ? AND asked_at >= ? ORDER BY id DESC LIMIT 12", (person["id"], str(start))).fetchall(), open=len(open_days), KINDS=kinds, HOW=how,
                               incidents=db().execute("SELECT i.* FROM incidents i JOIN incident_people w ON w.incident_id = i.id WHERE w.person_id = ? AND i.review != 'False alarm' ORDER BY i.id DESC LIMIT 10", (person["id"],)).fetchall(),
                               seen=db().execute("SELECT * FROM seen WHERE person_id = ? ORDER BY id DESC LIMIT 15", (person["id"],)).fetchall(),
                               marks=[dict(r, text=marks.TEXT[r["kind"]]) for r in db().execute("SELECT m.*, o.name AS other_name, o.code AS other_code FROM red_marks m LEFT JOIN people o ON o.id = m.other_id "
                                                                                               "WHERE m.person_id = ? AND m.day >= ? AND m.kind != 'ok' ORDER BY m.at DESC", (person["id"], str(start)))],
                               looks=db().execute("SELECT COUNT(*) FROM faces WHERE person_id = ?", (person["id"],)).fetchone()[0],
                               fresh=(datetime.now() - timedelta(minutes=2)).strftime(database.TIME_FORMAT))
