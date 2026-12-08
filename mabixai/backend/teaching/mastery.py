"""How well a child knows a lesson: one of six statuses, worked out from their answers and the help they needed.

    NOT_STARTED   never opened
    IN_PROGRESS   opened, no question of the lesson answered yet
    NEEDS_HELP    stuck: wrong several times in a row, or kept needing help, or a low score after a few answers
    PRACTICING    answering, not yet sure
    UNDERSTOOD    a good score over enough answers (the lesson counts as done: Progress.completed)
    MASTERED      a high score and several right answers in a row with no help

The numbers are rules a centre can change (Center.settings["mastery"]); the server's own defaults can be changed
with MABCAT_MASTERY_RULES (JSON). Partly right answers count as half and are named as such, never as wrong.
"""
import json
import os

NOT_STARTED, IN_PROGRESS, NEEDS_HELP, PRACTICING, UNDERSTOOD, MASTERED = (
    "NOT_STARTED", "IN_PROGRESS", "NEEDS_HELP", "PRACTICING", "UNDERSTOOD", "MASTERED")
STATUSES = (NOT_STARTED, IN_PROGRESS, NEEDS_HELP, PRACTICING, UNDERSTOOD, MASTERED)
DONE = (UNDERSTOOD, MASTERED)

DEFAULTS = {
    "understood_score": 0.75,   # mastery (0-1, a moving average of answer scores) for UNDERSTOOD …
    "understood_answers": 2,    # … after at least this many answers
    "mastered_score": 0.9,      # mastery for MASTERED …
    "mastered_in_a_row": 3,     # … and this many right answers in a row, each without help
    "needs_help_wrong_in_a_row": 2,  # NEEDS_HELP after this many wrong answers in a row …
    "needs_help_after_help": 3,      # … or this much help (hints, explaining again) since the last right answer …
    "needs_help_below": 0.4,         # … or a mastery under this after needs_help_answers answers
    "needs_help_answers": 2,
    "partial_from": 0.4,        # a score from here up to "correct" is a partly right answer
}
_LIMITS = {k: (0.0, 1.0) for k in ("understood_score", "mastered_score", "needs_help_below", "partial_from")}
_LIMITS.update({k: (1, 20) for k in ("understood_answers", "mastered_in_a_row", "needs_help_wrong_in_a_row",
                                      "needs_help_after_help", "needs_help_answers")})

LABELS = {NOT_STARTED: "Not started", IN_PROGRESS: "Started", NEEDS_HELP: "Needs help", PRACTICING: "Practising",
          UNDERSTOOD: "Understood", MASTERED: "Mastered"}


def clean(rules):
    """Only known keys, numbers inside their limits; raises ValueError naming the first bad one."""
    out = {}
    for k, v in (rules or {}).items():
        if k not in DEFAULTS:
            raise ValueError(f"unknown rule: {k}")
        lo, hi = _LIMITS[k]
        try:
            v = type(DEFAULTS[k])(v)
        except (TypeError, ValueError):
            raise ValueError(f"{k} must be a number") from None
        if not lo <= v <= hi:
            raise ValueError(f"{k} must be between {lo} and {hi}")
        out[k] = v
    return out


def _env():
    raw = os.environ.get("MABCAT_MASTERY_RULES", "").strip()
    if not raw:
        return {}
    try:
        return clean(json.loads(raw))
    except (ValueError, TypeError):
        return {}


def rules(center=None):
    """The rules in force: the defaults, the server's MABCAT_MASTERY_RULES, then the centre's own."""
    r = DEFAULTS | _env()
    mine = ((center.settings or {}) if center is not None else {}).get("mastery") or {}
    try:
        r |= clean(mine)
    except ValueError:
        pass
    if r["mastered_score"] < r["understood_score"]:
        r["mastered_score"] = r["understood_score"]
    return r


def rules_for(db, student):
    """The centre's rules, then this child's own (their accessibility profile: settings.mastery)."""
    from ..models import Center
    r = rules(db.get(Center, student.center_id) if student is not None and student.center_id else None)
    mine = (((getattr(student, "accessibility", None) or {}).get("settings") or {}).get("mastery")) or {}
    try:
        r = r | clean(mine)
    except ValueError:
        pass
    return r


def verdict(score, correct, r=DEFAULTS):
    """correct | partial | wrong for one answer."""
    if correct:
        return "correct"
    return "partial" if score >= r["partial_from"] else "wrong"


def status(p, r=DEFAULTS):
    """The status of one Progress row (None: never opened)."""
    if p is None:
        return NOT_STARTED
    n = p.attempts or 0
    if n == 0:
        return NEEDS_HELP if (p.help_run or 0) >= r["needs_help_after_help"] else IN_PROGRESS
    if (p.wrong_streak or 0) >= r["needs_help_wrong_in_a_row"] or (p.help_run or 0) >= r["needs_help_after_help"] \
            or (n >= r["needs_help_answers"] and p.mastery < r["needs_help_below"]):
        return NEEDS_HELP
    if p.mastery >= r["mastered_score"] and (p.streak or 0) >= r["mastered_in_a_row"]:
        return MASTERED
    if p.mastery >= r["understood_score"] and n >= r["understood_answers"]:
        return UNDERSTOOD
    return PRACTICING


def out(p, r=DEFAULTS):
    """What a dashboard shows for one lesson."""
    s = status(p, r)
    return {"status": s, "label": LABELS[s], "mastery": round(p.mastery, 2) if p else None,
            "answers": p.attempts if p else 0, "correct": (p.correct or 0) if p else 0,
            "partial": (p.partial or 0) if p else 0, "hints": (p.hints or 0) if p else 0,
            "reteaches": (p.reteaches or 0) if p else 0, "done": s in DONE}
