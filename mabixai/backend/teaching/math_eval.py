"""Deterministic marking of maths answers (no language model decides whether a sum is right).

check(answer, expected, question) compares the child's answer with the curriculum's answer-key value in
whichever form either is written:

    numbers      77 · seventy-seven · two hundred forty-six · 7 tens 7 ones · 3 hundreds 4 tens 6 ones · 77.0
    money        $1.25 · 125 cents · 1 dollar 25 cents · 25¢ · ₹50 · 50 rupees
    time         3:30 · half past three · 3 30 · quarter to four · thirty minutes past 3
    comparison   > · < · = · greater than · less than · equal
    lists        246, 247, 248 (the same numbers in the same order)
    fractions    1/2 · one half · a half · 2/4 (equal value)
    words        yes/no, shape names, even/odd … (the same word)

Without a reference answer it works out a single sum in the question ("35 + 42 = ___") itself. It answers
None when the answer is not maths it can mark: the caller then uses its usual marking.
"""
import re
from fractions import Fraction

from ..board import math_practice

_UNITS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
    "seventeen eighteen nineteen".split())}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fourty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
         "eighty": 80, "ninety": 90}
_SCALE = {"hundred": 100, "thousand": 1000}
_NUMWORD = "|".join(sorted(list(_UNITS) + list(_TENS) + list(_SCALE) + ["and"], key=len, reverse=True))
_WORDSEQ = re.compile(rf"\b(?:{_NUMWORD})(?:[\s-]+(?:{_NUMWORD}))*\b", re.I)
_PLACE = re.compile(r"(\d+)\s*(thousands?|hundreds?|tens?|ones?)\b", re.I)
_PLACE_VAL = {"thousand": 1000, "hundred": 100, "ten": 10, "one": 1}
_NUM = re.compile(r"(?<![\w.])-?\d+(?:,\d{3})*(?:\.\d+)?(?![\w])|(?<![\w.])-?\d+(?:\.\d+)?")
_FRACTION = re.compile(r"(?<!\d)(\d+)\s*/\s*(\d+)(?!\d)")
_FRACTION_WORDS = {"half": Fraction(1, 2), "halves": Fraction(1, 2), "third": Fraction(1, 3), "thirds": Fraction(1, 3),
                   "quarter": Fraction(1, 4), "fourth": Fraction(1, 4), "fourths": Fraction(1, 4),
                   "quarters": Fraction(1, 4)}
_CMP = {">": ">", "<": "<", "=": "=", "greater": ">", "more": ">", "bigger": ">", "larger": ">", "less": "<",
        "fewer": "<", "smaller": "<", "equal": "=", "same": "=", "equals": "="}
_BECAUSE = re.compile(r"\b(because|since|as|so that)\b", re.I)


def words_to_digits(text):
    """English number words as digits, up to the thousands: "two hundred and forty-six" -> "246"."""
    def repl(m):
        words = [w for w in re.split(r"[\s-]+", m.group().lower()) if w]
        if all(w == "and" for w in words):
            return m.group()
        total, cur, seen = 0, 0, False
        for w in words:
            if w == "and":
                continue
            if w in _UNITS:
                cur += _UNITS[w]
            elif w in _TENS:
                cur += _TENS[w]
            elif w in _SCALE:
                cur = max(cur, 1) * _SCALE[w]
                if _SCALE[w] == 1000:
                    total, cur = total + cur, 0
            seen = True
        lead = " " if m.group().lower().startswith("and ") else ""
        return f"{lead}{total + cur}" if seen else m.group()
    return _WORDSEQ.sub(repl, text)


def _clean(text):
    t = math_practice._normalize(words_to_digits((text or "").lower()))  # then every script's digits as 0-9
    t = re.sub(r"_{2,}|\?{2,}|□|☐", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _place_value(t):
    """"7 tens 7 ones" / "3 hundreds 4 tens 6 ones" -> 77 / 346, else None."""
    found = _PLACE.findall(t)
    if not found or len(found) < 2 and not re.fullmatch(r"\s*\d+\s*(hundreds?|tens?|thousands?)\s*", t):
        return None
    total = 0
    for n, unit in found:
        total += int(n) * _PLACE_VAL[unit.lower().rstrip("s")]
    return total


def _numbers(t):
    return [float(x.replace(",", "")) for x in _NUM.findall(t)]


def _money(t):
    """An amount in cents (or paise), else None."""
    m = re.search(r"[$₹]\s*(\d+(?:\.\d{1,2})?)", t)
    if m:
        return round(float(m.group(1)) * 100)
    d = re.search(r"(\d+)\s*(?:dollars?|rupees?|rs\.?)\b", t)
    c = re.search(r"(\d+)\s*(?:cents?|¢|c\b|paise|p\b)", t)
    if d or c:
        return (int(d.group(1)) * 100 if d else 0) + (int(c.group(1)) if c else 0)
    return None


def _time(t):
    """Minutes after 12 (0-719), else None."""
    m = re.search(r"\b(\d{1,2})\s*[:.]\s*(\d{2})\b", t)
    if m and int(m.group(1)) <= 24 and int(m.group(2)) < 60:
        return (int(m.group(1)) % 12) * 60 + int(m.group(2))
    m = re.search(r"\bhalf past (\d{1,2})\b", t)
    if m:
        return (int(m.group(1)) % 12) * 60 + 30
    m = re.search(r"\bquarter past (\d{1,2})\b", t)
    if m:
        return (int(m.group(1)) % 12) * 60 + 15
    m = re.search(r"\bquarter (?:to|till) (\d{1,2})\b", t)
    if m:
        return (int(m.group(1)) % 12) * 60 - 15 if int(m.group(1)) % 12 else 11 * 60 + 45
    m = re.search(r"\b(\d{1,2}) minutes? (past|after|to|before) (\d{1,2})\b", t)
    if m:
        h, mins = int(m.group(3)) % 12, int(m.group(1))
        return h * 60 + mins if m.group(2) in ("past", "after") else (h * 60 - mins) % 720
    m = re.search(r"\b(\d{1,2}) o'? ?clock\b", t)
    if m:
        return (int(m.group(1)) % 12) * 60
    return None


def _fraction(t):
    m = _FRACTION.search(t)
    if m and int(m.group(2)):
        return Fraction(int(m.group(1)), int(m.group(2)))
    m = re.search(r"\b(?:(\d+)\s+|an?\s+|one\s+)?(halves|half|thirds?|fourths?|quarters?)\b", t)
    if m and not re.search(r"half past|quarter (?:past|to|till)", t):
        return (int(m.group(1)) if m.group(1) else 1) * _FRACTION_WORDS[m.group(2)]
    return None


def _comparison(t):
    t = t.strip()
    if t in (">", "<", "="):
        return t
    m = re.search(r"\b(greater|more|bigger|larger|less|fewer|smaller|equal|equals|same)\b", t)
    return _CMP[m.group(1)] if m else None


def _kind(expected):
    """What kind of answer the answer key gives."""
    e = _clean(expected)
    if _money(e) is not None:
        return "money"
    if _time(e) is not None and re.search(r"\d\s*[:.]\s*\d{2}|o'? ?clock|past|quarter to", e):
        return "time"
    if re.fullmatch(r"[<>=]|(?:is )?(?:greater|less|more|fewer|equal)(?: than| to)?", e):
        return "comparison"
    if _FRACTION.search(e) or re.search(r"\b(half|halves|thirds?|fourths?|quarters?)\b", e):
        return "fraction"
    if _place_value(e) is not None:
        return "number"
    nums = _numbers(e)
    if len(nums) >= 2 and re.fullmatch(r"[\d\s,.;and-]+", e):
        return "list"
    if len(nums) == 1 and re.fullmatch(r"[^a-z]*\d[^a-z]*|[^a-z]*\d+\s*[a-z]{0,12}", e):
        return "number"
    return None


def _answer_number(t):
    """The number the child gives as the answer: after the last "=", else the place-value form, else the
    last number said before any "because"."""
    if "=" in t:
        after = _numbers(t.rsplit("=", 1)[1])
        if after:
            return after[0]
    pv = _place_value(t)
    if pv is not None:
        return float(pv)
    t = _BECAUSE.split(t, maxsplit=1)[0]
    nums = _numbers(t)
    return nums[-1] if nums else None


def solve(question):
    """The answer of a single sum in the question ("35 + 42 = ___", "What is 12 minus 4?"), else None."""
    t = re.sub(r"=\s*(?:_+|\?+|□|☐)?\s*$", "", (question or "").strip())
    p = math_practice.parse_problem(t)
    if not p:
        return None
    op, a, b = p
    return {"add": a + b, "sub": a - b, "mul": a * b, "div": a // b if b else None}[op]


def check(answer, expected, question=""):
    """{"correct", "score", "evaluator": "math", "kind"} when this is maths it can mark, else None."""
    exp = (expected or "").strip()
    if not exp:
        val = solve(question)
        if val is None:
            return None
        exp = str(val)
    kind = _kind(exp)
    if not kind:
        return None
    a, e = _clean(answer), _clean(exp)
    ok = None
    if kind == "number":
        want = _place_value(e)
        want = float(want) if want is not None else _numbers(e)[0]
        got = _answer_number(a)
        ok = got is not None and abs(got - want) < 1e-9
    elif kind == "list":
        want = _numbers(e)
        got = _numbers(a)
        ok = got[-len(want):] == want if len(got) >= len(want) else False
    elif kind == "money":
        got = _money(a)
        want = _money(e)
        if got is None and _numbers(a):  # a bare number: "1.25" for $1.25, "25" for 25¢, "5" for $5
            n = _numbers(a)[-1]
            got = round(n * 100) if not n.is_integer() else int(n) if (n >= 100 or want < 100) else int(n) * 100
        ok = got == want
    elif kind == "time":
        ok = _time(a) == _time(e)
    elif kind == "comparison":
        ok = _comparison(a) == _comparison(e)
    elif kind == "fraction":
        ok = _fraction(a) == _fraction(e)
    return {"correct": bool(ok), "score": 1.0 if ok else 0.0, "evaluator": "math", "kind": kind}


def consistent(question, expected):
    """For the curriculum check: False when the answer key disagrees with the sum in the question."""
    val = solve(question)
    if val is None or not (expected or "").strip():
        return True
    r = check(str(val), expected, question)
    return True if r is None else r["correct"]


# ------------------------------------------------------------------ what a wrong answer suggests
# kind: (category, label, hint for now — never the answer —, a line to revise it next time)
MISCONCEPTIONS = {
    "place_value_reversed": ("place_value", "Wrote the tens and ones the wrong way round",
                             "Look at which digit is the tens and which is the ones. The tens digit comes first.",
                             "Remember: in a two-digit number the first digit tells the tens and the second the ones."),
    "add_no_regroup": ("addition", "Added without making a new ten",
                       "Add the ones first. If they make 10 or more, make a new ten and add it to the tens.",
                       "Remember: when the ones add up to 10 or more, we make a new ten and carry it."),
    "sub_no_regroup": ("subtraction", "Took the smaller digit from the bigger one instead of regrouping",
                       "Look at the ones. If there are not enough ones, take one ten and make it ten ones.",
                       "Remember: when there are not enough ones to take away, we break a ten into ten ones."),
    "wrong_operation": ("addition_subtraction", "Used the opposite operation",
                        "Look at the sign again: are we putting together or taking away?",
                        "Remember: plus means put together, minus means take away."),
    "word_problem_operation": ("word_problem", "Chose the wrong operation for the story",
                               "Read the story again. Do we get more, or do some go away?",
                               "Remember: in a story, 'more', 'in all' and 'altogether' mean add; 'left' and 'gave away' mean take away."),
    "joined_numbers": ("addition", "Wrote the numbers side by side instead of adding",
                       "We don't write the numbers next to each other: we count them together.",
                       "Remember: adding means counting all of them together, not writing them side by side."),
    "off_by_one": ("counting", "Counted one too many or one too few",
                   "Count again slowly, one at a time, and touch each one as you count.",
                   "Remember: when we count on, we start from the next number."),
    "before_after": ("counting", "Mixed up the number before and the number after",
                     "'After' means the next number when we count up. Count up from the number.",
                     "Remember: 'after' is one more, 'before' is one less."),
    "off_by_ten": ("place_value", "The tens are off by one ten",
                   "Check the tens again: how many tens are there altogether?",
                   "Remember to check the tens as carefully as the ones."),
    "comparison_reversed": ("comparison", "Mixed up greater than and less than",
                            "Which number is bigger? The open side of the sign faces the bigger number.",
                            "Remember: the open mouth of > or < faces the bigger number."),
}
_ADD_WORDS = re.compile(r"\b(more|altogether|in all|total|together|join|gets|finds|buys|adds?)\b", re.I)
_SUB_WORDS = re.compile(r"\b(left|remain|gave away|gives away|ate|eats|lost|loses|fewer|less|spent|flew away|broke)\b", re.I)


def operation(question):
    """(op, a, b, story) for a two-number sum or difference in a question, a written sum or a word problem."""
    p = math_practice.parse_problem(_clean(question))
    if p and p[0] in ("add", "sub"):
        return p[0], p[1], p[2], False
    nums = [int(n) for n in re.findall(r"\d+", words_to_digits((question or "").lower()))]
    if len(nums) == 2:
        add, sub = bool(_ADD_WORDS.search(question)), bool(_SUB_WORDS.search(question))
        if add != sub:
            return ("add" if add else "sub"), nums[0], nums[1], True
    return None


def misconception(question, answer, expected):
    """The likely misconception behind a WRONG maths answer, from the numbers alone, or None:
    {"kind", "category", "label", "hint", "revise"}. One answer is a suspicion, not proof: history/ keeps
    the evidence and its confidence."""
    try:
        exp = _answer_number(_clean(str(expected or "")))
        got = _answer_number(_clean(str(answer or "")))
    except Exception:  # noqa: BLE001
        exp = got = None
    out = None
    if exp is None and expected and _kind(str(expected)) == "comparison":
        e, g = _comparison(_clean(str(expected))), _comparison(_clean(str(answer)))
        if e in "<>" and g in "<>" and e != g:
            out = "comparison_reversed"
    elif exp is not None and got is not None and got != exp:
        e, g = int(exp), int(got)
        op = operation(question)
        if op:
            kind, a, b, story = op
            if kind == "add" and g == a - b or kind == "sub" and g == a + b:
                out = "word_problem_operation" if story else "wrong_operation"
            elif kind == "add" and str(g) == f"{a}{b}":
                out = "joined_numbers"
            elif kind == "add" and (a % 10) + (b % 10) >= 10 and g in (e - 10, int(f"{a // 10 + b // 10}{(a + b) % 10}"),
                                                                       int(f"{a // 10 + b // 10}{a % 10 + b % 10}")):
                out = "add_no_regroup"
            elif kind == "sub" and (a % 10) < (b % 10) and g == (a // 10 - b // 10) * 10 + abs(a % 10 - b % 10):
                out = "sub_no_regroup"
        if out is None and len(str(e)) >= 2 and str(g) == str(e)[::-1] and str(e) != str(e)[::-1]:
            out = "place_value_reversed"
        elif out is None and abs(g - e) == 2 and re.search(r"\b(after|before)\b", question or "", re.I):
            out = "before_after"
        elif out is None and abs(g - e) == 1:
            out = "off_by_one"
        elif out is None and abs(g - e) in (10, 100):
            out = "off_by_ten"
    if not out:
        return None
    cat, label, hint, revise = MISCONCEPTIONS[out]
    return {"kind": out, "category": cat, "label": label, "hint": hint, "revise": revise}
