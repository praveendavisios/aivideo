"""MediaPipe Face Landmarker (with blendshapes) and Hand Landmarker, loaded on first use.

Both run on the CPU (about 15-30 ms for a 320x240 frame on a desktop). Model files come from
download_models.py into MABCAT_VISION_MODELS (default ~/.cache/mabcat/vision). Apache-2.0 models from Google;
no face recognition (nobody is identified), no picture is kept."""
import io
import os
import threading
import time

import numpy as np
from PIL import Image

from . import cues, looks

MODELS = os.path.expanduser(os.environ.get("MABCAT_VISION_MODELS", "~/.cache/mabcat/vision"))
FACE_TASK = os.path.join(MODELS, "face_landmarker.task")
HAND_TASK = os.path.join(MODELS, "hand_landmarker.task")
DETECT_TASK = os.path.join(MODELS, "efficientdet_lite0.tflite")    # COCO: 80 everyday things (show and tell)
CLASSIFY_TASK = os.path.join(MODELS, "efficientnet_lite0.tflite")  # ImageNet: 1000 things (show and tell)
NOT_SHOWN = {"person", "dining table", "chair", "couch", "bed", "tv", "laptop", "refrigerator", "oven", "toilet",
             "sink", "window shade", "window screen", "wall clock"}  # the room around the child, not what they hold


class Analyzer:
    def __init__(self, face_task=FACE_TASK, hand_task=HAND_TASK):
        self.face_task, self.hand_task = face_task, hand_task
        self._face = self._hand = None
        self._detect = self._classify = None
        self.lock = threading.Lock()  # a landmarker is not thread-safe
        self.loaded_at = None
        self.error = ""

    def _load(self):
        if self._face is not None:
            return
        from mediapipe.tasks.python import BaseOptions, vision
        self._face = vision.FaceLandmarker.create_from_options(vision.FaceLandmarkerOptions(
            base_options=BaseOptions(model_asset_path=self.face_task), running_mode=vision.RunningMode.IMAGE,
            num_faces=2, output_face_blendshapes=True, min_face_detection_confidence=0.5))
        self._hand = vision.HandLandmarker.create_from_options(vision.HandLandmarkerOptions(
            base_options=BaseOptions(model_asset_path=self.hand_task), running_mode=vision.RunningMode.IMAGE,
            num_hands=2, min_hand_detection_confidence=0.5))
        self.loaded_at = time.time()

    def ready(self):
        try:
            with self.lock:
                self._load()
            self.error = ""
            return True
        except Exception as exc:  # noqa: BLE001
            self.error = f"{exc.__class__.__name__}: {exc}"[:300]
            return False

    def analyze(self, jpeg: bytes, mode: str = "affect"):
        import mediapipe as mp
        img = Image.open(io.BytesIO(jpeg)).convert("RGB")
        if img.width > 640:
            img = img.resize((640, img.height * 640 // img.width))
        frame = mp.Image(image_format=mp.ImageFormat.SRGB, data=np.asarray(img))
        t0 = time.perf_counter()
        with self.lock:
            self._load()
            fr = self._face.detect(frame)
            hr = self._hand.detect(frame) if mode != "test" else None
        faces = [[(p.x, p.y) for p in f] for f in (fr.face_landmarks or [])]
        order = sorted(range(len(faces)), key=lambda i: -_area(faces[i]))  # the nearest (largest) face first
        faces = [faces[i] for i in order]
        blend = {}
        if order and fr.face_blendshapes:
            blend = {c.category_name: c.score for c in fr.face_blendshapes[order[0]]}
        aspect = img.width / max(1, img.height)  # hand shapes need square units: x in units of the height
        hands = [[(p.x * aspect, p.y) for p in h] for h in (hr.hand_landmarks or [])] if hr else []
        out = cues.labels(faces, blend, hands, mode)
        if "game" in mode:  # colour and shape games: what is held up in the middle of the picture
            out.update(looks.look(np.asarray(img)))
        out["ms"] = round((time.perf_counter() - t0) * 1000)
        return out


    def _load_objects(self):
        if self._detect is not None:
            return
        from mediapipe.tasks.python import BaseOptions, vision
        self._detect = vision.ObjectDetector.create_from_options(vision.ObjectDetectorOptions(
            base_options=BaseOptions(model_asset_path=DETECT_TASK), running_mode=vision.RunningMode.IMAGE,
            max_results=6, score_threshold=0.3))
        self._classify = vision.ImageClassifier.create_from_options(vision.ImageClassifierOptions(
            base_options=BaseOptions(model_asset_path=CLASSIFY_TASK), running_mode=vision.RunningMode.IMAGE,
            max_results=5, score_threshold=0.08))

    def objects(self, jpeg: bytes):
        """What the child holds up: the everyday things the detector finds (not people or furniture), nearest the
        middle and biggest first, then what the classifier sees in the middle of the picture."""
        import mediapipe as mp
        img = Image.open(io.BytesIO(jpeg)).convert("RGB")
        if img.width > 640:
            img = img.resize((640, img.height * 640 // img.width))
        w, h = img.size
        mid = img.crop((int(w * 0.15), int(h * 0.1), int(w * 0.85), int(h * 0.95)))
        t0 = time.perf_counter()
        with self.lock:
            self._load_objects()
            det = self._detect.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=np.asarray(img)))
            cls = self._classify.classify(mp.Image(image_format=mp.ImageFormat.SRGB, data=np.asarray(mid)))
        found = []
        for d in det.detections or []:
            c = d.categories[0]
            if c.category_name in NOT_SHOWN:
                continue
            b = d.bounding_box
            cx, cy = (b.origin_x + b.width / 2) / w, (b.origin_y + b.height / 2) / h
            size = b.width * b.height / (w * h)
            near = 1 - min(1.0, ((cx - 0.5) ** 2 + (cy - 0.5) ** 2) ** 0.5 * 1.6)
            found.append({"name": c.category_name, "score": round(c.score, 3), "source": "detector",
                          "rank": round(c.score * (0.5 + near) * (0.6 + min(size, 0.4)), 3)})
        found.sort(key=lambda x: -x["rank"])
        for c in (cls.classifications[0].categories if cls.classifications else []):
            found.append({"name": c.category_name, "score": round(c.score, 3), "source": "classifier"})
        return {"objects": found[:8], "ms": round((time.perf_counter() - t0) * 1000)}


def _area(pts):
    x0, y0, x1, y1 = cues.face_box(pts)
    return (x1 - x0) * (y1 - y0)
