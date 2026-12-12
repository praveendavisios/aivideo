"""From MediaPipe landmarks and blendshapes to the few labels the teacher uses. Pure functions (no MediaPipe
import), so they are tested in the main server's environment.

These are cues, not emotions: "puzzled" means brows lowered and lips pressed, not "the child is confused". The
server only acts on a cue together with how the answers are going (backend/vision/state.py). The weights below
are a first guess and have NOT been calibrated on children; see docs/mabcat/VISION.md, "Known limitations".
"""
# face mesh indices (MediaPipe Face Landmarker, 478 points)
NOSE, FOREHEAD, CHIN, EYE_L, EYE_R = 1, 10, 152, 33, 263
WRIST, MIDDLE_TIP = 0, 12

YAW_AWAY = 0.22     # nose this far from the middle of the eyes (share of eye distance): looking sideways
PITCH_DOWN = 0.62   # nose this far down between forehead and chin: looking down (writing, or at the desk)
PITCH_UP = 0.36


def _clamp(x):
    return max(0.0, min(1.0, float(x)))


def _avg(b, *names):
    vals = [float(b.get(n, 0.0)) for n in names]
    return sum(vals) / len(vals) if vals else 0.0


def expression_cues(b):
    """Blendshape scores (ARKit names, 0-1) -> {"smile", "surprise", "puzzled", "upset", "sad", "neutral"}."""
    smile = _avg(b, "mouthSmileLeft", "mouthSmileRight")
    brow_down = _avg(b, "browDownLeft", "browDownRight")
    brow_up = float(b.get("browInnerUp", 0.0))
    frown = _avg(b, "mouthFrownLeft", "mouthFrownRight")
    press = _avg(b, "mouthPressLeft", "mouthPressRight")
    wide = _avg(b, "eyeWideLeft", "eyeWideRight")
    jaw = float(b.get("jawOpen", 0.0))
    squint = _avg(b, "eyeSquintLeft", "eyeSquintRight")
    cues = {
        "smile": _clamp(smile),
        "surprise": _clamp((wide + jaw + brow_up) / 2.0) * (1 - _clamp(smile)),
        "puzzled": _clamp(0.6 * brow_down + 0.25 * max(press, float(b.get("mouthPucker", 0.0))) + 0.15 * squint
                          * 2) * (1 - _clamp(smile)),
        "upset": _clamp(0.5 * frown * 2 + 0.3 * brow_down + 0.2 * press) * (1 - _clamp(smile)),
        "sad": _clamp(0.6 * frown * 2 + 0.4 * brow_up) * (1 - _clamp(smile)),
    }
    cues["neutral"] = _clamp(1 - max(cues.values()))
    return {k: round(v, 2) for k, v in cues.items()}


def head_direction(pts):
    """pts: face landmarks [(x, y), ...] normalised 0-1. "screen", "down", or "away"."""
    try:
        nose, top, chin, el, er = pts[NOSE], pts[FOREHEAD], pts[CHIN], pts[EYE_L], pts[EYE_R]
    except (IndexError, TypeError):
        return None
    eye_w = abs(er[0] - el[0])
    face_h = chin[1] - top[1]
    if eye_w < 1e-4 or face_h < 1e-4:
        return None
    yaw = (nose[0] - (el[0] + er[0]) / 2) / eye_w
    pitch = (nose[1] - top[1]) / face_h
    if abs(yaw) > YAW_AWAY:
        return "away"
    if pitch > PITCH_DOWN:
        return "down"
    if pitch < PITCH_UP:
        return "away"
    return "screen"


def face_box(pts):
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def hands_summary(hands, chin_y=None):
    """hands: [[(x, y), ...21 points], ...]. -> (count, hands_up, low_hand). A hand is up when its wrist is above
    the chin (or the top 55% of the picture with no face) and the fingers point up; low: in the bottom 40%."""
    up, low = False, False
    line = chin_y if chin_y is not None else 0.55
    for h in hands or []:
        try:
            wrist, tip = h[WRIST], h[MIDDLE_TIP]
        except (IndexError, TypeError):
            continue
        if wrist[1] < line + 0.05 and tip[1] < wrist[1]:
            up = True
        if wrist[1] > 0.6:
            low = True
    return len(hands or []), up, low


def labels(faces, blendshapes, hands, mode):
    """The answer of /analyze. faces: list of landmark lists (largest first); blendshapes: dict for the largest
    face; hands: list of landmark lists. Only what the mode needs is computed and returned."""
    affect = "affect" in mode
    sign = "sign" in mode
    out = {"faces": len(faces or [])}
    main = faces[0] if faces else None
    if main is not None:  # its size says whether the child is too far from the camera
        out["face_box"] = [round(v, 3) for v in face_box(main)]
    if affect and main is not None:
        out["looking"] = head_direction(main)
        out["cues"] = expression_cues(blendshapes or {})
    if affect or sign:
        chin = main[CHIN][1] if main is not None and len(main) > CHIN else None
        n, up, low = hands_summary(hands, chin)
        out.update({"hands": n, "hands_up": up})
        if affect:
            out["writing"] = bool(out.get("looking") == "down" and low)
    return out
