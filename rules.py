"""
rules.py - the rule book.  Every incident type the system can detect, with its default settings.
The website (Rules page) and the AI engine both read this file, so they always agree.

One camera stores its rules as JSON, for example:
  {"fight": {"on": true, "sensitivity": "medium", "seconds": 2, "limit": 0, "from": "", "to": "", "zone": []}}
  zone = corner points in parts of the picture (0.0 - 1.0). Empty = the whole picture.
  from/to = active hours ("19:00" to "07:00" works across midnight). Empty = always.
"""
from datetime import datetime

LEVELS = ("low", "medium", "high")

# The groups on the Rules page, in this order
GROUPS = (("danger", "People in danger"), ("entry", "Who comes in"), ("place", "Closed places and times"),
          ("crowd", "Crowds"), ("things", "Things"), ("vehicle", "Vehicles and animals"), ("camera", "The camera itself"))

# seconds = how long it must last before an incident starts, for (low, medium, high) sensitivity
# help = what the rule does (Rules page), do = what security does now (incident page), area = name of the drawn area
RULES = {
    # ---- people in danger
    "fight": {"group": "danger", "title": "Possible fight", "severity": "High", "on": True, "zone": "optional", "seconds": (3, 2, 1.5), "demo": 1.5,
              "help": "Two people close together, both moving their arms fast.",
              "do": "Look at the live picture. If it is a fight, send two security officers and tell the head of security."},
    "fall": {"group": "danger", "title": "Person fallen", "severity": "High", "on": True, "zone": "optional", "seconds": (12, 8, 5), "demo": 4,
             "help": "A person is lying on the ground.",
             "do": "Look at the live picture. Send somebody with first aid. If the person does not answer, call an ambulance: 108."},
    "help": {"group": "danger", "title": "Person asks for help", "severity": "High", "on": True, "zone": "optional", "seconds": (4, 3, 2), "demo": 2,
             "help": "A person holds both hands above the head. Tell students and staff that this is the sign for help.",
             "do": "Look at the live picture and send the nearest security officer."},
    "weapon": {"group": "danger", "title": "Possible weapon", "severity": "High", "on": False, "zone": "optional", "seconds": (2, 1.5, 1), "demo": 1,
               "help": "Something that looks like a knife or a bat in the hand of a person. Keep it off at the sports ground and in the kitchen.",
               "do": "Compare the snapshot first. If it is a weapon, keep people away and call the police: 112."},
    "fire": {"group": "danger", "title": "Possible fire", "severity": "High", "on": False, "zone": "optional", "seconds": (8, 5, 3), "demo": 3,
             "help": "Bright, flickering flames. It works by colour and movement, so it does not replace a smoke detector.",
             "do": "Look at the live picture. If there is fire, start the fire alarm, clear the building and call the fire brigade: 101."},
    # ---- who comes in
    "gate": {"group": "entry", "title": "Entry without ID check", "severity": "High", "on": False, "zone": "required", "seconds": (30, 20, 12), "demo": 10, "area": "Inside the gate",
             "help": "Main gate camera only. Draw the area just inside the gate. Somebody walks in, but no card was scanned and no visitor pass was made.",
             "do": "Ask the person for the ID card, or make a visitor pass on the Main gate page."},
    "unverified": {"group": "entry", "title": "Person without gate entry", "severity": "High", "on": True, "quiet": True, "alert": True, "zone": "optional", "seconds": (20, 10, 6), "demo": 5,
                   "help": "For cameras inside the campus. Somebody who is not registered, or did not come in through the gate, gets a red box and a direct alert: one alert for each person, also when the person walks past more cameras. Somebody with an ID card who only did not scan it gives a message with the name, without the alarm sound.",
                   "do": "Go to the person and ask for the ID card. Without an ID card the person has to leave, or needs a visitor pass from the main gate."},
    "left": {"group": "entry", "title": "Left without permission", "severity": "High", "on": True, "instant": True, "zone": "none", "seconds": (0.5, 0.5, 0.5), "demo": 0.5,
             "help": "Exit camera only. Somebody goes out and nobody allowed it. The exit is written, and the attendance shows it in red. Who needs a permission is chosen in Settings, under Leaving the campus.",
             "do": "Stop the person at the gate and ask. If the person is gone already, tell the class teacher and call the phone number in the register."},
    "hidden": {"group": "entry", "title": "Face hidden", "severity": "High", "on": True, "quiet": True, "zone": "optional", "seconds": (8, 5, 3), "demo": 4,
               "help": "Somebody stands towards the camera, but the face is covered: with a scarf, a helmet, the hands or a bag. The live picture shows the words Face hidden. Only an exit camera always gives an alert, for the others switch it on here.",
               "do": "Go there and ask the person to show the face and the ID card. The page of the incident shows who it could be."},
    "blocked": {"group": "entry", "title": "Blocked person seen", "severity": "High", "on": True, "zone": "none", "seconds": (2, 1, 0.5), "demo": 0.5,
                "help": "Somebody whose ID is blocked in the register is here. Works for people with a saved face.",
                "do": "Compare the pictures. If it is the same person, bring the person to the security office."},
    "expired": {"group": "entry", "title": "Visitor pass expired", "severity": "Medium", "on": True, "zone": "none", "seconds": (120, 60, 10), "demo": 5,
                "help": "A visitor is still on the campus after the end time of the pass. One alert for each visitor.",
                "do": "Ask the visitor to leave, or make a longer pass on the Main gate page."},
    # ---- closed places and times
    "closed": {"group": "place", "title": "Person after closing time", "severity": "High", "on": False, "zone": "optional", "seconds": (10, 5, 2), "demo": 3,
               "hours": ("21:00", "06:00"), "help": "Somebody is here when nobody should be. Empty hours mean always, for example on the terrace. Staff with a saved face are ignored.",
               "do": "Look at the live picture and send a security officer to check who it is."},
    "restricted": {"group": "place", "title": "Restricted zone entry", "severity": "High", "on": False, "zone": "required", "seconds": (5, 2, 1), "demo": 1, "area": "Restricted zone",
                   "help": "A person stands inside a zone you draw. Set active hours for after-hours protection.",
                   "do": "Look at the live picture and ask the person to leave the zone."},
    "climb": {"group": "place", "title": "Person climbs a wall", "severity": "High", "on": False, "zone": "required", "seconds": (1.5, 1, 0.5), "demo": 0.5, "area": "Top of the wall",
              "help": "Draw a narrow area along the top of the wall or fence. People who walk in front of the wall are ignored.",
              "do": "Send a security officer to the wall, and check on the next camera where the person went."},
    "loitering": {"group": "place", "title": "Loitering", "severity": "Medium", "on": False, "zone": "optional", "seconds": (120, 60, 30), "demo": 10,
                  "hours": ("19:00", "07:00"), "help": "A person stays at one spot for a long time.",
                  "do": "Look at the live picture. If the person has no reason to be here, ask politely."},
    "phone": {"group": "place", "title": "Phone in exam hall", "severity": "Medium", "on": False, "zone": "optional", "seconds": (4, 2, 1), "demo": 1.5,
              "help": "A mobile phone is visible. Set active hours for the time of the exam. The camera must be near, small phones far away are missed.",
              "do": "Tell the supervisor of the exam hall. The supervisor decides, not the camera."},
    "post": {"group": "place", "title": "Security post empty", "severity": "Medium", "on": False, "zone": "required", "seconds": (600, 300, 120), "demo": 10, "area": "Security post",
             "help": "Nobody is inside the area you draw, for example the chair of the guard or the supervisor.",
             "do": "Call the person on duty and send a replacement."},
    # ---- crowds
    "crowd": {"group": "crowd", "title": "Crowd limit exceeded", "severity": "Medium", "on": True, "zone": "optional", "seconds": (30, 15, 5), "demo": 3,
              "limit": 15, "limit_label": "People", "help": "At least this many people in the area. In a hidden corner a small limit such as 4 helps against ragging.",
              "do": "Look at the live picture. If people push or block the way, send security and open a second way."},
    "running": {"group": "crowd", "title": "People running", "severity": "Medium", "on": False, "zone": "optional", "seconds": (3, 2, 1.5), "demo": 1.5,
                "limit": 3, "limit_label": "People", "help": "Several people running at the same time (panic, chase).",
                "do": "Look at the live picture and at the cameras next to it: what do they run from?"},
    # ---- things
    "bag": {"group": "things", "title": "Abandoned object", "severity": "Medium", "on": True, "zone": "optional", "seconds": (120, 60, 30), "demo": 10, "area": "Bag watch area",
            "help": "Alarm when somebody who is not the owner or a friend takes a bag, laptop or phone. Forgotten bags give an alert only if Settings allows it.",
            "do": "Compare the pictures of the owner and of the person who took it. Stop the person at the gate and ask."},
    "missing": {"group": "things", "title": "Watched thing missing", "severity": "High", "on": False, "zone": "required", "seconds": (60, 30, 15), "demo": 5, "area": "Watched thing",
                "help": "Draw the area tightly around a thing that must stay, for example a projector or a fire extinguisher.",
                "do": "Go there and check. The clip shows who was near it."},
    "exit": {"group": "things", "title": "Way out blocked", "severity": "Medium", "on": False, "zone": "required", "seconds": (600, 300, 120), "demo": 10, "area": "Keep clear",
             "help": "Draw the floor in front of an emergency exit. Something stands there for a long time.",
             "do": "Send somebody to clear the way."},
    # ---- vehicles and animals
    "vehicle": {"group": "vehicle", "title": "Vehicle in no-vehicle zone", "severity": "Medium", "on": False, "zone": "required", "seconds": (10, 5, 2), "demo": 2, "area": "No vehicles",
                "help": "A car, motorcycle, bus or truck stops inside a zone you draw.",
                "do": "Ask the driver to move the vehicle."},
    "triple": {"group": "vehicle", "title": "Three people on a motorcycle", "severity": "Medium", "on": False, "zone": "optional", "seconds": (1.5, 1, 0.5), "demo": 0.5,
               "help": "A moving motorcycle with three or more people on it.",
               "do": "Stop the motorcycle at the gate."},
    "animal": {"group": "vehicle", "title": "Animal on campus", "severity": "Medium", "on": False, "zone": "optional", "seconds": (6, 4, 2), "demo": 2,
               "help": "A dog, cow, horse, sheep, elephant or bear.",
               "do": "Keep students away and call the person who takes care of animals."},
    # ---- the camera itself
    "tamper": {"group": "camera", "title": "Camera view blocked", "severity": "High", "on": True, "zone": "none", "seconds": (10, 5, 3), "demo": 3,
               "help": "The lens is covered, blurred, or the picture is completely dark.",
               "do": "The clip shows who came near. Go there and clean or uncover the camera."},
    "moved": {"group": "camera", "title": "Camera moved", "severity": "Medium", "on": False, "zone": "none", "seconds": (60, 30, 15), "demo": 5,
              "help": "The camera was turned and looks at another place. Drawn areas do not fit any more.",
              "do": "Turn the camera back, or draw the areas again on the Rules page."},
    "offline": {"group": "camera", "title": "Camera offline", "severity": "Medium", "on": True, "zone": "none", "seconds": (120, 60, 30), "demo": 20,
                "help": "No picture arrives from the camera.",
                "do": "Check power, cable and network of the camera."},
}
NO_HOURS = ("tamper", "moved", "offline")       # these work all the time

# Ready sets for one place: which rules are on. (limit, from, to) only where they differ from the normal value.
# The website fills the form with it. Nothing is stored before the administrator looks at it and saves.
_ALWAYS = {"fight": {}, "fall": {}, "help": {}, "unverified": {}, "left": {}, "hidden": {}, "blocked": {}, "expired": {}, "tamper": {}, "offline": {}}
PLACES = {
    "gate": {"title": "Main gate", "on": {**_ALWAYS, "weapon": {}, "gate": {}, "crowd": {"limit": 30}, "triple": {}, "animal": {}, "moved": {}, "post": {}}},
    "corridor": {"title": "Corridor", "on": {**_ALWAYS, "weapon": {}, "unverified": {}, "crowd": {"limit": 20}, "running": {}, "closed": {"from": "20:00", "to": "06:00"}, "exit": {}}},
    "classroom": {"title": "Classroom", "on": {**_ALWAYS, "unverified": {}, "bag": {}, "missing": {}, "closed": {"from": "19:00", "to": "07:00"}}},
    "exam": {"title": "Exam hall", "on": {**_ALWAYS, "phone": {}, "post": {}, "unverified": {}}},
    "library": {"title": "Library or lab", "on": {**_ALWAYS, "bag": {}, "missing": {}, "unverified": {}, "fire": {}, "closed": {"from": "20:00", "to": "07:00"}}},
    "canteen": {"title": "Canteen or ground", "on": {**_ALWAYS, "crowd": {"limit": 50}, "running": {}, "bag": {}, "animal": {}}},
    "parking": {"title": "Parking", "on": {**_ALWAYS, "triple": {}, "animal": {}, "vehicle": {}, "loitering": {}, "moved": {}}},
    "hostel": {"title": "Hostel", "on": {**_ALWAYS, "weapon": {}, "unverified": {}, "crowd": {"limit": 6, "from": "22:00", "to": "06:00"}, "closed": {"from": "23:00", "to": "05:00"}}},
    "corner": {"title": "Hidden corner", "on": {**_ALWAYS, "weapon": {}, "crowd": {"limit": 4}, "loitering": {"from": "", "to": ""}}},
    "wall": {"title": "Wall or fence", "on": {**_ALWAYS, "climb": {}, "closed": {"from": "19:00", "to": "06:00"}, "animal": {}, "moved": {}}},
    "terrace": {"title": "Terrace", "on": {**_ALWAYS, "closed": {"from": "", "to": ""}, "climb": {}, "moved": {}}},
}
TAKEN_TITLE = "Object taken by another person"
FIGHT_SPEED = {"low": 2.0, "medium": 1.5, "high": 1.2}     # arm speed in body heights per second


# What a person can report (byhand.py). The AI never makes one of these by itself, except fight and fire, which are the same type as above
BY_HAND = {
    "emergency": {"title": "Emergency", "severity": "High", "do": "Call the person who pressed the button and send the nearest security officer. Ambulance 108, police 112, fire brigade 101."},
    "fight": {"title": "Fight", "severity": "High", "do": "Send two security officers and tell the head of security."},
    "ragging": {"title": "Ragging or harassment", "severity": "High", "do": "Speak to the person alone and in confidence. Inform the anti-ragging committee. National helpline: 1800-180-5522."},
    "theft": {"title": "Theft", "severity": "High", "do": "Look at the recordings of this time and save the evidence before it is deleted. Tell the head of security."},
    "accident": {"title": "Accident or injury", "severity": "High", "do": "Send somebody with first aid. If it is serious, call an ambulance: 108."},
    "fire": {"title": "Fire or smoke", "severity": "High", "do": "Start the fire alarm, clear the building and call the fire brigade: 101."},
    "stranger": {"title": "Unknown person", "severity": "Medium", "do": "Ask the person for the ID card."},
    "damage": {"title": "Damage to property", "severity": "Medium", "do": "Take a photo of the damage and look at the recordings of this time."},
    "lost": {"title": "Lost or found thing", "severity": "Medium", "do": "Write down who has the thing now and how the owner can be reached."},
    "other": {"title": "Something else", "severity": "Medium", "do": ""},
}


def title_of(key):
    return RULES[key]["title"] if key in RULES else BY_HAND[key]["title"] if key in BY_HAND else key


def advice(key, title):
    """What the person at the desk does now. A forgotten bag needs another answer than a stolen one."""
    if key == "bag" and title != TAKEN_TITLE:
        return "Ask the people near it. If nobody knows the owner, do not open it, keep people away and tell the head of security."
    if key in BY_HAND and title == BY_HAND[key]["title"]:
        return BY_HAND[key]["do"]
    return RULES[key]["do"] if key in RULES else ""


def default_rule(key):
    rule = RULES[key]
    start, end = rule.get("hours", ("", ""))
    return {"on": rule["on"], "sensitivity": "medium", "seconds": rule["seconds"][1], "limit": rule.get("limit", 0),
            "from": start, "to": end, "zone": [], **({"alert": rule.get("alert", False)} if rule.get("quiet") else {})}      # quiet = has a switch for the alert, without it there are only words on the picture


def is_time(text):
    try:
        datetime.strptime(str(text), "%H:%M")
        return True
    except ValueError:
        return False


def clean(data):
    """Whatever comes from the database or a form -> a complete and valid set of rules."""
    data = data if isinstance(data, dict) else {}
    result = {}
    for key in RULES:
        rule = default_rule(key)
        given = data.get(key)
        if isinstance(given, dict):
            rule["on"] = bool(given.get("on", rule["on"]))
            if "alert" in rule:
                rule["alert"] = given["alert"] is True if "alert" in given else rule["alert"]
            if given.get("sensitivity") in LEVELS:
                rule["sensitivity"] = given["sensitivity"]
            try:
                rule["seconds"] = max(0.5, min(3600.0, float(given.get("seconds", rule["seconds"]))))
                if rule["limit"]:
                    rule["limit"] = max(1, min(500, int(given.get("limit", rule["limit"]))))
            except (TypeError, ValueError):
                pass
            if "from" in given and "to" in given:
                both = is_time(given["from"]) and is_time(given["to"])
                rule["from"], rule["to"] = (given["from"], given["to"]) if both else ("", "")
            try:
                zone = [[min(1.0, max(0.0, float(x))), min(1.0, max(0.0, float(y)))] for x, y in given.get("zone") or []]
                rule["zone"] = zone if 3 <= len(zone) <= 40 else []
            except (TypeError, ValueError):
                pass
        if RULES[key]["zone"] == "required" and not rule["zone"]:
            rule["on"] = False                      # a zone rule cannot run without a zone
        result[key] = rule
    return result


def in_hours(rule, moment=None):
    if not rule["from"] or not rule["to"] or rule["from"] == rule["to"]:
        return True
    now = (moment or datetime.now()).strftime("%H:%M")
    if rule["from"] < rule["to"]:
        return rule["from"] <= now < rule["to"]
    return now >= rule["from"] or now < rule["to"]


def in_zone(zone, x, y):
    """Is the point inside the drawn polygon? (ray casting: count how many edges are crossed)"""
    if not zone:
        return True
    x, y = min(max(x, 0.002), 0.998), min(max(y, 0.002), 0.998)
    inside = False
    for (x1, y1), (x2, y2) in zip(zone, zone[1:] + zone[:1]):
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            inside = not inside
    return inside
