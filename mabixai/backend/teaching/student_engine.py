"""Student learning engine: mastery tracking, level adaptation, recommendations."""
from sqlalchemy import func, or_, select

from ..db import utcnow
from ..models import Assignment, Attempt, Curriculum, CurriculumNode, Progress, Student, TeachingSession
from ..curriculum import service
from . import mastery as mastery_rules

MASTERY_DONE = 0.75
ALPHA = 0.4  # weight of the newest answer in the mastery moving average


def _row(db, student, node_id):
    p = db.scalar(select(Progress).where(Progress.student_id == student.id, Progress.node_id == node_id))
    if not p:
        p = Progress(student_id=student.id, node_id=node_id, mastery=0.0, attempts=0, correct=0, partial=0, hints=0,
                     reteaches=0, streak=0, wrong_streak=0, help_run=0)
        db.add(p)
    return p


def _settle(db, student, p, r=None):
    """The lesson's status from its evidence (teaching/mastery.py); done = UNDERSTOOD or MASTERED."""
    p.status = mastery_rules.status(p, r or mastery_rules.rules_for(db, student))
    p.completed = p.status in mastery_rules.DONE
    return p


def start(db, student, node_id):
    """A lesson was opened: NOT_STARTED -> IN_PROGRESS (a lesson already answered keeps its status)."""
    if not node_id:
        return None
    p = _row(db, student, node_id)
    return _settle(db, student, p)


def record_attempt(db, session, student, node_id, question, answer, expected, score, correct, evaluator, mastery=True,
                   helped=False, problem_id=None, misconception=None, hint_count=None):
    """Save an answer. mastery=False: kept as evidence only (a lesson step's small check question), the
    lesson's mastery comes from its real questions; a right one still ends a run of help. helped: the child
    had a hint or another try on this question (a right answer then is not one "without help")."""
    tries = db.scalar(select(func.count()).select_from(Attempt).where(
        Attempt.student_id == student.id, (Attempt.problem_id == problem_id) if problem_id else
        ((Attempt.node_id == node_id) & (Attempt.question == question)))) or 0
    db.add(Attempt(session_id=session.id, student_id=student.id, node_id=node_id, question=question,
                   answer=answer[:2000], expected=expected[:2000], score=score, correct=correct, evaluator=evaluator,
                   problem_id=problem_id, misconception=misconception, attempt_number=tries + 1, hint_count=hint_count))
    if not node_id:
        return None
    r = mastery_rules.rules_for(db, student)
    p = _row(db, student, node_id)
    if not mastery:
        if correct:
            p.help_run = 0
        return _settle(db, student, p, r)
    p.attempts = (p.attempts or 0) + 1
    p.mastery = round(score if p.attempts == 1 else (1 - ALPHA) * p.mastery + ALPHA * score, 3)
    v = mastery_rules.verdict(score, correct, r)
    if v == "correct":
        p.correct = (p.correct or 0) + 1
        p.streak = 0 if helped else (p.streak or 0) + 1
        p.wrong_streak = p.help_run = 0
    elif v == "partial":
        p.partial = (p.partial or 0) + 1
        p.streak = 0
    else:
        p.streak = 0
        p.wrong_streak = (p.wrong_streak or 0) + 1
    _settle(db, student, p, r)
    from ..history.learner import review_after
    p.last_practiced_at, p.next_review_at = utcnow(), review_after(p.status)
    _update_level(db, student)
    return p


HINT_KINDS = ("hint",)


def note_help(db, student, node_id, kind):
    """Mab Cat helped: a hint, or the idea again another way (example, explain, guided, together, reteach)."""
    if not node_id:
        return None
    p = _row(db, student, node_id)
    if kind in HINT_KINDS:
        p.hints = (p.hints or 0) + 1
    else:
        p.reteaches = (p.reteaches or 0) + 1
    p.help_run = (p.help_run or 0) + 1
    return _settle(db, student, p)


def _update_level(db, student):
    avg = db.scalar(select(func.avg(Progress.mastery)).where(Progress.student_id == student.id)) or 0
    n = db.scalar(select(func.count(Progress.id)).where(Progress.student_id == student.id)) or 0
    student.level = "advanced" if n >= 3 and avg >= 0.85 else "intermediate" if n >= 2 and avg >= 0.6 else "beginner"


def difficulty(student, node_progress=None):
    """1 (gentlest) … 3 (challenge) — used to pick questions and wording. A lesson the child is stuck on is taught
    at the gentlest level; one they have mastered, one level higher."""
    base = {"beginner": 1, "intermediate": 2, "advanced": 3}.get(student.level, 1)
    if node_progress is not None:
        st = node_progress.status or mastery_rules.status(node_progress)
        if st == mastery_rules.NEEDS_HELP or (node_progress.mastery < 0.4 and node_progress.attempts >= 2):
            return 1
        if st == mastery_rules.MASTERED:
            return min(3, base + 1)
    return base


def in_force():
    """Assignments that count now: no end date, or an end date still ahead."""
    return or_(Assignment.expires_at.is_(None), Assignment.expires_at > utcnow())


def curricula_for(db, student):
    """The curricula Mab Cat may teach this student: assigned, not expired and published (curriculum/review.py:
    no review status = made before reviews, counted as published), in the order they were given."""
    return list(dict.fromkeys(db.scalars(select(Assignment.curriculum_id)
                                         .join(Curriculum, Curriculum.id == Assignment.curriculum_id)
                                         .where(Assignment.student_id == student.id, in_force(),
                                                Curriculum.review_status.is_(None) | (Curriculum.review_status == "PUBLISHED"))
                                         .order_by(Assignment.id))))


def summary(db, student):
    rows = db.execute(select(Progress, CurriculumNode.title, CurriculumNode.curriculum_id)
                      .join(CurriculumNode, CurriculumNode.id == Progress.node_id)
                      .where(Progress.student_id == student.id)).all()
    r = mastery_rules.rules_for(db, student)
    items = [{"node_id": p.node_id, "title": t, "curriculum_id": c, "mastery": p.mastery, "attempts": p.attempts,
              "completed": p.completed} | mastery_rules.out(p, r) for p, t, c in rows]
    by_status = {k: sum(1 for i in items if i["status"] == k) for k in mastery_rules.STATUSES[1:]}
    strengths = [i["title"] for i in sorted(items, key=lambda x: -x["mastery"]) if i["mastery"] >= 0.75][:5]
    weak = [i["title"] for i in sorted(items, key=lambda x: x["mastery"])
            if (i["mastery"] < 0.6 and i["attempts"]) or i["status"] == mastery_rules.NEEDS_HELP][:5]
    attempts = db.scalar(select(func.count(Attempt.id)).where(Attempt.student_id == student.id)) or 0
    correct = db.scalar(select(func.count(Attempt.id)).where(Attempt.student_id == student.id, Attempt.correct)) or 0
    seconds = db.scalar(select(func.sum(TeachingSession.active_seconds)).where(TeachingSession.student_id == student.id)) or 0
    return {"student_id": student.id, "level": student.level, "topics": items, "strengths": strengths,
            "needs_practice": weak, "answers": attempts, "correct": correct,
            "accuracy": round(correct / attempts, 2) if attempts else None, "learning_minutes": round(seconds / 60, 1),
            "completed_lessons": sum(1 for i in items if i["completed"]), "by_status": by_status,
            "needs_help": [i["title"] for i in items if i["status"] == mastery_rules.NEEDS_HELP][:5],
            "hints": sum(i["hints"] for i in items), "reteaches": sum(i["reteaches"] for i in items),
            "next": next_node(db, student)}


def mark_finished(db, student, node_id):
    """The child went through this lesson to its end (its quiz too)."""
    p = db.scalar(select(Progress).where(Progress.student_id == student.id, Progress.node_id == node_id))
    if p is None:
        p = Progress(student_id=student.id, node_id=node_id, mastery=0.0, attempts=0, completed=False)
        db.add(p)
    p.finished_at = utcnow()
    db.flush()
    return p


def next_node(db, student):
    """First assigned teachable lesson the child has not finished, in curriculum order. Finished means understood
    or mastered, or gone through to the end once (Progress.finished_at) without being stuck: it comes back as
    practice (GET /today) but does not hold up the next chapter. A lesson the child was stuck on (NEEDS_HELP) is
    taught again first."""
    done = {p.node_id: p for p in db.scalars(select(Progress).where(Progress.student_id == student.id))}
    for a in db.scalars(select(Assignment).where(Assignment.student_id == student.id, in_force()).order_by(Assignment.id)):
        nodes = service.leaf_nodes_in_order(db, a.curriculum_id)
        if a.node_id:
            nodes = [n for n in nodes if n.id == a.node_id or n.parent_id == a.node_id] or nodes
        for n in nodes:
            p = done.get(n.id)
            if not p or not (p.completed or (p.finished_at and p.status != mastery_rules.NEEDS_HELP)):
                return {"node_id": n.id, "title": n.title, "curriculum_id": a.curriculum_id}
    return None


def revision_list(db, student, limit=5):
    rows = db.execute(select(Progress, CurriculumNode.title).join(CurriculumNode, CurriculumNode.id == Progress.node_id)
                      .where(Progress.student_id == student.id,
                             ((Progress.attempts > 0) & (Progress.mastery < 0.6))
                             | (Progress.status == mastery_rules.NEEDS_HELP))
                      .order_by(Progress.mastery)).all()[:limit]
    return [{"node_id": p.node_id, "title": t, "mastery": p.mastery, "status": p.status} for p, t in rows]


def minutes_today(db, student):
    start = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    secs = db.scalar(select(func.sum(TeachingSession.active_seconds))
                     .where(TeachingSession.student_id == student.id, TeachingSession.started_at >= start)) or 0
    return secs / 60


def over_limit(db, student):
    return bool(student.daily_limit_minutes) and minutes_today(db, student) >= student.daily_limit_minutes
