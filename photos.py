"""
photos.py - a photo on the wall, a poster or a portrait in a frame is not a person.

The AI finds people by their shape, so a portrait on the wall is a "person" for it. The difference: a real person moves, a photo never does.
Measured on 25 Dec with a portrait behind the laptop: its look stays 0.95 to 0.99 the same, also when the camera shakes or the light changes.
A real person who moves falls below 0.85 within a second or two. But somebody who sits very still can also stay above 0.95 for 10 seconds.
So stillness alone is not enough. There are three cases:
1. Head and shoulders that hang in the air (no hips, no legs, and the box does not reach the lower edge of the picture): this is how a portrait looks.
   Not counted until it moves. A real person behind a desk moves within a moment.
2. The whole body is visible: counted at once. Only when nothing at all moved for 30 seconds since the beginning it is a poster.
3. Close to the camera, cut off by the lower edge of the picture, or lying on the ground: always a person.
Only a small grey picture is kept in the memory while the person is visible. Nothing is saved.
"""
import cv2

SAME, MOVED = 0.90, 0.85     # how similar two looks are: above = nothing moved, below = something moved
LOOK_EVERY = 0.4             # seconds between two looks
MOVES = 2                    # looks with movement, one after the other: it is alive
BACK = 2.0                   # somebody walked past the photo: when it looks as before for 2 seconds it is a photo again
POSTER = 30                  # seconds without any movement: a poster of a whole person
REAL = 10                    # seconds with movement: a real person, no more doubt
FROZEN = 60                  # ... until nothing moved for a whole minute
SIZE = 48                    # height of the small grey picture
HIPS_AND_LEGS = range(11, 17)


def hangs_in_the_air(p, height):
    return p["box"][3] < 0.96 * height and max(p["body"][k][2] for k in HIPS_AND_LEGS) < 0.5


def grey_part(picture, x1, y1, x2, y2, scale):
    height, width = picture.shape[:2]
    x1, y1, x2, y2 = max(0, int(x1)), max(0, int(y1)), min(width, int(x2)), min(height, int(y2))
    if x2 - x1 < 4 or y2 - y1 < 4:
        return None
    small = cv2.resize(picture[y1:y2, x1:x2], (max(4, round((x2 - x1) * scale)), max(4, round((y2 - y1) * scale))), interpolation=cv2.INTER_AREA)
    return cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)


def first_look(p, picture, now, photo):
    x1, y1, x2, y2 = p["box"]
    scale = SIZE / max(1, y2 - y1)
    return {"at": now, "scale": scale, "tall": y2 - y1, "ref": grey_part(picture, x1, y1, x2, y2, scale),
            "photo": photo, "moves": 0, "moved": 0.0, "same": now, "real": False}


def similar(look, p, picture):
    """1.0 = looks exactly as in the first picture. The camera may have moved a little: the best place near the box counts."""
    if look["ref"] is None:
        return 0.0
    x1, y1, x2, y2 = p["box"]
    side = 0.2 * look["tall"]
    part = grey_part(picture, x1 - side, y1 - side, x2 + side, y2 + side, look["scale"])
    if part is None or part.shape[0] < look["ref"].shape[0] or part.shape[1] < look["ref"].shape[1]:
        return 0.0
    return float(cv2.matchTemplate(part, look["ref"], cv2.TM_CCOEFF_NORMED).max())


def is_photo(p, picture, now):
    """True = this "person" is only a picture of a person: do not count it, do not show it."""
    height, tall = picture.shape[0], p["box"][3] - p["box"][1]
    look = p.get("look")
    if look is None or not 0.6 < tall / max(1, look["last"]) < 1.6:      # new, or the number went over to somebody else
        look = p["look"] = first_look(p, picture, now, hangs_in_the_air(p, height))
        look["last"] = tall
        return look["photo"]
    if now - look["at"] < LOOK_EVERY:
        return look["photo"]
    passed, look["at"], look["last"] = min(1.0, now - look["at"]), now, tall
    if "lying" in p or p["box"][3] >= 0.96 * height:
        look.update(photo=False, same=now)
        return False
    score, hangs = similar(look, p, picture), hangs_in_the_air(p, height)
    if look["real"]:
        if score < SAME:                                          # compare with the newest look, not with the first one
            look.update(ref=(new := first_look(p, picture, now, False))["ref"], scale=new["scale"], tall=new["tall"], same=now)
        elif hangs and now - look["same"] >= FROZEN:
            look.update(photo=True, real=False, moved=0.0)
        return look["photo"]
    if score < MOVED:
        look["moves"] += 1
        look["moved"] += passed
        look["same"] = None
        if look["moves"] >= MOVES:
            look["photo"] = False
        look["real"] = look["moved"] >= REAL
    elif score >= SAME:
        look["moves"], look["same"] = 0, look["same"] or now
        if now - look["same"] >= (BACK if hangs else POSTER):
            look["photo"] = True
    return look["photo"]
