"""Read a number a child wrote with a finger on the board.

The robot and the console send the finger strokes (lists of x, y points), not a picture. Here the
strokes are split into digits, each digit is drawn into a 28 x 28 image the way the MNIST dataset
prepares its digits (fitted into 20 x 20, centred by its centre of mass), and a small convolutional
network reads it. Inference is plain numpy: no PyTorch at run time.

Model: digits_cnn.npz (about 160 KB), trained on MNIST with extra shapes, sizes and stroke widths by
train_digits.py. MNIST: Yann LeCun, Corinna Cortes and Christopher J.C. Burges (CC BY-SA 3.0).
"""
import os
import threading

import numpy as np

MODEL_PATH = os.path.join(os.path.dirname(__file__), "digits_cnn.npz")
SYMMETRIC = {0, 1, 8}  # a mirrored 0, 1 or 8 looks the same
_model = None
_lock = threading.Lock()


class HandwritingUnavailable(RuntimeError):
    pass


# ------------------------------------------------------------------ model
def _load():
    global _model
    with _lock:
        if _model is None:
            if not os.path.exists(MODEL_PATH):
                raise HandwritingUnavailable(f"digit model missing: {MODEL_PATH}")
            with np.load(MODEL_PATH) as z:
                _model = {k: z[k].astype(np.float32) for k in z.files}
    return _model


def available():
    return os.path.exists(MODEL_PATH)


def _conv(x, w, b):
    """Valid 2-D convolution: x (N, C, H, W), w (F, C, k, k) -> (N, F, H-k+1, W-k+1)."""
    k = w.shape[-1]
    p = np.lib.stride_tricks.sliding_window_view(x, (k, k), axis=(2, 3))      # N, C, H', W', k, k
    n, c, h, ww = p.shape[:4]
    cols = p.transpose(0, 2, 3, 1, 4, 5).reshape(n * h * ww, c * k * k)
    out = cols @ w.reshape(w.shape[0], -1).T + b
    return out.reshape(n, h, ww, -1).transpose(0, 3, 1, 2)


def _pool(x):
    n, c, h, w = x.shape
    return x[:, :, : h // 2 * 2, : w // 2 * 2].reshape(n, c, h // 2, 2, w // 2, 2).max(axis=(3, 5))


def classify(images):
    """images: (N, 28, 28) floats in [0, 1] -> (N, 10) probabilities."""
    m = _load()
    x = np.asarray(images, dtype=np.float32)[:, None]
    x = (x - 0.1307) / 0.3081
    x = _pool(np.maximum(_conv(x, m["c1w"], m["c1b"]), 0))
    x = _pool(np.maximum(_conv(x, m["c2w"], m["c2b"]), 0))
    x = np.maximum(x.reshape(len(x), -1) @ m["f1w"].T + m["f1b"], 0)
    z = x @ m["f2w"].T + m["f2b"]
    z = np.exp(z - z.max(axis=1, keepdims=True))
    return z / z.sum(axis=1, keepdims=True)


# ------------------------------------------------------------------ strokes -> images
def clean(strokes):
    """[[[x, y(, t)], ...], ...] -> list of (n, 2) float arrays, tiny accidental taps removed."""
    out = []
    for s in strokes or []:
        pts = np.asarray([p[:2] for p in s if len(p) >= 2], dtype=np.float32)
        if len(pts) == 0:
            continue
        out.append(pts)
    if not out:
        return out
    span = max(np.ptp(np.concatenate(out), axis=0).max(), 1.0)
    return [s for s in out if np.ptp(s, axis=0).max() >= 0.03 * span or len(s) >= 4] or out


def split_digits(strokes, max_digits=3):
    """Group strokes into digits by their left-right position (a "4" or "5" may take two strokes)."""
    if not strokes:
        return []
    items = sorted(strokes, key=lambda s: (s[:, 0].min() + s[:, 0].max()) / 2)
    groups = [[items[0]]]
    for s in items[1:]:
        g = np.concatenate(groups[-1])
        gx0, gx1 = g[:, 0].min(), g[:, 0].max()
        sx0, sx1 = s[:, 0].min(), s[:, 0].max()
        overlap = min(gx1, sx1) - max(gx0, sx0)
        narrow = max(min(gx1 - gx0, sx1 - sx0), 1.0)
        if overlap >= 0.3 * narrow or overlap > -0.04 * np.ptp(g[:, 1]):
            groups[-1].append(s)
        else:
            groups.append([s])
    while len(groups) > max_digits:  # too many pieces: join the two closest neighbours
        gaps = [np.concatenate(groups[i + 1])[:, 0].min() - np.concatenate(groups[i])[:, 0].max()
                for i in range(len(groups) - 1)]
        i = int(np.argmin(gaps))
        groups[i:i + 2] = [groups[i] + groups[i + 1]]
    return groups


def render(group, size=28, box=20, width=2.3, ss=4):
    """Draw one digit's strokes MNIST-style: fitted into box x box, centred by mass in size x size."""
    pts = np.concatenate(group)
    x0, y0 = pts.min(axis=0)
    span = max(np.ptp(pts, axis=0).max(), 1.0)
    scale = box * ss / span
    big = size * ss
    off = (big - np.ptp(pts, axis=0) * scale) / 2
    yy, xx = np.mgrid[0:big, 0:big].astype(np.float32) + 0.5
    img = np.zeros((big, big), dtype=bool)
    r2 = (width * ss / 2) ** 2
    for s in group:
        p = (s - (x0, y0)) * scale + off
        if len(p) == 1:
            p = np.vstack([p, p])
        seg = []
        for a, b in zip(p[:-1], p[1:]):  # sample every ss/2 px along the stroke
            n = max(2, int(np.hypot(*(b - a)) / (ss / 2)) + 1)
            seg.append(a + (b - a) * np.linspace(0, 1, n)[:, None])
        q = np.concatenate(seg)
        for i in range(0, len(q), 256):
            c = q[i:i + 256]
            d = (xx[..., None] - c[:, 0]) ** 2 + (yy[..., None] - c[:, 1]) ** 2
            img |= (d <= r2).any(axis=-1)
    small = img.reshape(size, ss, size, ss).mean(axis=(1, 3))
    m = small.sum()
    if m > 0:  # centre of mass to the middle, like MNIST
        cy, cx = (np.indices(small.shape) * small).reshape(2, -1).sum(axis=1) / m
        dy, dx = int(round(size / 2 - cy)), int(round(size / 2 - cx))
        moved = np.zeros_like(small)  # shift without wrapping round the edges
        moved[max(dy, 0):size + min(dy, 0), max(dx, 0):size + min(dx, 0)] = \
            small[max(-dy, 0):size + min(-dy, 0), max(-dx, 0):size + min(-dx, 0)]
        small = moved
    return small.astype(np.float32)


# ------------------------------------------------------------------ public
def read_number(strokes, max_digits=3):
    """Strokes -> {text, value, confidence, digits: [{digit, p, probs, mirrored_probs}]}.
    text/value are None when nothing was written."""
    groups = split_digits(clean(strokes), max_digits)
    if not groups:
        return {"text": None, "value": None, "confidence": 0.0, "digits": []}
    imgs = np.stack([render(g) for g in groups])
    probs = classify(imgs)
    mprobs = classify(imgs[:, :, ::-1])  # the same digits mirrored left-right
    digits = [{"digit": int(p.argmax()), "p": float(p.max()), "probs": p.round(4).tolist(),
               "mirrored_probs": mp.round(4).tolist()} for p, mp in zip(probs, mprobs)]
    text = "".join(str(d["digit"]) for d in digits)
    return {"text": text, "value": int(text), "confidence": float(np.prod([d["p"] for d in digits])),
            "digits": digits}


def prob_of(reading, expected):
    """How likely the child wrote `expected` (str of digits), given the reading."""
    if not reading["digits"] or len(reading["digits"]) != len(expected):
        return 0.0
    return float(np.prod([d["probs"][int(c)] for d, c in zip(reading["digits"], expected)]))


def mirrored(reading, expected):
    """Digits of `expected` that the child wrote facing the wrong way (e.g. Ɛ for 3)."""
    if not reading["digits"] or len(reading["digits"]) != len(expected):
        return []
    return [int(c) for d, c in zip(reading["digits"], expected)
            if int(c) not in SYMMETRIC and d["probs"][int(c)] < 0.3 and d["mirrored_probs"][int(c)] >= 0.8]


# ------------------------------------------------------------------ a photo of a notebook (the camera)
def _box_mean(img, r):
    """Mean over a (2r+1) square around each pixel (integral image), edges clamped."""
    p = np.pad(img, r + 1, mode="edge").astype(np.float64)
    c = p.cumsum(0).cumsum(1)
    k = 2 * r + 1
    s = c[k:, k:] - c[:-k, k:] - c[k:, :-k] + c[:-k, :-k]
    return (s / (k * k))[: img.shape[0], : img.shape[1]]


def _label(mask):
    """Connected regions (8-neighbour) -> label image and count; scipy when installed."""
    try:
        from scipy import ndimage
        lab, n = ndimage.label(mask, structure=np.ones((3, 3)))
        return lab, n
    except ImportError:
        lab = np.zeros(mask.shape, dtype=np.int32)
        n = 0
        for y0, x0 in zip(*np.nonzero(mask)):
            if lab[y0, x0]:
                continue
            n += 1
            stack = [(y0, x0)]
            lab[y0, x0] = n
            while stack:
                y, x = stack.pop()
                for dy in (-1, 0, 1):
                    for dx in (-1, 0, 1):
                        ny, nx = y + dy, x + dx
                        if 0 <= ny < mask.shape[0] and 0 <= nx < mask.shape[1] and mask[ny, nx] and not lab[ny, nx]:
                            lab[ny, nx] = n
                            stack.append((ny, nx))
        return lab, n


def _mnist(crop, size=28, box=20):
    """A digit's ink (bool array) -> 28 x 28 MNIST-style: fitted into 20 x 20, centred by its centre of mass."""
    h, w = crop.shape
    scale = box / max(h, w)
    nh, nw = max(1, int(round(h * scale))), max(1, int(round(w * scale)))
    ys = (np.arange(nh * 4) / (nh * 4) * h).astype(int)
    xs = (np.arange(nw * 4) / (nw * 4) * w).astype(int)
    big = crop[ys][:, xs].astype(np.float32)
    small = big.reshape(nh, 4, nw, 4).mean(axis=(1, 3))
    out = np.zeros((size, size), dtype=np.float32)
    oy, ox = (size - nh) // 2, (size - nw) // 2
    out[oy:oy + nh, ox:ox + nw] = small
    m = out.sum()
    if m > 0:
        cy, cx = (np.indices(out.shape) * out).reshape(2, -1).sum(axis=1) / m
        dy, dx = int(round(size / 2 - cy)), int(round(size / 2 - cx))
        out = np.roll(np.roll(out, dy, axis=0), dx, axis=1)
    return np.clip(out * 1.6, 0, 1)


def read_image(rgb, max_digits=3):
    """A number written in dark pen or pencil on light paper, held up to the camera -> the same answer as
    read_number. Only the middle of the picture is read; the biggest writing on one line counts."""
    img = np.asarray(rgb, dtype=np.float32)
    gray = img.mean(axis=2) if img.ndim == 3 else img
    h, w = gray.shape
    gray = gray[int(h * 0.12):int(h * 0.92), int(w * 0.12):int(w * 0.88)]
    step = max(1, gray.shape[1] // 240)
    gray = gray[::step, ::step]
    if gray.size == 0 or gray.std() < 4:
        return {"text": None, "value": None, "confidence": 0.0, "digits": []}
    bg = _box_mean(gray, max(4, gray.shape[1] // 24))
    ink = (gray < bg * 0.72) & (gray < np.percentile(gray, 60))
    lab, n = _label(ink)
    if not n:
        return {"text": None, "value": None, "confidence": 0.0, "digits": []}
    boxes = []
    for i in range(1, n + 1):
        ys, xs = np.nonzero(lab == i)
        if len(ys) < 12:
            continue
        y0, y1, x0, x1 = ys.min(), ys.max(), xs.min(), xs.max()
        if y1 - y0 < 0.08 * gray.shape[0]:
            continue  # specks, dots, the paper's lines seen edge-on
        if (x1 - x0) > 0.6 * gray.shape[1] or (y1 - y0) > 0.9 * gray.shape[0]:
            continue  # a ruled line, the page's edge or a shadow
        boxes.append([x0, y0, x1, y1, i])
    if not boxes:
        return {"text": None, "value": None, "confidence": 0.0, "digits": []}
    tallest = max(boxes, key=lambda b: b[3] - b[1])
    mid, th = (tallest[1] + tallest[3]) / 2, tallest[3] - tallest[1]
    line = [b for b in boxes if abs((b[1] + b[3]) / 2 - mid) < 0.6 * th and (b[3] - b[1]) > 0.35 * th]
    line.sort(key=lambda b: b[0])
    groups = []  # pieces that overlap left-right are one digit (a 4 or 5 in two strokes)
    for b in line:
        if groups and b[0] <= groups[-1][2] - 0.3 * (b[2] - b[0]):
            g = groups[-1]
            groups[-1] = [min(g[0], b[0]), min(g[1], b[1]), max(g[2], b[2]), max(g[3], b[3]), g[4] + [b[4]]]
        else:
            groups.append([b[0], b[1], b[2], b[3], [b[4]]])
    if len(groups) > max_digits:
        return {"text": None, "value": None, "confidence": 0.0, "digits": [], "too_many": len(groups)}
    imgs = []
    for x0, y0, x1, y1, ids in groups:
        crop = np.isin(lab[y0:y1 + 1, x0:x1 + 1], ids)
        thick = max(1, int(round(max(crop.shape) / 22)))  # thin pen at camera distance: thicken like MNIST
        if thick > 1:
            from numpy.lib.stride_tricks import sliding_window_view
            p = np.pad(crop, thick // 2 + 1)
            crop = sliding_window_view(p, (thick, thick)).max(axis=(2, 3))[:crop.shape[0] + 1, :crop.shape[1] + 1]
        imgs.append(_mnist(crop))
    probs = classify(np.stack(imgs))
    digits = [{"digit": int(p.argmax()), "p": float(p.max()), "probs": p.round(4).tolist()} for p in probs]
    text = "".join(str(d["digit"]) for d in digits)
    return {"text": text, "value": int(text), "confidence": float(np.prod([d["p"] for d in digits])), "digits": digits}
