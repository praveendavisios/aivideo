"""Pictures Mab Cat draws on the whiteboard while teaching.

Each picture is a short list of shapes in a 100 x 100 box. The console draws them as SVG; the robot
draws them with LVGL (circles, ellipses, rectangles, filled polygons, lines and arcs), one shape after
another, so the picture appears as if Mab Cat were drawing it. No image files and no image decoder on
the robot. Shapes (docs/mabcat/WEBSOCKET_PROTOCOL.md section 8):

  {"t": "circle",  "x", "y", "r"}                    "fill": "#rrggbb" or "bg" (the board's paper colour)
  {"t": "ellipse", "x", "y", "rx", "ry"}             "line": "#rrggbb" outline colour, "lw": line width
  {"t": "rect",    "x", "y", "w", "h", "r"}          r = corner radius
  {"t": "poly",    "pts": [x0, y0, x1, y1, ...]}     filled as a fan from its centre: keep it convex
                                                     (or star-shaped around the middle)
  {"t": "line",    "pts": [x0, y0, x1, y1, ...]}     an open line (line, lw)
  {"t": "arc",     "x", "y", "r", "a0", "a1"}        degrees, 0 = right, clockwise (line, lw)

pick(text) chooses the picture that fits a piece of lesson text (English and the launch languages).
"""
import math
import re

INK = "#1d2b53"


def C(x, y, r, fill="", line="", lw=0):
    return _shape("circle", fill, line, lw, x=x, y=y, r=r)


def E(x, y, rx, ry, fill="", line="", lw=0):
    return _shape("ellipse", fill, line, lw, x=x, y=y, rx=rx, ry=ry)


def R(x, y, w, h, r=0, fill="", line="", lw=0):
    return _shape("rect", fill, line, lw, x=x, y=y, w=w, h=h, r=r)


def P(pts, fill="", line="", lw=0):
    return _shape("poly", fill, line, lw, pts=list(pts))


def L(pts, line=INK, lw=4):
    return _shape("line", "", line, lw, pts=list(pts))


def A(x, y, r, a0, a1, line=INK, lw=4):
    return _shape("arc", "", line, lw, x=x, y=y, r=r, a0=a0, a1=a1)


def _shape(t, fill, line, lw, **geo):
    s = {"t": t, **{k: (round(v, 1) if isinstance(v, float) else v) for k, v in geo.items()}}
    if "pts" in s:
        s["pts"] = [round(v, 1) if isinstance(v, float) else v for v in s["pts"]]
    if fill:
        s["fill"] = fill
    if line and lw:
        s["line"], s["lw"] = line, lw
    return s


def _ray(cx, cy, r0, r1, deg, color, lw):
    a = math.radians(deg)
    return L([cx + r0 * math.cos(a), cy + r0 * math.sin(a), cx + r1 * math.cos(a), cy + r1 * math.sin(a)], color, lw)


def _star(cx, cy, outer, inner, fill, line="", lw=0):
    pts = []
    for i in range(10):
        a = math.radians(-90 + 36 * i)
        rr = outer if i % 2 == 0 else inner
        pts += [cx + rr * math.cos(a), cy + rr * math.sin(a)]
    return P(pts, fill, line, lw)


def _cloud(cx, cy, s, fill, edge):
    """A puffy cloud: an outline layer (edge colour, a little bigger) under the white layer."""
    parts = [(-15, 4, 11), (0, -4, 15), (15, 4, 11)]
    out = [C(cx + dx * s, cy + dy * s, r * s + 2.5, edge) for dx, dy, r in parts]
    out.append(R(cx - 17.5 * s, cy, 35 * s, 17.5 * s, 8 * s, edge))
    out += [C(cx + dx * s, cy + dy * s, r * s, fill) for dx, dy, r in parts]
    out.append(R(cx - 15 * s, cy + 2.5 * s, 30 * s, 12.5 * s, 6 * s, fill))
    return out


def _sun(cx, cy, r, face=True):
    out = [_ray(cx, cy, r + 6, r + 17, a, "#f59e0b", 5) for a in range(0, 360, 45)]
    out.append(C(cx, cy, r, "#ffc93c", "#e09f00", 3))
    if face:
        out += [C(cx - 7, cy - 4, 2.5, "#7c2d12"), C(cx + 7, cy - 4, 2.5, "#7c2d12"),
                C(cx - 10, cy + 4, 3, "#fda4af"), C(cx + 10, cy + 4, 3, "#fda4af"),
                A(cx, cy + 1, 9, 30, 150, "#7c2d12", 3)]
    return out


GREEN, GREEN_D = "#4ade80", "#15803d"

PICTURES = {
    "sun": ("☀️", _sun(50, 50, 20)),
    "cloud": ("☁️", _cloud(50, 52, 1.6, "#f8fafc", "#93c5fd")),
    "rain": ("🌧️", _cloud(50, 40, 1.4, "#e2e8f0", "#64748b") + [
        L([36, 64, 32, 76], "#3b82f6", 4), L([50, 64, 46, 76], "#3b82f6", 4), L([64, 64, 60, 76], "#3b82f6", 4),
        L([43, 80, 40, 90], "#3b82f6", 4), L([57, 80, 54, 90], "#3b82f6", 4)]),
    "weather": ("⛅", _sun(36, 36, 14, face=False) + _cloud(58, 60, 1.3, "#f8fafc", "#93c5fd")),
    "rainbow": ("🌈", [A(50, 80, r, 180, 360, c, 6) for r, c in
                       ((40, "#ef4444"), (34, "#fb923c"), (28, "#facc15"), (22, "#22c55e"), (16, "#3b82f6"), (10, "#a78bfa"))]
               + _cloud(14, 80, 0.55, "#f8fafc", "#93c5fd") + _cloud(86, 80, 0.55, "#f8fafc", "#93c5fd")),
    "plant": ("🌱", [
        L([50, 60, 50, 34], GREEN_D, 4),
        P([50, 46, 42, 36, 28, 36, 34, 46, 44, 50], GREEN, GREEN_D, 2.5),
        P([50, 38, 58, 28, 72, 26, 68, 36, 58, 40], GREEN, GREEN_D, 2.5),
        L([48, 45, 33, 40], GREEN_D, 2), L([52, 37, 69, 29], GREEN_D, 2),
        P([30, 66, 70, 66, 64, 92, 36, 92], "#d97706", "#92400e", 2.5),
        R(27, 60, 46, 9, 3, "#b45309", "#92400e", 2.5)]),
    "tree": ("🌳", [
        L([16, 92, 84, 92], "#65a30d", 4),
        R(44, 56, 12, 36, 3, "#92400e", "#78350f", 2.5),
        C(50, 34, 24.5, GREEN_D), C(32, 46, 18.5, GREEN_D), C(68, 46, 18.5, GREEN_D), C(50, 54, 18.5, GREEN_D),
        C(50, 34, 22, "#22c55e"), C(32, 46, 16, "#22c55e"), C(68, 46, 16, "#22c55e"), C(50, 54, 16, "#22c55e"),
        C(40, 40, 3.5, "#ef4444"), C(62, 46, 3.5, "#ef4444"), C(52, 26, 3.5, "#ef4444"), C(30, 52, 3.5, "#ef4444")]),
    "leaf": ("🍃", [
        L([18, 82, 10, 90], GREEN_D, 4),
        P([18, 82, 20, 60, 30, 40, 48, 26, 70, 18, 84, 16, 82, 32, 74, 52, 58, 70, 38, 80], GREEN, GREEN_D, 3),
        L([18, 82, 80, 20], GREEN_D, 3),
        L([34, 66, 30, 52], GREEN_D, 2), L([34, 66, 48, 70], GREEN_D, 2), L([48, 52, 46, 38], GREEN_D, 2),
        L([48, 52, 62, 56], GREEN_D, 2), L([62, 38, 62, 28], GREEN_D, 2), L([62, 38, 72, 40], GREEN_D, 2)]),
    "flower": ("🌸", [
        L([50, 52, 50, 94], GREEN_D, 4), P([50, 78, 60, 68, 72, 68, 64, 78, 54, 82], GREEN, GREEN_D, 2)]
        + [C(50 + 14 * math.cos(math.radians(a)), 36 + 14 * math.sin(math.radians(a)), 11, "#f9a8d4", "#db2777", 2.5)
           for a in range(-90, 270, 60)]
        + [C(50, 36, 9, "#facc15", "#ca8a04", 2.5)]),
    "seed": ("🌱", [
        P([8, 70, 92, 70, 92, 94, 8, 94], "#a16207", "#713f12", 2),
        L([50, 76, 50, 46], GREEN_D, 4),
        P([50, 56, 42, 46, 32, 46, 38, 56, 46, 58], GREEN, GREEN_D, 2),
        P([50, 50, 58, 42, 68, 42, 62, 50, 54, 53], GREEN, GREEN_D, 2),
        E(50, 80, 11, 6.5, "#fde68a", "#92400e", 2), L([16, 78, 22, 78], "#713f12", 3), L([74, 86, 82, 86], "#713f12", 3)]),
    "water": ("💧", [
        P([50, 12, 60, 28, 68, 42, 72, 56, 70, 68, 64, 78, 55, 85, 45, 85, 36, 78, 30, 68, 28, 56, 32, 42, 40, 28],
          "#60a5fa", "#1d4ed8", 3),
        A(50, 60, 18, 200, 250, "#dbeafe", 4),
        C(43, 60, 2.8, "#1e3a8a"), C(57, 60, 2.8, "#1e3a8a"), A(50, 64, 6, 30, 150, "#1e3a8a", 2.5)]),
    "earth": ("🌍", [
        C(50, 50, 33, "#60a5fa", "#1d4ed8", 3),
        P([34, 30, 46, 24, 52, 32, 46, 44, 36, 46, 28, 40], GREEN, GREEN_D, 2),
        P([56, 52, 68, 48, 76, 56, 72, 68, 60, 72, 54, 62], GREEN, GREEN_D, 2),
        P([30, 60, 38, 62, 40, 70, 34, 74, 28, 68], GREEN, GREEN_D, 2),
        A(50, 50, 26, 200, 240, "#dbeafe", 3)]),
    "moon": ("🌙", [
        C(46, 50, 30, "#fde68a", "#eab308", 3), C(62, 40, 25, "bg"),
        _star(80, 72, 7, 3, "#facc15"), _star(26, 18, 5, 2.2, "#facc15"), _star(86, 30, 4, 1.8, "#facc15")]),
    "star": ("⭐", [
        _star(50, 54, 40, 17, "#facc15", "#ca8a04", 3),
        C(42, 52, 2.8, "#7c2d12"), C(58, 52, 2.8, "#7c2d12"), A(50, 57, 6, 30, 150, "#7c2d12", 2.5),
        L([12, 16, 20, 22], "#f59e0b", 3), L([88, 16, 80, 22], "#f59e0b", 3), L([50, 2, 50, 8], "#f59e0b", 3)]),
    "fish": ("🐟", [
        P([66, 50, 88, 34, 88, 66], "#fb923c", "#c2410c", 2.5),
        E(44, 50, 26, 16, "#fb923c", "#c2410c", 3),
        P([38, 36, 50, 24, 56, 36], "#fdba74", "#c2410c", 2),
        A(52, 50, 10, 300, 60, "#fdba74", 3),
        C(30, 46, 4.5, "#ffffff", INK, 2), C(29, 46, 2, INK), A(28, 54, 4, 20, 120, INK, 2),
        C(16, 30, 3, "", "#60a5fa", 2), C(12, 18, 4.5, "", "#60a5fa", 2), C(20, 8, 2.5, "", "#60a5fa", 2)]),
    "bird": ("🐦", [
        L([20, 86, 86, 86], "#92400e", 4),
        P([26, 56, 8, 46, 12, 66], "#2563eb", "#1d4ed8", 2),
        L([40, 70, 38, 84], "#c2410c", 3), L([50, 70, 52, 84], "#c2410c", 3),
        E(44, 58, 21, 15, "#60a5fa", "#1d4ed8", 3), C(63, 41, 12, "#60a5fa", "#1d4ed8", 3),
        P([73, 38, 86, 42, 73, 46], "#fb923c", "#c2410c", 2),
        E(40, 57, 11, 6, "#93c5fd", "#1d4ed8", 2), C(66, 39, 2.5, INK)]),
    "cat": ("🐱", [
        P([28, 46, 30, 14, 50, 32], "#fdba74", "#c2410c", 3), P([72, 46, 70, 14, 50, 32], "#fdba74", "#c2410c", 3),
        P([33, 38, 33, 23, 44, 32], "#fda4af"), P([67, 38, 67, 23, 56, 32], "#fda4af"),
        C(50, 56, 27, "#fdba74", "#c2410c", 3),
        E(40, 52, 4, 5.5, INK), E(60, 52, 4, 5.5, INK), C(41.5, 50, 1.5, "#ffffff"), C(61.5, 50, 1.5, "#ffffff"),
        P([46, 60, 54, 60, 50, 64], "#f472b6"), A(46, 64, 4, 20, 160, INK, 2), A(54, 64, 4, 20, 160, INK, 2),
        L([30, 60, 12, 56], INK, 2), L([30, 65, 12, 67], INK, 2), L([70, 60, 88, 56], INK, 2), L([70, 65, 88, 67], INK, 2)]),
    "butterfly": ("🦋", [
        E(33, 38, 17, 15, "#a78bfa", "#6d28d9", 3), E(67, 38, 17, 15, "#a78bfa", "#6d28d9", 3),
        E(36, 63, 13, 11, "#f9a8d4", "#be185d", 3), E(64, 63, 13, 11, "#f9a8d4", "#be185d", 3),
        C(31, 36, 4.5, "#ffffff"), C(69, 36, 4.5, "#ffffff"), C(36, 64, 3, "#ffffff"), C(64, 64, 3, "#ffffff"),
        E(50, 52, 4, 22, INK), L([48, 32, 41, 18], INK, 2), L([52, 32, 59, 18], INK, 2),
        C(41, 18, 2.5, INK), C(59, 18, 2.5, INK)]),
    "apple": ("🍎", [
        L([50, 34, 53, 18], "#78350f", 4),
        P([53, 26, 62, 17, 73, 17, 67, 26, 58, 29], GREEN, GREEN_D, 2),
        C(50, 58, 28, "#ef4444", "#b91c1c", 3),
        A(50, 58, 20, 200, 250, "#fecaca", 4)]),
    "heart": ("❤️", [
        C(35, 40, 18.5, "#be123c"), C(65, 40, 18.5, "#be123c"), P([35, 38, 65, 38, 80, 50.5, 50, 88, 20, 50.5], "#be123c"),
        C(35, 40, 16, "#fb7185"), C(65, 40, 16, "#fb7185"), P([35, 40, 65, 40, 77.5, 50, 50, 84, 22.5, 50], "#fb7185"),
        A(35, 40, 10, 200, 260, "#ffe4e6", 3)]),
    "eye": ("👁️", [
        L([30, 33, 25, 24], INK, 3), L([50, 29, 50, 19], INK, 3), L([70, 33, 75, 24], INK, 3),
        E(50, 52, 35, 21, "#ffffff", INK, 3),
        C(50, 52, 14, "#3b82f6", "#1d4ed8", 2), C(50, 52, 6.5, INK), C(55, 47, 2.8, "#ffffff")]),
    "book": ("📖", [
        P([10, 26, 50, 34, 90, 26, 90, 84, 50, 90, 10, 84], "#3b82f6", "#1d4ed8", 2),
        P([50, 30, 15, 23, 15, 77, 50, 83], "#ffffff", "#1d4ed8", 3),
        P([50, 30, 85, 23, 85, 77, 50, 83], "#ffffff", "#1d4ed8", 3),
        L([50, 30, 50, 83], "#1d4ed8", 3)]
        + [L([21, y, 44, y + 4], "#93c5fd", 3) for y in (34, 44, 54, 64)]
        + [L([79, y, 56, y + 4], "#93c5fd", 3) for y in (34, 44, 54)]),
    "pencil": ("✏️", [
        L([8, 95, 30, 92, 48, 95], "#93c5fd", 3),
        P([22, 70, 64, 28, 76, 40, 34, 82], "#facc15", "#ca8a04", 2.5),
        P([22, 70, 34, 82, 13, 91], "#fde68a", "#ca8a04", 2),
        P([13, 91, 16, 83, 21, 88], INK),
        P([64, 28, 76, 40, 80, 36, 68, 24], "#cbd5e1", "#64748b", 2),
        P([68, 24, 80, 36, 87, 29, 75, 17], "#f472b6", "#be185d", 2)]),
    "lightbulb": ("💡", [_ray(50, 40, 30, 39, a, "#f59e0b", 4) for a in (180, 225, 270, 315, 360)] + [
        C(50, 40, 21, "#fde047", "#ca8a04", 3),
        P([40, 54, 60, 54, 57, 65, 43, 65], "#fde047", "#ca8a04", 2.5),
        L([44, 47, 47, 38, 50, 47, 53, 38, 56, 47], "#f97316", 2.5),
        R(41, 65, 18, 15, 3, "#9ca3af", "#4b5563", 2.5), L([41, 70, 59, 70], "#4b5563", 2), L([41, 75, 59, 75], "#4b5563", 2)]),
    "magnet": ("🧲", [
        A(50, 46, 22, 180, 360, "#ef4444", 14), R(21, 46, 14, 26, 0, "#ef4444"), R(65, 46, 14, 26, 0, "#ef4444"),
        R(21, 72, 14, 10, 0, "#e5e7eb", "#6b7280", 2), R(65, 72, 14, 10, 0, "#e5e7eb", "#6b7280", 2),
        L([16, 90, 10, 97], "#3b82f6", 3), L([28, 90, 28, 98], "#3b82f6", 3), L([72, 90, 72, 98], "#3b82f6", 3),
        L([84, 90, 90, 97], "#3b82f6", 3)]),
    "clock": ("⏰", [C(50, 52, 35, "#ffffff", "#1d4ed8", 4)]
              + [_ray(50, 52, 27, 31, a, INK, 3) for a in range(0, 360, 30)]
              + [L([50, 52, 50, 31], INK, 4), L([50, 52, 64, 58], INK, 3), C(50, 52, 3.5, "#ef4444")]),
    "house": ("🏠", [
        R(63, 22, 9, 20, 0, "#b91c1c"), C(70, 14, 3, "#cbd5e1"), C(75, 8, 4, "#cbd5e1"),
        P([12, 52, 50, 18, 88, 52], "#ef4444", "#b91c1c", 3),
        R(24, 50, 52, 40, 0, "#fde68a", "#b45309", 3),
        R(43, 64, 14, 26, 2, "#92400e", "#78350f", 2), C(54, 78, 1.6, "#facc15"),
        R(29, 58, 10, 10, 0, "#bae6fd", "#1d4ed8", 2), R(61, 58, 10, 10, 0, "#bae6fd", "#1d4ed8", 2)]),
    "abacus": ("🧮", [
        L([22, 84, 14, 95], "#92400e", 4), L([78, 84, 86, 95], "#92400e", 4),
        R(14, 18, 72, 66, 6, "", "#92400e", 5)]
        + [L([18, y, 82, y], "#a16207", 2) for y in (34, 51, 68)]
        + [C(x, 34, 5, "#ef4444", "#b91c1c", 1.5) for x in (23, 32, 41, 68, 77)]
        + [C(x, 51, 5, "#3b82f6", "#1d4ed8", 1.5) for x in (23, 32, 41, 50, 77)]
        + [C(x, 68, 5, "#22c55e", "#15803d", 1.5) for x in (23, 32, 59, 68, 77)]),
    "shapes": ("🔺", [
        C(30, 32, 17, "#60a5fa", "#1d4ed8", 3), R(54, 15, 33, 33, 4, GREEN, GREEN_D, 3),
        P([50, 52, 74, 90, 26, 90], "#facc15", "#ca8a04", 3)]),
    "car": ("🚗", [
        L([4, 86, 96, 86], "#9ca3af", 3),
        P([28, 48, 36, 32, 64, 32, 72, 48], "#ef4444", "#b91c1c", 3),
        P([12, 62, 18, 48, 82, 48, 88, 62, 88, 74, 12, 74], "#ef4444", "#b91c1c", 3),
        P([33, 47, 39, 36, 49, 36, 49, 47], "#bae6fd", "#1d4ed8", 2), P([53, 47, 53, 36, 62, 36, 67, 47], "#bae6fd", "#1d4ed8", 2),
        C(30, 74, 9.5, INK), C(70, 74, 9.5, INK), C(30, 74, 3.5, "#e5e7eb"), C(70, 74, 3.5, "#e5e7eb"),
        C(84, 58, 3, "#fde047")]),
    "boat": ("⛵", [
        L([50, 64, 50, 14], "#78350f", 3), P([50, 14, 61, 17, 50, 21], "#ef4444"),
        P([53, 18, 53, 58, 80, 58], "#ffffff", "#1d4ed8", 3), P([47, 24, 47, 58, 27, 58], "#fde68a", "#ca8a04", 3),
        P([12, 63, 88, 63, 76, 80, 24, 80], "#92400e", "#78350f", 3),
        L([4, 86, 16, 81, 28, 86, 40, 81, 52, 86, 64, 81, 76, 86, 96, 81], "#3b82f6", 4)]),
    "fire": ("🔥", [
        L([22, 93, 78, 84], "#92400e", 7), L([22, 84, 78, 93], "#78350f", 7),
        P([50, 8, 62, 28, 73, 48, 73, 66, 65, 80, 50, 87, 35, 80, 27, 66, 27, 48, 38, 28], "#f97316", "#c2410c", 3),
        P([50, 34, 58, 50, 62, 64, 56, 78, 44, 78, 38, 64, 42, 50], "#facc15"),
        P([50, 54, 54, 64, 53, 76, 47, 76, 46, 64], "#fef9c3")]),
    "wind": ("🌬️", [
        L([8, 34, 50, 34, 60, 30, 62, 22, 56, 17, 49, 21], "#60a5fa", 5),
        L([8, 52, 72, 52, 82, 56, 84, 64, 78, 70, 70, 66], "#60a5fa", 5),
        L([8, 70, 40, 70, 48, 74, 48, 82, 42, 85], "#93c5fd", 5),
        P([78, 22, 88, 14, 94, 20, 86, 28], GREEN, GREEN_D, 2)]),
    "music": ("🎵", [
        P([40, 26, 78, 17, 78, 27, 40, 36], "#6d28d9"),
        L([40, 30, 40, 72], "#6d28d9", 4), L([76, 22, 76, 64], "#6d28d9", 4),
        E(32, 72, 10, 8, "#a78bfa", "#6d28d9", 3), E(68, 64, 10, 8, "#a78bfa", "#6d28d9", 3),
        L([14, 40, 14, 58], "#f472b6", 3), E(10, 58, 5, 4, "#f472b6")]),
    "person": ("🧒", [
        L([42, 78, 40, 94], INK, 6), L([58, 78, 60, 94], INK, 6),
        L([34, 48, 20, 66], "#fdba74", 6), L([66, 48, 80, 66], "#fdba74", 6),
        P([34, 44, 66, 44, 72, 80, 28, 80], "#60a5fa", "#1d4ed8", 3),
        C(50, 26, 14, "#fdba74", "#c2410c", 2.5), A(50, 24, 13, 190, 350, "#78350f", 6),
        C(45, 26, 1.8, INK), C(55, 26, 1.8, INK), A(50, 29, 6, 30, 150, "#7c2d12", 2)]),
    "ball": ("⚽", [
        C(50, 52, 32, "#ef4444", "#b91c1c", 3), C(50, 52, 21, "#facc15"), C(50, 52, 10, "#3b82f6"),
        A(50, 52, 26, 200, 240, "#ffffff", 3), L([20, 92, 80, 92], "#9ca3af", 3)]),
    "flask": ("⚗️", [
        P([42, 16, 58, 16, 58, 42, 80, 86, 20, 86, 42, 42], "#e0f2fe"),
        P([30.5, 64, 69.5, 64, 80, 86, 20, 86], GREEN),
        P([42, 16, 58, 16, 58, 42, 80, 86, 20, 86, 42, 42], "", "#1d4ed8", 3),
        R(38, 11, 24, 6, 2, "#bae6fd", "#1d4ed8", 2),
        C(44, 76, 3, "#ffffff"), C(57, 71, 2.5, "#ffffff"), C(50, 54, 2.5, "", "#22c55e", 2), C(54, 44, 2, "", "#22c55e", 2)]),
    "coin": ("🪙", [
        C(50, 52, 32, "#facc15", "#ca8a04", 4), C(50, 52, 23, "", "#ca8a04", 2),
        _star(50, 52, 13, 5.5, "#fde68a", "#ca8a04", 1.5), A(50, 52, 27, 200, 240, "#fef9c3", 3)]),
}

# Words that point to each picture (English stems, then the launch languages' words, matched as text).
_EN = {
    "sun": r"sun\w*|solar|daylight|light|shadows?",
    "plant": r"plants?|seedlings?|photosynthesis|chlorophyll|grow\w*|crops?|gardens?|soil|roots?|stems?",
    "leaf": r"lea(?:f|ves)|stomat\w*|green",
    "tree": r"trees?|forests?|woods?|branch\w*|mango\w*",
    "flower": r"flowers?|petals?|pollen|pollinat\w*|blossom\w*|bloom\w*",
    "seed": r"seeds?|germinat\w*|sprout\w*",
    "water": r"water\w*|drops?|droplets?|evaporat\w*|vapou?r|liquids?|rivers?|oceans?|seas?|lakes?|condens\w*|melt\w*|ice",
    "rain": r"rain\w*|monsoon|showers?|storms?",
    "cloud": r"clouds?|cloudy|sky",
    "weather": r"weather|seasons?|climate|temperature",
    "rainbow": r"rainbows?|colou?rs?|paint\w*",
    "earth": r"earth|planets?|world|globe|maps?|countr(?:y|ies)|continents?|space",
    "moon": r"moon\w*|night\w*",
    "star": r"stars?|twinkl\w*",
    "fish": r"fish\w*|aquatic|gills?|ponds?",
    "bird": r"birds?|feathers?|nests?|fly|flying|wings?|eggs?|parrots?|crows?|sparrows?|peacocks?",
    "cat": r"animals?|cats?|kittens?|pets?|dogs?|pupp(?:y|ies)|cows?|mammals?|tails?",
    "butterfly": r"butterfl(?:y|ies)|insects?|bees?|caterpillars?|ants?|moths?",
    "apple": r"foods?|fruits?|apples?|eat\w*|vegetables?|healthy|nutri\w*|diet|meals?",
    "heart": r"hearts?|blood|body|health|love|kind\w*|feel\w*|emotions?",
    "eye": r"eyes?|see|seeing|sight|vision|look\w*|observ\w*|senses?",
    "book": r"books?|read\w*|stor(?:y|ies)|poems?|letters?|alphabets?|words?|spell\w*|grammar|sentences?|nouns?|verbs?",
    "pencil": r"writ\w*|draw\w*|pencils?|pens?|homework",
    "lightbulb": r"electric\w*|bulbs?|energy|power|ideas?|invent\w*|batter(?:y|ies)|circuits?",
    "magnet": r"magnet\w*|forces?|push\w*|pull\w*|attract\w*|repel\w*|iron",
    "clock": r"time|clocks?|hours?|minutes?|seconds?|days?|weeks?|calendar",
    "house": r"houses?|homes?|famil(?:y|ies)|shelters?|buildings?|neighbou?r\w*",
    "abacus": r"numbers?|count\w*|add|adds|added|adding|addition|plus|sums?|subtract\w*|minus|multipl\w*|divi\w*|maths?|"
              r"mathematics|digits?|tens|ones",
    "shapes": r"shapes?|circles?|squares?|triangles?|rectangles?|geometr\w*|angles?",
    "car": r"cars?|bus|buses|vehicles?|transport\w*|roads?|travel\w*|traffic|trains?|bicycles?",
    "boat": r"boats?|ships?|sail\w*|float\w*|sink\w*",
    "fire": r"fire\w*|heat\w*|hot|burn\w*|flames?|cook\w*|warm\w*",
    "wind": r"wind\w*|air|breath\w*|blow\w*|oxygen|carbon dioxide|gas(?:es)?|lungs?",
    "music": r"music\w*|songs?|sing\w*|sounds?|hear\w*|ears?|rhym\w*|noise",
    "person": r"people|persons?|friends?|child|children|boys?|girls?|community|helpers?|doctors?|teachers?|farmers?",
    "ball": r"games?|play\w*|sports?|balls?|exercise",
    "flask": r"science|experiment\w*|mix\w*|solutions?|chemicals?|materials?|matter|solids?|substances?",
    "coin": r"money|coins?|rupees?|paise|shop\w*|buy\w*|sell\w*|prices?|cost\w*",
}
_INDIC = {
    "sun": "सूरज|सूर्य|धूप|സൂര്യ|വെയിൽ|சூரிய|வெயில்|ಸೂರ್ಯ|ಬಿಸಿಲು|సూర్య|ఎండ",
    "plant": "पौध|ചെടി|സസ്യ|செடி|தாவர|ಸಸ್ಯ|ಗಿಡ|మొక్క",
    "tree": "पेड़|वृक्ष|മരം|മരങ്ങ|மரம்|மரங்க|ಮರ|చెట్టు|చెట్ల",
    "leaf": "पत्ती|पत्ता|पत्ते|ഇല|இலை|ಎಲೆ|ఆకు",
    "flower": "फूल|പൂവ|പൂക്ക|பூக்க|பூவ|ಹೂವ|ಹೂಗಳ|పువ్వు|పూలు",
    "water": "पानी|ജല|വെള്ള|நீர்|தண்ணீர்|ನೀರು|నీరు|నీళ్ళు",
    "rain": "बारिश|वर्षा|മഴ|மழை|ಮಳೆ|వర్షం|వాన",
    "earth": "पृथ्वी|धरती|ഭൂമി|பூமி|ಭೂಮಿ|భూమి",
    "moon": "चाँद|चांद|चंद्र|ചന്ദ്ര|അമ്പിളി|நிலா|சந்திர|ಚಂದ್ರ|చంద్ర",
    "fish": "मछली|മത്സ്യ|മീൻ|மீன்|ಮೀನು|చేప",
    "bird": "पक्षी|चिड़िया|പക്ഷി|பறவை|ಹಕ್ಕಿ|ಪಕ್ಷಿ|పక్షి",
    "cat": "जानवर|पशु|बिल्ली|മൃഗ|പൂച്ച|விலங்கு|பூனை|ಪ್ರಾಣಿ|ಬೆಕ್ಕು|జంతు|పిల్లి",
    "apple": "फलों|भोजन|खाना|പഴ|ഭക്ഷണ|பழம்|பழங்க|உணவு|ಹಣ್ಣು|ಆಹಾರ|పండు|పండ్ల|ఆహార",
    "book": "किताब|पुस्तक|कहानी|പുസ്തക|കഥ|புத்தக|கதை|ಪುಸ್ತಕ|ಕಥೆ|పుస్తక|కథ",
    "abacus": "संख्या|गिनती|जोड़|घटाना|ഗണിത|സംഖ്യ|கணக்கு|கூட்டல்|ಗಣಿತ|ಸಂಖ್ಯೆ|ಎಣಿಕೆ|గణిత|సంఖ్య|లెక్క",
    "house": "घर|വീട്|வீடு|ಮನೆ|ఇల్లు|ఇంటి",
    "heart": "दिल|शरीर|ഹൃദയ|ശരീര|இதய|உடல்|ಹೃದಯ|ದೇಹ|గుండె|శరీర",
}
_MATCH = {name: re.compile(r"\b(?:" + _EN[name] + r")\b" + ("|" + _INDIC[name] if name in _INDIC else ""), re.I)
          for name in _EN}

# what each kind of step shows when its words name nothing
KIND_DEFAULT = {"title": "book", "words": "book", "example": "lightbulb", "activity": "pencil", "recap": "lightbulb",
                "quiz": "lightbulb", "done": "star"}


def names():
    return list(PICTURES)


def scores(text):
    text = text or ""
    return {n: len(m.findall(text)) for n, m in _MATCH.items() if m.search(text)}


def pick(text, default=None, avoid=None):
    """The picture whose words appear most often in the text (ties: the first in the list)."""
    got = scores(text)
    if avoid and len(got) > 1:
        got.pop(avoid, None)
    if not got:
        return default
    order = list(PICTURES)
    return max(got, key=lambda n: (got[n], -order.index(n)))


def get(name):
    """{"name", "emoji", "shapes"} or None."""
    if name not in PICTURES:
        return None
    emoji, shapes = PICTURES[name]
    return {"name": name, "emoji": emoji, "shapes": shapes}
