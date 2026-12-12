"""Colour and shape of what a child holds up in the middle of the picture (the colour and shape games).

Pure numpy (no MediaPipe, no OpenCV), so it is tested in the main server's environment.

colours: the share of the middle of the picture that is clearly red, orange, yellow, green, blue, purple or pink.
         Skin-like colours are left out, so a hand is not "orange".
shape:   the biggest clear blob in the middle (a coloured toy or card, or a shape drawn in dark pen on paper and
         filled in here) -> circle, square, rectangle or triangle, from how much of its smallest box it fills
         (circle about 0.79, square or rectangle about 1, triangle about 0.5) and that box's sides.
These are simple measures, good enough for a game; they are not object recognition.
"""
import numpy as np

COLOURS = ("red", "orange", "yellow", "green", "blue", "purple", "pink")
SHAPES = ("circle", "square", "rectangle", "triangle")
GRID_W = 96  # the middle of the picture is looked at this wide


def _middle(rgb):
    h, w = rgb.shape[:2]
    box = rgb[int(h * 0.18):int(h * 0.88), int(w * 0.22):int(w * 0.78)]
    step = max(1, box.shape[1] // GRID_W)
    return box[::step, ::step].astype(np.float32) / 255.0


def hsv(rgb):
    """rgb floats 0-1 (..., 3) -> hue degrees 0-360, saturation 0-1, value 0-1."""
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    mx, mn = rgb.max(axis=-1), rgb.min(axis=-1)
    d = mx - mn
    s = np.where(mx > 1e-6, d / np.maximum(mx, 1e-6), 0.0)
    h = np.zeros_like(mx)
    nz = d > 1e-6
    rr = nz & (mx == r)
    gg = nz & (mx == g) & ~rr
    bb = nz & ~rr & ~gg
    h[rr] = (60 * ((g[rr] - b[rr]) / d[rr])) % 360
    h[gg] = 60 * ((b[gg] - r[gg]) / d[gg]) + 120
    h[bb] = 60 * ((r[bb] - g[bb]) / d[bb]) + 240
    return h, s, mx


def colour_names(h, s, v):
    """Per pixel: index into COLOURS, or -1 (grey, white, black, skin-like)."""
    out = np.full(h.shape, -1, dtype=np.int8)
    vivid = (s > 0.42) & (v > 0.28)
    skin = (h >= 5) & (h <= 38) & (s < 0.62) & (v > 0.3)
    ok = vivid & ~skin
    bins = ((h < 12) | (h >= 345), (h >= 12) & (h < 40), (h >= 40) & (h < 70), (h >= 70) & (h < 165),
            (h >= 165) & (h < 255), (h >= 255) & (h < 295), (h >= 295) & (h < 345))
    for i, m in enumerate(bins):
        out[ok & m] = i
    return out


def colours(rgb):
    """{colour: share of the middle} for the colours that cover at least 2% of it."""
    mid = _middle(rgb)
    names = colour_names(*hsv(mid))
    total = names.size
    return {c: round(float((names == i).sum()) / total, 3) for i, c in enumerate(COLOURS)
            if (names == i).sum() >= 0.02 * total}


# ------------------------------------------------------------------ shapes
def _components(mask):
    """Connected regions (4-neighbour) of a small boolean mask -> list of (ys, xs) arrays, biggest first."""
    h, w = mask.shape
    seen = np.zeros_like(mask, dtype=bool)
    regions = []
    for y0, x0 in zip(*np.nonzero(mask)):
        if seen[y0, x0]:
            continue
        stack, ys, xs = [(y0, x0)], [], []
        seen[y0, x0] = True
        while stack:
            y, x = stack.pop()
            ys.append(y)
            xs.append(x)
            for ny, nx in ((y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1)):
                if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not seen[ny, nx]:
                    seen[ny, nx] = True
                    stack.append((ny, nx))
        regions.append((np.array(ys), np.array(xs)))
    regions.sort(key=lambda r: -len(r[0]))
    return regions


def _fill_holes(mask):
    """A drawn outline -> the filled shape: everything the border cannot reach without crossing ink."""
    h, w = mask.shape
    outside = np.zeros_like(mask, dtype=bool)
    stack = [(y, x) for y in range(h) for x in (0, w - 1) if not mask[y, x]] + \
            [(y, x) for x in range(w) for y in (0, h - 1) if not mask[y, x]]
    for y, x in stack:
        outside[y, x] = True
    while stack:
        y, x = stack.pop()
        for ny, nx in ((y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1)):
            if 0 <= ny < h and 0 <= nx < w and not mask[ny, nx] and not outside[ny, nx]:
                outside[ny, nx] = True
                stack.append((ny, nx))
    return ~outside


def classify_blob(ys, xs):
    """(shape name or None, fill of its smallest box, long side / short side)."""
    n = len(ys)
    if n < 30:
        return None, 0.0, 0.0
    pts = np.stack([xs, ys], axis=1).astype(np.float32)
    pts -= pts.mean(axis=0)
    best = None
    for deg in range(0, 90, 3):  # the smallest box over rotations: a tilted square is still a square
        a = np.radians(deg)
        rot = pts @ np.array([[np.cos(a), -np.sin(a)], [np.sin(a), np.cos(a)]], dtype=np.float32)
        w, h = np.ptp(rot[:, 0]) + 1, np.ptp(rot[:, 1]) + 1
        if best is None or w * h < best[0]:
            best = (w * h, w, h)
    area, w, h = best
    fill = n / area
    ratio = max(w, h) / max(1.0, min(w, h))
    if fill >= 0.88:
        name = "square" if ratio < 1.3 else "rectangle"
    elif 0.68 <= fill < 0.88 and ratio < 1.35:
        name = "circle"
    elif 0.36 <= fill < 0.64:
        name = "triangle"
    else:
        name = None
    return name, round(float(fill), 2), round(float(ratio), 2)


def shape(rgb):
    """{"shape": name or None, "fill", "ratio"} for the biggest clear blob in the middle of the picture."""
    mid = _middle(rgb)
    h, s, v = hsv(mid)
    names = colour_names(h, s, v)
    total = names.size
    candidates = [names >= 0, _fill_holes((v < 0.35) & (s < 0.5))]  # a coloured thing, or a shape drawn in dark pen
    found = {"shape": None, "fill": 0.0, "ratio": 0.0}
    for mask in candidates:
        regions = _components(mask)
        if not regions:
            continue
        ys, xs = regions[0]
        if not (0.03 * total <= len(ys) <= 0.7 * total):
            continue
        if ys.min() == 0 or xs.min() == 0 or ys.max() == mask.shape[0] - 1 or xs.max() == mask.shape[1] - 1:
            continue  # cut off by the edge of the middle: not the whole shape
        name, fill, ratio = classify_blob(ys, xs)
        if name:
            return {"shape": name, "fill": fill, "ratio": ratio}
        found = {"shape": None, "fill": fill, "ratio": ratio}
    return found


def look(rgb):
    """What the games need from one picture (rgb uint8 array, H x W x 3)."""
    return {"colours": colours(rgb), **shape(rgb)}
