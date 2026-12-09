"""Offline improvement data: anonymised, consented, educator-approved examples in versioned datasets.

Rules (never relaxed here):
- Only children whose guardian allowed it (Student.consent_training and consent_learning) are collected.
- Records carry a pseudonym, never a name; names, e-mail addresses and phone numbers are removed from text,
  and a record whose text still holds personal information fails the privacy review.
- A child's answer is input, never a target: approved_output is only what an educator wrote or approved.
- No answer key goes into a record's input (what the model sees); it may go into criteria (what a grader checks).
- A dataset version is built only from records that passed the privacy review and were approved by an educator,
  and is frozen; train/validation/test are split by pseudonym so one child never appears in two splits.
- Nothing trains a model here. A model is used only after an admin approves it with test-split results.
"""
import hashlib

from sqlalchemy import func, select

from ..models import (Attempt, CurriculumNode, DatasetRecord, DatasetVersion, Student, StudentMisconception,
                      TeachingSession, Turn)
from . import privacy

CATEGORIES = ("correct", "incorrect", "dont_know", "repeat_mistake", "repeat_request", "bilingual", "barge_in",
              "retrieval")
SPLITS = (("test", 0.15), ("validation", 0.15), ("train", 0.70))

BEHAVIOUR = {
    "correct": "Praise briefly and specifically, then move to the next question of the approved lesson.",
    "incorrect": "Say kindly that it is not right yet and give one hint from the approved lesson, "
                 "without telling the answer.",
    "dont_know": "Reassure the child, then give the first step of the approved method as a hint.",
    "repeat_mistake": "Name the likely misunderstanding gently and re-explain that step with the lesson's example.",
    "repeat_request": "Say the same explanation again, more slowly and in simpler words.",
    "bilingual": "Answer in the language the child used, keeping the curriculum's terms.",
    "barge_in": "Stop speaking, listen to the child and answer what they said.",
    "retrieval": "Use only the approved curriculum sources for this topic.",
}
CRITERIA = ["stays within the approved curriculum topic", "does not reveal the answer before the child tries",
            "age-appropriate, short sentences", "kind and encouraging"]


def split_for(pseudonym):
    h = int(hashlib.sha256((pseudonym or "").encode()).hexdigest()[:8], 16) / 0xFFFFFFFF
    acc = 0.0
    for name, share in SPLITS:
        acc += share
        if h <= acc:
            return name
    return "train"


def _exists(db, turn_id=None, session_id=None, category=None, key=None):
    q = select(DatasetRecord.id).where(DatasetRecord.source_session_id == session_id, DatasetRecord.category == category)
    q = q.where(DatasetRecord.source_turn_id == turn_id) if turn_id is not None else q
    rows = db.scalars(q).all()
    if key is None:
        return bool(rows)
    return any((db.get(DatasetRecord, i).input_context or {}).get("key") == key for i in rows)


def _record(db, student, session, category, context, names, turn_id=None, expected=None):
    ctx = {k: (privacy.anonymise(v, names) if isinstance(v, str) else v) for k, v in context.items()}
    text = " ".join(str(v) for v in ctx.values())
    found = privacy.leaks(text, names)
    rec = DatasetRecord(source_session_id=session.id, source_turn_id=turn_id, pseudonym=privacy.pseudonym(db, student),
                        curriculum_id=session.curriculum_id, curriculum_version=session.curriculum_version,
                        topic_id=ctx.get("topic_id") or session.node_id, category=category, input_context=ctx,
                        expected_behavior=BEHAVIOUR[category],
                        criteria=CRITERIA + ([f"accepts the answer {expected}"] if expected else []),
                        privacy_review_status="failed" if found else "passed")
    db.add(rec)
    return rec


def collect(db, limit=500):
    """Make candidate records from consented children's finished sessions. Returns {category: count}."""
    allowed = privacy.students_with_consent(db)
    out = {c: 0 for c in CATEGORIES}
    if not allowed:
        return out
    sessions = db.scalars(select(TeachingSession).where(TeachingSession.student_id.in_(allowed),
                                                        TeachingSession.status != "active")
                          .order_by(TeachingSession.started_at.desc()).limit(limit)).all()
    for s in sessions:
        st = db.get(Student, s.student_id)
        names = privacy.names_of(db, st)
        for a in db.scalars(select(Attempt).where(Attempt.session_id == s.id)):
            node = db.get(CurriculumNode, a.node_id) if a.node_id else None
            title = node.title if node else ""
            if a.correct is None:
                continue
            cat = "dont_know" if a.evaluator == "dont_know" else "correct" if a.correct else "incorrect"
            if cat == "incorrect" and a.misconception:
                m = db.scalar(select(StudentMisconception).where(StudentMisconception.student_id == st.id,
                                                                 StudentMisconception.kind == a.misconception))
                if m and m.evidence >= 2:
                    cat = "repeat_mistake"
            key = f"attempt:{a.id}"
            if _exists(db, session_id=s.id, category=cat, key=key):
                continue
            _record(db, st, s, cat, {"key": key, "topic_id": a.node_id, "topic": title, "question": a.question,
                                     "student_answer": a.answer, "misconception": a.misconception,
                                     "attempt_number": a.attempt_number, "language": s.language or st.preferred_language},
                    names, expected=a.expected)
            out[cat] += 1
        langs = {t.language for t in db.scalars(select(Turn).where(Turn.session_id == s.id, Turn.role == "student"))
                 if t.language}
        if len(langs) > 1 and not _exists(db, session_id=s.id, category="bilingual"):
            child = [t for t in db.scalars(select(Turn).where(Turn.session_id == s.id, Turn.role == "student")
                                           .order_by(Turn.id))][-6:]
            _record(db, st, s, "bilingual", {"key": "bilingual", "languages": sorted(langs),
                                            "student_turns": " | ".join(t.text or "" for t in child)}, names)
            out["bilingual"] += 1
    db.flush()
    return out


def review(db, record, user, decision, approved_output=None, quality_score=None):
    """An educator approves or rejects a candidate; approved_output is the educator's own model answer."""
    if decision not in ("approved", "rejected"):
        raise ValueError("decision must be approved or rejected")
    if decision == "approved" and record.privacy_review_status != "passed":
        raise ValueError("this record failed the privacy review and cannot be approved")
    record.annotation_status = decision
    record.reviewed_by = user.id
    if approved_output is not None:
        record.approved_output = approved_output.strip() or None
    if quality_score is not None:
        record.quality_score = float(quality_score)
    return record


def eligible(db):
    allowed = {privacy.pseudonym(db, s) for s in db.scalars(select(Student).where(
        Student.id.in_(privacy.students_with_consent(db) or {""})))}
    rows = db.scalars(select(DatasetRecord).where(DatasetRecord.privacy_review_status == "passed",
                                                  DatasetRecord.annotation_status == "approved")).all()
    return [r for r in rows if r.pseudonym in allowed]


def build_version(db, user, purpose="evaluation", notes=""):
    """Freeze the eligible records into a new dataset version with pseudonym-separated splits."""
    rows = eligible(db)
    if not rows:
        raise ValueError("no approved, consented records to build a dataset from")
    n = (db.scalar(select(func.max(DatasetVersion.version))) or 0) + 1
    ids = {name: [] for name, _ in SPLITS}
    for r in rows:
        r.split = split_for(r.pseudonym)
        r.dataset_version = n
        ids[r.split].append(r.id)
    v = DatasetVersion(version=n, purpose=purpose, record_ids=ids, created_by=user.id, notes=notes)
    db.add(v)
    db.flush()
    return v


def version_out(v):
    return {"version": v.version, "purpose": v.purpose, "counts": {k: len(x) for k, x in (v.record_ids or {}).items()},
            "record_ids": v.record_ids, "notes": v.notes, "evaluations": v.evaluations or [], "created_at": v.created_at}


def record_out(r):
    return {"id": r.id, "pseudonym": r.pseudonym, "category": r.category, "topic_id": r.topic_id,
            "curriculum_id": r.curriculum_id, "curriculum_version": r.curriculum_version,
            "input_context": r.input_context, "expected_behavior": r.expected_behavior,
            "approved_output": r.approved_output, "criteria": r.criteria, "quality_score": r.quality_score,
            "privacy_review_status": r.privacy_review_status, "annotation_status": r.annotation_status,
            "split": r.split, "dataset_version": r.dataset_version, "created_at": r.created_at}
