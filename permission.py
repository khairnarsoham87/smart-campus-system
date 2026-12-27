"""
permission.py - who may go home, and who may stay at home. Soham's wish, 25 Dec: the class teacher decides.

/permission      One page for everybody, also without an ID on the phone. The number of the ID card is typed, name and class come by themselves. Then
                 "Go home now" or "Stay at home" (from day, to day), the reason, and the class teacher. The last 4 digits of the own mobile number prove
                 that it is the own ID, so nobody asks for somebody else.
/me/class        The class teacher, on the own phone: who asks (Allow, Refuse), and the class of today. "Not in class" marks somebody who is inside by the
                 entry, but not in the room. Only an administrator makes somebody a class teacher (page Class teachers), never the registration.
Go home now      leave.py: with Allow the entry ends at once, the attendance shows when and by whom.
Stay at home     table "absences": green in the attendance. Who stays away without asking is blue.
A class without a teacher, or a teacher without an ID on a phone: the office answers. Security answers only for leaving, on the page Main gate.
"""
import re
import time
from datetime import date, datetime, timedelta

import activity
import attendance
import classes
import database
import far
import leave
import marks

MOST_DAYS, AHEAD = 30, 60    # one permission to stay at home: so many days at most, and so many days before
LOOKS, LOOK_TIME = 40, 600   # ID numbers from one phone in 10 minutes: nobody reads the whole register
WRONG, WRONG_TIME = 5, 3600  # wrong mobile numbers for one ID
looks, wrong = {}, {}        # address of a phone / person -> [count, since]


def too_many(book, key, most, seconds, count=True):
    now = time.time()
    if len(book) > 5000:
        book.clear()
    row = book.get(key)
    if row is None or now - row[1] > seconds:
        row = book[key] = [0, now]
    row[0] += count
    return row[0] > most


def read_code(text):
    """"st 3", "ST3" or "ST-00003" -> ST-00003"""
    found = re.fullmatch(r"\s*([A-Za-z]{2})[\s-]*0*(\d{1,6})\s*", text or "")
    return f"{found[1].upper()}-{int(found[2]):05d}" if found else ""


def teachers(db, person):
    """The class teachers of a student, from the register."""
    if person["kind"] != "student" or not person["branch"]:
        return []
    return db.execute("SELECT p.* FROM class_teachers t JOIN people p ON p.id = t.person_id WHERE t.course = ? AND t.branch = ? AND t.year = ? AND p.active = 1 ORDER BY p.name",
                      (person["course"], person["branch"], person["year"])).fetchall()


def on_phone(teacher):
    """Only a teacher with the ID on a phone can answer."""
    return bool(teacher["own_key"] or teacher["far_key"]) and teacher["joined"] != "new"


def decides(db, person):
    """The names of the class teachers who answer for this student, or "" when security and the office do it."""
    return " or ".join(t["name"] for t in teachers(db, person) if on_phone(t)) if database.get_setting(db, "exit_teacher") else ""


def classes_of(db, teacher):
    """[(course, branch, year)] of a class teacher."""
    return [tuple(r) for r in db.execute("SELECT course, branch, year FROM class_teachers WHERE person_id = ? ORDER BY course, branch, year", (teacher,))]


def ask_home(db, person, first, last, reason, teacher_id=None, teacher="", state="asked", by=None):
    db.execute("DELETE FROM absences WHERE person_id = ? AND state = 'asked'", (person,))
    db.execute("INSERT INTO absences (person_id, from_day, to_day, reason, teacher_id, teacher, state, asked_at, by_user, decided_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
               (person, str(first), str(last), reason[:120], teacher_id, teacher[:60], state, database.now(), by, database.now() if by else None))


def decide_home(db, number, allowed, by):
    """-> False when somebody has answered already"""
    return db.execute("UPDATE absences SET state = ?, by_user = ?, decided_at = ? WHERE id = ? AND state = 'asked'", ("given" if allowed else "refused", by[:60], database.now(), number)).rowcount > 0


def waiting_home(db):
    """Requests to stay at home nobody has answered yet."""
    return db.execute("SELECT a.*, p.name, p.code, p.team, p.photo, p.kind, p.course, p.branch, p.year FROM absences a JOIN people p ON p.id = a.person_id "
                      "WHERE a.state = 'asked' AND a.to_day >= ? ORDER BY a.id LIMIT 100", (str(date.today()),)).fetchall()


def days_text(first, last):
    a, b = (datetime.strptime(str(d), "%Y-%m-%d") for d in (first, last))
    if a == b:
        return "today" if a.date() == date.today() else f"on {a:%a} {a.day} {a:%b}"
    return f"from {a.day} {a:%b} to {b.day} {b:%b}"


def read_days(form):
    """-> (first, last, error)"""
    try:
        first, last = date.fromisoformat(form.get("from", "")), date.fromisoformat(form.get("to") or form.get("from", ""))
    except ValueError:
        return None, None, "Choose the first and the last day."
    if last < first:
        return None, None, "The last day is before the first day."
    if (last - first).days >= MOST_DAYS:
        return None, None, f"One permission can have {MOST_DAYS} days at most."
    return first, last, None


def register(app, db, admin, answer, setting, me, kinds):
    from flask import abort, g, jsonify, redirect, render_template, request, session, url_for

    import phone

    def note(who, text, warn=False):
        """A phone has no sign-in, so the line for the activity log is written here."""
        activity.add(db(), who, "People", text, warn=warn)

    def asking():
        """The person this phone asks for: the own ID, or the last ID with the right mobile number."""
        own, asked = me(), session.get("asks_for")
        return own or (db().execute("SELECT * FROM people WHERE id = ? AND active = 1", (asked,)).fetchone() if isinstance(asked, int) else None)

    def state(person):
        """The newest answer, for the phone that asked. -> {"state", "title", "text"}"""
        go = leave.current(db(), person["id"])
        home = db().execute("SELECT * FROM absences WHERE person_id = ? AND to_day >= ? ORDER BY id DESC LIMIT 1", (person["id"], str(date.today()))).fetchone()
        if go and (not home or go["asked_at"] >= home["asked_at"] or go["state"] == "given"):
            who = go["teacher"] or decides(db(), person) or "Security at the main gate"
            return {"asked": {"state": "asked", "title": "Waiting for the answer", "text": f"{who} has to allow it. You asked at {go['asked_at'][11:16]}. Stay in the college until the answer is here."},
                    "given": {"state": "given", "title": "You may go home", "text": f"Allowed by {go['by_user']} at {(go['decided_at'] or '')[11:16]}. Go out through the main gate until {(go['until_at'] or '')[11:16]}. Your entry has ended, the attendance shows this time."},
                    "refused": {"state": "refused", "title": "Not allowed", "text": f"{go['by_user']} refused it. Stay in the college, or speak with your class teacher."}}[go["state"]]
        if home:
            days = days_text(home["from_day"], home["to_day"])
            return {"asked": {"state": "asked", "title": "Waiting for the answer", "text": f"You asked to stay at home {days}. {home['teacher'] or 'The college office'} has to allow it."},
                    "given": {"state": "given", "title": "You may stay at home", "text": f"Allowed by {home['by_user']}, {days}. The attendance shows it in green."},
                    "refused": {"state": "refused", "title": "Not allowed", "text": f"{home['by_user']} refused it. If you stay at home {days}, the attendance shows that you were absent without permission."}}[home["state"]]
        return {"state": "none", "title": "", "text": ""}

    def shown(person, known):
        """In the internet anybody can type a number: without the own ID or the right mobile digits only "Asha P." is shown, so nobody reads the register."""
        first, *rest = person["name"].split() or [""]
        return person["name"] if known or not g.get("far") or not rest else f"{first} {rest[-1][:1]}."

    @app.get("/permission")
    def phone_permission():
        own, code, error = me(), read_code(request.args.get("code")), None
        person = own if not request.args.get("code") and not request.args.get("other") else None
        if request.args.get("code"):
            if too_many(looks, request.remote_addr, far.many(LOOKS), LOOK_TIME):
                error = "Too many numbers from this phone. Try again in 10 minutes."
            else:
                person = db().execute("SELECT * FROM people WHERE code = ? AND kind != 'visitor' AND active = 1", (code,)).fetchone() if code else None
                error = None if person else "There is no ID with this number. It stands on your ID card and looks like ST-00012."
        if not person:
            return render_template("permission.html", person=None, error=error, code=request.args.get("code", "")[:12]), 404 if error else 200
        asked = asking()
        mine = asked is not None and asked["id"] == person["id"]
        must, inside = leave.closed(person["kind"], leave.rules(db())), leave.is_inside(db(), person["id"])
        return render_template("permission.html", person=person, shown=shown(person, own is not None and own["id"] == person["id"] or mine), kinds=kinds, own=own is not None and own["id"] == person["id"], mine=mine, now=state(person) if mine else {"state": "none"}, teachers=[t["name"] for t in teachers(db(), person)],
                               must=must, inside=inside if mine else None, today=date.today(), last=date.today() + timedelta(days=AHEAD), share=phone.anywhere("/me/class"))

    @app.get("/permission/now")
    def phone_permission_now():
        person = asking()
        return jsonify(ok=True, **state(person)) if person else (jsonify(ok=False), 404)

    @app.post("/permission/ask")
    def phone_permission_ask():
        person, own = db().execute("SELECT * FROM people WHERE code = ? AND kind != 'visitor' AND active = 1", (read_code(request.form.get("code")),)).fetchone(), me()
        if not person or too_many(looks, request.remote_addr, far.many(LOOKS), LOOK_TIME):
            return answer(False, "There is no valid ID with this number.")
        if not own or own["id"] != person["id"]:                  # the ID is not on this phone: the mobile number proves it
            if too_many(wrong, person["id"], WRONG, WRONG_TIME, count=False) or wrong.get(person["id"], [0])[0] >= WRONG:
                return answer(False, "Too many wrong numbers for this ID. Try again in one hour, or go to the college office.")
            if len(person["phone"]) < 10:
                return answer(False, "No mobile number is saved with this ID. Ask the college office to add it, or open your ID on this phone.")
            if re.sub(r"\D", "", request.form.get("digits", "")) != person["phone"][-4:]:
                too_many(wrong, person["id"], WRONG, WRONG_TIME)
                return answer(False, "These are not the last 4 digits of the mobile number of this ID.")
            wrong.pop(person["id"], None)
        reason = " ".join(request.form.get("reason", "").split())[:120]
        if len(reason) < 3:
            return answer(False, "Write the reason, for example: doctor at 14:30.")
        known = teachers(db(), person)
        chosen = next((t for t in known if t["name"] == request.form.get("teacher")), known[0] if known and request.form.get("teacher") != "other" and not request.form.get("teacher_name") else None)
        teacher = chosen["name"] if chosen else " ".join(request.form.get("teacher_name", "").split())[:60]
        if len(teacher) < 3:
            return answer(False, "Write the name of the teacher who should allow it.")
        who = chosen["id"] if chosen else None
        waits = f"{teacher} has to answer now." if chosen and on_phone(chosen) else "The college office has to answer now."
        if request.form.get("what") == "home":
            first, last, problem = read_days(request.form)
            if problem:
                return answer(False, problem)
            if first < date.today() or first > date.today() + timedelta(days=AHEAD):
                return answer(False, f"The first day must be today or in the next {AHEAD} days. For a day in the past go to your class teacher.")
            if db().execute("SELECT 1 FROM absences WHERE person_id = ? AND state = 'given' AND from_day <= ? AND to_day >= ?", (person["id"], str(first), str(last))).fetchone():
                return answer(False, "You have permission for these days already.")
            ask_home(db(), person["id"], first, last, reason, who, teacher)
            text = f"asks to stay at home {days_text(first, last)}: {reason}"
        else:
            if not leave.is_inside(db(), person["id"]):
                return answer(False, "You are not inside the college now. If you are at home, choose Stay at home.")
            if not leave.closed(person["kind"], leave.rules(db())):
                return answer(False, "You need no permission now. You may go home.")
            leave.ask(db(), person["id"], reason, who, teacher)
            waits = waits if chosen and on_phone(chosen) else "Security at the main gate or the office has to answer now."
            text = f"asks to go home: {reason}"
        note(f"{person['name']} ({person['code']})", f"{text}. Teacher: {teacher}.")
        db().commit()
        session["asks_for"] = person["id"]
        session.permanent = True
        return answer(True, f"Your request is sent. {waits}", go=url_for("phone_permission", code=person["code"]))

    # ---------------------------------------------------------------- the class teacher, on the own phone
    def teacher():
        """-> (person, classes) of a class teacher whose ID is on this phone, or (None, [])"""
        person = me()
        mine = classes_of(db(), person["id"]) if person and person["active"] and person["joined"] != "new" else []
        return (person, mine) if mine else (None, [])

    def of(rows, mine):
        return [r for r in rows if r["kind"] == "student" and (r["course"], r["branch"], r["year"]) in mine]

    @app.get("/me/class")
    def phone_me_class():
        person, mine = teacher()
        if not person:
            if not me():
                return render_template("phone_note.html", title="Open your ID first", text="This page is for class teachers. It opens on the phone that has the ID of the teacher.", link=url_for("phone_join", have=1), label="Open my ID"), 401
            return render_template("phone_note.html", title="No class", text="You are not a class teacher in this system. An administrator sets it on the page People, Class teachers.", link=url_for("phone_me"), label="My ID"), 403
        day, groups = date.today(), []
        for course, branch, year in mine:
            rows, seen = attendance.listed(db(), day, "p.kind = 'student' AND p.course = ? AND p.branch = ? AND p.year = ?", (course, branch, year))
            groups.append({"title": classes.title("student", course, branch, year), "rows": rows, "counts": attendance.counted(rows), "open": seen.open})
        page = render_template("_my_class.html" if request.args.get("part") else "my_class.html", person=person, groups=groups, go=of(leave.waiting(db()), mine), home=of(waiting_home(db()), mine), days_text=days_text, STATES=attendance.STATES)
        return page

    @app.post("/me/class/answer")
    def phone_me_class_answer():
        person, mine = teacher()
        if not person:
            return answer(False, "Only the class teacher can answer.")
        allowed, home = request.form.get("allow") == "1", request.form.get("what") == "home"
        row = next((r for r in of(waiting_home(db()) if home else leave.waiting(db()), mine) if str(r["id"]) == request.form.get("id")), None)
        if not row:
            return answer(False, "This request was answered already.")
        if home:
            decide_home(db(), row["id"], allowed, person["name"])
            text = f"{row['name']} {'may' if allowed else 'may not'} stay at home {days_text(row['from_day'], row['to_day'])}."
        elif allowed:
            leave.let_go(db(), row["person_id"], person["name"])
            text = f"{row['name']} may go home. The entry has ended."
        else:
            leave.decide(db(), row["person_id"], False, person["name"])
            text = f"{row['name']} may not go home."
        note(f"{person['name']} ({person['code']})", text + " Answer of the class teacher.")
        db().commit()
        return answer(True, text)

    @app.post("/me/class/missing")
    def phone_me_class_missing():
        """The student is inside by the entry, but not in the room: a red mark, visible for the office and security. Taken back when the student comes."""
        person, mine = teacher()
        student = db().execute("SELECT * FROM people WHERE code = ?", (request.form.get("code"),)).fetchone() if person else None
        if not student or not of([student], mine):
            return answer(False, "Only the class teacher can do this.")
        if request.form.get("back") == "1":
            db().execute("DELETE FROM red_marks WHERE person_id = ? AND day = ? AND kind = 'missing'", (student["id"], str(date.today())))
            text = f"{student['name']} is in the class."
        else:
            if not leave.is_inside(db(), student["id"]):
                return answer(False, f"{student['name']} is not inside the college.")
            marks.add(db(), student["id"], "missing", person["name"])
            text = f"{student['name']} is not in the class. The attendance shows it in red."
        note(f"{person['name']} ({person['code']})", text)
        db().commit()
        return answer(True, text)

    # ---------------------------------------------------------------- the office, on the computer
    @app.route("/people/teachers", methods=["GET"])
    @admin
    def class_teachers():
        given = {}
        for r in db().execute("SELECT t.id, t.course, t.branch, t.year, p.id AS person_id, p.name, p.code, p.active, p.joined, p.own_key, p.far_key FROM class_teachers t JOIN people p ON p.id = t.person_id ORDER BY p.name"):
            given.setdefault((r["course"], r["branch"], r["year"]), []).append(dict(r, phone=on_phone(r)))
        count = {(r["course"], r["branch"], r["year"]): r["n"] for r in db().execute("SELECT course, branch, year, COUNT(*) AS n FROM people WHERE kind = 'student' AND active = 1 AND branch != '' GROUP BY course, branch, year")}
        every = [(c, b, y) for c, branches in setting("branches").items() for b in branches for y in range(1, classes.most_years(c, b) + 1)]
        rows = [{"key": k, "title": classes.title("student", *k), "students": count.get(k, 0), "teachers": given.get(k, [])} for k in dict.fromkeys([*every, *count, *given])]
        rows.sort(key=lambda r: (not r["students"] and not r["teachers"]))
        staff = db().execute("SELECT id, code, name, team, post FROM people WHERE kind = 'staff' AND active = 1 ORDER BY name").fetchall()
        return render_template("teachers.html", rows=rows, staff=staff, used=sum(1 for r in rows if r["students"] or r["teachers"]), link=phone.anywhere("/me/class"))

    @app.post("/people/teachers")
    @admin
    def class_teachers_change():
        where = url_for("class_teachers")
        if request.form.get("remove", "").isdigit():
            db().execute("DELETE FROM class_teachers WHERE id = ?", (int(request.form["remove"]),))
            db().commit()
            return answer(True, "Removed. This teacher does not decide for the class any more.", where)
        course, _, rest = request.form.get("class", "").partition("|")
        branch, _, year = rest.rpartition("|")
        person = db().execute("SELECT * FROM people WHERE id = ? AND kind = 'staff' AND active = 1", (request.form.get("person", type=int),)).fetchone()
        if course not in classes.COURSES or not branch or year not in ("1", "2", "3", "4") or not person:
            return answer(False, "Choose the teacher from the list.", where)
        db().execute("INSERT OR IGNORE INTO class_teachers (course, branch, year, person_id) VALUES (?, ?, ?, ?)", (course, branch, int(year), person["id"]))
        db().commit()
        return answer(True, f"{person['name']} is class teacher of {classes.title('student', course, branch, int(year))}.", where)

    @app.post("/attendance/home/<int:number_>")
    @admin
    def home_answer(number_):
        """The office answers a request to stay at home, also instead of the class teacher."""
        row = db().execute("SELECT a.*, p.name FROM absences a JOIN people p ON p.id = a.person_id WHERE a.id = ?", (number_,)).fetchone() or abort(404)
        allowed = request.form.get("allow") == "1"
        done = decide_home(db(), number_, allowed, g.user["name"])
        db().commit()
        return answer(done, f"{row['name']} {'may' if allowed else 'may not'} stay at home {days_text(row['from_day'], row['to_day'])}." if done else "This request was answered already.", url_for("attendance"))

    @app.post("/attendance/home")
    @admin
    def home_write():
        """The office writes a permission itself, also for a day in the past, or takes one back."""
        person = db().execute("SELECT * FROM people WHERE code = ? AND kind != 'visitor'", (request.form.get("code"),)).fetchone() or abort(404)
        where = url_for("person_days", code=person["code"])
        if request.form.get("remove", "").isdigit():
            db().execute("DELETE FROM absences WHERE id = ? AND person_id = ?", (int(request.form["remove"]), person["id"]))
            db().commit()
            return answer(True, f"The permission of {person['name']} is taken back.", where)
        first, last, problem = read_days(request.form)
        reason = " ".join(request.form.get("reason", "").split())[:120]
        if problem or len(reason) < 3:
            return answer(False, problem or "Write the reason.", where)
        ask_home(db(), person["id"], first, last, reason, None, " ".join(request.form.get("teacher", "").split())[:60], "given", g.user["name"])
        db().commit()
        return answer(True, f"{person['name']} may stay at home {days_text(first, last)}. The attendance shows it in green.", where)
