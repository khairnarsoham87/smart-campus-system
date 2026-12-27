r"""
phone.py - two pages for phones in the college network, on their own port 5080. Off until an administrator switches them on in Settings.

/phone   for security: scan ID cards and save faces with a phone, so more than one person can work at the gate.
         Security signs in with the ID number and the password of the own account. One account works on one phone (accounts.py).
/join    for students and staff: everybody registers with the own phone, and /me: the own ID on the phone (own_id.py).
/enter   for students and staff: the own entry at the gate, only with the own face (self_entry.py).

This port answers nothing else: no camera picture, no incident, no setting (see guard() in web.py). The public link is encrypted (https). The Wi-Fi of the
college is not (http): so the page Main gate shows the public link first, and an administrator can never sign in on a phone.

"The link does not open on other phones" (Soham, 25 Dec) has two reasons. The phone is in another Wi-Fi or uses mobile data: so the pages say the name of
the Wi-Fi, and show a code that connects the phone (Settings, Phones). Or the computer is in another Wi-Fi than yesterday, then its address is a new one:
old codes and posters are dead. The Mobile hotspot of Windows always has the same address (HOTSPOT), so it is taken first.
"""
import base64
import re
import secrets
import socket
import subprocess
import threading
import time

import cv2
from flask import abort, g, jsonify, make_response, redirect, render_template, request, session, url_for

import accounts
import activity
import database
import enroll
import far
import onvif

PORT = 5080
COOKIE, DAYS = "gate_phone", 30         # a connected phone of security: "number.key"
TRIES, TRY_MINUTES = 12, 10      # wrong names from one phone, then a break: nobody can guess through the register
wrong = {}                       # address of a phone -> [count, since]
status = {"text": "", "problem": ""}
HOTSPOT = "192.168.137.1"        # this computer, when Windows shares its own Wi-Fi: the same address every day
wifi = {"address": None, "name": ""}      # the network of this computer, asked again when the address changes
seen = {"at": 0.0}               # the last time that another device opened one of these pages


def addresses():
    """Own addresses in the private networks, the one with the way out first."""
    found = [own for own, _ in onvif.own_networks()]
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:         # nothing is sent: Windows only says which network it would use
        try:
            probe.connect(("10.255.255.255", 9))
            main = probe.getsockname()[0]
        except OSError:
            main = None
    return sorted(set(found), key=lambda a: (a != HOTSPOT, a != main, a))


def look_for_wifi():
    """The name of the Wi-Fi this computer is in, for the text next to the codes. Windows needs about a second for the answer, so not in a page."""
    own = (addresses() or [""])[0]
    if own == wifi["address"]:
        return
    name = ""
    if own and own != HOTSPOT and hasattr(subprocess, "CREATE_NO_WINDOW"):
        ask = (f"[Console]::OutputEncoding=[Text.Encoding]::UTF8; $a = Get-NetIPAddress -IPAddress {own}; $n = Get-NetConnectionProfile -InterfaceIndex $a.InterfaceIndex; "
               "$k = (Get-NetAdapter -InterfaceIndex $a.InterfaceIndex).PhysicalMediaType; if ($k -like '*802.11*') { $n.Name }")
        try:
            name = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ask], capture_output=True, timeout=20, creationflags=subprocess.CREATE_NO_WINDOW,
                                  stdin=subprocess.DEVNULL).stdout.decode("utf-8", "replace").strip()[:60]
        except (OSError, subprocess.SubprocessError):
            pass
    wifi.update(address=own, name=name)


def wifi_text(name, password):
    """The text of a QR code that connects a phone to a Wi-Fi. Android and iPhone know it."""
    safe = lambda t: re.sub(r'([\\;,:"])', r"\\\1", t)
    return f"WIFI:T:{'WPA' if password else 'nopass'};S:{safe(name)};{'P:' + safe(password) + ';' if password else ''};"


def link(path):
    own = addresses()
    return f"http://{own[0]}:{PORT}{path}" if own else None


def anywhere(path):
    """The address that opens on every phone, also on mobile data (far.py). Without that line the one for the Wi-Fi of the college."""
    return far.public(path) or link(path)


def qr_image(text):
    picture = cv2.QRCodeEncoder.create().encode(text)
    picture = cv2.resize(cv2.copyMakeBorder(picture, 2, 2, 2, 2, cv2.BORDER_CONSTANT, value=255), None, fx=8, fy=8, interpolation=cv2.INTER_NEAREST)
    return "data:image/png;base64," + base64.b64encode(cv2.imencode(".png", picture)[1].tobytes()).decode()


def serve_when_wanted(app, host="0.0.0.0"):
    """Runs as a thread of start.py: opens and closes the port when the switch in Settings changes."""
    from waitress import create_server
    server, turn = None, 0
    while True:
        try:
            db = database.connect()
            wanted = bool(database.get_setting(db, "phone_on"))
            db.close()
            if wanted and server is None:
                server = create_server(app, host=host, port=PORT, threads=8)
                threading.Thread(target=run, args=(server,), daemon=True).start()
                status.update(text="open", problem="")
            elif not wanted and server is not None:
                server.close()
                server.task_dispatcher.shutdown()
                server = None
                status.update(text="", problem="")
            if wanted and turn % 5 == 0:                          # every 10 seconds: another Wi-Fi?
                look_for_wifi()
            turn += 1
        except OSError as error:
            status.update(text="", problem=f"Port {PORT} could not be opened ({error.strerror or 'used by another program'}).")
        except Exception as error:                                # the main website must go on
            print("Phone pages:", error, flush=True)
        time.sleep(2)


def run(server):
    try:
        server.run()
    except OSError:                                               # the port was closed while it was waiting
        pass


def plain(text):
    return re.sub(r"[^\w ]", " ", text.casefold()).split()


def same_name(typed, saved):
    """First and last name must be right; the order and a middle name do not matter."""
    typed, saved = plain(typed), plain(saved)
    return bool(typed) and len(typed) >= min(2, len(saved)) and all(word in saved for word in typed)


def identify(db, number, name):
    """Roll number or ID, and the name, both as on the card -> (person, None) or (None, what is wrong)."""
    address = request.remote_addr or "?"
    count, since = wrong.get(address, (0, 0))
    if time.time() - since > TRY_MINUTES * 60:
        count = 0
    if count >= far.many(TRIES):
        return None, f"Too many tries. Wait {TRY_MINUTES} minutes, or go to the main gate."
    text, name = (number or "").strip()[:30], (name or "")[:60]
    rows = db.execute("SELECT * FROM people WHERE active = 1 AND kind != 'visitor' AND (code = ? COLLATE NOCASE OR (number != '' AND number = ? COLLATE NOCASE)) LIMIT 200",
                      (text, text)).fetchall() if text else []
    person = next((r for r in rows if same_name(name, r["name"])), None)
    if person:
        return person, None
    if len(wrong) > 5000:
        wrong.clear()
    wrong[address] = (count + 1, since if count else time.time())
    return None, "This number and name do not belong together in the register. Write both exactly as on your ID card."


def register(app, db, admin, answer, setting, tools):
    def picture():
        file = request.files.get("photo")
        return enroll.open_picture(file.read() if file else b"")

    @app.post("/phones/<int:number_>/remove")
    def phones_remove(number_):
        db().execute("UPDATE phones SET active = 0 WHERE id = ?", (number_,))
        db().commit()
        return answer(True, "The phone is disconnected.", url_for("gate"))

    @app.context_processor
    def join_link():
        """For the People page: the code with which students and staff register."""
        def join_code():
            address = anywhere("/join") if setting("phone_on") and setting("join_on") and setting("face_on") else None
            return {"image": qr_image(address), "address": address} if address else None

        def scanner_code():
            """For the page Main gate: security opens this on the own phone and signs in."""
            address, near = anywhere("/phone"), link("/phone")
            return {"image": qr_image(address), "address": address, "near": near if near != address else None} if address else None

        def permission_code():
            address = anywhere("/permission") if setting("phone_on") else None
            return {"image": qr_image(address), "address": address} if address else None

        def wifi_code():
            """{"name", "image", "hotspot"}: the Wi-Fi a phone needs. The image only when an administrator has written name and password in Settings."""
            name = setting("wifi_name")
            return {"name": name or wifi["name"], "image": qr_image(wifi_text(name, setting("wifi_password"))) if name else None, "hotspot": wifi["address"] == HOTSPOT}
        return {"join_code": join_code, "scanner_code": scanner_code, "permission_code": permission_code, "everywhere": far.online, "line_made": lambda: bool(setting("relay_on") and setting("relay_url")), "wifi_code": wifi_code, "phone_seen": lambda: time.strftime("%H:%M", time.localtime(seen["at"])) if seen["at"] else ""}

    @app.get("/join/poster")
    def join_poster():
        what = "permission" if request.args.get("what") == "permission" else "join"
        address = anywhere("/" + what)
        return render_template("poster.html", what=what, address=address, image=qr_image(address) if address else None, on=setting("phone_on") and (what == "permission" or setting("join_on")))

    # ---------------------------------------------------------------- phone of security
    @app.get("/phone")
    def phone_home():
        if not g.user:
            return render_template("phone_in.html", error=None, who=""), 401
        return render_template("phone.html", face_on=bool(setting("face_on") and enroll.ready()))

    @app.post("/phone/in")
    def phone_sign_in():
        """Security signs in with ID and password. The phone can then only scan cards, and it is the only device of this account (accounts.py)."""
        who = request.form.get("who", "")[:80]
        user, problem = accounts.on_phone(db(), who, request.form.get("password", "")[:200], request, g.far)
        if problem:
            db().commit()
            return render_template("phone_in.html", error=problem, who=who), 401
        session.clear()
        key, now, name = secrets.token_urlsafe(24), database.now(), accounts.device_name(request.user_agent)
        db().execute("UPDATE phones SET active = 0 WHERE user_id = ?", (user["id"],))
        number = db().execute("INSERT INTO phones (name, key, user_id, created_at, used_at) VALUES (?, ?, ?, ?, ?)", (name, key, user["id"], now, now)).lastrowid
        activity.add(db(), user["name"], "Phones", f"{name} connected for the main gate.")
        reply = redirect(url_for("phone_home"))
        reply.set_cookie(COOKIE, f"{number}.{key}", max_age=DAYS * 86400, httponly=True, samesite="Lax", secure=g.far)
        accounts.bind(db(), user, request, reply, secure=g.far)
        db().commit()
        return reply

    @app.post("/phone/leave")
    def phone_leave():
        if g.get("phone"):
            db().execute("UPDATE phones SET active = 0 WHERE id = ?", (g.phone["id"],))
            db().commit()
        session.clear()
        reply = make_response(render_template("phone_note.html", title="This phone is disconnected", text="You can close this page. The account stays on this phone: open the link again and sign in."))
        reply.delete_cookie(COOKIE)
        return reply

    @app.post("/phone/check")
    def phone_check():
        """A photo of the card, or the typed ID."""
        way = "out" if request.form.get("way") == "out" else "in"
        if "photo" not in request.files:
            if request.form.get("scan") == "1":                    # the browser has read the QR code itself
                return jsonify(tools.check(tools.ours(request.form.get("code", "")[:300]), way, "phone"))
            return jsonify(tools.check(request.form.get("code"), way))
        shot = picture()
        if shot is None:
            return jsonify(ok=False, title="No picture", message="The photo could not be read. Try again.")
        text = enroll.read_qr(shot)
        if not text:
            return jsonify(ok=False, title="No code found", again=True, message="Hold the phone about 15 cm above the QR code, with light on the card. Or type the ID.")
        if request.form.get("last") and request.form["last"] == text:      # the same card is still in front of the camera
            return jsonify(ok=True, same=True)
        return jsonify({**tools.check(tools.ours(text), way, "phone"), "text": text})

    @app.post("/phone/unlock/<code>")
    def phone_unlock(code):
        return tools.unlock(code)

    @app.post("/phone/out/<code>")
    def phone_let_out(code):
        return tools.let_out(code)

    @app.post("/phone/face/<code>")
    def phone_face(code):
        """Security takes a photo of a person who agreed. The photo is thrown away, the numbers stay."""
        person = tools.find(code)
        if not setting("face_on"):
            return answer(False, "Face recognition is switched off in Settings.")
        if request.form.get("agreed") != "1":
            return answer(False, "Ask the person first.")
        saved, message = tools.save_face(person, picture(), "at the gate")
        db().commit()
        return answer(saved, f"{message} From now on no scan is needed." if saved else message)
