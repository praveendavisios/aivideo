"""Download the MediaPipe models (Apache-2.0, Google) the vision worker uses.

  python -m mabixai.vision_worker.download_models        -> ~/.cache/mabcat/vision (or MABCAT_VISION_MODELS)
"""
import os
import sys
import urllib.request

from .analyzer import MODELS

BASE = "https://storage.googleapis.com/mediapipe-models"
FILES = {
    "face_landmarker.task": f"{BASE}/face_landmarker/face_landmarker/float16/latest/face_landmarker.task",
    "hand_landmarker.task": f"{BASE}/hand_landmarker/hand_landmarker/float16/latest/hand_landmarker.task",
    # show and tell: everyday things (COCO) and a wider list (ImageNet)
    "efficientdet_lite0.tflite": f"{BASE}/object_detector/efficientdet_lite0/float16/latest/efficientdet_lite0.tflite",
    "efficientnet_lite0.tflite": f"{BASE}/image_classifier/efficientnet_lite0/float32/latest/efficientnet_lite0.tflite",
}


def main():
    os.makedirs(MODELS, exist_ok=True)
    for name, url in FILES.items():
        dest = os.path.join(MODELS, name)
        if os.path.exists(dest) and os.path.getsize(dest) > 100_000:
            print(f"have {dest}")
            continue
        print(f"downloading {url}")
        urllib.request.urlretrieve(url, dest + ".part")
        os.replace(dest + ".part", dest)
        print(f"saved {dest} ({os.path.getsize(dest) // 1024} KB)")
    print("ok")


if __name__ == "__main__":
    sys.exit(main())
