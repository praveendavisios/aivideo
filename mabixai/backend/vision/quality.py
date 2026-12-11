"""Picture quality of one JPEG: is it dark, overexposed, blurry, or the same picture again (a frozen camera)?

Pillow only, about 2 ms for a 320x240 frame. The picture is decoded, measured and dropped; nothing is kept but the
numbers and a hash (the hash cannot be turned back into a picture)."""
import hashlib
import io

from PIL import Image, ImageFilter, ImageStat

DARK = 25          # mean grey level (0-255) below which the picture is too dark to use
BRIGHT = 235       # ... above which it is washed out
BLURRY = 40.0      # variance of the Laplacian below which the picture is out of focus (320x240 grey)
MAX_BYTES = 300_000

_LAPLACE = ImageFilter.Kernel((3, 3), [0, 1, 0, 1, -4, 1, 0, 1, 0], scale=1, offset=128)


def measure(jpeg: bytes):
    """{"ok", "width", "height", "brightness", "sharpness", "digest", "issue"}; ok False when it is not a picture."""
    if not jpeg or len(jpeg) > MAX_BYTES:
        return {"ok": False, "issue": "too_large" if jpeg else "empty"}
    try:
        img = Image.open(io.BytesIO(jpeg))
        img.draft("L", (320, 240))  # JPEG: decode at a reduced size, much faster
        grey = img.convert("L")
    except Exception:  # noqa: BLE001 - a broken or cut-off frame
        return {"ok": False, "issue": "not_a_picture"}
    if grey.width > 320:
        grey = grey.resize((320, max(1, grey.height * 320 // grey.width)))
    brightness = ImageStat.Stat(grey).mean[0]
    sharpness = ImageStat.Stat(grey.filter(_LAPLACE)).var[0]
    issue = "dark" if brightness < DARK else "overexposed" if brightness > BRIGHT else \
        "blurry" if sharpness < BLURRY else None
    return {"ok": True, "width": img.width, "height": img.height, "brightness": round(brightness, 1),
            "sharpness": round(sharpness, 1), "digest": hashlib.sha1(jpeg).hexdigest()[:16], "issue": issue}
