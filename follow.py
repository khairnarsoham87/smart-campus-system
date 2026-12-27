"""
follow.py - the boxes on the live picture move with the people between two looks of the AI.

The AI looks 2 or 3 times a second at each camera, the live picture changes about 12 times a second. Without this the box stays behind and jumps.
Between two looks the body points are followed with "optical flow" (OpenCV): where did the small piece of picture around each point go?
Only for the eyes: rules, counting and names use what the AI really found.
"""
import cv2
import numpy as np

WIDTH = 320              # small grey pictures are enough, about 2 ms for each live picture
LOST = 28                # the piece of picture around a point looks different now (0 = the same): the person turned away or left
SURE = 0.35              # body points the AI is less sure about are not followed
SETTINGS = {"winSize": (15, 15), "maxLevel": 3, "criteria": (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 12, 0.03)}


def small(picture):
    height, width = picture.shape[:2]
    return cv2.cvtColor(cv2.resize(picture, (WIDTH, max(8, round(height * WIDTH / width))), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)


def move(overlay, picture):
    """-> the same drawing, but every person moved to the place in this newer picture. overlay["grey"] = the picture the AI saw."""
    if not overlay["people"] or overlay.get("grey") is None:
        return overlay
    grey, scale = small(picture), WIDTH / picture.shape[1]
    before, people = overlay.get("moved") or (overlay["grey"], overlay["people"])
    if before.shape != grey.shape:
        return overlay
    if grey.std() < 5:                                            # covered or black: nobody is visible
        return dict(overlay, people=[])
    points = [(i, k, body[k][0] * scale, body[k][1] * scale) for i, (_, body, _, _) in enumerate(people) for k in range(len(body)) if body[k][2] >= SURE]
    if not points:
        return overlay
    old = np.array([[x, y] for _, _, x, y in points], np.float32).reshape(-1, 1, 2)
    new, found, change = cv2.calcOpticalFlowPyrLK(before, grey, old, None, **SETTINGS)
    found = found.ravel().astype(bool) & (change.ravel() < LOST)
    steps = (new - old).reshape(-1, 2) / scale
    result = []
    for i, (box, body, text, color) in enumerate(people):
        mine = [(k, steps[n]) for n, (owner, k, _, _) in enumerate(points) if owner == i and found[n]]
        if len(mine) < 2 and sum(owner == i for owner, _, _, _ in points) >= 2:
            continue                                              # gone: no box in the empty air. The next look of the AI decides
        if len(mine) >= 2:
            middle = np.median([step for _, step in mine], axis=0)
            tall = max(1, box[3] - box[1])
            if np.abs(middle).max() < 0.4 * tall:
                body = np.array(body, np.float32, copy=True)
                body[:, :2] += middle
                for k, step in mine:                              # an arm moves differently from the rest, a lost point does not count
                    if np.abs(step - middle).max() < 0.15 * tall:
                        body[k][:2] += step - middle
                height, width = picture.shape[:2]
                x, y = (int(round(float(v))) for v in middle)
                left, top = 2 < box[0], 2 < box[1]                # an edge that lies on the border of the picture stays there
                right, bottom = box[2] < width - 2, box[3] < height - 2
                box = (max(0, box[0] + x * left), max(0, box[1] + y * top), min(width, box[2] + x * right), min(height, box[3] + y * bottom))
        result.append((box, body, text, color))
    overlay["moved"] = (grey, result)
    return dict(overlay, people=result)
