"""Children's data: pseudonyms, anonymisation, retention, export and deletion.

- Analytics and datasets use a pseudonym (HMAC of the child's id with the server secret), never the name.
- anonymise() removes the child's and parent's names, e-mail addresses and phone numbers from text.
- Retention: conversation, events, decisions, retrieval logs and answers older than
  MABCAT_HISTORY_RETENTION_DAYS (default 365) are deleted by purge(); mastery (progress) stays.
- Raw audio is not stored by the history (only transcribed text).
"""
import hashlib
import hmac
import os
import re
from datetime import timedelta

from sqlalchemy import delete, select

from ..db import utcnow
from ..models import (Attempt, DatasetRecord, FeedbackRecord, RetrievalLog, Student, StudentMisconception,
                      TeachingDecision, TeachingEvent, TeachingSession, Turn, User)

EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
PHONE = re.compile(r"(?<!\d)(?:\+?\d[\d\s-]{8,}\d)(?!\d)")


def retention_days():
    try:
        return max(1, int(os.environ.get("MABCAT_HISTORY_RETENTION_DAYS", "365")))
    except ValueError:
        return 365


def _secret():
    from ..config import settings
    return (getattr(settings, "SECRET_KEY", "") or os.environ.get("MABCAT_SECRET_KEY") or "mabcat").encode()


def pseudonym(db, student):
    if not student.pseudonym:
        student.pseudonym = "learner_" + hmac.new(_secret(), student.id.encode(), hashlib.sha256).hexdigest()[:12]
        db.flush()
    return student.pseudonym


def names_of(db, student):
    out = [student.display_name or ""]
    if student.parent_id:
        p = db.get(User, student.parent_id)
        if p:
            out += [p.email or "", (p.email or "").split("@")[0], getattr(p, "name", "") or ""]
    return [n for n in out if n and len(n) >= 2]


def anonymise(text, names):
    t = EMAIL.sub("[email]", text or "")
    t = PHONE.sub("[phone]", t)
    for n in sorted(names, key=len, reverse=True):
        for part in {n, *n.split()}:
            if len(part) >= 2:
                t = re.sub(rf"(?<!\w){re.escape(part)}(?!\w)", "[child]", t, flags=re.I)
    return t


def leaks(text, names):
    """Personal information left in the text (the privacy review)."""
    t = text or ""
    found = []
    if EMAIL.search(t):
        found.append("email")
    if PHONE.search(t):
        found.append("phone")
    found += [f"name:{n}" for n in names if re.search(rf"(?<!\w){re.escape(n)}(?!\w)", t, re.I)]
    return found


def purge(db, days=None, now=None):
    """Delete history older than the retention period. Returns what was deleted, per table."""
    cut = (now or utcnow()) - timedelta(days=days or retention_days())
    out = {}
    old_sessions = select(TeachingSession.id).where(TeachingSession.started_at < cut, TeachingSession.status != "active")
    for name, model, col in (("turns", Turn, Turn.created_at), ("events", TeachingEvent, TeachingEvent.created_at),
                             ("decisions", TeachingDecision, TeachingDecision.created_at),
                             ("retrieval_logs", RetrievalLog, RetrievalLog.created_at),
                             ("answers", Attempt, Attempt.created_at)):
        out[name] = db.execute(delete(model).where(col < cut)).rowcount or 0
    out["sessions"] = db.execute(delete(TeachingSession).where(TeachingSession.id.in_(old_sessions))).rowcount or 0
    return out


def delete_history(db, student):
    """A parent's or admin's erasure of one child's learning history (progress, the child and the account stay;
    the child's anonymised dataset records go too)."""
    sids = select(TeachingSession.id).where(TeachingSession.student_id == student.id)
    out = {"turns": db.execute(delete(Turn).where(Turn.session_id.in_(sids))).rowcount or 0,
           "events": db.execute(delete(TeachingEvent).where(TeachingEvent.student_id == student.id)).rowcount or 0,
           "decisions": db.execute(delete(TeachingDecision).where(TeachingDecision.session_id.in_(sids))).rowcount or 0,
           "retrieval_logs": db.execute(delete(RetrievalLog).where(RetrievalLog.session_id.in_(sids))).rowcount or 0,
           "feedback": db.execute(delete(FeedbackRecord).where(FeedbackRecord.student_id == student.id)).rowcount or 0,
           "answers": db.execute(delete(Attempt).where(Attempt.student_id == student.id)).rowcount or 0,
           "misconceptions": db.execute(delete(StudentMisconception).where(
               StudentMisconception.student_id == student.id)).rowcount or 0}
    if student.pseudonym:
        out["dataset_records"] = db.execute(delete(DatasetRecord).where(
            DatasetRecord.pseudonym == student.pseudonym)).rowcount or 0
    out["sessions"] = db.execute(delete(TeachingSession).where(TeachingSession.student_id == student.id,
                                                               TeachingSession.status != "active")).rowcount or 0
    return out


def export(db, student):
    """Everything kept about one child's learning, for the parent (a data access request)."""
    sessions = db.scalars(select(TeachingSession).where(TeachingSession.student_id == student.id)).all()
    ids = [s.id for s in sessions]
    turns = db.scalars(select(Turn).where(Turn.session_id.in_(ids or [""])).order_by(Turn.id)).all()
    return {"student": {"id": student.id, "display_name": student.display_name, "grade": student.grade,
                        "language": student.preferred_language, "consent_learning": student.consent_learning,
                        "consent_audio": student.consent_audio, "consent_training": bool(student.consent_training)},
            "sessions": [{"id": s.id, "started_at": s.started_at, "ended_at": s.ended_at, "topic_id": s.node_id,
                          "curriculum_id": s.curriculum_id, "completion_status": s.completion_status} for s in sessions],
            "conversation": [{"session_id": t.session_id, "role": t.role, "text": t.text, "at": t.created_at,
                              "language": t.language} for t in turns],
            "answers": [{"session_id": a.session_id, "question": a.question, "answer": a.answer, "correct": a.correct,
                         "at": a.created_at} for a in db.scalars(select(Attempt).where(Attempt.student_id == student.id))],
            "misconceptions": [{"topic_id": m.topic_id, "kind": m.kind, "confidence": m.confidence, "status": m.status}
                               for m in db.scalars(select(StudentMisconception).where(
                                   StudentMisconception.student_id == student.id))]}


def students_with_consent(db):
    return {s.id for s in db.scalars(select(Student).where(Student.consent_training.is_(True),
                                                           Student.consent_learning.is_(True)))}
