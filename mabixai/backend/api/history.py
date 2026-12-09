"""Learning history, audit logs and the offline improvement workflow.

Who sees what:
- parent: their own child's summary, sessions, conversation, misconceptions; export and delete the history.
- teacher: the same for the children they teach (read only); feedback; educator review of dataset records.
- developer: retrieval and decision logs, quality figures and anonymised datasets; never a child's name or
  conversation.
- admin: everything, plus retention purge, dataset versions, prompt versions and model approval.
Exports, deletions, purges and approvals are written to the audit log.
"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import get_db, utcnow
from ..history import datasets, learner, privacy
from ..history import misconceptions as hmis
from ..models import (Attempt, CurriculumNode, DatasetRecord, DatasetVersion, FeedbackRecord, ModelVersion, PromptVersion,
                      RetrievalLog, TeachingDecision, TeachingEvent, TeachingSession, Turn, User)
from ..security import audit, current_user, get_student_for, require

router = APIRouter(prefix="/api/v1/history", tags=["history"])
FEEDBACK_TYPES = ("wrong_explanation", "poor_retrieval", "curriculum_mismatch", "good_example", "too_fast",
                  "language", "other")


class FeedbackIn(BaseModel):
    session_id: str | None = None
    turn_id: int | None = None
    retrieval_id: int | None = None
    feedback_type: str
    content: str = Field(default="", max_length=4000)


class FeedbackReview(BaseModel):
    review_status: str  # accepted|rejected|fixed


class PromptIn(BaseModel):
    name: str = Field(min_length=2, max_length=60)
    text: str = Field(min_length=1)
    notes: str = ""
    evaluation: dict = {}


class ReviewIn(BaseModel):
    decision: str
    approved_output: str | None = None
    quality_score: float | None = Field(default=None, ge=0, le=1)


class VersionIn(BaseModel):
    purpose: str = "evaluation"
    notes: str = ""


class EvaluationIn(BaseModel):
    model: str
    prompt_version: int | None = None
    split: str = "test"
    scores: dict


class ModelIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    provider: str = ""


def _session_for(db, user, session_id, write=False):
    s = db.get(TeachingSession, session_id)
    if not s:
        raise HTTPException(404, "Session not found")
    get_student_for(db, user, s.student_id, write=write)  # 404 unless parent, teacher of the child, or admin
    return s


def _session_out(s):
    return {"id": s.id, "student_id": s.student_id, "curriculum_id": s.curriculum_id,
            "curriculum_version": s.curriculum_version, "chapter_id": s.chapter_id, "topic_id": s.node_id,
            "teaching_mode": s.teaching_mode, "language": s.language, "status": s.status,
            "completion_status": s.completion_status, "started_at": s.started_at, "ended_at": s.ended_at,
            "active_seconds": s.active_seconds}


def _decision_out(d):
    return {"id": d.id, "session_id": d.session_id, "topic_id": d.topic_id, "previous_state": d.previous_state,
            "action": d.action, "reason": d.reason, "context": d.context, "retrieved_ids": d.retrieved_ids,
            "next_state": d.next_state, "at": d.created_at}


def _retrieval_out(r, full=False):
    out = {"id": r.id, "session_id": r.session_id, "purpose": r.purpose, "query": r.query_text, "topic_id": r.topic_id,
           "curriculum_ids": r.curriculum_ids, "curriculum_versions": r.curriculum_versions, "status": r.status,
           "latency_ms": r.latency_ms, "selected_ids": r.selected_ids, "error": r.error, "at": r.created_at}
    if full:
        out.update(filters=r.filters, sql=r.sql_results, bm25=r.bm25_results, semantic=r.semantic_results,
                   fused=r.fused_results, reranked=r.reranked_results)
    return out


# ------------------------------------------------------------------ a child's learning history
@router.get("/students/{sid}/summary")
def student_summary(sid: str, days: int = 30, db: Session = Depends(get_db), user: User = Depends(current_user)):
    st = get_student_for(db, user, sid)
    return learner.summary(db, st, days=max(1, min(days, 3650)))


@router.get("/students/{sid}/sessions")
def student_sessions(sid: str, limit: int = 50, db: Session = Depends(get_db), user: User = Depends(current_user)):
    st = get_student_for(db, user, sid)
    rows = db.scalars(select(TeachingSession).where(TeachingSession.student_id == st.id)
                      .order_by(TeachingSession.started_at.desc()).limit(max(1, min(limit, 500)))).all()
    titles = {n.id: n.title for n in db.scalars(select(CurriculumNode).where(
        CurriculumNode.id.in_({s.node_id for s in rows if s.node_id} or {""})))}
    return [dict(_session_out(s), topic=titles.get(s.node_id)) for s in rows]


@router.get("/students/{sid}/misconceptions")
def student_misconceptions(sid: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    st = get_student_for(db, user, sid)
    return [hmis.out(r) for r in hmis.active(db, st.id, likely_only=False)]


@router.get("/sessions/{session_id}")
def session_timeline(session_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """The whole lesson in order: what was said, events, decisions and answers."""
    s = _session_for(db, user, session_id)
    items = [{"kind": "turn", "id": t.id, "role": t.role, "text": t.text, "language": t.language,
              "message_type": t.message_type, "topic_id": t.topic_id, "state": t.teaching_state, "at": t.created_at}
             for t in db.scalars(select(Turn).where(Turn.session_id == s.id))]
    items += [{"kind": "event", "id": e.id, "type": e.event_type, "topic_id": e.topic_id, "problem_id": e.problem_id,
               "data": e.data, "at": e.created_at}
              for e in db.scalars(select(TeachingEvent).where(TeachingEvent.session_id == s.id))]
    items += [{"kind": "decision", **_decision_out(d)}
              for d in db.scalars(select(TeachingDecision).where(TeachingDecision.session_id == s.id))]
    items += [{"kind": "answer", "id": a.id, "question": a.question, "answer": a.answer, "correct": a.correct,
               "problem_id": a.problem_id, "misconception": a.misconception, "attempt_number": a.attempt_number,
               "hint_count": a.hint_count, "at": a.created_at}
              for a in db.scalars(select(Attempt).where(Attempt.session_id == s.id))]
    order = {"turn": 0, "event": 1, "answer": 2, "decision": 3}
    items.sort(key=lambda i: (i["at"] or utcnow(), order[i["kind"]], i["id"]))
    return {"session": _session_out(s), "timeline": items,
            "retrievals": [_retrieval_out(r) for r in db.scalars(select(RetrievalLog).where(
                RetrievalLog.session_id == s.id))] if user.role in ("admin", "teacher") else []}


@router.get("/students/{sid}/export")
def export_history(sid: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    st = get_student_for(db, user, sid, write=True)  # parent of the child or admin
    out = privacy.export(db, st)
    audit(db, user.email, "history_export", st.id)
    db.commit()
    return out


@router.delete("/students/{sid}")
def delete_history(sid: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    st = get_student_for(db, user, sid, write=True)
    out = privacy.delete_history(db, st)
    audit(db, user.email, "history_delete", st.id, **out)
    db.commit()
    return {"deleted": out}


@router.post("/purge")
def purge(days: int | None = None, db: Session = Depends(get_db), user: User = Depends(require("admin"))):
    out = privacy.purge(db, days=days)
    audit(db, user.email, "history_purge", "", days=days or privacy.retention_days(), **out)
    db.commit()
    return {"retention_days": days or privacy.retention_days(), "deleted": out}


# ------------------------------------------------------------------ RAG and decision audit (no child data)
@router.get("/retrieval-logs")
def retrieval_logs(session_id: str | None = None, status: str | None = None, purpose: str | None = None,
                   limit: int = 100, db: Session = Depends(get_db), user: User = Depends(require("developer"))):
    q = select(RetrievalLog).order_by(RetrievalLog.id.desc()).limit(max(1, min(limit, 1000)))
    for col, v in ((RetrievalLog.session_id, session_id), (RetrievalLog.status, status), (RetrievalLog.purpose, purpose)):
        if v:
            q = q.where(col == v)
    return [_retrieval_out(r) for r in db.scalars(q)]


@router.get("/retrieval-logs/{rid}")
def retrieval_log(rid: int, db: Session = Depends(get_db), user: User = Depends(require("developer"))):
    r = db.get(RetrievalLog, rid)
    if not r:
        raise HTTPException(404, "Retrieval log not found")
    return _retrieval_out(r, full=True)


@router.get("/decisions")
def decisions(session_id: str | None = None, action: str | None = None, limit: int = 200,
              db: Session = Depends(get_db), user: User = Depends(require("developer"))):
    q = select(TeachingDecision).order_by(TeachingDecision.id.desc()).limit(max(1, min(limit, 1000)))
    if session_id:
        q = q.where(TeachingDecision.session_id == session_id)
    if action:
        q = q.where(TeachingDecision.action == action)
    return [_decision_out(d) for d in db.scalars(q)]


@router.get("/quality")
def quality(db: Session = Depends(get_db), user: User = Depends(require("developer"))):
    """AI quality at a glance: retrieval health, answers, feedback, dataset review queue."""
    n = db.scalar(select(func.count(RetrievalLog.id))) or 0
    by_status = dict(db.execute(select(RetrievalLog.status, func.count()).group_by(RetrievalLog.status)).all())
    lat = db.scalar(select(func.avg(RetrievalLog.latency_ms))) or 0
    right = db.scalar(select(func.count(Attempt.id)).where(Attempt.correct.is_(True))) or 0
    total = db.scalar(select(func.count(Attempt.id)).where(Attempt.correct.is_not(None))) or 0
    fb = dict(db.execute(select(FeedbackRecord.feedback_type, func.count()).group_by(FeedbackRecord.feedback_type)).all())
    fb_open = db.scalar(select(func.count(FeedbackRecord.id)).where(FeedbackRecord.review_status == "open")) or 0
    ds = dict(db.execute(select(DatasetRecord.annotation_status, func.count())
                         .group_by(DatasetRecord.annotation_status)).all())
    actions = dict(db.execute(select(TeachingDecision.action, func.count()).group_by(TeachingDecision.action)).all())
    return {"retrieval": {"searches": n, "by_status": by_status, "empty_rate": round(by_status.get("empty", 0) / n, 3) if n else 0,
                          "avg_latency_ms": round(float(lat), 1)},
            "answers": {"total": total, "correct": right, "accuracy": round(right / total, 3) if total else None},
            "decisions": actions, "feedback": {"by_type": fb, "open": fb_open}, "dataset_records": ds}


# ------------------------------------------------------------------ feedback
@router.post("/feedback")
def add_feedback(body: FeedbackIn, db: Session = Depends(get_db), user: User = Depends(require("teacher", "developer"))):
    if body.feedback_type not in FEEDBACK_TYPES:
        raise HTTPException(422, f"feedback_type must be one of {', '.join(FEEDBACK_TYPES)}")
    student_id = None
    if body.session_id:
        if user.role == "developer":
            if not db.get(TeachingSession, body.session_id):
                raise HTTPException(404, "Session not found")
        else:
            student_id = _session_for(db, user, body.session_id).student_id
    r = FeedbackRecord(session_id=body.session_id, student_id=student_id, turn_id=body.turn_id,
                       retrieval_id=body.retrieval_id, feedback_type=body.feedback_type, content=body.content,
                       created_by=user.id)
    db.add(r)
    db.commit()
    return {"id": r.id, "review_status": r.review_status}


@router.get("/feedback")
def list_feedback(status: str | None = None, db: Session = Depends(get_db),
                  user: User = Depends(require("teacher", "developer"))):
    q = select(FeedbackRecord).order_by(FeedbackRecord.id.desc()).limit(500)
    if status:
        q = q.where(FeedbackRecord.review_status == status)
    if user.role == "teacher":
        q = q.where(FeedbackRecord.created_by == user.id)
    return [{"id": r.id, "session_id": r.session_id, "turn_id": r.turn_id, "retrieval_id": r.retrieval_id,
             "feedback_type": r.feedback_type, "content": r.content, "review_status": r.review_status,
             "reviewed_by": r.reviewed_by, "created_at": r.created_at} for r in db.scalars(q)]


@router.patch("/feedback/{fid}")
def review_feedback(fid: int, body: FeedbackReview, db: Session = Depends(get_db), user: User = Depends(require("admin"))):
    r = db.get(FeedbackRecord, fid)
    if not r:
        raise HTTPException(404, "Feedback not found")
    if body.review_status not in ("accepted", "rejected", "fixed", "open"):
        raise HTTPException(422, "review_status must be accepted, rejected, fixed or open")
    r.review_status, r.reviewed_by = body.review_status, user.id
    db.commit()
    return {"id": r.id, "review_status": r.review_status}


# ------------------------------------------------------------------ prompt versions
@router.get("/prompts")
def prompts(db: Session = Depends(get_db), user: User = Depends(require("developer"))):
    return [{"id": p.id, "name": p.name, "version": p.version, "active": p.active, "notes": p.notes,
             "evaluation": p.evaluation, "text": p.text, "created_at": p.created_at}
            for p in db.scalars(select(PromptVersion).order_by(PromptVersion.name, PromptVersion.version))]


@router.post("/prompts")
def add_prompt(body: PromptIn, db: Session = Depends(get_db), user: User = Depends(require("developer"))):
    n = (db.scalar(select(func.max(PromptVersion.version)).where(PromptVersion.name == body.name)) or 0) + 1
    p = PromptVersion(name=body.name, version=n, text=body.text, notes=body.notes, evaluation=body.evaluation,
                      created_by=user.id)
    db.add(p)
    db.commit()
    return {"id": p.id, "name": p.name, "version": p.version, "active": False}


@router.post("/prompts/{pid}/activate")
def activate_prompt(pid: int, db: Session = Depends(get_db), user: User = Depends(require("admin"))):
    p = db.get(PromptVersion, pid)
    if not p:
        raise HTTPException(404, "Prompt version not found")
    if not p.evaluation:
        raise HTTPException(409, "evaluate this prompt version before activating it")
    for o in db.scalars(select(PromptVersion).where(PromptVersion.name == p.name)):
        o.active = o.id == p.id
    audit(db, user.email, "prompt_activate", f"{p.name} v{p.version}")
    db.commit()
    return {"id": p.id, "name": p.name, "version": p.version, "active": True}


# ------------------------------------------------------------------ datasets
@router.post("/datasets/collect")
def collect(db: Session = Depends(get_db), user: User = Depends(require("admin"))):
    out = datasets.collect(db)
    db.commit()
    return {"added": out}


@router.get("/datasets/records")
def records(status: str | None = None, category: str | None = None, db: Session = Depends(get_db),
            user: User = Depends(require("teacher", "developer"))):
    q = select(DatasetRecord).order_by(DatasetRecord.id.desc()).limit(1000)
    if status:
        q = q.where(DatasetRecord.annotation_status == status)
    if category:
        q = q.where(DatasetRecord.category == category)
    return [datasets.record_out(r) for r in db.scalars(q)]


@router.post("/datasets/records/{rid}/review")
def review_record(rid: int, body: ReviewIn, db: Session = Depends(get_db), user: User = Depends(require("teacher"))):
    r = db.get(DatasetRecord, rid)
    if not r:
        raise HTTPException(404, "Record not found")
    try:
        datasets.review(db, r, user, body.decision, body.approved_output, body.quality_score)
    except ValueError as e:
        raise HTTPException(409, str(e))
    audit(db, user.email, "dataset_review", str(rid), decision=body.decision)
    db.commit()
    return datasets.record_out(r)


@router.get("/datasets/versions")
def versions(db: Session = Depends(get_db), user: User = Depends(require("developer"))):
    return [datasets.version_out(v) for v in db.scalars(select(DatasetVersion).order_by(DatasetVersion.version))]


@router.post("/datasets/versions")
def build_version(body: VersionIn, db: Session = Depends(get_db), user: User = Depends(require("admin"))):
    if body.purpose not in ("evaluation", "training"):
        raise HTTPException(422, "purpose must be evaluation or training")
    try:
        v = datasets.build_version(db, user, body.purpose, body.notes)
    except ValueError as e:
        raise HTTPException(409, str(e))
    audit(db, user.email, "dataset_version", str(v.version), purpose=v.purpose)
    db.commit()
    return datasets.version_out(v)


@router.get("/datasets/versions/{ver}/records")
def version_records(ver: int, split: str | None = None, db: Session = Depends(get_db),
                    user: User = Depends(require("developer"))):
    v = db.scalar(select(DatasetVersion).where(DatasetVersion.version == ver))
    if not v:
        raise HTTPException(404, "Dataset version not found")
    ids = [i for k, x in (v.record_ids or {}).items() if not split or k == split for i in x]
    return [dict(datasets.record_out(db.get(DatasetRecord, i)), split=next(k for k, x in v.record_ids.items() if i in x))
            for i in ids if db.get(DatasetRecord, i)]


@router.post("/datasets/versions/{ver}/evaluations")
def add_evaluation(ver: int, body: EvaluationIn, db: Session = Depends(get_db), user: User = Depends(require("developer"))):
    v = db.scalar(select(DatasetVersion).where(DatasetVersion.version == ver))
    if not v:
        raise HTTPException(404, "Dataset version not found")
    if body.split not in ("validation", "test"):
        raise HTTPException(422, "evaluate on the validation or test split")
    v.evaluations = list(v.evaluations or []) + [{"model": body.model, "prompt_version": body.prompt_version,
                                                  "split": body.split, "scores": body.scores, "by": user.id,
                                                  "at": utcnow().isoformat()}]
    db.commit()
    return datasets.version_out(v)


# ------------------------------------------------------------------ model versions
@router.get("/models")
def models(db: Session = Depends(get_db), user: User = Depends(require("developer"))):
    return [{"id": m.id, "name": m.name, "provider": m.provider, "status": m.status, "evaluation": m.evaluation,
             "dataset_version": m.dataset_version, "approved_by": m.approved_by} for m in db.scalars(select(ModelVersion))]


@router.post("/models")
def add_model(body: ModelIn, db: Session = Depends(get_db), user: User = Depends(require("developer"))):
    m = ModelVersion(name=body.name, provider=body.provider)
    db.add(m)
    db.commit()
    return {"id": m.id, "name": m.name, "status": m.status}


@router.post("/models/{mid}/approve")
def approve_model(mid: int, dataset_version: int, db: Session = Depends(get_db), user: User = Depends(require("admin"))):
    """Admin approval: only with a test-split evaluation of this model on that dataset version."""
    m = db.get(ModelVersion, mid)
    v = db.scalar(select(DatasetVersion).where(DatasetVersion.version == dataset_version))
    if not m or not v:
        raise HTTPException(404, "Model or dataset version not found")
    ev = [e for e in (v.evaluations or []) if e.get("model") == m.name and e.get("split") == "test"]
    if not ev:
        raise HTTPException(409, "evaluate this model on the test split of that dataset version first")
    m.status, m.evaluation, m.dataset_version, m.approved_by = "approved", ev[-1], v.version, user.id
    audit(db, user.email, "model_approve", m.name, dataset_version=v.version)
    db.commit()
    return {"id": m.id, "name": m.name, "status": m.status, "evaluation": m.evaluation}

