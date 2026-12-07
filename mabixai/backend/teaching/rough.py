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


# ------------------------------------------------------------------ step by step together (the child's own sum)
CHUNK = 5  # numbers on one line of the paper


def _count_lines(start, seq, hide_last=True, chunk=CHUNK):
    """"7: 8, 9, ?" — counted numbers, five to a line, with "?" for the one the child says next."""
    shown = [str(x) for x in seq] + (["?"] if hide_last else [])
    rows = [shown[i:i + chunk] for i in range(0, len(shown), chunk)] or [[]]
    out = [(f"{start}: " if start is not None else "") + ", ".join(rows[0])]
    out += [", ".join(r) for r in rows[1:]]
    return out


def walk(op, a, b, lang="en"):
    """The child's own sum worked out together, one small question at a time, on Mab Cat's paper. The child
    answers every step (says it or writes it); the last step is the whole sum. Returns {"intro", "steps"} or
    None when it would take too many steps. Each step: {"q": what Mab Cat asks, "want": the number, "lines":
    the paper while she asks, "turn": the small sum to show ("8 + 1 = ?")}; "done": the paper at the end."""
    from ..board import math_practice
    if op == "div" and (not b or a % b):
        return None
    c = _answer(op, a, b)
    p = lambda key, **kw: phrases.text(lang, key, **kw)  # noqa: E731
    ask = lambda o, x, y: math_practice._say(lang, o, a=x, b=y)  # noqa: E731  "What is 8 plus 4?"
    head, sym = expression(op, a, b), SYMBOL[op]
    steps = []
    if op in ("add", "sub") and (min(a, b) if op == "add" else b) < 10:  # count on / back, one by one
        big, small = (max(a, b), min(a, b)) if op == "add" else (a, b)
        if small < 1:
            return None
        d = 1 if op == "add" else -1
        seq = []
        for k in range(1, small + 1):
            prev = big + d * (k - 1)
            steps.append({"q": p("walk_after" if d > 0 else "walk_before", n=prev), "want": prev + d,
                          "lines": [head] + _count_lines(big, seq), "turn": f"{prev} {sym} 1 = ?"})
            seq.append(prev + d)
        intro = p("walk_start_on" if d > 0 else "walk_start_back", a=big, b=small)
        work = _count_lines(big, seq, hide_last=False)
    elif op in ("add", "sub"):  # tens first, then the ones
        big, small = (max(a, b), min(a, b)) if op == "add" else (a, b)
        t, u = small - small % 10, small % 10
        d = 1 if op == "add" else -1
        if not u:  # 23 + 20: ten at a time
            if t // 10 > MAX_SEQ:
                return None
            work = []
            for k in range(1, t // 10 + 1):
                prev = big + d * 10 * (k - 1)
                steps.append({"q": ask(op, prev, 10), "want": prev + d * 10, "lines": [head] + work[-2:] + [f"{prev} {sym} 10 = ?"],
                              "turn": f"{prev} {sym} 10 = ?"})
                work.append(f"{prev} {sym} 10 = {prev + d * 10}")
            work = work[-2:]
            intro = p("walk_start_tens", a=big, b=small)
        else:
            mid = big + d * t
            steps.append({"q": ask(op, big, t), "want": mid, "lines": [head, f"{big} {sym} {t} = ?"], "turn": f"{big} {sym} {t} = ?"})
            steps.append({"q": ask(op, mid, u), "want": mid + d * u, "lines": [head, f"{big} {sym} {t} = {mid}", f"{mid} {sym} {u} = ?"],
                          "turn": f"{mid} {sym} {u} = ?"})
            intro = p("walk_start_split", a=big, t=t, u=u)
            work = [f"{big} {sym} {t} = {mid}", f"{mid} {sym} {u} = {mid + d * u}"]
    elif op in ("mul", "div"):  # add the same number again and again
        if op == "mul":
            n, g = (a, b) if a <= b else (b, a)
            intro = p("walk_start_mul", n=n, g=g)
        else:
            n, g = c, b
            intro = p("walk_start_div", a=a, b=b)
        if n < 1 or n > MAX_SEQ:
            return None
        seq = [g]
        for k in range(2, n + 1):
            prev = g * (k - 1)
            steps.append({"q": ask("add", prev, g), "want": prev + g, "lines": [head] + _count_lines(None, seq, chunk=6),
                          "turn": f"{prev} + {g} = ?"})
            seq.append(prev + g)
        work = _count_lines(None, seq, hide_last=False, chunk=6)
    else:
        return None
    last = p("walk_how_many", a=a, b=b) if op == "div" else f"{p('walk_so')} {ask(op, a, b)}"
    steps.append({"q": last, "want": c, "lines": [head] + work, "turn": head})
    for s in steps:
        s["lines"] = s["lines"][:MAX_LINES]
    return {"intro": intro, "steps": steps, "done": ([expression(op, a, b, c)] + work)[:MAX_LINES]}


# ------------------------------------------------------------------ a word answer, one part at a time
_JOIN = re.compile(r"\s*(?:,|;|\band\b|\bor\b|&|\bऔर\b|मற்றும்|மற்றும்|ಮತ್ತು|మరియు)\s*", re.I)
_SMALL = {"the", "a", "an", "of", "to", "in", "on", "is", "are", "it", "its", "and", "or", "for", "with", "from", "by",
          "that", "this", "they", "them", "their", "was", "were", "be", "as", "at", "need", "needs", "have", "has",
          "make", "makes", "made", "called", "use", "uses", "used", "give", "gives", "take", "takes", "also", "very",
          "using", "own", "which", "into", "about", "like", "such", "some", "many", "more", "most", "process", "thing",
          "things", "there", "these", "those", "when", "where", "what", "who", "how", "why", "can", "will", "not"}


def _blank(part, letter_only=True):
    from .fun import _first_letter
    return (_first_letter(part) + "___") if letter_only else "___"


def _key_words(text):
    return [w for w in re.findall(r"[^\W\d_][\wऀ-෿]*", text or "") if len(w) > 2 and w.lower() not in _SMALL]


def text_walk(answer, lang="en", question=""):
    """The book's answer worked out with the child, one part at a time ("Sunlight, w___, ___ — what comes
    next? It starts with w"), then the whole answer. From the curriculum's own answer only. None when there is
    nothing to split (no answer)."""
    from .fun import _first_letter
    answer = (answer or "").strip().rstrip(".!।")
    if not answer:
        return None
    p = lambda key, **kw: phrases.text(lang, key, **kw)  # noqa: E731
    answer = answer[:160].rsplit(" ", 1)[0] + "…" if len(answer) > 160 else answer
    parts = [x.strip() for x in _JOIN.split(answer) if x and x.strip()]
    steps = []
    if 2 <= len(parts) <= 5 and all(len(x.split()) <= 4 for x in parts):  # a list of things  # "sunlight, water and carbon dioxide": each thing in turn
        def gap(part):  # "They need s___": small words stay, the thing to say is a gap with its first letter
            keys = _key_words(part)
            if not keys:
                return _blank(part), part
            head = part[:part.find(keys[0])]
            return f"{head}{_blank(keys[0])}" + (" ___" if len(keys) > 1 else ""), " ".join(keys)

        for i, part in enumerate(parts):
            shown_gap, want = gap(part)
            shown = parts[:i] + [shown_gap] + ["___"] * (len(parts) - i - 1)
            letter = _first_letter((_key_words(part) or [part])[0])
            steps.append({"q": p("walk_part_first" if i == 0 else "walk_part", letter=letter),
                          "want": want, "lines": [", ".join(shown)[:MAX_CHARS]], "turn": shown_gap})
        whole = ", ".join(parts)
    else:  # one phrase: its key words in turn (at most three), the rest of the sentence written
        asked = {w.lower()[:5] for w in _key_words(question)}  # words the question already says are not gaps
        key_set = {w.lower() for w in _key_words(answer)}
        keys, run = [], []
        for tok in re.findall(r"[\w\u0900-\u0dff]+|[^\w\s]", answer) + ["."]:  # neighbouring key words: one gap
            if tok.lower() in key_set and tok.lower()[:5] not in asked:
                run.append(tok)
                continue
            if run and " ".join(run).lower() not in {k.lower() for k in keys}:
                keys.append(" ".join(run))
            run = []
        if len(keys) > 3:  # a long definition: the last things it names (what it is made of / does), in order
            keys = keys[-3:]
        keys = keys or [answer]
        done = []
        for k in keys:
            line = answer
            for other in keys:
                if other not in done:
                    line = re.sub(rf"(?<![\w]){re.escape(other)}(?![\w])", _blank(other) if other == k else "___", line, count=1)
            line = line if line != answer else _blank(k)
            steps.append({"q": p("walk_word", letter=_first_letter(k)), "want": k, "lines": [line],
                          "turn": _blank(k)})
            done.append(k)
        whole = answer
        if len(keys) == 1 and keys[0].lower() == answer.lower():  # a one-word answer: that step was the answer
            steps[-1]["whole"] = True
            return {"intro": p("walk_start_text"), "steps": steps, "done": [answer]}
    steps.append({"q": p("walk_whole"), "want": answer, "lines": [whole], "turn": None, "whole": True})
    return {"intro": p("walk_start_text"), "steps": steps, "done": [whole]}


def part_said(text, part):
    """The child said this part: its key words (a word that starts the same counts: "leaves" for "leaf",
    Indian languages join words)."""
    said = [w.lower() for w in re.findall(r"[\wऀ-෿]+", text or "")]
    want = [w.lower() for w in (_key_words(part) or re.findall(r"[\wऀ-෿]+", part or ""))]
    if not want or not said:
        return False
    hit = sum(1 for x in want if any(w.startswith(x[:max(3, len(x) - 2)]) or (len(w) >= 3 and x.startswith(w)) for w in said))
    return hit * 2 >= len(want)
