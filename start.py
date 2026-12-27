"""
start.py - started by START.bat or by the icon on the desktop. Starts the AI engine and the website, and opens the window of the app (window.py).
To stop everything: Settings, System health, "Stop the system", or close the black window.
"""
import os
import subprocess
import sys
import threading
import time
import urllib.request

import speed
import window

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
PORT = 5000
ADDRESS = f"http://127.0.0.1:{PORT}"


def already_running():
    """The text of /ping of the system that runs now, or "" when there is none."""
    try:
        text = urllib.request.urlopen(ADDRESS + "/ping", timeout=2).read().decode()
        return text if "Smart Campus system" in text else ""
    except Exception:
        return ""


def end_old():
    """The files are newer than the system that runs: it ends, so that this double-click starts the new one. -> True when the place is free."""
    import psutil
    for line in psutil.net_connections("tcp"):
        if line.status == psutil.CONN_LISTEN and line.laddr.port == PORT and line.pid:
            old = psutil.Process(line.pid)
            if old.name().lower() in ("python.exe", "pythonw.exe") and "start.py" in " ".join(old.cmdline()):
                old.kill()
                psutil.wait_procs([old], timeout=10)
                time.sleep(6)                                     # its AI engine sees within 3 seconds that it is alone, finishes its files and ends
                return not already_running()
    return False


def stop():
    """From the website. The engine sees within 3 seconds that this program is gone, finishes its files and ends too."""
    import far
    print("Stopped from the website.", flush=True)

    def end():
        threading.Timer(12, os._exit, [0]).start()                # no internet: not longer than this
        far.bye()                                                 # the links go on with the copy at once
        os._exit(0)
    threading.Timer(1.5, end).start()


def when_closed():
    """The black window is closed: Windows gives 5 seconds. Without a word the links would wait half a minute for this computer."""
    import ctypes

    @ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint)
    def told(event):
        if event in (2, 5, 6):                                    # closed, signed out, Windows stops
            import far
            work = threading.Thread(target=far.bye, args=(True,), daemon=True)
            work.start()
            work.join(4.2)
        return 0
    when_closed.keep = told                                       # Windows calls it later: it must not be thrown away
    ctypes.windll.kernel32.SetConsoleCtrlHandler(told, 1)


def keep_engine_running():
    while True:
        engine = subprocess.Popen([sys.executable, os.path.join(HERE, "engine.py"), str(os.getpid())])
        engine.wait()
        print("The AI engine stopped. Starting it again in 3 seconds...", flush=True)
        time.sleep(3)


if __name__ == "__main__":
    running = already_running()
    if running and running.split()[-1] != window.version():
        print("Smart Campus was updated. The old version ends now, the new one starts in a few seconds.", flush=True)
        running = "" if end_old() else running
    if running:
        print("Smart Campus is already running. Opening the window.")
        window.show(ADDRESS)
        sys.exit()
    speed.full_speed()
    from waitress import serve

    import byhand
    import far
    import phone
    from web import app
    print("=" * 62)
    print("  SMART CAMPUS SURVEILLANCE")
    print(f"  Open in the browser:  {ADDRESS}")
    print("  This window may be minimised. Closing it stops the system.")
    print("=" * 62, flush=True)
    threading.Thread(target=keep_engine_running, daemon=True).start()
    threading.Thread(target=phone.serve_when_wanted, args=(app,), daemon=True).start()      # only when it is switched on in Settings
    threading.Thread(target=far.keep_open, args=(app,), daemon=True).start()                # the links that open everywhere, only with an address in the settings
    when_closed()
    byhand.resume()
    if "--no-browser" not in sys.argv:
        threading.Timer(2, window.show, [ADDRESS]).start()
        threading.Thread(target=window.make_icon_once, daemon=True).start()
    app.config["stop"] = stop
    try:
        serve(app, host="127.0.0.1", port=PORT, threads=16, _quiet=True)
    except OSError as error:
        print(f"\nPort {PORT} is used by another program ({error}).\nClose the old Smart Campus / web.py window and start again.")
        sys.exit(1)
