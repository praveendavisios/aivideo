"""What happened in a lesson (teaching_events), why Mab Cat chose what it did (teaching_decision_logs) and
how a curriculum search found its sources (rag_retrieval_logs). Writing a log never stops teaching: errors
are logged and swallowed. No child's name is written here: sessions and students are referred to by id."""
import logging

from ..models import RetrievalLog, TeachingDecision, TeachingEvent

log = logging.getLogger("mabcat.history")
EVENTS = ("CONCEPT_INTRODUCED", "TEACHING_STEP_COMPLETED", "QUESTION_ASKED", "STUDENT_RESPONDED", "ANSWER_CORRECT",
          "ANSWER_INCORRECT", "HINT_PROVIDED", "RETEACH_TRIGGERED", "MISCONCEPTION_DETECTED", "TOPIC_COMPLETED",
          "ASSESSMENT_STARTED", "ASSESSMENT_COMPLETED", "SESSION_PAUSED", "SESSION_RESUMED", "HISTORY_USED",
          "CAMERA_UNAVAILABLE", "WELLBEING_CONCERN")


def event(db, session, event_type, topic_id=None, problem_id=None, **data):
    if event_type not in EVENTS:
        raise ValueError(f"unknown teaching event {event_type}")
    try:
        db.add(TeachingEvent(session_id=getattr(session, "id", None), student_id=getattr(session, "student_id", None),
                             event_type=event_type, topic_id=topic_id, problem_id=problem_id,
                             data={k: v for k, v in data.items() if v is not None}))
    except Exception:  # noqa: BLE001
        log.exception("could not record %s", event_type)


def decision(db, session, action, reason, previous_state=None, next_state=None, topic_id=None, context=None,
             retrieved_ids=None):
    try:
        db.add(TeachingDecision(session_id=getattr(session, "id", None), topic_id=topic_id, previous_state=previous_state,
                                action=action, reason=reason[:2000], context=context or {},
                                retrieved_ids=list(retrieved_ids or []), next_state=next_state))
    except Exception:  # noqa: BLE001
        log.exception("could not record decision %s", action)


def retrieval(db, trace, purpose, session_id=None, topic_id=None, error=None):
    """Store one search's trace (rag.search(..., trace=...)). Only ids, ranks, scores and sources: the chunk
    text stays in the curriculum tables."""
    if trace is None:
        return None
    try:
        row = RetrievalLog(session_id=session_id, purpose=purpose, query_text=(trace.get("query") or "")[:2000],
                           curriculum_ids=trace.get("curriculum_ids") or [], topic_id=topic_id,
                           curriculum_versions={"versions": trace.get("versions") or []},
                           filters=trace.get("filters") or {}, bm25_results=trace.get("bm25") or [],
                           semantic_results=trace.get("semantic") or [], sql_results=trace.get("sql") or [],
                           fused_results=trace.get("fused") or [], reranked_results=trace.get("reranked"),
                           selected_ids=trace.get("selected") or [], latency_ms=int(trace.get("latency_ms") or 0),
                           status="error" if error else trace.get("status") or "empty", error=error)
        db.add(row)
        return row
    except Exception:  # noqa: BLE001
        log.exception("could not record retrieval")
        return None
