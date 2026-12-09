"""Suspected misconceptions of one child, with evidence. One wrong answer is a suspicion (confidence 0.3);
the same mistake again makes it likely (0.6, then 0.85). Right answers to the same kind of problem in that
topic lower the confidence; below 0.15 it is resolved. Personalisation uses only likely ones."""
from sqlalchemy import select

from ..db import utcnow
from ..models import StudentMisconception

LIKELY = 0.5


def _confidence(evidence):
    return 0.3 if evidence <= 1 else 0.6 if evidence == 2 else 0.85


def note_wrong(db, student_id, topic_id, mis, problem_id=None, question="", answer=""):
    """Record the evidence of a detected misconception (teaching/math_eval.misconception). Returns the row."""
    row = db.scalar(select(StudentMisconception).where(StudentMisconception.student_id == student_id,
                                                       StudentMisconception.topic_id == topic_id,
                                                       StudentMisconception.kind == mis["kind"]))
    if row is None:
        row = StudentMisconception(student_id=student_id, topic_id=topic_id, kind=mis["kind"], evidence=0, counter=0,
                                   examples=[])
        db.add(row)
    row.evidence = (row.evidence or 0) + 1
    row.confidence = max(row.confidence or 0.0, _confidence(row.evidence))
    row.status = "likely" if row.confidence >= LIKELY else "suspected"
    row.last_seen_at = utcnow()
    row.examples = ((row.examples or []) + [{"problem_id": problem_id, "question": question[:300], "answer": answer[:100],
                                             "at": row.last_seen_at.isoformat(timespec="seconds")}])[-5:]
    db.flush()
    return row


def note_right(db, student_id, topic_id):
    """A right answer in the topic: the evidence against its open misconceptions."""
    rows = db.scalars(select(StudentMisconception).where(StudentMisconception.student_id == student_id,
                                                         StudentMisconception.topic_id == topic_id,
                                                         StudentMisconception.status != "resolved")).all()
    for r in rows:
        r.counter = (r.counter or 0) + 1
        r.confidence = round(max(0.0, (r.confidence or 0) - 0.25), 2)
        r.status = "resolved" if r.confidence < 0.15 else "likely" if r.confidence >= LIKELY else "suspected"
    return rows


def active(db, student_id, likely_only=True):
    rows = db.scalars(select(StudentMisconception).where(StudentMisconception.student_id == student_id,
                                                         StudentMisconception.status != "resolved")
                      .order_by(StudentMisconception.confidence.desc(), StudentMisconception.last_seen_at.desc())).all()
    return [r for r in rows if not likely_only or (r.confidence or 0) >= LIKELY]


def out(r):
    from ..teaching.math_eval import MISCONCEPTIONS
    cat, label, _, revise = MISCONCEPTIONS.get(r.kind, ("other", r.kind, "", ""))
    return {"topic_id": r.topic_id, "kind": r.kind, "category": cat, "label": label, "evidence": r.evidence,
            "counter_evidence": r.counter, "confidence": r.confidence, "status": r.status, "revise": revise,
            "last_seen_at": r.last_seen_at, "examples": r.examples or []}
