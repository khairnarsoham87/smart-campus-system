r"""
detector.py - the AI "eyes".

Two YOLO models (in the models folder):
    yolov8n-pose.pt  finds PERSONS and 17 body points (shoulders, elbows, wrists, hips, knees...)
                     -> we need the body points for fight (fast arms) and fall (body lying flat)
    yolov8s.pt       finds OBJECTS: bags, laptops, mobile phones, cars, motorcycles... (it knows 80 kinds;
                     we keep only the ones our rules need: things that can be stolen, and vehicles)
                     "s" = small model: 3 times bigger than "n" and much better at bags. It runs only twice a
                     second (objects move slowly), so the extra time does not matter.

The AI only says WHAT and WHERE (a box). The RULES decide if it is an incident.
"""
import os
import time

import cv2
import numpy as np

MODELS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models")

BAGS = {"backpack", "handbag", "suitcase", "laptop", "cell phone"}   # things that can be left alone or stolen
VEHICLES = {"car", "motorcycle", "bus", "truck"}
ANIMALS = {"dog", "cow", "horse", "sheep", "elephant", "bear"}
WEAPONS = {"knife", "baseball bat"}
POINT_LIMIT = 0.35            # a body point the AI is less sure about than this is not used
# How sure the AI must be, per kind of object.  The AI knows only 80 kinds of things. Something it does not
# know (a writing board, a file) is called the most similar thing it knows (a flat board -> "laptop").
# A real laptop is usually found 80-90% sure, a look-alike only ~50-60%, so a laptop needs 70%.
SURE_NEEDED = {"backpack": 0.25, "handbag": 0.30, "suitcase": 0.30, "laptop": 0.70, "cell phone": 0.40,
               "knife": 0.50, "baseball bat": 0.50, "dog": 0.55, "cow": 0.55, "horse": 0.60, "sheep": 0.60, "elephant": 0.60, "bear": 0.70}
OTHER_SURE = 0.40             # cars, motorcycles, buses, trucks

# which body points are joined by a line when we draw the "skeleton"
BONES = [(5, 7), (7, 9), (6, 8), (8, 10), (5, 6), (5, 11), (6, 12), (11, 12), (11, 13), (13, 15), (12, 14), (14, 16)]


class Detector:
    def __init__(self, size=640, sure=0.4):
        from ultralytics import YOLO          # loaded here: the import takes a few seconds
        self.size = size                      # picture size for the AI: 480 = faster, 640 = normal, 800 = sharper
        self.object_seconds = 0.1             # how long objects() takes on this computer (measured while working)
        self.person_seconds = 0.1             # the same for persons()
        self.sure = sure                      # only boxes the AI is at least 40% sure about
        self.pose_model = YOLO(os.path.join(MODELS, "yolov8n-pose.pt"))
        self.object_model = YOLO(os.path.join(MODELS, "yolov8s.pt"))
        names = self.object_model.names       # {0: "person", 24: "backpack", 2: "car", ...}
        self.object_ids = [i for i, name in names.items() if name in BAGS | VEHICLES | ANIMALS | WEAPONS]
        self.threads = self._tune()

    def _tune(self):
        """How many processor cores should one AI look use? Measured on Soham's laptop (2 fast and 8 slow cores): 2 cores take 95 ms, 6 cores 130 ms,
        because the fast cores wait for the slow ones, and the live video has no cores left. So: try it for two seconds, take the smallest good number."""
        import torch
        picture = np.random.default_rng(1).integers(0, 255, (480, 640, 3), dtype=np.uint8)
        size, self.size = self.size, 480
        self.persons(picture)
        self.objects(picture)
        for model in (self.pose_model, self.object_model):        # this order of the numbers in memory is faster on a processor
            model.predictor.model.to(memory_format=torch.channels_last)
        most, times = max(1, (os.cpu_count() or 2) - 2), {}
        for threads in [n for n in (2, 3, 4, 6) if n <= most] or [1]:
            torch.set_num_threads(threads)
            self.persons(picture)
            looks = []
            for _ in range(5):
                begin = time.perf_counter()
                self.persons(picture)
                looks.append(time.perf_counter() - begin)
            times[threads] = sorted(looks)[1]
        best = min(times.values())
        threads = min(n for n, seconds in times.items() if seconds <= 1.2 * best)
        torch.set_num_threads(threads)
        self.size, self.object_seconds, self.person_seconds = size, 0.1, 0.1
        return threads

    def persons(self, picture):
        """-> [{"box": (x1, y1, x2, y2), "sure": 0.87, "points": 17 x (x, y, sure)}]"""
        started = time.time()
        result = self.pose_model.predict(picture, imgsz=self.size, conf=self.sure, verbose=False)[0]
        self.person_seconds = 0.9 * self.person_seconds + 0.1 * min(2.0, time.time() - started)
        found = []
        if len(result.boxes):
            boxes = result.boxes.xyxy.cpu().numpy()
            sures = result.boxes.conf.cpu().numpy()
            points = result.keypoints.data.cpu().numpy()
            for box, sure, body in zip(boxes, sures, points):
                found.append({"box": tuple(int(v) for v in box), "sure": float(sure), "points": body})
        return found

    def objects(self, picture):
        """-> [{"label": "backpack", "box": (x1, y1, x2, y2), "sure": 0.66}]  (bags, vehicles, animals, weapons)"""
        started = time.time()
        result = self.object_model.predict(picture, imgsz=self.size, conf=min(SURE_NEEDED.values()),
                                           classes=self.object_ids, verbose=False)[0]
        self.object_seconds = 0.8 * self.object_seconds + 0.2 * min(2.0, time.time() - started)
        found = []
        for b in result.boxes:
            label, sure = result.names[int(b.cls[0])], float(b.conf[0])
            if sure >= SURE_NEEDED.get(label, OTHER_SURE):
                found.append({"label": label, "box": tuple(int(v) for v in b.xyxy[0]), "sure": sure})
        return found


def zoom(picture):
    """1.0 for a webcam (640 x 480), 2.25 for a phone or IP camera with 1920 x 1080: text and lines grow with the picture."""
    height, width = picture.shape[:2]
    return max(1.0, min(height / 480, width / 640))


def draw_label(picture, text, x, y, color, text_color=(0, 0, 0)):
    size = zoom(picture)
    thick, gap = max(1, round(size)), lambda n: round(n * size)
    (w, h), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 0.55 * size, thick)
    x, y = max(0, min(x, picture.shape[1] - w - gap(8))), max(y, h + gap(6))
    cv2.rectangle(picture, (x, y - h - gap(6)), (x + w + gap(8), y + gap(2)), color, -1)
    cv2.putText(picture, text, (x + gap(4), y - gap(4)), cv2.FONT_HERSHEY_SIMPLEX, 0.55 * size, text_color, thick, cv2.LINE_AA)


def draw_body(picture, body, color):
    thick = round(2 * zoom(picture))
    for a, b in BONES:
        if body[a][2] >= POINT_LIMIT and body[b][2] >= POINT_LIMIT:
            cv2.line(picture, (int(body[a][0]), int(body[a][1])), (int(body[b][0]), int(body[b][1])), color, thick, cv2.LINE_AA)
