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

from . import cues

MODELS = os.path.expanduser(os.environ.get("MABCAT_VISION_MODELS", "~/.cache/mabcat/vision"))
FACE_TASK = os.path.join(MODELS, "face_landmarker.task")
HAND_TASK = os.path.join(MODELS, "hand_landmarker.task")


class Analyzer:
    def __init__(self, face_task=FACE_TASK, hand_task=HAND_TASK):
        self.face_task, self.hand_task = face_task, hand_task
        self._face = self._hand = None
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
            hr = self._hand.detect(frame) if ("affect" in mode or "sign" in mode) else None
        faces = [[(p.x, p.y) for p in f] for f in (fr.face_landmarks or [])]
        order = sorted(range(len(faces)), key=lambda i: -_area(faces[i]))  # the nearest (largest) face first
        faces = [faces[i] for i in order]
        blend = {}
        if order and fr.face_blendshapes:
            blend = {c.category_name: c.score for c in fr.face_blendshapes[order[0]]}
        hands = [[(p.x, p.y) for p in h] for h in (hr.hand_landmarks or [])] if hr else []
        out = cues.labels(faces, blend, hands, mode)
        out["ms"] = round((time.perf_counter() - t0) * 1000)
        return out


def _area(pts):
    x0, y0, x1, y1 = cues.face_box(pts)
    return (x1 - x0) * (y1 - y0)
