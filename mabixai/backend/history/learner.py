"""A child's learning history: the summary teachers see, and the context Mab Cat reads before teaching.

History never changes WHAT is taught: the next lesson is always the next one in the approved curriculum order
(student_engine.next_node). It changes HOW: a likely misconception is revised briefly first, and its own hint
is used when the same mistake comes back."""
from datetime import timedelta

from sqlalchemy import func, select

from ..db import utcnow
from ..models import Attempt, CurriculumNode, Progress, TeachingEvent, TeachingSession
from ..teaching import mastery, student_engine
from . import misconceptions


def summary(db, student, days=30):
    sid = student.id
    sessions = db.scalars(select(TeachingSession).where(TeachingSession.student_id == sid)
                          .order_by(TeachingSession.started_at.desc())).all()
    progress = db.execute(select(Progress, CurriculumNode.title).join(CurriculumNode, CurriculumNode.id == Progress.node_id)
                          .where(Progress.student_id == sid)).all()
    attempts = db.scalars(select(Attempt).where(Attempt.student_id == sid)).all()
    st = [(p.status or mastery.NOT_STARTED) for p, _ in progress]
    since = utcnow() - timedelta(days=days)
    by_day = {}
    for a in attempts:
        if a.created_at and a.created_at >= since:
            d = by_day.setdefault(a.created_at.date().isoformat(), {"date": a.created_at.date().isoformat(),
                                                                       "answers": 0, "correct": 0})
            d["answers"] += 1
            d["correct"] += bool(a.correct)
    assessments = db.scalar(select(func.count()).select_from(TeachingEvent).where(
        TeachingEvent.student_id == sid, TeachingEvent.event_type == "ASSESSMENT_COMPLETED")) or 0
    last = sessions[0] if sessions else None
    titles = {}
    if last and last.node_id:
        n = db.get(CurriculumNode, last.node_id)
        titles[last.node_id] = n.title if n else None
    return {
        "student_id": sid, "pseudonym": student.pseudonym,
        "sessions": len(sessions),
        "last_session": {"id": last.id, "started_at": last.started_at, "ended_at": last.ended_at,
                         "topic": titles.get(last.node_id), "status": last.status,
                         "completion_status": last.completion_status} if last else None,
        "topics_studied": sum(1 for s in st if s != mastery.NOT_STARTED),
        "topics_completed": sum(1 for s in st if s in mastery.DONE),
        "topics_mastered": sum(1 for s in st if s == mastery.MASTERED),
        "topics_to_revise": student_engine.revision_list(db, student, limit=20),
        "questions_attempted": len(attempts),
        "correct": sum(1 for a in attempts if a.correct),
        "incorrect": sum(1 for a in attempts if not a.correct),
        "hints_used": sum((p.hints or 0) for p, _ in progress),
        "assessments_completed": assessments,
        "progress_over_time": sorted(by_day.values(), key=lambda d: d["date"]),
        "topics": [{"node_id": p.node_id, "title": t, "status": p.status or mastery.NOT_STARTED,
                    "attempts": p.attempts, "correct": p.correct, "hints": p.hints, "reteaches": p.reteaches,
                    "mastery": p.mastery, "last_practiced_at": p.last_practiced_at, "next_review_at": p.next_review_at}
                   for p, t in progress],
        "misconceptions": [misconceptions.out(r) for r in misconceptions.active(db, sid, likely_only=False)],
        "recommended_next": student_engine.next_node(db, student),
    }


def context(db, student):
    """What Mab Cat reads before a session: where to continue, what to revise, how much help was needed."""
    nxt = student_engine.next_node(db, student)
    likely = misconceptions.active(db, student.id)
    recent = db.scalars(select(Attempt).where(Attempt.student_id == student.id)
                        .order_by(Attempt.id.desc()).limit(20)).all()
    rows = db.scalars(select(Progress).where(Progress.student_id == student.id)).all()
    mastered = {p.node_id for p in rows if p.status == mastery.MASTERED}
    hints = [p.hints or 0 for p in rows if p.attempts]
    return {"next": nxt, "mastered": sorted(mastered),
            "misconceptions": [misconceptions.out(r) for r in likely[:3]],
            "recent_wrong": [{"question": a.question[:200], "answer": a.answer[:60], "problem_id": a.problem_id,
                              "misconception": a.misconception} for a in recent if not a.correct][:5],
            "average_hints": round(sum(hints) / len(hints), 1) if hints else 0.0}


def opening(db, student, node):
    """A short revision line before this lesson when the history shows a likely misconception (strongest first),
    and why. None when there is nothing to revise. The lesson itself is not changed."""
    likely = misconceptions.active(db, student.id)
    if not likely:
        return None
    m = misconceptions.out(likely[0])
    return {"say": m["revise"], "kind": m["kind"], "topic_id": m["topic_id"], "confidence": m["confidence"],
            "evidence": m["evidence"]}


def review_after(status):
    """When a topic should come back for practice (spaced: the better it is known, the later)."""
    days = {mastery.MASTERED: 14, mastery.UNDERSTOOD: 5, mastery.PRACTICING: 2}.get(status, 1)
    return utcnow() + timedelta(days=days)
