r"""
"What does this person / bag look like?"  ->  a small colour fingerprint.

The AI (YOLO) only says "person" or "backpack". To follow the SAME person from camera 1 to camera 4,
we remember the colours of the clothes: the upper part (shirt, jacket) and the lower part (pants, skirt).

A fingerprint is a list of 21 numbers that add up to 1:
    18 numbers = how much of each colour (red, orange, yellow, ... pink), only for clear colours
     3 numbers = how much black, grey and white
Two fingerprints are compared with "histogram intersection": 1.0 = the same colours, 0.0 = nothing in common.

Honest limit (tell this in the viva): colours change with light, and two persons in the same uniform
look the same. So a match is only a POSSIBLE match. A security person must check the picture.
You do not run this file. engine.py uses it.
"""
import cv2
import numpy as np

HUE_BINS = 18                  # 18 colour steps of 20 degrees each
SAT_MIN = 60                   # less colourful than this = black / grey / white
DARK = 55                      # darker than this = black
BRIGHT = 185                   # brighter than this (and not colourful) = white
MIN_PIXELS = 60                # a smaller area gives no reliable colour
SMALL = 48                     # every area is shrunk to at most 48 x 48 pixels first (fast, and removes noise)
KP_CONF = 0.35

COLOR_WORDS = {                # hue in degrees (0-360) -> colour name, for the text on the dashboard
    "red": [(0, 15), (345, 360)], "orange": [(15, 40)], "yellow": [(40, 70)], "green": [(70, 165)],
    "sky blue": [(165, 200)], "blue": [(200, 255)], "purple": [(255, 290)], "pink": [(290, 345)],
}


def _hue_word(degrees):
    for word, ranges in COLOR_WORDS.items():
        for low, high in ranges:
            if low <= degrees < high:
                return word
    return "red"


def area_fingerprint(frame, box, light=1.0):
    """box = (x1, y1, x2, y2) -> {"hist": [21 numbers], "color": "blue"} or None if the area is too small.
    light = brightness correction (a darker camera is made brighter so black / grey / white compare fairly)."""
    height, width = frame.shape[:2]
    x1, y1, x2, y2 = [int(round(v)) for v in box]
    x1, y1 = max(0, x1), max(0, y1)
    x2, y2 = min(width, x2), min(height, y2)
    if (x2 - x1) * (y2 - y1) < MIN_PIXELS:
        return None
    crop = frame[y1:y2, x1:x2]
    scale = SMALL / max(crop.shape[:2])
    if scale < 1:
        crop = cv2.resize(crop, (max(1, int(crop.shape[1] * scale)), max(1, int(crop.shape[0] * scale))),
                          interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV).reshape(-1, 3).astype(np.int32)
    h, s, v = hsv[:, 0] * 2, hsv[:, 1], np.clip(hsv[:, 2] * light, 0, 255)   # OpenCV hue is 0-179, we use degrees 0-359
    colourful = (s >= SAT_MIN) & (v >= DARK) & ((v >= 110) | (s >= 110))   # dark + slightly coloured = still black
    hist = np.zeros(HUE_BINS + 3, np.float64)
    if colourful.any():
        bins = np.minimum(h[colourful] // (360 // HUE_BINS), HUE_BINS - 1)
        hist[:HUE_BINS] = np.bincount(bins, minlength=HUE_BINS)
    rest = ~colourful
    hist[HUE_BINS] = np.count_nonzero(rest & (v < DARK))                     # black
    hist[HUE_BINS + 2] = np.count_nonzero(rest & (v >= BRIGHT))              # white
    hist[HUE_BINS + 1] = np.count_nonzero(rest) - hist[HUE_BINS] - hist[HUE_BINS + 2]   # grey
    total = hist.sum()
    if total <= 0:
        return None
    hist /= total
    top = int(np.argmax(hist))
    if top < HUE_BINS:
        word = _hue_word(top * (360 // HUE_BINS) + 10)
        if word == "orange" and np.median(v[colourful]) < 140:
            word = "brown"                                  # dark orange looks brown
    else:
        word = ("black", "grey", "white")[top - HUE_BINS]
    return {"hist": [round(float(x), 4) for x in hist], "color": word}


def _light_correction(frame, box):
    """Each camera has its own light. We make the middle brightness of the whole person the same (120)
    on every camera, so a black shirt stays "black" on a bright camera and on a dark one."""
    height, width = frame.shape[:2]
    x1, y1, x2, y2 = [int(round(v)) for v in box]
    crop = frame[max(0, y1):min(height, y2), max(0, x1):min(width, x2)]
    if crop.size == 0:
        return 1.0
    middle = float(np.median(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)))
    return float(np.clip(120.0 / max(middle, 1.0), 0.6, 1.8))


def _point(kp, k):
    if kp is None or kp[k][2] < KP_CONF:
        return None
    return float(kp[k][0]), float(kp[k][1])


def person_fingerprint(frame, box, kp=None):
    """Colours of the upper and lower body. kp = the 17 body points from the pose model (optional).
    Returns {"upper": {...}, "lower": {...}, "text": "red top, blue bottom"} or None."""
    x1, y1, x2, y2 = box
    w, h = x2 - x1, y2 - y1
    if w < 8 or h < 24:
        return None
    # default: guess the body parts from the box
    upper = [x1 + 0.25 * w, y1 + 0.18 * h, x2 - 0.25 * w, y1 + 0.48 * h]
    lower = [x1 + 0.28 * w, y1 + 0.58 * h, x2 - 0.28 * w, y1 + 0.88 * h]
    # better: use shoulders (5, 6) and hips (11, 12) when the pose model found them
    ls, rs, lh, rh = (_point(kp, k) for k in (5, 6, 11, 12))
    if ls and rs and lh and rh:
        top = (ls[1] + rs[1]) / 2
        hip = (lh[1] + rh[1]) / 2
        if hip - top > 0.12 * h:
            left = min(ls[0], rs[0], lh[0], rh[0])
            right = max(ls[0], rs[0], lh[0], rh[0])
            pad = 0.15 * (right - left)
            upper = [left + pad, top + 0.1 * (hip - top), right - pad, hip - 0.05 * (hip - top)]
            lower = [left + pad, hip + 0.1 * (y2 - hip), right - pad, hip + 0.7 * (y2 - hip)]
    elif ls and rs and y2 - (ls[1] + rs[1]) / 2 > 0.05 * h:       # sitting close to a camera: only the shirt under the shoulders is visible
        top = (ls[1] + rs[1]) / 2
        left, right = sorted((ls[0], rs[0]))
        pad = 0.15 * (right - left)
        upper = [left + pad, top + 0.05 * (y2 - top) + 4, right - pad, y2 - 3]
        lower = [0, 0, 0, 0]
    elif h < 1.6 * w:                                             # only a head: its colours say nothing about the clothes
        return None
    light = _light_correction(frame, box)
    up = area_fingerprint(frame, upper, light)
    low = area_fingerprint(frame, lower, light)
    if up is None and low is None:
        return None
    parts = []
    if up:
        parts.append(f"{up['color']} top")
    if low:
        parts.append(f"{low['color']} bottom")
    return {"upper": up, "lower": low, "text": ", ".join(parts)}


def same_colours(a, b):
    """Two area fingerprints -> 0.0 (nothing in common) ... 1.0 (same colours)."""
    if not a or not b:
        return None
    return float(np.minimum(np.array(a["hist"]), np.array(b["hist"])).sum())


def same_person(a, b):
    """Two person fingerprints -> 0.0 ... 1.0. The upper body counts more (it is bigger and easier to see)."""
    if not a or not b:
        return 0.0
    up = same_colours(a.get("upper"), b.get("upper"))
    low = same_colours(a.get("lower"), b.get("lower"))
    if up is not None and low is not None:
        return 0.6 * up + 0.4 * low
    if up is not None:
        return 0.9 * up            # only one part visible: a little less sure
    if low is not None:
        return 0.9 * low
    return 0.0
