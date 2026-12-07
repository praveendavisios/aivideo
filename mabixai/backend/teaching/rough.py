"""Rough sheet: when a child is stuck, Mab Cat does not tell the answer. She works a small example on her
rough sheet, step by step, then the child tries their own question again, taking their time.

The example comes from the curriculum only, never made up:
  * a sum: another sum from the child's assigned curricula (their questions and worked examples, see
    board/math_practice.curriculum_problems), of the same kind, worked out step by step here in Python
    (count on, count back, tens first, groups, sharing). No curriculum sum of that kind: no rough sheet.
  * any other question: the lesson's own worked example from the uploaded book (node.examples), else a
    question from the book with the book's own answer. Never one that contains this question's answer.
  * no such example: no rough sheet (the next help is the lesson's own step again).

Lines are what the sheet shows, one by one: sums are written with digits and + - × ÷ (the same in every
language; the robot writes × as x and ÷ as /); what Mab Cat says is in the child's language.
"""
import re

from ..board import math_practice
from ..conversation import phrases

SYMBOL = math_practice.SYMBOL
MAX_LINES = 4
MAX_CHARS = 110
MAX_SEQ = 12           # longest count shown ("3, 6, 9, ...")


def _answer(op, a, b):
    return {"add": a + b, "sub": a - b, "mul": a * b, "div": a // b if b else 0}[op]


def expression(op, a, b, answer=None):
    return f"{a} {SYMBOL[op]} {b} = {'?' if answer is None else answer}"


def worked(op, a, b, lang="en", hide=False):
    """(lines, what to say) working out a sum step by step, or None when it would take too long to show.
    hide: leave the last result for the child ("10 + 2 = ?")."""
    if op == "div" and (not b or a % b):
        return None
    c = _answer(op, a, b)
    last = "?" if hide else c
    head = expression(op, a, b)
    p = lambda key, **kw: phrases.text(lang, key, **kw)  # noqa: E731
    if op in ("add", "sub"):
        big, small = (max(a, b), min(a, b)) if op == "add" else (a, b)
        if small <= 10:  # count on (from the bigger number) or count back, one by one
            seq = [big + i if op == "add" else big - i for i in range(1, small + 1)]
            shown = seq[:-1] + ["?"] if hide else seq
            lines = [head, f"{big}: " + ", ".join(map(str, shown)), expression(op, a, b, last)]
            say = p("rough_on" if op == "add" else "rough_back", a=big, b=small,
                    seq=", ".join(map(str, seq[:-1] if hide else seq)) + ("…" if hide else ""), c=last)
            return lines, say
        t, u = small - small % 10, small % 10
        mid = big + t if op == "add" else big - t
        if not u:  # 23 + 20: count on in tens
            seq = [big + k if op == "add" else big - k for k in range(10, t + 1, 10)]
            if len(seq) > MAX_SEQ:
                return None
            shown = seq[:-1] + ["?"] if hide else seq
            lines = [head, f"{big}: " + ", ".join(map(str, shown)), expression(op, a, b, last)]
            say = p("rough_on" if op == "add" else "rough_back", a=big, b=small,
                    seq=", ".join(map(str, seq[:-1] if hide else seq)) + ("…" if hide else ""), c=last)
            return lines, say
        sym = SYMBOL[op]
        lines = [head, f"{big} {sym} {t} = {mid}", f"{mid} {sym} {u} = {last}"]
        if not hide:
            lines.append(expression(op, a, b, c))
        say = p("rough_split_" + op, a=big, t=t, p=mid, u=u, c=last)
        return lines, say
    if op == "mul":
        n, g = (a, b) if a <= b else (b, a)  # fewer groups of the bigger number
        if n > MAX_SEQ:
            return None
        seq = [g * k for k in range(1, n + 1)]
        shown = seq[:-1] + ["?"] if hide else seq
        lines = [head, ", ".join(map(str, shown)), expression(op, a, b, last)]
        return lines, p("rough_groups", n=n, b=g, seq=", ".join(map(str, seq[:-1] if hide else seq)) + ("…" if hide else ""),
                        c=last)
    if op == "div":
        if c > MAX_SEQ or c < 1:
            return None
        seq = [b * k for k in range(1, c + 1)]
        lines = [head, ", ".join(map(str, seq)), expression(op, a, b, last)]
        return lines, p("rough_share", a=a, b=b, seq=", ".join(map(str, seq)), c=last)
    return None


def math_example(problem, pool, lang="en"):
    """A rough sheet for the sum `problem` (op, a, b): another sum of the same kind from `pool` (the
    curriculum's sums), smallest first, worked out step by step. None when the curriculum has none."""
    op, a, b = problem
    answer = _answer(op, a, b)
    seen = []
    for cand in pool or []:
        if cand[0] != op or tuple(cand) == tuple(problem) or cand in seen:
            continue
        seen.append(cand)
    seen.sort(key=lambda x: (abs(_answer(*x)) > abs(answer), x[1] + x[2]))  # a smaller one first
    for cop, ca, cb in seen:
        if _answer(cop, ca, cb) == answer:
            continue  # its answer would be the child's answer
        w = worked(cop, ca, cb, lang)
        if w:
            lines, say = w
            return {"kind": "math", "example": (cop, ca, cb), "lines": lines,
                    "say": f"{phrases.text(lang, 'rough_intro')} {say} {phrases.text(lang, 'rough_your_turn')}",
                    "your_turn": expression(op, a, b)}
    return None


# ------------------------------------------------------------------ examples from the book
def _norm(t):
    return re.sub(r"[^\w\s]", " ", (t or "").lower()).split()


def _words(t):
    return {w for w in _norm(t) if len(w) > 2}


def _gives_away(text, answer):
    """True when the example holds this question's answer (all of a short answer, or most of a long one)."""
    want = _norm(answer)
    if not want:
        return False
    have = " ".join(_norm(text))
    if " ".join(want) in have:
        return True
    key = {w for w in want if len(w) > 3}
    return bool(key) and len(key & set(_norm(text))) / len(key) >= 0.6


def _lines(text):
    out = []
    for s in re.split(r"(?<=[.!?।])\s+", (text or "").strip()):
        s = s.strip()
        if not s:
            continue
        if len(s) > MAX_CHARS:
            s = s[:MAX_CHARS].rsplit(" ", 1)[0] + "…"
        out.append(s)
        if len(out) >= MAX_LINES - 1:
            break
    return out


def book_example(node, q, lang="en"):
    """A rough sheet from the lesson's own book: its worked examples, else another of its questions with the
    book's answer. None when the book has none that does not give this answer away."""
    question, answer = q.get("question", ""), q.get("expected_answer", "")
    want = _words(f"{question} {answer}")
    examples = [e.get("text", "") if isinstance(e, dict) else str(e) for e in (getattr(node, "examples", None) or [])]
    examples = [e for e in examples if e.strip() and not _gives_away(e, answer)]
    if examples:
        best = max(examples, key=lambda e: len(want & _words(e)))
        lines = _lines(best)
        if lines:
            return {"kind": "book", "lines": lines, "your_turn": question,
                    "say": f"{phrases.text(lang, 'rough_lesson')} {' '.join(lines)} {phrases.text(lang, 'rough_your_turn')}"}
    qs = []
    for x in getattr(node, "questions", None) or []:
        if not isinstance(x, dict) or not x.get("answer") or not x.get("question"):
            continue
        if _norm(x["question"]) == _norm(question) or _gives_away(f"{x['question']} {x['answer']}", answer):
            continue
        qs.append(x)
    if qs:
        best = max(qs, key=lambda x: len(want & _words(f"{x['question']} {x['answer']}")))
        lines = [best["question"][:MAX_CHARS], "→ " + best["answer"][:MAX_CHARS]]
        return {"kind": "book", "lines": lines, "your_turn": question,
                "say": f"{phrases.text(lang, 'rough_lesson_q', q=best['question'], a=best['answer'])} "
                       f"{phrases.text(lang, 'rough_your_turn')}"}
    return None


def blanks(answer):
    """The answer with its end left for the child: "Sunlight, water and ___", or "s___" for one word."""
    words = (answer or "").split()
    if not words:
        return None
    if len(words) >= 3:
        keep = max(1, (len(words) * 3) // 5)
        return " ".join(words[:keep]) + " ___"
    from .fun import _first_letter
    return _first_letter(answer) + "___"
