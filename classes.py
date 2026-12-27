"""
classes.py - who belongs where: the groups of people, and for students course (Diploma, Degree or Pharmacy), branch and year.

Every course has its own list of branches in Settings, so every college can write its own. A person keeps the three parts in the table
"people"; the column "team" holds the same as one text, for cards and lists: "Computer Diploma, 2nd year".
Staff have a department (one of the branches, or an office) and a post: Assistant professor, Lab assistant, Peon, Accountant ...
"""
import re

COURSES = {"Diploma": 3, "Degree": 4, "Pharmacy": 4}        # course -> years
SHORTER = {"D.Pharm": 2, "M.Pharm": 2}                      # branches with fewer years than the course
BRANCHES = {"Diploma": ["Civil", "Computer", "Electrical", "Mechanical", "Mechatronics"],
            "Degree": ["Computer", "Electrical", "Electronics and Telecommunication", "Mechanical"],
            "Pharmacy": ["B.Pharm", "D.Pharm"]}             # the admission poster of the college, 2026. Can be changed in Settings
YEARS = {1: "1st year", 2: "2nd year", 3: "3rd year", 4: "4th year"}
STAFF = {"staff": "Teaching staff", "support": "Non-teaching staff", "office": "Office staff", "service": "Security and services"}      # they have a department and a post
GROUPS = ("student", *STAFF)                                # everybody who has an ID for longer than a day
MANY = {"student": "Students", **STAFF, "visitor": "Visitors"}      # the tabs of the attendance
OFFICES = ("Office", "Accounts", "Exam section", "Admissions", "Library", "Laboratory", "Workshop", "Training and placement", "Housekeeping", "Security", "Transport", "Hostel", "Canteen")      # departments of the staff that are no branch
POSTS = {"staff": ("Principal", "Vice principal", "Head of department", "Professor", "Associate professor", "Assistant professor", "Lecturer", "Guest lecturer", "Sports teacher"),
         "support": ("Lab assistant", "Lab technician", "Workshop instructor", "Library assistant", "Peon", "Attendant", "Housekeeping", "Gardener", "Electrician"),
         "office": ("Registrar", "Office superintendent", "Accountant", "Cashier", "Clerk", "Computer operator", "Librarian", "Exam section", "Admission counsellor", "Placement officer", "Receptionist", "Store keeper"),
         "service": ("Security guard", "Security supervisor", "Driver", "Canteen staff", "Hostel warden", "Cleaner", "Contract worker")}
OTHER = "Other"
MOST_BRANCHES = 40

# what stands in the lists of colleges -> the branch, if the college has it
SHORT = {"co": "Computer", "cm": "Computer", "cs": "Computer", "cse": "Computer", "comp": "Computer", "computer science": "Computer", "computer technology": "Computer",
         "it": "Information Technology", "if": "Information Technology", "entc": "Electronics and Telecommunication", "e&tc": "Electronics and Telecommunication",
         "extc": "Electronics and Telecommunication", "ej": "Electronics and Telecommunication", "ee": "Electrical", "me": "Mechanical", "mech": "Mechanical", "ce": "Civil",
         "bpharm": "B.Pharm", "b pharm": "B.Pharm", "b pharmacy": "B.Pharm", "dpharm": "D.Pharm", "d pharm": "D.Pharm", "d pharmacy": "D.Pharm"}
WORDS = {"first": 1, "second": 2, "third": 3, "fourth": 4, "final": 0, "fy": 1, "sy": 2, "ty": 3, "i": 1, "ii": 2, "iii": 3, "iv": 4}


def title(kind, course, branch, year):
    if kind in STAFF:
        return branch
    return ", ".join(x for x in (" ".join(x for x in (branch, "" if course == "Pharmacy" and "pharm" in branch.lower() else course) if x), YEARS.get(year, "")) if x)


def table(saved):
    """The setting "branches" -> {course: [branches]}. Until 25 Dec it was one list for all courses."""
    if isinstance(saved, dict):
        return {c: list(saved.get(c, [])) for c in COURSES}
    old = ["Computer", "Information Technology", "Electronics and Telecommunication", "Electrical", "Mechanical", "Civil"]
    return {c: list(BRANCHES[c]) if c == "Pharmacy" or not saved or list(saved) == old else list(saved) for c in COURSES}


def flat(branches):
    """Every branch once, for the departments of the staff and for filters."""
    return list(dict.fromkeys(b for c in COURSES for b in branches.get(c, [])))


def most_years(course, branch=""):
    return SHORTER.get(branch, COURSES.get(course, 4))


def branches_from(text):
    """One box in Settings, one branch per line -> a clean list."""
    names = {}
    for line in text.replace(",", "\n").splitlines():
        name = " ".join(line.split())[:40]
        if name:
            names.setdefault(name.lower(), name)
    return list(names.values())[:MOST_BRANCHES]


def read_course(text):
    text = text.lower().replace(".", "").replace(" ", "")
    if "pharm" in text:
        return "Pharmacy"
    return "Diploma" if "dip" in text or "poly" in text else "Degree" if "deg" in text or text.startswith(("be", "bt")) or "btech" in text else ""


def read_year(text, course=""):
    text = text.lower()
    digit = re.search(r"(?<!\d)[1-4](?!\d)", text)
    year = int(digit[0]) if digit else next((n or COURSES.get(course, 0) for w in re.findall(r"[a-z]+", text) for word, n in WORDS.items() if w == word), 0)
    return year if 1 <= year <= COURSES.get(course, 4) else 0


def read_post(text, kind):
    """The post of a member of staff, from a form or a list. Students have none."""
    if kind not in STAFF:
        return ""
    text = " ".join((text or "").split())[:40]
    return next((p for p in (*POSTS[kind], OTHER) if p.lower() == text.lower()), text)


def read_group(text):
    """The word in the column "kind" of a list -> the group."""
    word = text.lower().replace("-", " ").strip()
    return "service" if re.search(r"secur|guard|driver|canteen|warden|service|contract", word) else \
        "office" if re.search(r"office|clerk|account|cashier|regist|admin|librarian", word) else \
        "support" if word.startswith("non") or re.search(r"support|peon|assistant$|technician|attendant|shipai", word) and "professor" not in word else \
        "staff" if re.search(r"staff|teach|employee|profess|lecturer|principal", word) else "student"


def read_branch(text, branches):
    text = re.sub(r"\s+(engineering|engg|department|dept)\.?$", "", " ".join(text.split()), flags=re.I)
    have = {b.lower(): b for b in branches}
    return have.get(text.lower()) or have.get(SHORT.get(text.lower(), "").lower()) or text[:40]


def mobile(text):
    """An Indian mobile number -> (10 digits, None) or ("", what is wrong). +91 or 0 in front is taken off."""
    text = (text or "").strip()
    digits = re.sub(r"[\s\-()+.]", "", text)
    if text.startswith("+91") or (len(digits) == 12 and digits.startswith("91")):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if not text:
        return "", "Write the phone number, 10 digits."
    if not re.fullmatch(r"[0-9]{10}", digits):
        return "", f"The phone number needs exactly 10 digits. You wrote {sum(c.isdigit() for c in digits)}."
    if digits[0] not in "6789" or re.search(r"([0-9])\1{6}", digits) or digits in ("9876543210", "6789012345"):
        return "", "This is not a real mobile number. Write the 10 digits of your own phone. They start with 6, 7, 8 or 9."
    return digits, None


def full_name(text):
    """First and last name in English letters, as on the college ID card -> (name, None) or ("", what is wrong)"""
    name = " ".join((text or "").split())[:60]
    if not re.fullmatch(r"[A-Za-z][A-Za-z.'\- ]*", name):
        return "", "Write the name in English letters, without numbers or signs."
    if sum(len(re.sub(r"[^A-Za-z]", "", word)) >= 2 for word in name.split()) < 2:
        return "", "Write first and last name, as on the college ID card."
    if re.search(r"([a-z])\1\1", name.lower()):
        return "", "This is not a real name. Write it as on the college ID card."
    return name.title() if name.islower() or name.isupper() else name, None


def roll_number(text, kind="student"):
    """-> (number, None) or ("", what is wrong)"""
    word, number = "roll number" if kind == "student" else "employee number", " ".join((text or "").split()).upper()
    if not number:
        return "", f"Write the {word}, as on the college ID card."
    if len(number) > 20 or not re.fullmatch(r"[A-Z0-9][A-Z0-9/.\- ]*", number) or not re.search(r"[1-9]", number):
        return "", f"This is not a valid {word}. It has digits, and letters if they are on the college ID card."
    return number, None


def from_form(form, kind, branches, keep=None):
    """-> (course, branch, year, error message). keep = (course, branch) that this person has already: allowed, also when it is not in Settings any more"""
    branch, course = form.get("branch", ""), form.get("course", "")
    if kind != "student":
        known = branch in flat(branches) or branch in OFFICES or keep and branch and branch == keep[1]
        return ("", branch, 0, None) if known else ("", "", 0, "Choose the department from the list.")
    if course not in COURSES:
        return "", "", 0, "Choose the course."
    if branch not in branches.get(course, []) and (course, branch) != keep:
        return "", "", 0, f"Choose the branch from the list of {course}."
    year, most = int(form["year"]) if form.get("year", "") in ("1", "2", "3", "4") else 0, most_years(course, branch)
    if not 1 <= year <= most:
        return "", "", 0, f"Choose the year. {branch if branch in SHORTER else course} has {most} years."
    return course, branch, year, None


def chosen(args):
    """Filters in an address -> {"course", "branch", "year"}, only the ones that are used."""
    found = {"course": args.get("course") if args.get("course") in COURSES else "", "branch": args.get("branch", "")[:40],
             "year": int(args["year"]) if args.get("year", "") in ("1", "2", "3", "4") else 0}
    return {k: v for k, v in found.items() if v}


def where(used, table="p"):
    """-> (parts of the SQL, values)"""
    return [f"{table}.{k} = ?" for k in used], list(used.values())


def overview(rows, branches):
    """Rows of (kind, course, branch, year, n, came) -> the table "Classes": one line per branch and course, one cell per year."""
    lines, without = {}, 0
    for r in rows:
        if not r["branch"]:
            without += r["n"]
            continue
        name = STAFF.get(r["kind"], r["course"])
        line = lines.setdefault((r["branch"], name), {"branch": r["branch"], "course": name, "years": {}, "n": 0, "came": 0})
        cell = line["years"].setdefault(r["year"], {"n": 0, "came": 0})
        for part in (line, cell):
            part["n"] += r["n"]
            part["came"] += r["came"]
    order = {b: i for i, b in enumerate((*flat(branches), *OFFICES))}
    names = [*COURSES, "", *STAFF.values()]
    return sorted(lines.values(), key=lambda x: (names.index(x["course"]) if x["course"] in names else 9, order.get(x["branch"], 999), x["branch"])), without
