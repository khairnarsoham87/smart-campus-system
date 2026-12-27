"""
window.py - Smart Campus as an app of its own: an icon on the desktop, a window without address bar and tabs.

The window is Microsoft Edge (on every Windows) or Google Chrome in its app mode, with an own small profile in data/window. Because of the own
profile the alarm sound works without a click first, and alerts also come while the window is minimised. Without both: the normal browser.
Nothing is installed and nothing is loaded from the internet.
"""
import os
import subprocess
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))


def version():
    """Changes when a program file or a page changes. So start.py knows that the system that runs now is older than the files."""
    files = [os.path.join(HERE, n) for n in os.listdir(HERE) if n.endswith(".py")] + [os.path.join(HERE, "templates", n) for n in os.listdir(os.path.join(HERE, "templates"))]
    return str(int(max(os.path.getmtime(f) for f in files)))
PROFILE = os.path.join(HERE, "data", "window")
DONE = os.path.join(HERE, "data", "icon_made.txt")      # the icon is made once for every place of this folder: who deletes it does not want it
FLAGS = ["--no-first-run", "--no-default-browser-check", "--disable-sync", "--disable-background-networking", "--disable-component-update",
         "--disable-features=Translate,msEdgeSidebarV2,msHubApps", "--autoplay-policy=no-user-gesture-required",
         "--disable-background-timer-throttling", "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows", "--start-maximized"]


def browser():
    places = [os.environ.get(name, "") for name in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")]
    for path in (r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe"):
        for place in places:
            if place and os.path.exists(os.path.join(place, path)):
                return os.path.join(place, path)
    return None


def show(address, profile=PROFILE):
    program = browser()
    try:
        if program:
            return subprocess.Popen([program, f"--app={address}", f"--user-data-dir={profile}", *FLAGS], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass
    webbrowser.open(address)


def make_icon(folder=None):
    """The icon on the desktop. It starts START.bat, or opens the window when the system is running already. -> True when it is there."""
    quote = lambda text: "'" + text.replace("'", "''") + "'"
    where = quote(folder) if folder else "([Environment]::GetFolderPath('Desktop'))"
    script = (f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path {where} 'Smart Campus.lnk')); "
              f"$s.TargetPath = {quote(os.path.join(HERE, 'START.bat'))}; $s.WorkingDirectory = {quote(HERE)}; "
              f"$s.IconLocation = {quote(os.path.join(HERE, 'static', 'app.ico'))}; $s.WindowStyle = 7; "
              "$s.Description = 'Smart Campus surveillance and alerts'; $s.Save()")
    try:
        return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def made_here():
    """False also after the folder got a new name or place: the old icon starts nothing any more."""
    try:
        with open(DONE, encoding="utf-8") as file:
            return HERE in file.read().splitlines()
    except OSError:
        return False


def make_icon_once():
    if os.name == "nt" and not made_here() and make_icon():
        with open(DONE, "w", encoding="utf-8") as file:
            file.write(f"The icon on the desktop was made for this folder. Delete this file to get it again.\n{HERE}\n")
