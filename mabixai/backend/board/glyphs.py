"""Single-stroke "marker" glyphs so Mab Cat can write on the board like a person, stroke by stroke.

Each glyph is a list of strokes; each stroke is a list of (x, y) points in a box 0.6 wide and 1.0 tall
(y grows downwards, like the screen). The robot and the console animate the points in order.
Digits 0-9 and + - × ÷ = ? are enough for arithmetic; words are spoken, not written.
"""
import math

W = 0.6          # glyph width (height is 1.0)
GAP = 0.22       # space between glyphs of one number
OP_GAP = 0.42    # space around operators


def _arc(cx, cy, rx, ry, a0, a1, step=12):
    """Points on an ellipse from angle a0 to a1 (degrees; 0 = right, 90 = down)."""
    n = max(2, int(abs(a1 - a0) / step) + 1)
    return [(cx + rx * math.cos(math.radians(a0 + (a1 - a0) * i / (n - 1))),
             cy + ry * math.sin(math.radians(a0 + (a1 - a0) * i / (n - 1)))) for i in range(n)]


def _dot(x, y):
    return [(x, y), (x + 0.004, y + 0.004)]


GLYPHS = {
    "0": [_arc(0.3, 0.5, 0.27, 0.48, -90, -450)],
    "1": [[(0.1, 0.22), (0.33, 0.0), (0.33, 1.0)]],
    "2": [_arc(0.3, 0.28, 0.25, 0.26, -160, 20) + [(0.03, 1.0), (0.58, 1.0)]],
    "3": [_arc(0.28, 0.26, 0.24, 0.24, -150, 90) + _arc(0.28, 0.74, 0.28, 0.26, -90, 150)],
    "4": [[(0.38, 0.0), (0.02, 0.68), (0.6, 0.68)], [(0.44, 0.28), (0.44, 1.0)]],
    "5": [[(0.55, 0.0), (0.12, 0.0), (0.09, 0.45)] + _arc(0.3, 0.68, 0.27, 0.3, -135, 140)],
    "6": [_arc(0.36, 0.62, 0.33, 0.6, -70, -180) + _arc(0.31, 0.73, 0.28, 0.26, 180, -150)],
    "7": [[(0.02, 0.0), (0.58, 0.0), (0.22, 1.0)]],
    "8": [_arc(0.3, 0.25, 0.22, 0.24, -90, -450), _arc(0.3, 0.73, 0.27, 0.27, -90, 270)],
    "9": [_arc(0.28, 0.3, 0.26, 0.28, 0, -360) + [(0.48, 1.0)]],
    "+": [[(0.05, 0.5), (0.55, 0.5)], [(0.3, 0.25), (0.3, 0.75)]],
    "-": [[(0.05, 0.5), (0.55, 0.5)]],
    "×": [[(0.1, 0.3), (0.5, 0.7)], [(0.5, 0.3), (0.1, 0.7)]],
    "÷": [[(0.05, 0.5), (0.55, 0.5)], _dot(0.3, 0.3), _dot(0.3, 0.7)],
    "=": [[(0.05, 0.4), (0.55, 0.4)], [(0.05, 0.62), (0.55, 0.62)]],
    "?": [_arc(0.3, 0.25, 0.24, 0.22, -160, 60) + [(0.3, 0.64)], _dot(0.3, 0.92)],
}
OPERATORS = set("+-×÷=?")


def tokens_width(tokens):
    """Width (in glyph heights) of tokens like ["12", "+", "7", "="]."""
    w = 0.0
    for i, tok in enumerate(tokens):
        if i:
            w += OP_GAP
        w += len(tok) * W + (len(tok) - 1) * GAP
    return w


def write(tokens, x, y, height):
    """Strokes for tokens written left to right from (x, y) at the given glyph height.
    Returns (strokes, glyph boxes): strokes are lists of [x, y] ints in board coordinates; each box is
    (token index, x, y, w, h) so callers can put dots under numbers."""
    strokes, boxes, cx = [], [], x
    for i, tok in enumerate(tokens):
        if i:
            cx += OP_GAP * height
        start = cx
        for j, ch in enumerate(tok):
            if j:
                cx += GAP * height
            for s in GLYPHS[ch]:
                strokes.append([[round(cx + px * height), round(y + py * height)] for px, py in s])
            cx += W * height
        boxes.append((i, round(start), round(y), round(cx - start), round(height)))
    return strokes, boxes
