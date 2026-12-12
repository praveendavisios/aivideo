"""Pictures that show THIS maths problem being worked out, instead of the same small abacus every time.

scene(text, reveal) reads the arithmetic in a step or question ("7 + 5", "12 ÷ 3", "Ravi has 5 apples and gets
3 more", "share 12 sweets among 3 children", "3/4") and draws it as a short animation in the usual shape list
(pictures.py): things appear in the order a child would work it out, with pauses between the stages.

  add       the first group, "+", the second group; then a ring around them all and "= 7"
  sub       the whole group; then the ones taken away are crossed out one by one; then "= 4"
  mul       rows of things appear one row at a time (3 rows of 4); then "= 12"
  div       the things, then plates; they are dealt one round at a time onto the plates; then "= 4"
  bigger    (past 20, or too many to draw) a number line: jumps of hundreds, tens and ones from the first number
  fraction  a circle cut into equal slices, the counted slices coloured one by one

reveal=False (questions and "your turn" steps): the problem is drawn and the answer is not. No ring, no
dealing, no end point, the sum ends in "?". The child works it out from the picture.

Every shape has "at": when it starts, in ms from the start of the picture (older robots ignore it and draw the
shapes evenly one after another, which still reads in the right order).
"""
import math
import re

from ..board import glyphs, math_practice

INK = "#1d2b53"
ANSWER = "#16a34a"
MAX_SHAPES = 90      # the robot draws up to 96
MAX_POINTS = 640     # ... and up to 720 line points
ITEM_MS, PAUSE_MS = 120, 650

# small things to count: (match in the words, fill, outline, leaf/detail colour or "")
THINGS = (
    ("apple", r"apples?|fruits?|mangoes|mangos?|oranges?|सेब|आम|ആപ്പിൾ|മാങ്ങ|ஆப்பிள்|மாம்பழ|ಸೇಬು|ಮಾವು|ఆపిల్|మామిడి", "#ef4444", "#b91c1c", "#15803d"),
    ("ball", r"balls?|marbles?|गेंद|പന്ത|பந்து|ಚೆಂಡು|బంతి", "#3b82f6", "#1d4ed8", ""),
    ("coin", r"coins?|rupees?|rs\.?|₹|paise|money|सिक्के|रुपये|നാണയ|രൂപ|நாணய|ரூபாய்|ನಾಣ್ಯ|ರೂಪಾಯಿ|నాణే|రూపాయ", "#facc15", "#ca8a04", ""),
    ("star", r"stars?|stickers?|तारे|നക്ഷത്ര|நட்சத்திர|ನಕ್ಷತ್ರ|నక్షత్ర", "#facc15", "#ca8a04", ""),
    ("flower", r"flowers?|फूल|പൂ|பூ|ಹೂ|పువ్వు|పూలు", "#f472b6", "#db2777", "#facc15"),
    ("fish", r"fish(?:es)?|मछलि|മീൻ|மீன்|ಮೀನು|చేప", "#38bdf8", "#0369a1", ""),
    ("bird", r"birds?|पक्षी|चिड़िया|പക്ഷി|பறவை|ಹಕ್ಕಿ|పక్షి", "#fb923c", "#c2410c", ""),
    ("sweet", r"sweets?|candies|candy|chocolates?|laddoos?|ladoos?|मिठाई|ലഡ്ഡു|മിഠായി|மிட்டாய்|ಸಿಹಿ|మిఠాయి", "#c084fc", "#7e22ce", ""),
    ("pencil", r"pencils?|pens?|crayons?|पेंसिल|പെൻസിൽ|பென்சில்|ಪೆನ್ಸಿಲ್|పెన్సిల్", "#facc15", "#a16207", ""),
)
_THING_RE = [(n, re.compile(rf"(?:\b|^)(?:{pat})", re.I), f, l, d) for n, pat, f, l, d in THINGS]
DOT = ("dot", None, "#60a5fa", "#1d4ed8", "")
ROW_COLORS = (("#60a5fa", "#1d4ed8"), ("#f472b6", "#db2777"), ("#4ade80", "#15803d"), ("#facc15", "#ca8a04"),
              ("#fb923c", "#c2410c"), ("#c084fc", "#7e22ce"))
SECOND = ("#fb923c", "#c2410c")  # the second group in a sum

# story words -> the operation
_ADD = re.compile(r"\b(more|gets?|got|buys?|bought|finds?|found|joins?|joined|came|comes|added|altogether|in all|total|"
                  r"together|both|gave (?:him|her|them)|receives?|received)\b|मिल|और आए|കൂടി|ചേർ|சேர்|கூடுதல்|ಸೇರ|ಒಟ್ಟು|కలి|మొత్తం", re.I)
_SUB = re.compile(r"\b(left|remain\w*|ate|eats|eaten|gave away|gives away|lost|loses|flew away|flies away|broke|"
                  r"spent|sold|took away|fewer|less than|how many more|went away|popped|fell)\b|बचे|ബാക്കി|மீதி|ಉಳಿದ|మిగిలి", re.I)
_MUL = re.compile(r"\b(each|every|rows? of|groups? of|bags? of|boxes of|packets? of|times)\b|प्रत्येक|ഓരോ|ஒவ்வொரு|ಪ್ರತಿ|ప్రతి", re.I)
_DIV = re.compile(r"\b(share[sd]?|sharing|equally|divide[sd]?|split|among|between|each get|each gets?)\b|बाँट|ബാക്കി വീതം|പങ്കി|பகிர்|ಹಂಚ|పంచ", re.I)
_FRAC = re.compile(r"(?<![\d/])(\d{1,2})\s*/\s*(\d{1,2})(?![\d/])")
_FRAC_WORDS = (
    (re.compile(r"\b(?:a |one )?half\b|\bhalves\b|आधा|പകുതി|பாதி|ಅರ್ಧ|సగం", re.I), (1, 2)),
    (re.compile(r"\b(?:a |one )?third\b", re.I), (1, 3)),
    (re.compile(r"\b(?:a |one )?quarter\b|\bfourth\b|चौथाई|കാൽ|கால்|ಕಾಲು|పావు", re.I), (1, 4)),
    (re.compile(r"\bthree quarters\b", re.I), (3, 4)),
)


# ------------------------------------------------------------------ reading the problem
def _thing(text):
    for n, rx, f, l, d in _THING_RE:
        if rx.search(text or ""):
            return (n, rx, f, l, d)
    return DOT


def problem(text):
    """(op, a, b, stated_answer or None) for the one arithmetic problem in the text, or a fraction
    ("frac", n, d, None), else None. Symbols first ("7 + 5", "add 2 and 6", "3 x 4"), then a word problem with
    exactly two numbers and a word that says what happens ("gets 3 more", "ate 2", "share ... equally")."""
    t = math_practice._with_ops(text or "")
    m = math_practice._one_expression(t)
    if m:
        op = {"+": "add", "-": "sub", "*": "mul", "/": "div"}[m.group(2)]
        got = math_practice._check(op, int(m.group(1)), int(m.group(3)))
        if got:
            ans = re.match(r"\s*(?:=|is|equals|makes)\s*(\d+)", t[m.end():])
            return (*got, int(ans.group(1)) if ans else None)
    f = _FRAC.search(t)
    if f and 0 < int(f.group(2)) <= 12 and int(f.group(1)) <= int(f.group(2)):
        return ("frac", int(f.group(1)), int(f.group(2)), None)
    nums = [int(n) for n in re.findall(r"(?<![\d.])\d{1,3}(?!\d|\.\d)", t)]
    if len(nums) == 2:
        a, b = nums
        for op, rx in (("div", _DIV), ("mul", _MUL), ("sub", _SUB), ("add", _ADD)):
            if rx.search(t):
                got = math_practice._check(op, a, b) or (math_practice._check(op, b, a) if op in ("sub",) else None)
                if got:
                    return (*got, None)
    if not nums:
        for rx, (n, d) in _FRAC_WORDS:
            if rx.search(t):
                return ("frac", n, d, None)
    return None


def answer(op, a, b):
    return {"add": a + b, "sub": a - b, "mul": a * b, "div": a // b if b else None, "frac": None}[op]


# ------------------------------------------------------------------ drawing
class _Pic:
    def __init__(self):
        self.shapes, self.t = [], 0

    def add(self, s, gap=ITEM_MS):
        s["at"] = self.t
        self.shapes.append(s)
        self.t += gap
        return s

    def pause(self, ms=PAUSE_MS):
        self.t += ms

    def write(self, tokens, x, y, h, color=INK, gap=160, lw=3):
        """Digits and signs as pen strokes (board/glyphs.py), centred on x."""
        cx, out = x - glyphs.tokens_width(tokens) * h / 2, []
        for i, tok in enumerate(tokens):
            if i:
                cx += glyphs.OP_GAP * h
            for j, ch in enumerate(tok):
                if j:
                    cx += glyphs.GAP * h
                for st in glyphs.GLYPHS[ch]:
                    xs, ys = [p[0] for p in st], [p[1] for p in st]
                    if max(xs) - min(xs) < 0.05 and max(ys) - min(ys) < 0.05:  # the dots of ÷
                        dy = 0.12 if ys[0] < 0.5 else 0.88  # well clear of the bar, or it reads as +
                        out.append(self.add({"t": "circle", "x": round(cx + xs[0] * h, 1), "y": round(y + dy * h, 1),
                                             "r": round(lw * 0.55, 1), "fill": color}, gap))
                        continue
                    pts = []
                    for px, py in st:
                        pts += [round(cx + px * h, 1), round(y + py * h, 1)]
                    out.append(self.add({"t": "line", "pts": pts, "line": color, "lw": lw}, gap))
                cx += glyphs.W * h
        return out


def _item(pic, kind, x, y, r, fill, line, detail, gap=ITEM_MS):
    """One thing to count: one or two shapes."""
    name = kind[0]
    if name == "star":
        pts = []
        for i in range(10):
            a = math.radians(-90 + 36 * i)
            rr = r * 1.15 if i % 2 == 0 else r * 0.5
            pts += [round(x + rr * math.cos(a), 1), round(y + rr * math.sin(a), 1)]
        return [pic.add({"t": "poly", "pts": pts, "fill": fill, "line": line, "lw": 1.2}, gap)]
    if name == "fish":
        return [pic.add({"t": "poly", "pts": [round(x + r * .55, 1), y, round(x + r * 1.15, 1), round(y - r * .6, 1),
                                               round(x + r * 1.15, 1), round(y + r * .6, 1)], "fill": line}, 0),
                pic.add({"t": "ellipse", "x": round(x - r * .2, 1), "y": y, "rx": round(r * .9, 1), "ry": round(r * .6, 1),
                         "fill": fill, "line": line, "lw": 1.2}, gap)]
    if name == "pencil":
        return [pic.add({"t": "rect", "x": round(x - r * .35, 1), "y": round(y - r, 1), "w": round(r * .7, 1),
                         "h": round(r * 1.6, 1), "fill": fill, "line": line, "lw": 1.2}, 0),
                pic.add({"t": "poly", "pts": [round(x - r * .35, 1), round(y + r * .6, 1), round(x + r * .35, 1),
                                               round(y + r * .6, 1), x, round(y + r * 1.15, 1)], "fill": "#fde68a", "line": line, "lw": 1}, gap)]
    if name == "sweet":
        return [pic.add({"t": "poly", "pts": [round(x - r * 1.3, 1), round(y - r * .5, 1), round(x - r * .7, 1), y,
                                               round(x - r * 1.3, 1), round(y + r * .5, 1)], "fill": line}, 0),
                pic.add({"t": "circle", "x": x, "y": y, "r": round(r * .75, 1), "fill": fill, "line": line, "lw": 1.2}, gap)]
    out = [pic.add({"t": "circle", "x": x, "y": y, "r": r, "fill": fill, "line": line, "lw": 1.2}, 0 if detail else gap)]
    if detail:
        if name == "apple":
            out.append(pic.add({"t": "line", "pts": [x, round(y - r * .8, 1), round(x + r * .45, 1), round(y - r * 1.35, 1)],
                                "line": detail, "lw": 1.5}, gap))
        else:
            out.append(pic.add({"t": "circle", "x": x, "y": y, "r": round(r * .38, 1), "fill": detail}, gap))
    return out


def _grid(n, x0, y0, w, h, per_row=5):
    """Centres for n things in rows of per_row inside the box, and the radius."""
    rows = max(1, math.ceil(n / per_row))
    cols = min(n, per_row) or 1
    step = min(w / cols, h / rows)
    r = min(step * 0.38, 7.5)
    gx = x0 + (w - cols * step) / 2 + step / 2
    gy = y0 + (h - rows * step) / 2 + step / 2
    return [(round(gx + (i % per_row) * step, 1), round(gy + (i // per_row) * step, 1)) for i in range(n)], r


def _sum_tokens(op, a, b, ans, reveal):
    return [str(a), {"add": "+", "sub": "-", "mul": "×", "div": "÷"}[op], str(b), "=", str(ans) if reveal else "?"]


def _equation(pic, op, a, b, ans, reveal, y=78, h=14):
    toks = _sum_tokens(op, a, b, ans, reveal)
    width = glyphs.tokens_width(toks) * h
    if width > 92:
        h = h * 92 / width
    pic.write(toks[:4], 50 - glyphs.tokens_width(toks) * h / 2 + glyphs.tokens_width(toks[:4]) * h / 2, y, h, INK, 110)
    pic.pause(250 if reveal else 0)
    x_last = 50 + glyphs.tokens_width(toks) * h / 2 - len(toks[4]) * glyphs.W * h / 2 - (len(toks[4]) - 1) * glyphs.GAP * h / 2
    pic.write([toks[4]], x_last, y, h, ANSWER if reveal else "#f59e0b", 200, 3.5)


def _add(pic, a, b, thing, reveal):
    left, r = _grid(a, 2, 4, 40, 62, min(5, math.ceil(math.sqrt(a))))
    right, r2 = _grid(b, 58, 4, 40, 62, min(5, math.ceil(math.sqrt(b))))
    r = min(r, r2)
    for x, y in left:
        _item(pic, thing, x, y, r, thing[2], thing[3], thing[4])
    pic.pause(300)
    pic.write(["+"], 50, 28, 12, INK, 200)
    pic.pause(250)
    for x, y in right:
        fill, line = SECOND if thing[0] == "dot" else (thing[2], thing[3])
        _item(pic, thing, x, y, r, fill, line, thing[4])
    pic.pause()
    if reveal:
        pic.add({"t": "rect", "x": 1, "y": 2, "w": 98, "h": 66, "r": 10, "line": ANSWER, "lw": 2.5}, 400)
    _equation(pic, "add", a, b, a + b, reveal)


def _sub(pic, a, b, thing, reveal):
    pts, r = _grid(a, 4, 4, 92, 62, min(10, max(3, math.ceil(a / 2))) if a > 4 else a)
    for x, y in pts:
        _item(pic, thing, x, y, r, thing[2], thing[3], thing[4])
    pic.pause()
    for x, y in pts[a - b:][::-1]:  # the last ones go, one by one
        pic.add({"t": "line", "pts": [round(x - r * 1.2, 1), round(y + r * 1.2, 1), round(x + r * 1.2, 1), round(y - r * 1.2, 1)],
                 "line": "#dc2626", "lw": 2.5}, 260)
    pic.pause()
    if reveal:
        for x, y in pts[:a - b]:
            pic.add({"t": "circle", "x": x, "y": y, "r": round(r * 1.3, 1), "line": ANSWER, "lw": 1.5}, 150)
        pic.pause(300)
    _equation(pic, "sub", a, b, a - b, reveal)


def _mul(pic, a, b, thing, reveal):
    rows, cols = a, b
    step = min(92 / max(cols, 1), 64 / max(rows, 1))
    r = min(step * 0.36, 6.5)
    x0 = 50 - cols * step / 2 + step / 2
    y0 = 36 - rows * step / 2 + step / 2
    for i in range(rows):
        fill, line = ROW_COLORS[i % len(ROW_COLORS)] if thing[0] == "dot" else (thing[2], thing[3])
        for j in range(cols):
            _item(pic, thing, round(x0 + j * step, 1), round(y0 + i * step, 1), r, fill, line, thing[4], 60)
        pic.pause(450)
    _equation(pic, "mul", a, b, a * b, reveal)


def _div(pic, a, b, thing, reveal):
    q = a // b
    pw = min(30.0, 96 / b)
    py = 46 if reveal else 54
    plates = [(round(50 - b * pw / 2 + pw / 2 + k * pw, 1), py) for k in range(b)]
    if not reveal:
        top, r = _grid(a, 4, 2, 92, 30, min(10, max(4, math.ceil(a / 2))))
        for x, y in top:
            _item(pic, thing, x, y, r, thing[2], thing[3], thing[4], 60)
        pic.pause(300)
    for x, y in plates:
        pic.add({"t": "ellipse", "x": x, "y": y, "rx": round(pw * 0.46, 1), "ry": 17, "fill": "#f1f5f9",
                 "line": "#64748b", "lw": 1.5}, 150)
    pic.pause()
    if reveal:
        cols = max(1, min(3, q)) if pw >= 20 else max(1, min(2, q))
        rows = math.ceil(q / cols)
        r = min(pw * 0.8 / (cols * 2.3), 26 / (rows * 2.3), 5.5)
        for k in range(q):  # one round: one more on every plate
            for x, y in plates:
                ox = (k % cols - (cols - 1) / 2) * r * 2.3
                oy = (k // cols - (rows - 1) / 2) * r * 2.3
                _item(pic, thing, round(x + ox, 1), round(y + oy, 1), r, thing[2], thing[3], "", 70)
            pic.pause(300)
    _equation(pic, "div", a, b, q, reveal)


def _number_line(pic, op, a, b, reveal):
    """Jumps of hundreds, tens and ones from a (adding) or back from a (taking away); mul: b jumps of a from 0."""
    if op == "mul":
        start, jumps = 0, [a] * b
    else:
        start, jumps = a, []
        for unit in (100, 10, 1):
            jumps += [unit] * ((b // unit) % 10 if unit < 100 else b // 100)
    sign = -1 if op == "sub" else 1
    end = start + sign * sum(jumps)
    lo, hi = min(start, end), max(start, end)
    X = lambda v: 8 + (v - lo) * 84 / max(1, hi - lo)  # noqa: E731
    pic.add({"t": "line", "pts": [3, 56, 97, 56], "line": INK, "lw": 2.5}, 200)
    pic.add({"t": "line", "pts": [round(X(start), 1), 51, round(X(start), 1), 61], "line": INK, "lw": 2.5}, 150)
    pic.write([str(start)], X(start), 63, 9, INK, 90, 2.5)
    pic.pause(300)
    v = start
    colors = {100: "#7c3aed", 10: "#2563eb", 1: "#f97316"}
    for j in jumps[:30]:
        nv = v + sign * j
        x0, x1 = X(v), X(nv)
        mid, rad = (x0 + x1) / 2, abs(x1 - x0) / 2
        if rad >= 0.6:
            col = colors.get(j, "#2563eb")
            pic.add({"t": "arc", "x": round(mid, 1), "y": 56, "r": round(rad, 1), "a0": 180, "a1": 360, "line": col, "lw": 2}, 170)
        v = nv
        if not reveal and len(pic.shapes) > MAX_SHAPES - 22:
            break
    pic.pause()
    if reveal:
        pic.add({"t": "circle", "x": round(X(end), 1), "y": 56, "r": 3, "fill": ANSWER}, 250)
        pic.write([str(end)], X(end), 63, 9, ANSWER, 120, 2.5)
    _equation(pic, op, a, b, answer(op, a, b), reveal, y=80, h=12)


def _fraction(pic, n, d):
    cx, cy, R = 50, 46, 38
    for k in range(d):
        a0, a1 = -90 + 360 * k / d, -90 + 360 * (k + 1) / d
        pts = [cx, cy]
        steps = max(2, int((a1 - a0) / 15) + 1)
        for i in range(steps):
            a = math.radians(a0 + (a1 - a0) * i / (steps - 1))
            pts += [round(cx + R * math.cos(a), 1), round(cy + R * math.sin(a), 1)]
        pic.add({"t": "poly", "pts": pts, "fill": "#f8fafc", "line": INK, "lw": 2}, 140)
    pic.pause(400)
    for k in range(n):
        a0, a1 = -90 + 360 * k / d, -90 + 360 * (k + 1) / d
        pts = [cx, cy]
        steps = max(2, int((a1 - a0) / 15) + 1)
        for i in range(steps):
            a = math.radians(a0 + (a1 - a0) * i / (steps - 1))
            pts += [round(cx + (R - 1.5) * math.cos(a), 1), round(cy + (R - 1.5) * math.sin(a), 1)]
        pic.add({"t": "poly", "pts": pts, "fill": "#fb923c"}, 320)
    pic.pause(300)
    # n over d beside the circle
    pic.add({"t": "line", "pts": [88, 74, 98, 74], "line": INK, "lw": 2.5}, 0)
    pic.write([str(n)], 93, 63, 9, INK, 120, 2.5)
    pic.write([str(d)], 93, 76, 9, INK, 120, 2.5)


def _fits(pic):
    pts = sum(len(s.get("pts") or ()) // 2 for s in pic.shapes)
    return len(pic.shapes) <= MAX_SHAPES and pts <= MAX_POINTS


def scene(text, reveal=True):
    """{"name", "emoji", "shapes", "parts": [], "math"} showing the problem in the text being solved, or None when
    the text has no problem this can draw. reveal=False never draws the answer."""
    p = problem(text)
    if not p:
        return None
    op, a, b, stated = p
    if stated is not None and stated != answer(op, a, b):
        return None  # the text says something else: do not draw a different answer
    if stated is None and re.search(r"=\s*(?:\?|_{2,}|\.{3}|…|\[\s*\])|\btry\b|\byour turn\b", text or "", re.I):
        reveal = False  # the step asks the child: never draw the answer
    thing = _thing(text)
    tries = []  # (drawing, uses things to count)
    if op == "frac":
        tries.append((lambda pic, th: _fraction(pic, a, b), False))
    elif op == "add" and a + b <= 20 and a and b:
        tries.append((lambda pic, th: _add(pic, a, b, th, reveal), True))
    elif op == "sub" and a <= 20 and b:
        tries.append((lambda pic, th: _sub(pic, a, b, th, reveal), True))
    elif op == "mul" and a * b <= 40 and a <= 8 and b <= 10 and a and b:
        tries.append((lambda pic, th: _mul(pic, a, b, th, reveal), True))
    elif op == "div" and b and a <= 30 and b <= 6:
        tries.append((lambda pic, th: _div(pic, a, b, th, reveal), True))
    if op in ("add", "sub") and b or (op == "mul" and a and 1 < b <= 10 and a * b <= 999):
        tries.append((lambda pic, th: _number_line(pic, op, a, b, reveal), False))
    for draw, counts in tries:
        for th in ((thing, DOT) if counts and thing is not DOT else (DOT,)):
            pic = _Pic()
            draw(pic, th)
            if _fits(pic):
                emoji = {"add": "➕", "sub": "➖", "mul": "✖️", "div": "➗", "frac": "🍕"}[op]
                return {"name": f"math-{op}", "emoji": emoji, "shapes": pic.shapes, "parts": [],
                        "math": {"op": op, "a": a, "b": b, "reveal": bool(reveal) and op != "frac"}}
    return None
