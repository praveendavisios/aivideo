"""Curriculum upload, structure, search, lesson plans, materials and assignments."""
import os
import re
import shutil
from datetime import datetime, timezone
from types import SimpleNamespace

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from .. import languages
from ..config import settings
from ..curriculum import extraction, lesson_planner, materials, rag, review, service
from ..db import get_db, utcnow
from ..models import (Assignment, AuditLog, Chunk, Curriculum, CurriculumNode, CurriculumVersion, Document, LessonPlan,
                      Material, Progress, Student, User)
from ..security import audit, current_user, get_student_for, require, visible_student_ids
from ..teaching import checks, lesson_board, llm, mastery, pictures, scenes
from ..teaching.personas import PERSONAS, persona_for_subject
from ..teaching.student_engine import in_force

router = APIRouter(prefix="/api/v1")
UPLOAD_DIR = os.path.join(settings.DATA_DIR, "documents")
os.makedirs(UPLOAD_DIR, exist_ok=True)


def _doc_out(d):
    return {"id": d.id, "filename": d.filename, "kind": d.kind, "pages": d.pages, "status": d.status,
            "method": d.method, "error": d.error, "stage": d.stage, "progress": d.progress, "version": d.version,
            "checksum": d.checksum}


def _cur_out(c):
    return {"id": c.id, "title": c.title, "subject": c.subject, "grade": c.grade, "language": c.language,
            "board": c.board, "status": c.status, "error": c.error, "created_at": c.created_at, "center_id": c.center_id,
            "owner_id": c.owner_id, "version": c.version, "busy": service.busy(c.id),
            "picture_games": bool(c.picture_games), "expected_counts": c.expected_counts or {},
            "documents": [_doc_out(d) for d in c.documents]} | review.out(c)


def _version_out(v):
    return {"version": v.version, "reason": v.reason, "status": v.status, "created_at": v.created_at,
            "finished_at": v.finished_at, "created_by": v.created_by, "stats": v.stats or {},
            "validation": v.validation or {}, "error": v.error,
            "documents": [{k: d.get(k) for k in ("id", "filename", "checksum", "status")} for d in v.documents or []]}


def _not_busy(c):
    if service.busy(c.id) or any(d.status == "processing" for d in c.documents):
        raise HTTPException(409, "This curriculum is being read right now — try again when it is ready")


def readable_curricula(db, user):
    if user.role == "admin":
        return None
    if user.role == "teacher":
        ids = set(db.scalars(select(Curriculum.id).where(Curriculum.owner_id == user.id)))
        if user.center_id:
            ids |= set(db.scalars(select(Curriculum.id).where(Curriculum.center_id == user.center_id)))
        return ids
    ids = visible_student_ids(db, user) or {""}
    return set(db.scalars(select(Assignment.curriculum_id).where(Assignment.student_id.in_(ids))))


def get_curriculum(db, user, cid, write=False):
    c = db.get(Curriculum, cid)
    if not c:
        raise HTTPException(404, "Curriculum not found")
    if user.role == "admin" or c.owner_id == user.id:
        return c
    if not write and cid in (readable_curricula(db, user) or set()):
        return c
    raise HTTPException(404, "Curriculum not found")


def get_node(db, user, node_id, write=False):
    n = db.get(CurriculumNode, node_id)
    if not n:
        raise HTTPException(404, "Node not found")
    get_curriculum(db, user, n.curriculum_id, write)
    return n


async def _save_upload(f: UploadFile, cur_id):
    ext = os.path.splitext(f.filename or "")[1].lower().lstrip(".")
    if ext not in settings.DOC_EXT:
        raise HTTPException(415, f"Unsupported file .{ext}. Allowed: {', '.join(sorted(settings.DOC_EXT))}")
    safe = "".join(ch for ch in os.path.basename(f.filename) if ch.isalnum() or ch in "._- ")[:120] or f"upload.{ext}"
    path = os.path.join(UPLOAD_DIR, f"{cur_id}_{os.urandom(4).hex()}_{safe}")
    size, limit = 0, settings.MAX_DOC_MB * 1024 * 1024
    with open(path, "wb") as out:
        while chunk := await f.read(1024 * 1024):
            size += len(chunk)
            if size > limit:
                out.close()
                os.remove(path)
                raise HTTPException(413, f"{f.filename} is larger than {settings.MAX_DOC_MB} MB")
            out.write(chunk)
    try:
        extraction.validate_magic(path, ext)
    except extraction.ExtractionError as exc:
        os.remove(path)
        raise HTTPException(422, str(exc))
    return path, ext, safe


def _remove_files(paths):
    for p in set(paths):
        if p and os.path.isfile(p) and os.path.realpath(p).startswith(os.path.realpath(UPLOAD_DIR) + os.sep):
            os.remove(p)


def _file_history(db, cid, doc_id=None):
    """Every stored file of the curriculum (or one document), including earlier versions of replaced files."""
    paths = []
    for v in db.scalars(select(CurriculumVersion).where(CurriculumVersion.curriculum_id == cid)):
        paths += [d.get("path") for d in v.documents or [] if doc_id is None or d.get("id") == doc_id]
    return paths


@router.post("/curricula", tags=["curriculum"])
async def upload_curriculum(title: str = Form(...), subject: str = Form(""), grade: str = Form(""),
                            language: str = Form("en"), center_id: str | None = Form(None), board: str = Form(""),
                            files: list[UploadFile] = File(...),
                            db: Session = Depends(get_db), user=Depends(require("teacher", "parent"))):
    """Upload one or more documents (PDF, DOCX, PPTX, TXT, MD, JSON, images). Processing runs in the background
    as version 1; follow it with GET /curricula/{id}/status."""
    if center_id and user.role != "admin" and center_id != user.center_id:
        raise HTTPException(403, "You can only upload to your own center")
    c = Curriculum(owner_id=user.id, title=title[:200], subject=subject[:100], grade=grade[:20], language=language[:10],
                   center_id=center_id or user.center_id, board=board[:60] or None,
                   review_status=review.UPLOADED)  # taught only once a teacher has checked and published it
    db.add(c)
    db.flush()
    for f in files[:20]:
        path, ext, name = await _save_upload(f, c.id)
        db.add(Document(curriculum_id=c.id, filename=name, kind=ext, path=path, checksum=service.checksum(path),
                        stage="queued", progress=0))
    audit(db, user.id, "curriculum.upload", c.id, files=len(files))
    db.commit()
    service.process_async(c.id, reason="upload", user_id=user.id)
    return _cur_out(c)


@router.post("/curricula/{cid}/documents", tags=["curriculum"])
async def add_documents(cid: str, files: list[UploadFile] = File(...), db: Session = Depends(get_db), user=Depends(current_user)):
    c = get_curriculum(db, user, cid, write=True)
    _not_busy(c)
    ids = []
    for f in files[:20]:
        path, ext, name = await _save_upload(f, c.id)
        d = Document(curriculum_id=c.id, filename=name, kind=ext, path=path, checksum=service.checksum(path),
                     stage="queued", progress=0)
        db.add(d)
        db.flush()
        ids.append(d.id)
    c.status = "processing"
    audit(db, user.id, "curriculum.add_documents", c.id, files=len(ids))
    db.commit()
    service.process_async(c.id, ids, reason="add_documents", user_id=user.id)
    return _cur_out(c)


@router.put("/curricula/{cid}/documents/{doc_id}", tags=["curriculum"])
async def replace_document(cid: str, doc_id: str, file: UploadFile = File(...), db: Session = Depends(get_db),
                           user=Depends(current_user)):
    """A new edition of one file: read again as a new version. Lessons whose chapter/topic is still there keep
    their ids (students' progress and approved plans stay); the earlier file is kept with the earlier version."""
    c = get_curriculum(db, user, cid, write=True)
    d = db.get(Document, doc_id)
    if not d or d.curriculum_id != c.id:
        raise HTTPException(404, "Document not found")
    _not_busy(c)
    path, ext, name = await _save_upload(file, c.id)
    digest = service.checksum(path)
    if digest == d.checksum and d.status == "ready":
        os.remove(path)
        return _cur_out(c) | {"unchanged": True}
    d.filename, d.kind, d.path, d.checksum = name, ext, path, digest
    d.status, d.stage, d.progress, d.error = "pending", "queued", 0, None
    c.status = "processing"
    audit(db, user.id, "curriculum.replace_document", c.id, document=d.id, filename=name)
    db.commit()
    service.process_async(c.id, [d.id], reason="replace", user_id=user.id, force=True)
    return _cur_out(c)


@router.delete("/curricula/{cid}/documents/{doc_id}", tags=["curriculum"])
def delete_document(cid: str, doc_id: str, db: Session = Depends(get_db), user=Depends(current_user)):
    """Take one file out of the curriculum. Its lessons that students have progress on (or that have plans or
    assignments) are archived — kept for their history, no longer taught — the rest are deleted."""
    c = get_curriculum(db, user, cid, write=True)
    d = db.get(Document, doc_id)
    if not d or d.curriculum_id != c.id:
        raise HTTPException(404, "Document not found")
    _not_busy(c)
    files = _file_history(db, c.id, d.id) + [d.path]
    v = service.remove_document(db, c, d, user.id)
    audit(db, user.id, "curriculum.delete_document", c.id, document=doc_id, version=v.version, **v.stats)
    db.commit()
    _remove_files(files)
    db.refresh(c)
    return _cur_out(c) | {"removed": v.stats}


@router.post("/curricula/{cid}/index", tags=["curriculum"])
def reindex(cid: str, document_id: str | None = None, failed_only: bool = False, db: Session = Depends(get_db),
            user=Depends(current_user)):
    """Read the curriculum's files again as a new version (all of them, one document, or only the ones that
    failed: a retry). Lesson ids are kept wherever the chapter/topic is still there."""
    c = get_curriculum(db, user, cid, write=True)
    _not_busy(c)
    docs = [d for d in c.documents if (document_id is None or d.id == document_id)
            and (not failed_only or d.status == "failed")]
    if document_id and not docs:
        raise HTTPException(404, "Document not found")
    if not docs:
        raise HTTPException(400, "Nothing to read again" + (" — no file failed" if failed_only else ""))
    for d in docs:
        d.status, d.stage, d.progress = "pending", "queued", 0
    c.status = "processing"
    audit(db, user.id, "curriculum.reindex", c.id, documents=len(docs), retry=failed_only)
    db.commit()
    service.process_async(c.id, [d.id for d in docs], reason="retry" if failed_only else "reindex", user_id=user.id,
                          force=True)
    return _cur_out(c)


@router.get("/curricula/{cid}/status", tags=["curriculum"])
def curriculum_status(cid: str, db: Session = Depends(get_db), user=Depends(current_user)):
    """Reading progress: each file's stage (queued, extracting, structuring, chunking, embedding, done or
    failed) and percent, errors, and the latest version with its retrieval check."""
    c = get_curriculum(db, user, cid)
    last = db.scalar(select(CurriculumVersion).where(CurriculumVersion.curriculum_id == c.id)
                     .order_by(CurriculumVersion.version.desc()))
    chunks = db.scalar(select(func.count()).select_from(Chunk).where(Chunk.curriculum_id == c.id))
    return {"id": c.id, "status": c.status, "error": c.error, "busy": service.busy(c.id), "version": c.version,
            "chunks": chunks, "documents": [_doc_out(d) for d in c.documents],
            "latest": _version_out(last) if last else None}


@router.get("/curricula/{cid}/versions", tags=["curriculum"])
def curriculum_versions(cid: str, db: Session = Depends(get_db), user=Depends(current_user)):
    c = get_curriculum(db, user, cid)
    return [_version_out(v) for v in db.scalars(select(CurriculumVersion).where(CurriculumVersion.curriculum_id == c.id)
                                                .order_by(CurriculumVersion.version.desc()))]


class ReviewAction(BaseModel):
    action: str  # approve | publish | request_changes | unpublish
    note: str = ""


@router.post("/curricula/{cid}/review", tags=["curriculum"])
def review_curriculum(cid: str, body: ReviewAction, db: Session = Depends(get_db), user=Depends(current_user)):
    """Check a read curriculum before it is taught (curriculum/review.py): approve, publish, request changes
    (with a note) or unpublish. Only a published curriculum can be assigned and taught. Who may: whoever may
    change it (its owner, a teacher of its center, an admin)."""
    c = get_curriculum(db, user, cid, write=True)
    _not_busy(c)
    if body.action in ("approve", "publish", "republish"):
        blocking = publish_errors(db, c)
        if blocking:
            raise HTTPException(409, {"message": f"{len(blocking)} problem(s) in the extraction report must be fixed "
                                                 f"first: " + "; ".join(blocking[:5]), "errors": blocking})
    review.act(db, c, body.action, user, body.note)
    db.commit()
    if body.action in ("unpublish", "republish"):  # robots teaching it stop offering it / fetch the new lessons
        for sid in db.scalars(select(Assignment.student_id).where(Assignment.curriculum_id == c.id)):
            _changed(sid, c.id, body.action + "ed")
    return _cur_out(c)


class ExpectedCounts(BaseModel):
    chapters: int | None = None
    topics: int | None = None
    practice_per_topic: int | None = None


def publish_errors(db, c):
    """What stops approving or publishing: the extraction report's errors (fewer chapters, topics or practice
    problems than expected; an answer key that disagrees with its sum; a problem number twice)."""
    from .topics import report
    return [i["message"] if not i.get("topic") else f"{i['topic']}: {i['message']}"
            for i in report(db, c)["issues"] if i["severity"] == "error"]


class CurriculumSettings(BaseModel):
    picture_games: bool | None = None
    expected_counts: ExpectedCounts | None = None  # what the document should hold (the extraction report)


@router.put("/curricula/{cid}/settings", tags=["curriculum"])
def curriculum_settings(cid: str, body: CurriculumSettings, db: Session = Depends(get_db), user=Depends(current_user)):
    """How its lessons are taught. picture_games: add a "find it" and a "draw it" step (pictures from Mab Cat's
    own library, not from the book) to lessons about something that can be drawn. Off by default."""
    c = get_curriculum(db, user, cid, write=True)
    if body.picture_games is not None:
        c.picture_games = body.picture_games
    if body.expected_counts is not None:
        exp = {k: v for k, v in body.expected_counts.model_dump().items() if v}
        if any(v < 0 or v > 5000 for v in exp.values()):
            raise HTTPException(422, "Expected counts must be between 1 and 5000")
        c.expected_counts = exp or None
    audit(db, user.id, "curriculum.settings", c.id, picture_games=c.picture_games, expected_counts=c.expected_counts)
    db.commit()
    return _cur_out(c)


@router.get("/curricula/{cid}/audit", tags=["curriculum"])
def curriculum_audit(cid: str, limit: int = 200, db: Session = Depends(get_db), user=Depends(current_user)):
    """What happened to this curriculum, newest first: uploads, files added or replaced, topics edited, added,
    moved or deleted, reviews and publishing, assignments."""
    c = get_curriculum(db, user, cid)
    rows = db.scalars(select(AuditLog).where((AuditLog.target == c.id) | AuditLog.action.like("assignment.%"))
                      .order_by(AuditLog.id.desc()).limit(max(1, min(limit, 1000)) * 3)).all()
    out = [r for r in rows if r.target == c.id or (r.detail or {}).get("curriculum") == c.id][:max(1, min(limit, 1000))]
    names = {u.id: u.email for u in db.scalars(select(User).where(User.id.in_({r.actor for r in out} or {""})))}
    return [{"at": r.created_at, "action": r.action, "by": names.get(r.actor, r.actor), "detail": r.detail or {}}
            for r in out]


@router.get("/curricula", tags=["curriculum"])
def list_curricula(db: Session = Depends(get_db), user=Depends(current_user)):
    ids = readable_curricula(db, user)
    q = select(Curriculum) if ids is None else select(Curriculum).where(Curriculum.id.in_(ids or {""}))
    return [_cur_out(c) for c in db.scalars(q.order_by(Curriculum.created_at.desc()))]


@router.get("/curricula/{cid}", tags=["curriculum"])
def curriculum_detail(cid: str, db: Session = Depends(get_db), user=Depends(current_user)):
    c = get_curriculum(db, user, cid)
    tree = service.node_tree(db, cid)
    ids = select(CurriculumNode.id).where(CurriculumNode.curriculum_id == cid)
    plans = {}  # each lesson's plan: approved beats draft
    for nid, st in db.execute(select(LessonPlan.node_id, LessonPlan.status).where(LessonPlan.node_id.in_(ids))):
        if plans.get(nid) != "approved":
            plans[nid] = st

    def mark(nodes):
        for n in nodes:
            n["plan"] = plans.get(n["id"])  # "approved" | "draft" | None
            mark(n["children"])
    mark(tree)
    return _cur_out(c) | {"tree": tree}


@router.delete("/curricula/{cid}", tags=["curriculum"])
def delete_curriculum(cid: str, force: bool = False, db: Session = Depends(get_db), user=Depends(current_user)):
    """Delete a curriculum, its files and its lessons. When students are learning it (assigned, or with
    progress on its lessons) this answers 409 with the numbers, and needs force=true: their progress on it is
    deleted too."""
    c = get_curriculum(db, user, cid, write=True)
    _not_busy(c)
    node_ids = select(CurriculumNode.id).where(CurriculumNode.curriculum_id == c.id)
    learners = db.scalar(select(func.count(func.distinct(Progress.student_id))).where(Progress.node_id.in_(node_ids))) or 0
    assigned = db.scalar(select(func.count()).select_from(Assignment).where(Assignment.curriculum_id == c.id, in_force())) or 0
    if (learners or assigned) and not force:
        raise HTTPException(409, {"message": f"{learners} student(s) have progress on this curriculum and it is "
                                             f"assigned {assigned} time(s). Deleting it deletes their progress on it.",
                                  "students_with_progress": learners, "assignments": assigned})
    files = _file_history(db, c.id) + [d.path for d in c.documents]
    db.delete(c)
    audit(db, user.id, "curriculum.delete", cid, students_with_progress=learners, assignments=assigned, forced=force)
    db.commit()
    _remove_files(files)
    service.rag.invalidate(cid)
    return {"ok": True}


@router.get("/curricula/{cid}/search", tags=["curriculum"])
def search(cid: str, q: str, k: int = 5, db: Session = Depends(get_db), user=Depends(current_user)):
    c = get_curriculum(db, user, cid)
    return {"query": q, "results": rag.search(db, [cid], q, k=min(k, 20), student=not answers_for(db, user, c.id))}


@router.get("/nodes/{node_id}", tags=["curriculum"])
def node_detail(node_id: str, db: Session = Depends(get_db), user=Depends(current_user)):
    n = get_node(db, user, node_id)
    plans = db.scalars(select(LessonPlan).where(LessonPlan.node_id == n.id).order_by(LessonPlan.updated_at.desc())).all()
    mats = db.scalars(select(Material).where(Material.node_id == n.id).order_by(Material.created_at.desc())).all()
    see = answers_for(db, user, n.curriculum_id)
    return {"id": n.id, "title": n.title, "level": n.level, "curriculum_id": n.curriculum_id, "objectives": n.objectives,
            "definitions": n.definitions, "examples": n.examples, "activities": n.activities,
            "questions": n.questions if see else [{k: v for k, v in q.items() if k != "answer"} for q in n.questions or []],
            "sources": n.sources, "plans": [_plan_out(p, see) for p in plans], "answers_visible": see,
            "materials": [_mat_out(materials.refresh_video_status(m), see) for m in mats]}


def answers_for(db, user, curriculum_id):
    """May this user see answers, answer keys and worked solutions (api/topics.can_see_answers)?"""
    from .topics import can_see_answers
    c = db.get(Curriculum, curriculum_id)
    return bool(c) and can_see_answers(db, user, c)


ANSWER_KEYS = ("answer", "expected_answer", "answers", "solution", "explanation")


def hide_answers(obj):
    """The same data without any answer in it (lesson plans, materials, previews), for parents and children."""
    if isinstance(obj, dict):
        return {k: hide_answers(v) for k, v in obj.items() if k not in ANSWER_KEYS}
    if isinstance(obj, list):
        return [hide_answers(x) for x in obj]
    return obj


class NodeEdit(BaseModel):
    title: str | None = None
    objectives: list[str] | None = None
    prerequisites: list[str] | None = None
    definitions: list[dict] | None = None   # [{term, meaning}]
    examples: list[dict | str] | None = None
    activities: list[str] | None = None
    questions: list[dict] | None = None     # [{question, answer}]


LEVELS = ("chapter", "topic", "subtopic")


def _clean_edit(body):
    """The edited fields, tidied: text trimmed and limited (an upload's text is data, never instructions)."""
    out = {}
    for k, v in body.model_dump(exclude_none=True).items():
        if k == "title":
            v = v.strip()[:300]
            if not v:
                raise HTTPException(400, "A topic needs a title")
        elif k == "examples":
            v = [{"text": str(e)[:1000], "page": None} if not isinstance(e, dict) else
                 {"text": str(e.get("text", ""))[:1000], "page": e.get("page")} for e in v[:50]]
        elif k == "definitions":
            v = [{"term": str(d.get("term", ""))[:120], "meaning": str(d.get("meaning", ""))[:1000], "source": "edited"}
                 for d in v[:50] if d.get("term")]
        elif k == "questions":
            v = [{"question": str(q.get("question", ""))[:500], "answer": str(q.get("answer", ""))[:500], "source": "edited"}
                 for q in v[:50] if q.get("question")]
        else:
            v = [str(x)[:500] for x in v[:50]]
        out[k] = v
    return out


def _siblings(db, curriculum_id, parent_id, but=None):
    return [x for x in db.scalars(select(CurriculumNode).where(CurriculumNode.curriculum_id == curriculum_id,
                                                               CurriculumNode.parent_id.is_(None) if parent_id is None
                                                               else CurriculumNode.parent_id == parent_id)
                                  .order_by(CurriculumNode.position, CurriculumNode.created_at))
            if x.id != but and not x.archived]


def _place(db, node, parent_id, position):
    """Put `node` under `parent_id` at `position` (0 = first; none = last) and number its siblings 0, 1, 2..."""
    sibs = _siblings(db, node.curriculum_id, parent_id, but=node.id)
    at = len(sibs) if position is None else max(0, min(int(position), len(sibs)))
    sibs.insert(at, node)
    node.parent_id = parent_id
    for i, x in enumerate(sibs):
        x.position = i
    return at


def _parent_in(db, cur, parent_id):
    if parent_id is None:
        return None
    p = db.get(CurriculumNode, parent_id)
    if not p or p.curriculum_id != cur.id or p.archived:
        raise HTTPException(404, "Parent topic not found in this curriculum")
    return p


@router.patch("/nodes/{node_id}", tags=["curriculum"])
def edit_node(node_id: str, body: NodeEdit, db: Session = Depends(get_db), user=Depends(require("teacher", "parent"))):
    """Chapter explorer: correct a topic's title, objectives, prerequisites, definitions, examples, activities or
    questions. Kept in the curriculum's audit trail (GET /curricula/{id}/audit)."""
    n = get_node(db, user, node_id, write=True)
    changes = _clean_edit(body)
    for k, v in changes.items():
        setattr(n, k, v)
    audit(db, user.id, "curriculum.node.edit", n.curriculum_id, node=n.id, title=n.title, fields=sorted(changes))
    db.commit()
    return {"ok": True}


class NodeNew(NodeEdit):
    title: str
    level: str = "topic"
    parent_id: str | None = None
    position: int | None = None


@router.post("/curricula/{cid}/nodes", tags=["curriculum"])
def add_node(cid: str, body: NodeNew, db: Session = Depends(get_db), user=Depends(require("teacher", "parent"))):
    """Chapter explorer: add a chapter, topic or subtopic the book missed (or that the teacher wants)."""
    c = get_curriculum(db, user, cid, write=True)
    _not_busy(c)
    if body.level not in LEVELS:
        raise HTTPException(400, f"level is one of {', '.join(LEVELS)}")
    parent = _parent_in(db, c, body.parent_id)
    if parent is None:  # a chapter goes under the curriculum's grade node when there is one
        root = db.scalar(select(CurriculumNode).where(CurriculumNode.curriculum_id == c.id,
                                                      CurriculumNode.parent_id.is_(None)).order_by(CurriculumNode.position))
        parent = root if root is not None and root.level in ("subject", "grade") else None
    fields = _clean_edit(NodeEdit(**body.model_dump(exclude={"level", "parent_id", "position"})))
    n = CurriculumNode(curriculum_id=c.id, level=body.level, sources=[], **fields)
    db.add(n)
    db.flush()
    at = _place(db, n, parent.id if parent else None, body.position)
    audit(db, user.id, "curriculum.node.add", c.id, node=n.id, title=n.title, level=n.level,
          parent=parent.id if parent else None, position=at)
    db.commit()
    return {"id": n.id, "position": at, "tree": service.node_tree(db, c.id)}


class NodeMove(BaseModel):
    parent_id: str | None = None   # none: keep the parent it has
    position: int


@router.post("/nodes/{node_id}/move", tags=["curriculum"])
def move_node(node_id: str, body: NodeMove, db: Session = Depends(get_db), user=Depends(require("teacher", "parent"))):
    """Chapter explorer: change the order of topics (or move one to another chapter). Lessons are taught in this
    order."""
    n = get_node(db, user, node_id, write=True)
    c = db.get(Curriculum, n.curriculum_id)
    _not_busy(c)
    parent_id = n.parent_id if body.parent_id is None else _parent_in(db, c, body.parent_id).id
    p = parent_id
    while p:  # not under itself
        if p == n.id:
            raise HTTPException(400, "A topic cannot be moved under itself")
        p = db.get(CurriculumNode, p).parent_id
    old = (n.parent_id, n.position)
    at = _place(db, n, parent_id, body.position)
    if old[0] != parent_id:
        for i, x in enumerate(_siblings(db, c.id, old[0])):
            x.position = i
    audit(db, user.id, "curriculum.node.move", c.id, node=n.id, title=n.title, parent=parent_id, position=at,
          old_parent=old[0], old_position=old[1])
    db.commit()
    return {"ok": True, "position": at, "tree": service.node_tree(db, c.id)}


@router.delete("/nodes/{node_id}", tags=["curriculum"])
def delete_node(node_id: str, db: Session = Depends(get_db), user=Depends(require("teacher", "parent"))):
    """Chapter explorer: take a topic (and everything under it) out of the curriculum. Topics that students
    have progress, plans or assignments on are archived — kept for their history, no longer taught — the rest
    are deleted."""
    n = get_node(db, user, node_id, write=True)
    c = db.get(Curriculum, n.curriculum_id)
    _not_busy(c)
    nodes, frontier = [n], [n.id]
    while frontier:
        kids = db.scalars(select(CurriculumNode).where(CurriculumNode.parent_id.in_(frontier))).all()
        nodes += kids
        frontier = [k.id for k in kids]
    title, parent_id = n.title, n.parent_id
    gone = [x.id for x in nodes]
    db.execute(delete(Chunk).where(Chunk.node_id.in_(gone)))  # its text no longer answers questions either
    out = service.retire(db, nodes)
    rag.invalidate(c.id)
    for i, x in enumerate(_siblings(db, c.id, parent_id)):
        x.position = i
    audit(db, user.id, "curriculum.node.delete", c.id, node=node_id, title=title, **out)
    db.commit()
    return {"ok": True, **out, "tree": service.node_tree(db, c.id)}


# ------------------------------------------------------------------ plans
def _plan_out(p, answers=True):
    return {"id": p.id, "node_id": p.node_id, "status": p.status, "persona": p.persona, "generator": p.generator,
            "content": p.content if answers else hide_answers(p.content), "updated_at": p.updated_at}


@router.post("/nodes/{node_id}/plans", tags=["lesson plans"])
def generate_plan(node_id: str, persona: str | None = None, db: Session = Depends(get_db), user=Depends(require("teacher", "parent"))):
    n = get_node(db, user, node_id, write=True)
    c = db.get(Curriculum, n.curriculum_id)
    content, gen, persona = lesson_planner.generate(db, n, persona, c.grade, c.language, c.subject)
    p = LessonPlan(node_id=n.id, persona=persona, content=content, generator=gen)
    db.add(p)
    audit(db, user.id, "plan.generate", p.id, generator=gen)
    db.commit()
    return _plan_out(p)


class PlanEdit(BaseModel):
    content: dict | None = None
    status: str | None = None


@router.patch("/plans/{plan_id}", tags=["lesson plans"])
def edit_plan(plan_id: str, body: PlanEdit, db: Session = Depends(get_db), user=Depends(require("teacher", "parent"))):
    p = db.get(LessonPlan, plan_id)
    if not p:
        raise HTTPException(404, "Plan not found")
    n = get_node(db, user, p.node_id, write=True)
    if body.content is not None:
        p.content, p.edited_by = body.content, user.id
    if body.status:
        if body.status not in ("draft", "approved"):
            raise HTTPException(400, "status must be draft or approved")
        p.status = body.status
    audit(db, user.id, "plan.edit", p.id, status=p.status)
    audit(db, user.id, "curriculum.plan." + ("approve" if body.status == "approved" else "edit"), n.curriculum_id,
          node=n.id, title=n.title, plan=p.id)  # in the curriculum's history too
    db.commit()
    return _plan_out(p)


# -------------------------------------------------------------- materials
def _mat_out(m, answers=True):
    return {"id": m.id, "node_id": m.node_id, "kind": m.kind, "status": m.status,
            "content": m.content if answers else hide_answers(m.content),
            "has_file": bool(m.path), "studio_video_id": m.studio_video_id, "error": m.error,
            "approval": m.approval or "approved", "approval_note": m.approval_note, "approved_by": m.approved_by,
            "approved_at": m.approved_at.isoformat() + "Z" if m.approved_at else None}


def for_children(m):
    """A material a child may see: approved (or made before approvals) and finished."""
    return (m.approval in (None, "approved")) and m.status in ("ready", "done", "completed")


class MaterialReview(BaseModel):
    action: str
    note: str = ""


@router.post("/materials/{material_id}/review", tags=["materials"])
def review_material(material_id: str, body: MaterialReview, db: Session = Depends(get_db),
                    user=Depends(require("teacher"))):
    """Approve a material (a video made in the studio) so children see it with its lesson, or reject it.
    A video is approved only once it is ready."""
    m = db.get(Material, material_id)
    if not m:
        raise HTTPException(404, "Material not found")
    n = get_node(db, user, m.node_id, write=True)
    if body.action not in ("approve", "reject"):
        raise HTTPException(400, "action must be approve or reject")
    materials.refresh_video_status(m)
    if body.action == "approve" and m.status != "ready" and m.kind == "video":
        raise HTTPException(409, "The video is not ready yet")
    if body.action == "reject" and not body.note.strip():
        raise HTTPException(400, "Say what is wrong (note)")
    m.approval = "approved" if body.action == "approve" else "rejected"
    m.approval_note, m.approved_by, m.approved_at = body.note.strip()[:500] or None, user.id, utcnow()
    audit(db, user.id, f"material.{body.action}", n.curriculum_id, material=m.id, node=n.id, kind=m.kind)
    db.commit()
    return _mat_out(m)


# -------------------------------------------------------------- approvals (admin): everything waiting, approve all
def _waiting(db, cid=None):
    """What waits for a person's approval: curricula read but not yet approved or published, lessons whose newest
    plan is a draft, and studio videos not yet approved. Archived topics are left out."""
    q = select(Curriculum).where(Curriculum.status == "ready")
    curs = [c for c in db.scalars(q.where(Curriculum.id == cid) if cid else q.order_by(Curriculum.created_at))
            if review.state(c) in (review.NEEDS_REVIEW, review.APPROVED)]
    nodes = select(CurriculumNode.id).where(CurriculumNode.archived.is_not(True))
    if cid:
        nodes = nodes.where(CurriculumNode.curriculum_id == cid)
    newest = {}
    for p in db.scalars(select(LessonPlan).where(LessonPlan.node_id.in_(nodes)).order_by(LessonPlan.updated_at)):
        newest[p.node_id] = p
    plans = [p for p in newest.values() if p.status == "draft"]
    mats = db.scalars(select(Material).where(Material.node_id.in_(nodes), Material.approval == "pending")
                      .order_by(Material.created_at)).all()
    return curs, plans, mats


@router.get("/approvals", tags=["approvals"])
def approvals(curriculum_id: str | None = None, db: Session = Depends(get_db), user=Depends(require("admin"))):
    """Admin: everything waiting for approval (optionally in one curriculum), with counts."""
    curs, plans, mats = _waiting(db, curriculum_id)
    for m in mats:
        materials.refresh_video_status(m)
    titles = {n.id: (n.title, n.curriculum_id) for n in db.scalars(
        select(CurriculumNode).where(CurriculumNode.id.in_({p.node_id for p in plans} | {m.node_id for m in mats} or {""})))}
    names = {c.id: c.title for c in db.scalars(select(Curriculum))}
    return {
        "counts": {"curricula": len(curs), "plans": len(plans), "materials": len(mats),
                   "total": len(curs) + len(plans) + len(mats)},
        "curricula": [{"id": c.id, "title": c.title, "state": review.state(c), "busy": bool(service.busy(c.id))}
                      for c in curs],
        "plans": [{"id": p.id, "node_id": p.node_id, "lesson": titles.get(p.node_id, ("", ""))[0],
                   "curriculum": names.get(titles.get(p.node_id, ("", ""))[1], ""), "generator": p.generator}
                  for p in plans],
        "materials": [{"id": m.id, "node_id": m.node_id, "kind": m.kind, "status": m.status,
                       "lesson": titles.get(m.node_id, ("", ""))[0],
                       "curriculum": names.get(titles.get(m.node_id, ("", ""))[1], "")} for m in mats],
    }


class ApproveAll(BaseModel):
    curriculum_id: str | None = None          # only this curriculum; none: everything
    kinds: list[str] = ["curricula", "plans", "materials"]
    publish: bool = True                      # approved curricula are also published (can then be assigned)
    note: str = ""


@router.post("/approvals/approve-all", tags=["approvals"])
def approve_all(body: ApproveAll, db: Session = Depends(get_db), user=Depends(require("admin"))):
    """Admin: approve everything waiting in one go. Nothing is skipped silently: a curriculum still being read or
    a video not ready yet is listed under `skipped` with the reason. Every approval is in the audit log as if it
    was done one by one, plus one `approvals.approve_all` entry with the totals."""
    bad = set(body.kinds) - {"curricula", "plans", "materials"}
    if bad or not body.kinds:
        raise HTTPException(400, "kinds: curricula, plans, materials")
    curs, plans, mats = _waiting(db, body.curriculum_id)  # plans first: approving them is not an edit after publishing
    done = {"curricula": 0, "published": 0, "plans": 0, "materials": 0}
    skipped = []
    note = body.note.strip()[:500]
    if "plans" in body.kinds:
        nodes = {n.id: n for n in db.scalars(select(CurriculumNode).where(
            CurriculumNode.id.in_({p.node_id for p in plans} or {""})))}
        for p in plans:
            n = nodes.get(p.node_id)
            p.status = "approved"
            audit(db, user.id, "curriculum.plan.approve", n.curriculum_id if n else None, node=p.node_id,
                  title=n.title if n else "", plan=p.id, bulk=True)
            done["plans"] += 1
    if "curricula" in body.kinds:
        for c in curs:
            if service.busy(c.id) or any(d.status == "processing" for d in c.documents):
                skipped.append({"kind": "curriculum", "id": c.id, "title": c.title, "why": "being read right now"})
                continue
            blocking = publish_errors(db, c)
            if blocking:
                skipped.append({"kind": "curriculum", "id": c.id, "title": c.title,
                                "why": f"{len(blocking)} error(s) in the extraction report: {blocking[0]}"})
                continue
            if review.state(c) == review.NEEDS_REVIEW:
                review.act(db, c, "approve", user, note)
                done["curricula"] += 1
            if body.publish:
                review.act(db, c, "publish", user, note)
                done["published"] += 1
    if "materials" in body.kinds:
        for m in mats:
            materials.refresh_video_status(m)
            if m.kind == "video" and m.status != "ready":
                skipped.append({"kind": "material", "id": m.id, "title": m.kind, "why": f"video is {m.status}"})
                continue
            m.approval, m.approval_note, m.approved_by, m.approved_at = "approved", note or None, user.id, utcnow()
            n = db.get(CurriculumNode, m.node_id)
            audit(db, user.id, "material.approve", n.curriculum_id if n else None, material=m.id, node=m.node_id,
                  kind=m.kind, bulk=True)
            done["materials"] += 1
    audit(db, user.id, "approvals.approve_all", body.curriculum_id, **done, skipped=len(skipped),
          kinds=body.kinds, publish=body.publish)
    db.commit()
    return {"approved": done, "skipped": skipped}


class PrepareAll(BaseModel):
    curriculum_id: str | None = None   # only this curriculum; none: every curriculum that is read
    use_llm: bool = False              # False: quick plans from the book's own text (no language model)
    publish: bool = True
    note: str = ""


@router.post("/approvals/prepare-all", tags=["approvals"])
def prepare_all(body: PrepareAll, db: Session = Depends(get_db), user=Depends(require("admin"))):
    """Admin, for testing: write a lesson plan for every lesson that has none, then approve everything waiting
    (curricula approved and published, plans, ready videos) as POST /approvals/approve-all does. A curriculum
    whose extraction report has errors is still not published: it is listed under `skipped` with the reason."""
    q = select(Curriculum).where(Curriculum.status == "ready")
    curs = db.scalars(q.where(Curriculum.id == body.curriculum_id) if body.curriculum_id else q).all()
    if body.curriculum_id and not curs:
        raise HTTPException(404, "Curriculum not found or not read yet")
    prepared, skipped = 0, []
    for c in curs:
        if service.busy(c.id):
            skipped.append({"kind": "curriculum", "id": c.id, "title": c.title, "why": "being read right now"})
            continue
        have = set(db.scalars(select(LessonPlan.node_id).join(CurriculumNode, CurriculumNode.id == LessonPlan.node_id)
                              .where(CurriculumNode.curriculum_id == c.id)))
        for n in service.leaf_nodes_in_order(db, c.id):
            if n.id in have:
                continue
            content, gen, persona = lesson_planner.generate(db, n, None, c.grade, c.language, c.subject,
                                                            use_llm=body.use_llm)
            db.add(LessonPlan(node_id=n.id, persona=persona, content=content, generator=gen))
            prepared += 1
        db.flush()
    audit(db, user.id, "approvals.prepare_all", body.curriculum_id, prepared=prepared, use_llm=body.use_llm)
    db.flush()
    out = approve_all(ApproveAll(curriculum_id=body.curriculum_id, publish=body.publish,
                                 note=body.note or "prepared and approved in one go (testing)"), db, user)
    return {"prepared": prepared, "approved": out["approved"], "skipped": skipped + out["skipped"]}


@router.post("/nodes/{node_id}/materials", tags=["materials"])
def create_material(node_id: str, kind: str, device_id: str | None = None, db: Session = Depends(get_db),
                    user=Depends(require("teacher", "parent"))):
    n = get_node(db, user, node_id, write=True)
    if kind in ("flashcards", "worksheet", "quiz"):
        m = materials.create_text_material(db, n, kind)
    elif kind in ("illustration", "diagram"):
        m = materials.create_illustration(db, n, device_id)
    elif kind in ("video", "story_video"):
        m = materials.create_video(db, n, "story" if kind == "story_video" else "answer")
    else:
        raise HTTPException(400, "kind must be flashcards, worksheet, quiz, illustration, video or story_video")
    db.commit()
    return _mat_out(m)


@router.get("/materials/{material_id}", tags=["materials"])
def material(material_id: str, db: Session = Depends(get_db), user=Depends(current_user)):
    m = db.get(Material, material_id)
    if not m:
        raise HTTPException(404, "Material not found")
    n = get_node(db, user, m.node_id)
    materials.refresh_video_status(m)
    db.commit()
    return _mat_out(m, answers_for(db, user, n.curriculum_id))


@router.get("/materials/{material_id}/file", tags=["materials"])
def material_file(material_id: str, db: Session = Depends(get_db), user=Depends(current_user)):
    m = db.get(Material, material_id)
    if not m or not m.path or not os.path.exists(m.path):
        raise HTTPException(404, "File not ready")
    get_node(db, user, m.node_id)
    return FileResponse(m.path)


# ------------------------------------------------------------ assignments
def _changed(student_id, curriculum_id, action):
    """Tell the screens teaching this student (robot, consoles) to fetch their lesson library again."""
    if materials.notify_student:
        materials.notify_student(student_id, {"type": "curriculum_changed", "student_id": student_id,
                                               "curriculum_id": curriculum_id, "action": action})


@router.post("/assignments", tags=["assignments"])
def assign(student_id: str, curriculum_id: str, node_id: str | None = None, expires_at: datetime | None = None,
           db: Session = Depends(get_db), user=Depends(require("teacher", "parent"))):
    """Give a student a curriculum (Mab Cat teaches only assigned ones). `expires_at` (ISO date-time, UTC):
    the last moment it counts, e.g. the end of a term; none = until it is taken away. Assigning again
    changes the end date."""
    c = get_curriculum(db, user, curriculum_id)
    if c.status != "ready":
        raise HTTPException(409, f"{c.title!r} is {c.status}: it can be assigned once its files have been read")
    if not review.published(c):
        raise HTTPException(409, f"{c.title!r} is {review.state(c).replace('_', ' ').lower()}: it can be assigned "
                                 "once a teacher has reviewed and published it")
    st = get_student_for(db, user, student_id)
    if expires_at is not None:
        if expires_at.tzinfo:
            expires_at = expires_at.astimezone(timezone.utc).replace(tzinfo=None)
        if expires_at <= utcnow():
            raise HTTPException(400, "expires_at is in the past")
    a = db.scalar(select(Assignment).where(Assignment.student_id == st.id, Assignment.curriculum_id == curriculum_id,
                                           Assignment.node_id == node_id))
    if a:
        a.expires_at = expires_at
    else:
        db.add(Assignment(student_id=st.id, curriculum_id=curriculum_id, node_id=node_id, assigned_by=user.id,
                          expires_at=expires_at))
    audit(db, user.id, "assignment.create", st.id, curriculum=curriculum_id, node=node_id,
          expires_at=expires_at.isoformat() if expires_at else None)
    db.commit()
    _changed(st.id, curriculum_id, "assigned")
    return {"ok": True}


@router.delete("/assignments", tags=["assignments"])
def revoke(student_id: str, curriculum_id: str, db: Session = Depends(get_db), user=Depends(require("teacher", "parent"))):
    """Take a curriculum away from a student. Their progress is kept (it comes back if it is assigned again)."""
    st = get_student_for(db, user, student_id)
    rows = db.scalars(select(Assignment).where(Assignment.student_id == st.id,
                                               Assignment.curriculum_id == curriculum_id)).all()
    if not rows:
        raise HTTPException(404, "Not assigned")
    if user.role != "admin" and not any(a.assigned_by == user.id for a in rows) and st.parent_id != user.id:
        get_curriculum(db, user, curriculum_id, write=True)  # only the owner / who assigned it / the parent
    for a in rows:
        db.delete(a)
    audit(db, user.id, "assignment.revoke", st.id, curriculum=curriculum_id)
    db.commit()
    _changed(st.id, curriculum_id, "revoked")
    return {"ok": True}


@router.get("/students/{student_id}/assignments", tags=["assignments"])
def assignments(student_id: str, db: Session = Depends(get_db), user=Depends(current_user)):
    st = get_student_for(db, user, student_id)
    out = []
    for a in db.scalars(select(Assignment).where(Assignment.student_id == st.id, in_force())):
        c = db.get(Curriculum, a.curriculum_id)
        out.append({"curriculum_id": a.curriculum_id, "title": c.title if c else "?", "node_id": a.node_id,
                    "lessons": [{"node_id": n.id, "title": n.title, "level": n.level}
                                for n in service.leaf_nodes_in_order(db, a.curriculum_id)]})
    return out


def _chapters(db, c, lesson):
    """The curriculum's lessons in order, grouped by chapter: [{"id", "title", "lessons": [lesson(node)]}]."""
    nodes = {n.id: n for n in db.scalars(select(CurriculumNode).where(CurriculumNode.curriculum_id == c.id))}
    chapters, index = [], {}
    for n in service.leaf_nodes_in_order(db, c.id):
        ch = n if n.level == "chapter" else None
        p = nodes.get(n.parent_id)
        while p is not None and ch is None:
            ch = p if p.level == "chapter" else None
            p = nodes.get(p.parent_id)
        key = ch.id if ch else ""
        if key not in index:
            index[key] = len(chapters)
            chapters.append({"id": key or None, "title": ch.title if ch else c.title, "lessons": []})
        chapters[index[key]]["lessons"].append(lesson(n))
    return chapters


@router.get("/students/{student_id}/library", tags=["assignments"])
def library(student_id: str, db: Session = Depends(get_db), user=Depends(current_user)):
    """The curricula assigned to this student, each with its chapters and every lesson in order, what the
    student has finished or started, and the recommended next lesson. Only assigned curricula: this is what
    Mab Cat may teach (the server checks it again when a lesson starts)."""
    st = get_student_for(db, user, student_id)
    rows = db.scalars(select(Assignment).where(Assignment.student_id == st.id, in_force()).order_by(Assignment.id)).all()
    assigned = list(dict.fromkeys(a.curriculum_id for a in rows))
    ends = {}  # when each curriculum stops counting: the latest end date; no end date beats any date
    for a in rows:
        old = ends.get(a.curriculum_id, a.expires_at)
        ends[a.curriculum_id] = None if old is None or a.expires_at is None else max(old, a.expires_at)
    done = {p.node_id: p for p in db.scalars(select(Progress).where(Progress.student_id == st.id))}
    rules = mastery.rules_for(db, st)
    out = []
    for c in (db.get(Curriculum, cid) for cid in assigned):
        if not c or not review.published(c):  # unpublished (taken back for review): not taught, not listed
            continue

        def lesson(n):
            pr = done.get(n.id)
            return {"node_id": n.id, "title": n.title, "level": n.level, "done": bool(pr and pr.completed),
                    "started": bool(pr and pr.attempts), "mastery": round(pr.mastery, 2) if pr else None,
                    "status": mastery.status(pr, rules), "questions": len(n.questions or [])}
        chapters = _chapters(db, c, lesson) if c.status == "ready" else []
        lessons = [ls for ch in chapters for ls in ch["lessons"]]
        nxt = next((ls for ls in lessons if not ls["done"]), None)
        out.append({"curriculum_id": c.id, "title": c.title, "subject": c.subject, "grade": c.grade,
                    "language": c.language, "status": c.status, "error": c.error, "assigned": True,
                    "expires_at": ends[c.id].isoformat() + "Z" if ends.get(c.id) else None,
                    "lessons": len(lessons), "done": sum(ls["done"] for ls in lessons),
                    "next": {"node_id": nxt["node_id"], "title": nxt["title"]} if nxt else None, "chapters": chapters})
    return out


@router.get("/students/{student_id}/assignment-history", tags=["assignments"])
def assignment_history(student_id: str, db: Session = Depends(get_db), user=Depends(current_user)):
    """Who gave or took away which curriculum, and when (newest first), from the audit log."""
    st = get_student_for(db, user, student_id)
    rows = db.scalars(select(AuditLog).where(AuditLog.target == st.id,
                                             AuditLog.action.in_(("assignment.create", "assignment.revoke")))
                      .order_by(AuditLog.id.desc()).limit(200)).all()
    out = []
    for r in rows:
        cid = (r.detail or {}).get("curriculum")
        c = db.get(Curriculum, cid) if cid else None
        who = db.get(User, r.actor)
        out.append({"at": r.created_at.isoformat() + "Z", "action": "assigned" if r.action.endswith("create") else "revoked",
                    "curriculum_id": cid, "title": c.title if c else None,
                    "by": (who.name or who.email) if who else r.actor,
                    "expires_at": (r.detail or {}).get("expires_at")})
    return out



# ------------------------------------------------------------------ what a curriculum teaches
def teaching_plan(db, node):
    """The plan Mab Cat teaches this lesson from (lesson_planner.taught_plan: the newest approved one, else the
    book-only one), or None. Same choice as the teacher engine, without making a plan."""
    return lesson_planner.taught_plan(db, node)


def _first_sentence(text, limit=160):
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    m = re.match(r"(.{20,}?[.!?।])(\s|$)", text)
    out = m.group(1) if m else text
    return out if len(out) <= limit else out[:limit - 1].rsplit(" ", 1)[0] + "…"


def _summary(node, plan):
    """One line on what the lesson is about: the plan's own introduction (not the generic one), else the
    first objective, else the first explanation sentence or definition."""
    c = (plan.content if plan else None) or {}
    intro = c.get("introduction") or ""
    if intro and not intro.startswith("Today we are going to learn about"):
        return _first_sentence(intro)
    if node.objectives:
        return _first_sentence(node.objectives[0])
    if c.get("explanation"):
        return _first_sentence(c["explanation"])
    if node.definitions:
        d = node.definitions[0]
        term, meaning = str(d.get("term") or ""), str(d.get("meaning") or "")
        return _first_sentence(meaning if meaning.lower().startswith(term.lower()) else f"{term}: {meaning}")
    return ""


@router.get("/curricula/{cid}/overview", tags=["curriculum"])
def curriculum_overview(cid: str, student_id: str | None = None, db: Session = Depends(get_db),
                        user=Depends(current_user)):
    """Everything the curriculum covers, for teachers and parents: each chapter's lessons in teaching order,
    what each is about, its objectives and key words, how much the document gives Mab Cat to teach from, and
    whether its lesson plan is prepared and approved. With student_id: that student's progress too."""
    c = get_curriculum(db, user, cid)
    plans = {}
    for p in db.scalars(select(LessonPlan).join(CurriculumNode, LessonPlan.node_id == CurriculumNode.id)
                        .where(CurriculumNode.curriculum_id == c.id).order_by(LessonPlan.updated_at.desc())):
        if p.node_id not in plans or (p.status == "approved" and plans[p.node_id].status != "approved"):
            plans[p.node_id] = p
    progress = {}
    if student_id:
        st = get_student_for(db, user, student_id)
        progress = {p.node_id: p for p in db.scalars(select(Progress).where(Progress.student_id == st.id))}
        rules = mastery.rules_for(db, st)

    def lesson(n):
        plan = plans.get(n.id)
        pic = pictures.pick(" ".join([n.title] * 3 + list(n.objectives or [])), "book")
        out = {"node_id": n.id, "title": n.title, "level": n.level, "summary": _summary(n, plan),
               "objectives": [o for o in n.objectives or [] if o][:4],
               "key_terms": [d.get("term") for d in n.definitions or [] if d.get("term")][:6],
               "counts": {"definitions": len(n.definitions or []), "examples": len(n.examples or []),
                          "activities": len(n.activities or []), "questions": len(n.questions or [])},
               "picture": {"name": pic, "emoji": pictures.PICTURES[pic][0]},
               "plan": {"id": plan.id, "status": plan.status, "persona": plan.persona, "generator": plan.generator,
                        "questions": len((plan.content or {}).get("questions") or []),
                        "has_story": bool((plan.content or {}).get("story"))} if plan else None}
        if student_id:
            pr = progress.get(n.id)
            out["progress"] = mastery.out(pr, rules) | {"done": bool(pr and pr.completed),
                                                         "started": bool(pr and pr.attempts)}
        return out

    chapters = _chapters(db, c, lesson)
    lessons = [ls for ch in chapters for ls in ch["lessons"]]
    totals = {"chapters": len(chapters), "lessons": len(lessons),
              "planned": sum(1 for ls in lessons if ls["plan"]),
              "approved": sum(1 for ls in lessons if ls["plan"] and ls["plan"]["status"] == "approved"),
              "key_terms": sum(ls["counts"]["definitions"] for ls in lessons),
              "questions": sum(ls["counts"]["questions"] for ls in lessons)}
    if student_id:
        totals["done"] = sum(1 for ls in lessons if ls["progress"]["done"])
    return {"curriculum": _cur_out(c), "persona": persona_for_subject(c.subject), "totals": totals,
            "chapters": chapters}


def _preview(db, node, lang, use_llm):
    c = db.get(Curriculum, node.curriculum_id)
    plan = teaching_plan(db, node)
    lang = languages.base(lang) or languages.base(c.language) or "en"
    persona = (plan.persona if plan else None) or persona_for_subject(c.subject)
    content = plan.content if plan else lesson_planner.offline_plan(node, service.node_context(db, node))
    holder = plan or SimpleNamespace(content=content)
    steps, gen, cache = lesson_board.steps_for(holder, node, persona, lang, c.grade or "", c.language, use_llm=use_llm)
    if cache is not None and plan is not None:
        plan.content = cache  # the model's steps, the same ones the robot will use
    steps = checks.attach([dict(st) for st in scenes.for_curriculum(steps, c, lang, node.id)], lang)
    shown = []
    for i, st in enumerate(steps):
        m = lesson_board.show_message(None, node, steps, i, lang)
        m = {k: m[k] for k in ("step", "total", "kind", "title", "lines", "highlight", "picture", "find", "draw", "check")
             if k in m}
        m["say"] = st.get("say") or ""
        if st.get("check"):  # the teacher sees the question the child will be asked, and its answer
            m["check"] = {**m["check"], "answer": st["check"].get("answer")}
        if st.get("find"):
            m["find"]["answer"] = st["find"]  # the teacher may see which part is right
        shown.append(m)
    qs = [{"question": q.get("question"), "expected_answer": q.get("expected_answer") or q.get("answer") or "",
           "options": q.get("options")} for q in content.get("questions") or [] if q.get("question")]
    cached = gen != "offline"
    return {
        "node_id": node.id, "title": node.title, "language": lang,
        "curriculum": {"id": c.id, "title": c.title, "subject": c.subject, "grade": c.grade, "language": c.language},
        "persona": {"key": persona, **PERSONAS.get(persona, PERSONAS["friendly"])},
        "plan": {"id": plan.id, "status": plan.status, "generator": plan.generator} if plan else None,
        "manner": {"introduction": content.get("introduction") or "", "story": content.get("story") or "",
                   "explanation": content.get("explanation") or "",
                   "storytelling": persona == "storyteller" and bool(content.get("story")),
                   "real_life_examples": content.get("real_life_examples") or [],
                   "activities": content.get("activities") or [],
                   "common_misunderstandings": content.get("common_misunderstandings") or [],
                   "key_terms": [t for t in content.get("key_terms") or [] if isinstance(t, dict) and t.get("term")],
                   "objectives": content.get("learning_objectives") or node.objectives or []},
        "steps": shown, "steps_by": gen,
        # the lesson is taught in the plan's own words; only another language is translated by the model
        "will_rewrite": not cached and llm.available() and lang != (languages.base(c.language) or "en"),
        "questions": qs, "gaps": content.get("gaps") or [],
        "sources": (content.get("sources") or [])[:6],
    }


@router.get("/nodes/{node_id}/preview", tags=["lesson plans"])
def lesson_preview(node_id: str, lang: str | None = None, db: Session = Depends(get_db), user=Depends(current_user)):
    """What Mab Cat will teach in this lesson and how: her teaching style, the story or explanation, and
    every board step as the child will see it (picture, words, what she says, the find-it and draw-it
    activities), then the questions. Never calls the language model: it shows the steps the model already
    made for this plan, or the ones built from the document."""
    n = get_node(db, user, node_id)
    out = _preview(db, n, lang, use_llm=False)
    return out if answers_for(db, user, n.curriculum_id) else hide_answers(out)


@router.post("/nodes/{node_id}/preview", tags=["lesson plans"])
def prepare_lesson_preview(node_id: str, lang: str | None = None, db: Session = Depends(get_db),
                           user=Depends(require("teacher", "parent"))):
    """Let the language model write the board steps now (kept with the lesson plan, so the robot uses the
    same ones), and return the preview. Needs a lesson plan."""
    n = get_node(db, user, node_id, write=True)
    if not teaching_plan(db, n):
        raise HTTPException(400, "Prepare the lesson plan first")
    out = _preview(db, n, lang, use_llm=True)
    db.commit()
    return out


# --------------------------------------------------------- the child's day (Master spec Phase 7)
@router.get("/students/{student_id}/today", tags=["assignments"])
def today(student_id: str, db: Session = Depends(get_db), user=Depends(current_user)):
    """What we will learn today: the next lesson (what it is about, its key words, its approved videos), the
    lessons to practise again first (NEEDS_HELP), and the road through every assigned curriculum with each
    lesson's status. The same answer for the child's screen, the parent and the teacher."""
    from ..teaching import student_engine
    st = get_student_for(db, user, student_id)
    rules = mastery.rules_for(db, st)
    prog = {p.node_id: p for p in db.scalars(select(Progress).where(Progress.student_id == st.id))}
    nxt = student_engine.next_node(db, st)
    road = []
    for cid in student_engine.curricula_for(db, st):
        c = db.get(Curriculum, cid)
        if not c or c.status != "ready":
            continue
        nodes = service.leaf_nodes_in_order(db, cid)
        lessons = [{"node_id": n.id, "title": n.title, **mastery.out(prog.get(n.id), rules),
                    "today": bool(nxt and nxt["node_id"] == n.id)} for n in nodes]
        road.append({"curriculum_id": cid, "title": c.title, "subject": c.subject, "lessons": lessons,
                     "done": sum(1 for ls in lessons if ls["done"]), "total": len(lessons)})
    lesson = None
    if nxt:
        n = db.get(CurriculumNode, nxt["node_id"])
        plan = db.scalar(select(LessonPlan).where(LessonPlan.node_id == n.id)
                         .order_by((LessonPlan.status == "approved").desc(), LessonPlan.updated_at.desc()))
        vids = [m for m in db.scalars(select(Material).where(Material.node_id == n.id, Material.kind == "video"))]
        for m in vids:
            materials.refresh_video_status(m)
        lesson = {"node_id": n.id, "title": n.title, "curriculum_id": n.curriculum_id, "summary": _summary(n, plan),
                  "objectives": [o for o in n.objectives or [] if o][:4],
                  "key_terms": [d.get("term") for d in n.definitions or [] if d.get("term")][:6],
                  "status": mastery.status(prog.get(n.id), rules),
                  "videos": [{"id": m.id, "media_url": (m.content or {}).get("media_url")} for m in vids if for_children(m)]}
    practise = [{"node_id": r["node_id"], "title": r["title"]} for r in student_engine.revision_list(db, st)
                if r.get("status") == mastery.NEEDS_HELP][:3]
    db.commit()
    say = (f"Today we will learn about {lesson['title']}!" if lesson else "You have finished every lesson. Well done!")
    if practise and lesson and practise[0]["node_id"] == lesson["node_id"]:
        say = f"Today we will practise {lesson['title']} again, slowly, one small piece at a time."
    elif practise:
        say = f"First, let's practise {practise[0]['title']} again. " + say
    return {"student_id": st.id, "name": st.display_name, "say": say, "lesson": lesson, "practise_first": practise,
            "road": road, "minutes_today": round(student_engine.minutes_today(db, st), 1),
            "daily_limit_minutes": st.daily_limit_minutes}
