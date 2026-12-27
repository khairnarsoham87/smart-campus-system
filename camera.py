r"""
camera.py - reads pictures from ONE camera.

Works with:  0, 1 (webcam)  |  rtsp://... (CP Plus / Dahua / Hikvision / NVR)  |  http://.../video (phone, IP Webcam app)
             |  a video file (plays again and again, useful for a demo)

A CCTV camera sends 25 pictures a second. If the AI is slower, pictures pile up and the video falls behind.
So a helper thread reads all the time and keeps only the NEWEST picture for the AI.
The same thread also remembers the last seconds as small JPEGs: that is how a clip can start 5 s BEFORE an incident.
"""
import os
import re
import threading
import time
from collections import deque

import cv2

MAX_WIDTH = 1280          # bigger pictures (1080p, 4K) are made smaller: much faster
CLIP_FPS = 10             # pictures per second in the clips
CLIP_WIDTH = 960
CALM_FPS = 4              # when nothing moved for some seconds: fewer pictures are enough, it saves work
WEBCAM_WAIT = 0.9         # seconds. A working webcam sends a picture much faster than this
os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp")      # TCP: no grey, broken pictures
os.environ.setdefault("OPENCV_LOG_LEVEL", "ERROR")


def hide_password(link):
    """rtsp://admin:secret@10.0.0.5/... -> rtsp://admin:***@10.0.0.5/..."""
    return re.sub(r"(://[^:/@]+:).*@", r"\1***@", str(link))


def is_network(link):
    return str(link).lower().startswith(("rtsp://", "http://", "https://"))


def shrink(picture, width):
    if picture.shape[1] <= width:
        return picture
    way = cv2.INTER_AREA if picture.shape[1] >= 2 * width else cv2.INTER_LINEAR      # a little smaller: linear looks the same and is 3 times faster
    return cv2.resize(picture, (width, int(picture.shape[0] * width / picture.shape[1]) // 2 * 2), interpolation=way)


def open_source(link):
    link = str(link).strip()
    if link.isdigit():
        if os.name == "nt":
            cap = cv2.VideoCapture(int(link), cv2.CAP_DSHOW)          # Windows webcam: opens fast
            if cap.isOpened():
                return cap
        return cv2.VideoCapture(int(link))
    if is_network(link):                                              # give up after 8 seconds, never hang
        return cv2.VideoCapture(link, cv2.CAP_FFMPEG, [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 8000, cv2.CAP_PROP_READ_TIMEOUT_MSEC, 8000])
    if not os.path.isabs(link):
        link = os.path.join(os.path.dirname(os.path.abspath(__file__)), link)
    return cv2.VideoCapture(link)


def test_source(link):
    """For the "Test camera" button: (picture or None, message)."""
    cap = open_source(link)
    try:
        if not cap.isOpened():
            return None, "Could not connect. Check the address, user name, password and network."
        until = time.time() + 8
        picture = None
        good = 0
        while time.time() < until and good < 5:                       # the first webcam pictures are often dark
            ok, frame = cap.read()
            if ok and frame is not None:
                picture, good = frame, good + 1
            else:
                time.sleep(0.05)
        if picture is None:
            return None, "Connected, but no picture arrived."
        return picture, f"Connected. Picture size {picture.shape[1]} x {picture.shape[0]}."
    finally:
        cap.release()


class Camera:
    def __init__(self, link):
        self.link = str(link).strip()
        self.is_file = not self.link.isdigit() and not is_network(self.link)
        self.lock = threading.Lock()
        self.picture, self.picture_time, self.used_time = None, 0.0, 0.0
        self.recent = deque()             # (time, jpeg) of the last seconds
        self.keep_from = None             # an open incident needs pictures from this time on
        self.keep_seconds = 8.0
        self.moved_at = time.time()       # when something moved in the picture (the AI looks at moving pictures first)
        self.before = None                # (time, small grey picture) to compare with
        self.speed = 0.0                  # pictures per second that arrive
        self.status = "starting"          # starting / online / offline
        self.lost_at = time.time()        # since when there is no picture
        self.running = True
        self.thread = threading.Thread(target=self._keep_reading, daemon=True)
        self.thread.start()

    def _keep_reading(self):
        if os.name == "nt":                                           # reading comes before the AI work, also on a busy computer
            import ctypes
            kernel = ctypes.windll.kernel32
            kernel.GetCurrentThread.restype = ctypes.c_void_p
            kernel.SetThreadPriority(ctypes.c_void_p(kernel.GetCurrentThread()), 2)
        while self.running:
            cap = None
            try:
                cap = open_source(self.link)
                self._read_until_lost(cap)
            except Exception as error:                                # a broken camera must never stop the system
                print("Camera problem:", hide_password(error), flush=True)
            finally:
                if cap is not None:
                    cap.release()
            if not self.running:
                return
            self.status = "offline"
            self.lost_at = self.lost_at or time.time()
            for _ in range(30):                                       # try again after 3 seconds
                if not self.running:
                    return
                time.sleep(0.1)

    def _read_until_lost(self, cap):
        step = 1.0 / min(60.0, max(5.0, cap.get(cv2.CAP_PROP_FPS) or 25.0)) if self.is_file else 0
        last_good, last_clip, next_time = time.time(), 0.0, time.time()
        last_turn, counted, pictures = time.time(), time.time(), 0
        webcam = self.link.isdigit()
        if webcam:
            last_good += 4                                            # a webcam may need some seconds for its first picture
        while self.running and cap.isOpened():
            asked = time.time()
            ok, picture = cap.read()
            now = time.time()
            if webcam and now - asked > WEBCAM_WAIT:                  # unplugged: Windows waits 1 second and gives an old picture
                ok = False
            if not self.is_file and now - last_turn > 8:              # the laptop was asleep: a webcam then sends broken pictures
                print("The computer was asleep. Connecting the camera again.", flush=True)
                return
            last_turn = now
            if not ok or picture is None:
                if now - last_good > 1.8:
                    return
                if self.is_file:
                    cap.set(cv2.CAP_PROP_POS_FRAMES, 0)               # the video ended: play it again
                time.sleep(0.02)
                continue
            pictures += 1
            if now - counted >= 3:
                self.speed, pictures, counted = pictures / (now - counted), 0, now
            last_good = now
            picture = shrink(picture, MAX_WIDTH)
            with self.lock:
                self.picture, self.picture_time = picture, now
            self.status, self.lost_at = "online", None
            if now - last_clip >= 1.0 / CLIP_FPS - 0.01:
                last_clip = now
                self._remember(now, picture)
            if step:
                next_time = max(next_time + step, now - 0.2)
                time.sleep(max(0, next_time - time.time()))

    def _watch_motion(self, now, picture):
        """Compares small grey pictures about 3 times a second. Costs less than 1 ms."""
        if self.before and now - self.before[0] < 0.3:
            return
        grey = cv2.cvtColor(cv2.resize(picture, (320, 180), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
        grey = cv2.GaussianBlur(grey, (5, 5), 0)
        if self.before is None or now - self.before[0] > 3:
            self.moved_at = now
        elif cv2.countNonZero(cv2.threshold(cv2.absdiff(grey, self.before[1]), 10, 255, cv2.THRESH_BINARY)[1]) >= 8:
            self.moved_at = now
        self.before = now, grey

    def _remember(self, now, picture):
        picture = shrink(picture, CLIP_WIDTH)
        self._watch_motion(now, picture)
        if now - self.moved_at > 4 and self.keep_from is None and self.recent and now - self.recent[-1][0] < 1 / CALM_FPS - 0.01:
            return
        ok, jpeg = cv2.imencode(".jpg", picture, [cv2.IMWRITE_JPEG_QUALITY, 75])
        if not ok:
            return
        with self.lock:
            self.recent.append((now, jpeg.tobytes()))
            border = now - self.keep_seconds
            if self.keep_from is not None:
                border = min(border, self.keep_from)
            while self.recent and self.recent[0][0] < border:
                self.recent.popleft()

    def read(self):
        """The newest picture that was not used yet, or None."""
        with self.lock:
            if self.picture is None or self.picture_time <= self.used_time:
                return None, 0.0
            self.used_time = self.picture_time
            return self.picture.copy(), self.picture_time

    def newest(self):
        """For the live picture: the newest picture, also when the AI did not look at it yet."""
        with self.lock:
            return self.picture, self.picture_time

    def frames(self, start, end):
        with self.lock:
            return [(t, jpeg) for t, jpeg in self.recent if start <= t <= end]

    def offline_for(self):
        return 0.0 if self.status == "online" or self.lost_at is None else time.time() - self.lost_at

    def stop(self):
        self.running = False
        self.thread.join(timeout=3)
