# Smart Campus Surveillance and Incident Alert System

AI-assisted CCTV for a college. It watches the cameras, reports possible incidents once with a snapshot and a clip, checks who came in through the main gate, and keeps the attendance. A person always makes the decision.

Final-year diploma group project.

## What it does

- Reads webcams, phones and network cameras (RTSP, ONVIF) and finds 28 types of possible incidents
- One incident gives one alert, one snapshot and one clip, however long it lasts
- Students and staff register themselves with a QR code: details and a short video or a photo of the face. An administrator confirms every registration, only then the ID card appears on their phone
- One profile on the phone: ID card with QR code, asking for permission to leave, one correction, mobile number, own days. Nobody else can open or change it
- Links for registration and permission open on every phone, also at home. The entry never does: it is made only at the main gate
- Class teachers answer requests to go home early or to stay at home, on their own phone
- Permission to leave: with Allow the entry ends at once. Who stays inside or leaves without permission gets a red mark
- Main gate: QR ID card, face scan, visitor passes, and own entry with the phone. A photo, a screen or an old video is refused
- Leaving needs a permission: the exit camera reports who goes without one, and who hides the face
- People without a gate entry get a red box with a number on every camera, a list of their own, and one direct alert
- Incidents show the names of the people whose face was known at that moment
- Security accounts are made by an administrator, belong to an ID card and work on one device only
- Attendance for students, teaching, non-teaching, office and service staff, by branch, course and year, with colours for permission, late arrivals and CSV files
- Recordings, reports, evidence files with fingerprints, activity log

The entry at the gate works only for phones in the same Wi-Fi as the computer. The pages say which one, and can show a code that connects the phone.

Cameras, AI, register and recordings stay on one Windows computer. The cloud is not needed for them, and no recording leaves the computer. An administrator who opens Live on a connected phone sees small still pictures over an encrypted line.

## Links that open everywhere (optional)

`bridge/bridge.py` is a small program for a server in the internet. The computer of the college opens the line to it from the inside (`far.py`), so no port is opened. Everybody reaches only the pages for phones in `far.PAGES`. The pages of the administrator open only on a device that was connected with a code for one use (`remote.py`, address `/admin`).

With the switch "The links also work while this computer is off" the server keeps a small encrypted copy of the register (`twin.py`) and runs the same website with it while the college computer is off. Changes made there are taken over when the computer is on again. Numbers of saved faces, camera passwords, clips and recordings are never part of the copy.

1. Make a long random secret. Run `bridge/bridge.py` on a server with HTTPS (for example a free web service of Render, start command `python bridge/bridge.py`) with the environment variable `LINE_HASH` = SHA-256 of the secret.
2. Write the address and the secret into the settings `relay_url` and `relay_key` of `data/campus.db`.
3. Switch on Settings, Phones, "The links open everywhere, also at home".

## Start on your own laptop

You need Windows 10 or 11 (64-bit), a webcam, about 3 GB of free space, and internet for the first start.

1. On this page press **Code**, then **Download ZIP**.
2. Right-click the ZIP file, choose **Extract All**, and open the new folder. Do not start anything inside the ZIP file.
3. Double-click **START.bat**. If Windows says "Windows protected your PC", press **More info**, then **Run anyway**.
4. The first start takes 5 to 20 minutes, because it downloads the libraries (about 300 MB). If Python 3.12 is missing, it offers to install it. Leave the black window open.
5. The window of Smart Campus opens by itself, and an icon appears on the desktop. From now on the icon starts the system in a few seconds, also without internet.
6. Sign in with the first user (see `DEMO_GUIDE.md`, in Marathi) and change the password at once.

Every laptop has its own empty register. Nothing is shared between two laptops.

## If something does not start

| What you see | What to do |
| --- | --- |
| "Setup did not finish" | Check the internet connection and double-click `START.bat` again |
| "The name of this folder is too long" | Move the folder to `C:\SmartCampus` |
| A text with "DLL" | Install the [Visual C++ files from Microsoft](https://aka.ms/vs/17/release/vc_redist.x64.exe), then `START.bat` again |
| "Port 5000 is used by another program" | Close the other program, or restart the laptop |
| The administrator forgot the password | Double-click `NEW_PASSWORD.bat` on this laptop and type a new one |
| The camera is offline | Close Zoom, Teams and the Camera app, and look for a camera key on the keyboard |

## Built with

Python, OpenCV, Ultralytics YOLOv8, Flask, Waitress, SQLite, and plain HTML, CSS and JavaScript. The AI models in `models` were made by others, see `models/README.md`.

## Privacy

Faces are saved only for people who agreed, as numbers and not as pictures, and can be deleted at any time. The folder `data` (register, pictures, clips) is never part of this repository.

## Limits

The system was tested with staged scenes on one laptop. Fights, weapons, fire, climbing, vehicles, animals and real CP Plus cameras were not tested in real life. AI makes mistakes, so every alert is checked by a person.
