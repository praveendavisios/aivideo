"""Math practice on the board: Mab Cat writes a sum, the child writes (or says) the answer.

The correct answer is always computed here in Python, never by the language model.
Board coordinates: 800 x 380 (the robot's screen below its 100 px top bar); clients scale them.

    ┌──────────────────────── 800 ────────────────────────┐
    │   1  +  2  =                         ┌──────────┐   │
    │                                       │  answer  │   │ 380
    │   ●     ● ●      (counting dots)      │   box    │   │
    │                                       └──────────┘   │
    │                                  [Clear]   [Done]    │  ← drawn by the client
    └──────────────────────────────────────────────────────┘
"""
import random
import re
import uuid

from .. import languages
from . import glyphs, handwriting

BOARD_W, BOARD_H = 800, 380
ANSWER_BOX = [548, 24, 232, 232]          # x, y, w, h
EXPR_AREA = (24, 24, 500, 232)            # where the sum is written
INK, DOT_A, DOT_B, GOOD = "#1d2b53", "#3b82f6", "#f97316", "#16a34a"
ROUND = 5                                 # problems per practice round

# Accept / ask / re-write thresholds for handwriting
SURE, UNSURE = 0.80, 0.45

PHRASES = {
    "en": {
        "start": "Let's do some maths on my board!",
        "add": "What is {a} plus {b}?",
        "sub": "What is {a} minus {b}?",
        "correct": ["Yes! {a} {op} {b} is {c}. Well done!", "Great job! It's {c}!", "Correct! {c}. You're a star!"],
        "wrong": "Not quite. Let's count together.",
        "wrong_big": "Not quite. Try once more.",
        "solution": "The answer is {c}. Let's try another one.",
        "mirrored": "So close! Your {d} is facing the other way. Write it like mine.",
        "confirm": "Did you write {n}?",
        "unreadable": "I couldn't read that. Please write it again, nice and big.",
        "hint_add": "Count all the dots: the blue ones and the orange ones.",
        "hint_sub": "Count the dots that are not crossed out.",
        "hint_big": "Start at {a} and count {b} {more}.",
        "more": {"add": "more", "sub": "back"},
        "done": "You got {k} out of {n}! {cheer}",
        "cheer_good": "Fantastic work!", "cheer_ok": "Good practice! We'll get even better.",
        "stop": "Okay, we'll do more maths later!",
        "op": {"add": "plus", "sub": "minus"},
    },
    "hi": {
        "start": "चलो, मेरे बोर्ड पर थोड़ा गणित करते हैं!",
        "add": "{a} और {b} मिलाकर कितने होते हैं?",
        "sub": "{a} में से {b} घटाएँ तो कितने बचते हैं?",
        "correct": ["शाबाश! सही जवाब {c} है।", "बहुत बढ़िया! {c} बिल्कुल सही है!"],
        "wrong": "थोड़ा और सोचो। चलो साथ में गिनते हैं।",
        "wrong_big": "थोड़ा और सोचो। एक बार फिर कोशिश करो।",
        "solution": "सही जवाब {c} है। चलो अगला करते हैं।",
        "mirrored": "बहुत पास! तुम्हारा {d} उल्टी तरफ़ है। मेरे जैसा लिखो।",
        "confirm": "क्या तुमने {n} लिखा?",
        "unreadable": "मैं पढ़ नहीं पाई। फिर से बड़ा करके लिखो।",
        "hint_add": "सारे बिंदु गिनो: नीले और नारंगी दोनों।",
        "hint_sub": "जो बिंदु कटे नहीं हैं, उन्हें गिनो।",
        "hint_big": "{a} से शुरू करो और {b} गिनो।",
        "done": "तुमने {n} में से {k} सही किए! {cheer}",
        "cheer_good": "बहुत बढ़िया!", "cheer_ok": "अच्छा अभ्यास! हम और बेहतर करेंगे।",
        "stop": "ठीक है, गणित बाद में करेंगे!",
    },
    "ml": {
        "start": "വാ, എന്റെ ബോർഡിൽ കുറച്ച് കണക്ക് ചെയ്യാം!",
        "add": "{a} ഉം {b} ഉം കൂട്ടിയാൽ എത്ര?",
        "sub": "{a} ൽ നിന്ന് {b} കുറച്ചാൽ എത്ര?",
        "correct": ["കൊള്ളാം! ശരിയുത്തരം {c} ആണ്.", "അടിപൊളി! {c} തന്നെ!"],
        "wrong": "ശരിയായില്ല. നമുക്ക് ഒരുമിച്ച് എണ്ണാം.",
        "wrong_big": "ശരിയായില്ല. ഒന്നുകൂടി നോക്കൂ.",
        "solution": "ഉത്തരം {c} ആണ്. അടുത്തത് നോക്കാം.",
        "mirrored": "ഏകദേശം ശരി! നിന്റെ {d} തിരിഞ്ഞുപോയി. എന്റേത് പോലെ എഴുതൂ.",
        "confirm": "നീ എഴുതിയത് {n} ആണോ?",
        "unreadable": "എനിക്ക് വായിക്കാൻ പറ്റിയില്ല. ഒന്നുകൂടി വലുതായി എഴുതൂ.",
        "hint_add": "എല്ലാ കുത്തുകളും എണ്ണൂ: നീലയും ഓറഞ്ചും.",
        "hint_sub": "വെട്ടാത്ത കുത്തുകൾ എണ്ണൂ.",
        "hint_big": "{a} ൽ നിന്ന് തുടങ്ങി {b} എണ്ണൂ.",
        "done": "{n} ൽ {k} ശരി! {cheer}",
        "cheer_good": "അടിപൊളി!", "cheer_ok": "നല്ല പരിശീലനം! നമ്മൾ ഇനിയും മെച്ചപ്പെടും.",
        "stop": "ശരി, കണക്ക് പിന്നെ ചെയ്യാം!",
    },
}

# "let's do maths", "teach me addition", "കണക്ക്", "गणित", "கணக்கு", "ಗಣಿತ"
_ASK = re.compile(r"\b(let'?s|lets|practi[cs]e|play|do|start|teach|learn|want|show)\b", re.I)
_MATH = re.compile(r"\b(maths?|sums|addition|adding|subtraction|subtracting|counting|numbers)\b", re.I)
_MATH_INDIC = ("കണക്ക്", "गणित", "கணக்கு", "ಗಣಿತ", "ಲೆಕ್ಕ")
_STOP = re.compile(r"\b(stop|enough|no more|i'?m done|finish|bye|close the board)\b", re.I)
_WORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen".split())}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}


def wants_math(text):
    t = (text or "").strip()
    return any(w in t for w in _MATH_INDIC) or bool(_ASK.search(t) and _MATH.search(t))


def wants_stop(text):
    return bool(_STOP.search(text or ""))


def spoken_number(text):
    """A number in a spoken or typed answer: "3", "३", "it's three", "twenty one" -> int, else None."""
    t = (text or "").lower().replace("-", " ")
    m = re.search(r"\d+", t)  # also Devanagari/Malayalam/Tamil/Kannada digits (Unicode decimals)
    if m:
        return int(m.group())
    total, found = 0, False
    for w in re.findall(r"[a-z]+", t):
        if w in _TENS:
            total, found = total + _TENS[w], True
        elif w in _WORDS:
            total, found = total + _WORDS[w], True
        elif found:
            break
    return total if found else None


def level_for(student):
    """1: add within 5 (with dots) · 2: add/subtract within 10 · 3: within 20 · 4: two-digit numbers."""
    m = re.search(r"\d+", str(getattr(student, "grade", "") or ""))
    if m:
        g = int(m.group())
    elif getattr(student, "age", None):
        g = max(0, int(student.age) - 5)
    else:
        g = 1
    return 1 if g <= 1 else min(4, g)


def make_problem(level, rng):
    if level <= 1:
        a = rng.randint(1, 4)
        return "add", a, rng.randint(1, 5 - a)
    top = {2: 10, 3: 20}.get(level, 99)
    op = "add" if rng.random() < (0.7 if level == 2 else 0.55) else "sub"
    lo = 10 if level >= 4 else 1
    if op == "add":
        a = rng.randint(lo, top - 1)
        return op, a, rng.randint(1, max(1, top - a))
    a = rng.randint(max(2, lo), top)
    return op, a, rng.randint(1, a - 1)


def _say(lang, key, **kw):
    table = PHRASES.get(languages.base(lang) or "en", PHRASES["en"])
    val = table.get(key, PHRASES["en"][key])
    if isinstance(val, list):
        val = random.choice(val)
    if key == "correct" and "{op}" in val:
        kw["op"] = PHRASES["en"]["op"][kw.get("op_name", "add")]
    if key == "hint_big" and "{more}" in val:
        kw["more"] = PHRASES["en"]["more"][kw.get("op_name", "add")]
    return val.format(**kw)


def _dots(n, x, y, color, per_row=5, r=11, gap=34):
    return [{"op": "dot", "x": x + (i % per_row) * gap, "y": y + (i // per_row) * gap, "r": r, "color": color}
            for i in range(n)]


def _stroke(points, color=INK, width=9):
    return {"op": "stroke", "points": points, "width": width, "color": color}


class Problem:
    def __init__(self, op, a, b, level, item, total):
        self.op, self.a, self.b, self.level, self.item, self.total = op, a, b, level, item, total
        self.answer = a + b if op == "add" else a - b
        self.id = f"brd_{uuid.uuid4().hex[:8]}"
        self.attempts = 0
        self.hinted = False
        self.pending_confirm = None
        self.solved = False  # finished: answered correctly, or shown the answer after two tries

    @property
    def tokens(self):
        return [str(self.a), "+" if self.op == "add" else "-", str(self.b), "="]

    @property
    def expression(self):
        return f"{self.a} {'+' if self.op == 'add' else '-'} {self.b} = ?"

    def _layout(self):
        x, y, w, h = EXPR_AREA
        height = min(110, w / glyphs.tokens_width(self.tokens))
        strokes, boxes = glyphs.write(self.tokens, x, y + (h - height) / 2 - 30, height)
        return strokes, boxes, height

    def steps(self):
        strokes, boxes, _ = self._layout()
        out = [_stroke(s) for s in strokes]
        if self.level <= 1:  # first level: counting dots from the start
            out += self.counting_dots(boxes)
        return out

    def counting_dots(self, boxes=None):
        if boxes is None:
            boxes = self._layout()[1]
        ya = EXPR_AREA[1] + EXPR_AREA[3] - 40
        if self.op == "add":
            return _dots(self.a, boxes[0][1], ya, DOT_A) + _dots(self.b, boxes[2][1], ya, DOT_B)
        dots = _dots(self.a, boxes[0][1], ya, DOT_A)
        crosses = []
        for d in dots[self.a - self.b:]:  # cross out the ones taken away
            cx, cy, r = d["x"], d["y"], d["r"]  # the cross stays inside its own dot's space
            crosses += [_stroke([[cx - r, cy - r], [cx + r, cy + r]], DOT_B, 4),
                        _stroke([[cx + r, cy - r], [cx - r, cy + r]], DOT_B, 4)]
        return dots + crosses

    def solution_steps(self):
        x, y, w, h = ANSWER_BOX
        digits = str(self.answer)
        height = min(150, (w - 40) / glyphs.tokens_width([digits]))
        width = glyphs.tokens_width([digits]) * height
        strokes, _ = glyphs.write([digits], x + (w - width) / 2, y + (h - height) / 2, height)
        return [_stroke(s, GOOD, 10) for s in strokes]

    def model_digit_steps(self, d):
        """A correctly written digit in green, beside the answer box, to copy."""
        strokes, _ = glyphs.write([str(d)], 448, 262, 100)
        return [_stroke(s, GOOD, 10) for s in strokes]

    def show(self):
        return {"type": "board_show", "board_id": self.id, "activity": "math", "item": self.item, "total": self.total,
                "level": self.level, "op": self.op, "expression": self.expression, "size": [BOARD_W, BOARD_H],
                "answer_box": ANSWER_BOX, "max_digits": len(str(self.answer)) + 1, "steps": self.steps()}


class MathPractice:
    """One practice round for one teaching connection (kept in memory)."""

    def __init__(self, student, language="en", level=None, total=ROUND, seed=None):
        self.language = languages.base(language) or "en"
        self.level = level or level_for(student)
        self.total = total
        self.rng = random.Random(seed)
        self.correct = 0
        self.done = 0
        self.streak = 0
        self.misses = 0
        self.seen = set()
        self.problem = None

    def say(self, key, **kw):
        return _say(self.language, key, **kw)

    def next_problem(self):
        for _ in range(50):
            op, a, b = make_problem(self.level, self.rng)
            if (op, a, b) not in self.seen:
                break
        self.seen.add((op, a, b))
        self.problem = Problem(op, a, b, self.level, self.done + 1, self.total)
        return self.problem

    def question_text(self):
        p = self.problem
        return self.say(p.op, a=p.a, b=p.b)

    # -------------------------------------------------------------- answers
    def judge_strokes(self, strokes):
        """Handwriting -> (status, reading). status: correct | wrong | confirm | unreadable | mirrored."""
        p = self.problem
        reading = handwriting.read_number(strokes, max_digits=len(str(p.answer)) + 1)
        if reading["text"] is None:
            return "unreadable", reading
        expected = str(p.answer)
        if handwriting.prob_of(reading, expected) >= 0.5:
            return "correct", reading
        if handwriting.mirrored(reading, expected):
            return "mirrored", reading
        if reading["confidence"] >= SURE:
            return "wrong", reading
        if reading["confidence"] >= UNSURE:
            return "confirm", reading
        return "unreadable", reading

    def judge_value(self, value):
        return "correct" if value == self.problem.answer else "wrong"

    def outcome(self, status, read=None, reading=None):
        """Board messages + what Mab Cat says for one answer. Updates the score."""
        p = self.problem
        base = {"type": "board_result", "board_id": p.id, "status": status, "read": read,
                "confidence": round(reading["confidence"], 3) if reading else None, "attempt": p.attempts + 1}
        if status == "confirm":
            p.pending_confirm = read
            return [base | {"clear": False}], self.say("confirm", n=read), "thinking"
        if status == "unreadable":
            return [base | {"clear": True}], self.say("unreadable"), "concerned"
        p.attempts += 1
        if status == "correct":
            p.solved = True
            self._finish(True)
            return ([base | {"correct": True, "next": True, "steps": []}],
                    self.say("correct", a=p.a, b=p.b, c=p.answer, op_name=p.op), "happy")
        if status == "mirrored":
            d = handwriting.mirrored(reading, str(p.answer))[0]
            return [base | {"correct": False, "clear": True, "mirrored": d, "steps": p.model_digit_steps(d)}], \
                self.say("mirrored", d=d), "concerned"
        if p.attempts == 1:  # first miss: a hint, then try again
            p.hinted = True
            small = p.a <= 10 and p.b <= 10
            hint = p.counting_dots() if small and p.level > 1 else []
            if small:
                text = self.say("wrong") + " " + self.say("hint_" + p.op)
            else:
                text = self.say("wrong_big") + " " + self.say("hint_big", a=p.a, b=p.b, op_name=p.op)
            return [base | {"correct": False, "clear": True},
                    {"type": "board_hint", "board_id": p.id, "steps": hint}], text, "concerned"
        p.solved = True  # finished (not solved by the child): show the answer in green, then move on
        self._finish(False)
        return [base | {"correct": False, "next": True, "steps": p.solution_steps(), "expected": p.answer}], \
            self.say("solution", c=p.answer), "neutral"

    def _finish(self, ok):
        self.done += 1
        if ok:
            self.correct += 1
            self.streak, self.misses = self.streak + 1, 0
            if self.streak >= 3 and self.level < 4:
                self.level, self.streak = self.level + 1, 0
        else:
            self.streak, self.misses = 0, self.misses + 1
            if self.misses >= 2 and self.level > 1:
                self.level, self.misses = self.level - 1, 0

    @property
    def finished(self):
        return self.done >= self.total

    def summary_text(self):
        good = self.correct >= max(1, self.total - 1)
        return self.say("done", k=self.correct, n=self.total, cheer=self.say("cheer_good" if good else "cheer_ok"))
