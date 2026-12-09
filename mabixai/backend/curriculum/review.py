"""Curriculum review: a new upload is taught only after a teacher has checked and published it.

    UPLOADED -> EXTRACTING -> STRUCTURED -> NEEDS_REVIEW -> APPROVED -> PUBLISHED

The first three follow the reading of the files (service._process / ingest_document). A person then acts:

    approve          NEEDS_REVIEW -> APPROVED
    publish          APPROVED     -> PUBLISHED        (now it can be assigned and taught)
    request_changes  NEEDS_REVIEW | APPROVED -> NEEDS_REVIEW   (with a note: what to fix)
    unpublish        PUBLISHED    -> APPROVED          (no longer assigned or taught; progress is kept)
    republish        PUBLISHED    -> PUBLISHED         (after editing: checked again, search refreshed, robots told)

Curricula made before this existed have no review status: they count as PUBLISHED (grandfathered), so nothing
a child is learning stops. Reading a published curriculum again (a new file, a new edition) keeps it published —
children go on learning — and the change is in its audit trail and versions.

Every action is written to the audit log (`curriculum.review.<action>`, target = the curriculum) with the note,
and kept on the curriculum (`review_note`, `reviewed_by`, `reviewed_at`, `published_at`).
"""
from fastapi import HTTPException

from ..models import utcnow

UPLOADED, EXTRACTING, STRUCTURED = "UPLOADED", "EXTRACTING", "STRUCTURED"
NEEDS_REVIEW, APPROVED, PUBLISHED = "NEEDS_REVIEW", "APPROVED", "PUBLISHED"
STATES = (UPLOADED, EXTRACTING, STRUCTURED, NEEDS_REVIEW, APPROVED, PUBLISHED)

ACTIONS = {  # action: (from states, to state)
    "approve": ((NEEDS_REVIEW,), APPROVED),
    "publish": ((APPROVED,), PUBLISHED),
    "request_changes": ((NEEDS_REVIEW, APPROVED), NEEDS_REVIEW),
    "unpublish": ((PUBLISHED,), APPROVED),
    "republish": ((PUBLISHED,), PUBLISHED),  # after edits to a published curriculum: checked again, search refreshed
}


def state(cur):
    """The review state; none (made before reviews existed) = PUBLISHED."""
    return cur.review_status or PUBLISHED


def published(cur):
    return state(cur) == PUBLISHED


def teachable(cur):
    """May be assigned and taught: its files are read and it is published."""
    return cur is not None and cur.status == "ready" and published(cur)


def reading(cur, stage):
    """The files are being read (EXTRACTING) / have been structured (STRUCTURED). A published curriculum stays
    published while it is read again."""
    if not published(cur):
        cur.review_status = stage


def read_done(cur, ok):
    """Reading finished: ready for a person to check (NEEDS_REVIEW). Failed: it stays where it was."""
    if ok and not published(cur):
        cur.review_status = NEEDS_REVIEW


def act(db, cur, action, user, note=""):
    """A person's review action. Raises 409 when it does not apply in the current state."""
    from ..security import audit
    if action not in ACTIONS:
        raise HTTPException(400, f"Unknown action {action!r}: one of {', '.join(ACTIONS)}")
    if cur.status != "ready":
        raise HTTPException(409, f"{cur.title!r} is {cur.status}: it can be reviewed once its files have been read")
    src, dst = ACTIONS[action]
    now = state(cur)
    if now not in src:
        raise HTTPException(409, f"Cannot {action.replace('_', ' ')} a curriculum that is {now.replace('_', ' ').lower()}")
    if action == "request_changes" and not (note or "").strip():
        raise HTTPException(400, "Say what needs to change (note)")
    cur.review_status = dst
    cur.review_note = (note or "").strip()[:2000] or None
    cur.reviewed_by, cur.reviewed_at = user.id, utcnow()
    if dst == PUBLISHED:
        cur.published_at = cur.reviewed_at
    audit(db, user.id, f"curriculum.review.{action}", cur.id, **{"from": now, "to": dst, "note": cur.review_note,
                                                               "version": cur.version})
    from . import pipeline_log, rag
    rag.set_approval(db, cur)  # the chunks' approval_status, and children's retrieval sees only published ones
    who = getattr(user, "email", user.id)
    if action == "republish":
        rag.invalidate(cur.id)
        pipeline_log.append(db, cur, "published", "done", f"republished by {who}" + (f": {cur.review_note}" if cur.review_note else ""))
    elif dst == PUBLISHED:
        pipeline_log.append(db, cur, "published", "done", f"published by {who}")
    elif dst == APPROVED:
        pipeline_log.append(db, cur, "awaiting_approval", "done", f"approved by {who}" + (" (unpublished)" if now == PUBLISHED else ""))
    else:
        pipeline_log.append(db, cur, "awaiting_approval", "warning", f"changes requested by {who}: {cur.review_note or ''}")
    return dst


def edits_since_publish(cur):
    """How many changes (topics, plans, files, settings) were made after it was last published or republished."""
    from sqlalchemy import func, select
    from sqlalchemy.orm import object_session
    from ..models import AuditLog
    db = object_session(cur)
    if db is None or state(cur) != PUBLISHED or not cur.published_at:
        return 0
    return db.scalar(select(func.count(AuditLog.id)).where(
        AuditLog.target == cur.id, AuditLog.created_at > cur.published_at, AuditLog.action.like("curriculum.%"),
        AuditLog.action.not_like("curriculum.review.%"))) or 0


def out(cur):
    """The review fields for the API."""
    return {"review_status": state(cur), "review_note": cur.review_note, "reviewed_by": cur.reviewed_by,
            "edits_since_publish": edits_since_publish(cur),
            "reviewed_at": cur.reviewed_at, "published_at": cur.published_at, "teachable": teachable(cur),
            "review_actions": [a for a, (src, _) in ACTIONS.items() if state(cur) in src] if cur.status == "ready" else []}
