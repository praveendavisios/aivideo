"""One small question after each lesson step, and how the child's answer to it is judged.

A lesson step explains one small idea; the step ends with ONE question and Mab Cat waits for the child
(conversation stage WAITING_FOR_STUDENT, teaching/stages.py). Nothing moves on until the child answers, asks
for help, or taps Next. The questions are made from the step's own words, so they never go beyond the
curriculum:

  ready      the first step ("Are you ready?"), the worksheet / fun start, an activity, the recap before the quiz:
             any reply that is not "no" or "wait" goes on
  sum        a step with a sum ("23 + 45"): "What is 23 + 45?" — on the math board when the screen has one
  term       a key-words step: "What does photosynthesis mean?" — judged by its meaning's words
  cloze      an explanation: one key word of the step's sentence is left out ("...we ___ them.")
  recall     nothing to blank out: "Tell me one thing you learned" — any real answer counts as taking part

Help when the child does not know or gets it wrong (`help_ladder`): say the idea again more simply with a clue
(the first letter), then a choice of two, then Mab Cat says the word and the child says it back. The step is
never skipped because the child could not answer, and the answer is never given before the clue and the choice.
"""
import re

from .. import languages
from ..board import math_practice
from ..conversation import phrases

READY_KINDS = ("title", "activity", "recap", "worksheet", "fun")
STOP = set("""a an the and or but of to in on at by for from with as is are was were be been being it its this that
these those there here they them their we our you your he she his her i me my not no yes so very can could will
would should may might must do does did done have has had into onto over under than then when what which who whom
whose why how all any each every some many much more most other such only own same too just also about after again
before between both down during few further once out off up while because until if let lets let's today learn
learned learning lesson things thing things""".split())
WORD = re.compile(r"[^\W\d_]+(?:[-'][^\W\d_]+)?", re.UNICODE)


def _words(text):
    return WORD.findall(text or "")


def _stem(w):
    w = w.lower()
    for suf in ("ing", "ed", "es", "s"):
        if len(w) > len(suf) + 2 and w.endswith(suf):
            return w[: -len(suf)]
    return w


# a sentence about Mab Cat or the lesson itself is not something to learn: no blank is made in it
SELF = re.compile(r"\b(I am|I'm|I will|Mab ?Cat|your (AI )?teacher|AI teacher|robot teacher|today we|let's learn|"
                  r"we are going to|we will learn)\b", re.I)


def _key_word(lines, highlight, lesson_counts):
    """The word to leave out: a marked key word if a line has one, else the content word the lesson uses most
    (ties: the longer word). Returns (word, line) or (None, None)."""
    for term in highlight or []:
        for line in lines:
            if len(term.split()) == 1 and re.search(rf"(?<!\w){re.escape(term)}(?!\w)", line, re.I):
                return re.search(rf"(?<!\w){re.escape(term)}(?!\w)", line, re.I).group(0), line
    best = None
    for line in lines:
        for w in _words(line):
            if len(w) < 4 or w.lower() in STOP:
                continue
            score = (lesson_counts.get(_stem(w), 0), len(w))
            if best is None or score > best[0]:
                best = (score, w, line)
    return (best[1], best[2]) if best else (None, None)


def _lesson_counts(steps):
    counts = {}
    for st in steps:
        for w in _words(" ".join([st.get("title") or ""] + list(st.get("lines") or []))):
            if len(w) >= 4 and w.lower() not in STOP:
                counts[_stem(w)] = counts.get(_stem(w), 0) + 1
    return counts


def _blank(line, word, mark):
    return re.sub(rf"(?<!\w){re.escape(word)}(?!\w)", mark, line, count=1)


def _sum_in(text):
    for part in re.split(r"(?<=[.!?:])\s+|=", text or ""):
        p = math_practice.parse_problem(part)
        if p:
            return p
    return None


def _answer(op, a, b):
    return math_practice.Problem(op, a, b, 1, 1, 1).answer


def _like(op, a, b):
    """A sum just like a worked example, one step different (never negative, division stays exact)."""
    if op == "sub":
        return (op, a + 1, b)
    if op == "div":
        return (op, a + b, b) if b else (op, a, b)
    return (op, a, b + 1)


_REL = {"that", "which", "who", "because"}           # a new piece starts here (not after "through", "of" ...)
_AFTER_COMMA = {"and", "but", "so", "when", "while", "where", "then"}  # ... or here, after a comma
_PREP = {"through", "in", "of", "on", "by", "with", "from", "to", "at", "for", "into", "about", "under", "over"}
_LEAD = re.compile(r"^(that|which|who)\s+", re.I)


def _cut(sent):
    words, parts, cur = sent.split(), [], []
    for w in words:
        lw = re.sub(r"\W", "", w.lower())
        prev = cur[-1] if cur else ""
        if cur and len(cur) >= 3 and ((lw in _REL and re.sub(r"\W", "", prev.lower()) not in _PREP)
                                      or (lw in _AFTER_COMMA and prev.endswith(","))):
            parts.append(" ".join(cur).rstrip(","))
            cur = []
        cur.append(w)
    if cur:
        parts.append(" ".join(cur))
    return parts


def pieces(lines, most=6, size=9):
    """The step's own sentences cut into small pieces (a few words each) to explain one at a time: a sentence
    longer than `size` words is cut at commas and joining words ("that", "which", "because", "and" ...). A piece
    starting with "that/which/who" starts with "It" instead. Nothing is added: only the lesson's words."""
    out = []
    for line in lines or []:
        for sent in re.split(r"(?<=[.!?।])\s+", str(line or "").strip()):
            sent = sent.strip()
            if not sent:
                continue
            parts = [sent] if len(sent.split()) <= size else _cut(sent)
            merged = []
            for part in parts:  # a piece of one or two words joins the one before
                if merged and len(part.split()) < 3:
                    merged[-1] = f"{merged[-1]} {part}"
                else:
                    merged.append(part)
            for part in merged:
                part = re.sub(r"^(and|then)\s+", "", _LEAD.sub("It ", part), flags=re.I).strip(" ,;")
                part = part[0].upper() + part[1:] if part else part
                if part and not re.search(r"[.!?।]$", part):
                    part += "."
                if part and part not in out:
                    out.append(part)
    return out[:most]


def _p(lang, key, **kw):
    return phrases.text(lang, key, **kw)


def make(step, lang, steps):
    """The check question for one step (None for find/draw steps: they wait for a tap or a drawing)."""
    kind = step.get("kind")
    lang = languages.base(lang) or "en"
    lines = [x for x in step.get("lines") or [] if x]
    if kind in ("find", "draw", "done"):
        return None
    if kind in READY_KINDS:
        key = {"recap": "check_quiz_ready", "activity": "check_activity"}.get(kind, "check_ready")
        return {"kind": "ready", "question": _p(lang, key)}
    text = " ".join(lines + [step.get("say") or ""])
    prob = _sum_in(" ".join(lines)) or _sum_in(step.get("say") or "")
    if prob:
        op, a, b = prob
        lead = ""
        if re.search(rf"=\s*{_answer(op, a, b)}(?!\d)", text):  # a worked example: the answer is on the screen
            op, a, b = _like(op, a, b)  # so the child tries one just like it
            lead = _p(lang, "check_try") + " "
        return {"kind": "sum", "question": lead + math_practice._say(lang, op, a=a, b=b), "answer": str(_answer(op, a, b)),
                "sum": [op, a, b]}
    if kind == "words":
        m = re.match(r"^(.{1,40}?)\s+(?:means|is|are|:)\s+(.+)$", lines[0]) if lines else None
        term = (step.get("highlight") or [None])[0] or (m.group(1) if m else None)
        meaning = m.group(2) if m else ""
        if term and meaning:
            return {"kind": "term", "question": _p(lang, "check_term", term=term), "answer": meaning, "term": term,
                    "line": lines[0]}
    lines = [x for x in lines if not SELF.search(str(x))]
    word, line = _key_word(lines, step.get("highlight"), _lesson_counts(steps))
    if word:
        others = [w for w, _ in sorted(((w, c) for w, c in _lesson_counts(steps).items() if w != _stem(word)),
                                       key=lambda x: -x[1])]
        distractor = next((w for w in others if len(w) >= 3 and w not in line.lower()), None)
        return {"kind": "cloze", "question": _p(lang, "check_cloze", s=_blank(line, word, "...")),
                "board": _blank(line, word, "____"), "answer": word, "line": line, "choice": distractor}
    if text.strip():
        return {"kind": "recall", "question": _p(lang, "check_recall")}
    return {"kind": "ready", "question": _p(lang, "check_ready")}


def attach(steps, lang):
    """Every step gets its question (kept in the lesson state; only the question is sent to the screen)."""
    for st in steps:
        st["check"] = make(st, lang, steps)
    return steps


def public(check):
    """What the screen may show: never the answer."""
    if not check:
        return None
    out = {"kind": check["kind"], "question": check["question"]}
    if check.get("board"):
        out["board"] = check["board"]
    return out


def judge(check, text):
    """'correct' | 'partial' | 'wrong' for the child's words (ready/recall: 'correct' for any real reply)."""
    t = (text or "").strip()
    kind = check.get("kind")
    if kind in ("ready", "recall"):
        return "correct" if t else "wrong"
    if kind == "sum":
        reply = math_practice.read_reply(t)
        return "correct" if reply["answer"] is not None and str(reply["answer"]) == check["answer"] else "wrong"
    if kind == "cloze":
        want = _stem(check["answer"])
        for w in _words(t):
            s = _stem(w)
            if s == want or (len(want) >= 4 and len(s) >= 4 and (s.startswith(want) or want.startswith(s))):
                return "correct"
        return "wrong"
    if kind == "term":
        want = {_stem(w) for w in _words(check["answer"]) if len(w) >= 4 and w.lower() not in STOP}
        got = {_stem(w) for w in _words(t)}
        if not want:
            return "correct" if t else "wrong"
        share = len(want & got) / len(want)
        return "correct" if share >= 0.5 else "partial" if share > 0 else "wrong"
    return "wrong"


def help_ladder(check, level, lang):
    """(what Mab Cat says, board line or None, whether the child must now say the word back) for help number
    `level` (1, 2, 3...). Level 1: the idea again with a clue; 2: a choice of two; 3+: Mab Cat says it, the child
    says it back."""
    lang = languages.base(lang) or "en"
    kind = check.get("kind")
    ans = check.get("answer") or ""
    if kind == "cloze":
        if level == 1:
            return (_p(lang, "check_again", line=check["line"]) + " " + _p(lang, "check_clue", letter=ans[:1].upper()) + " "
                    + _p(lang, "check_cloze", s=_blank(check["line"], ans, "...")), check.get("board"), False)
        if level == 2 and check.get("choice"):
            a, b = sorted([ans.lower(), check["choice"]], key=lambda w: (len(w), w))  # the order gives nothing away
            return _p(lang, "check_choice", a=a, b=b), check.get("board"), False
        return _p(lang, "check_tell", w=ans), check["line"], True
    if kind == "term":
        if level == 1:
            words = [w for w in _words(ans) if len(w) >= 4 and w.lower() not in STOP]
            clue = words[0] if words else ans
            return _p(lang, "check_term_clue", term=check["term"], clue=clue), None, False
        return _p(lang, "check_tell_term", line=check["line"], term=check["term"]), check["line"], True
    if kind == "sum":  # the math board has its own help; by voice: count on together
        return _p(lang, "check_sum_help"), None, False
    return _p(lang, "check_any"), None, False


def said_back(check, text):
    """After Mab Cat told the answer: did the child say it (or anything close)? Any reply counts as trying."""
    return bool((text or "").strip())
