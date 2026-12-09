"""Curriculum ingestion: documents → structured node tree + RAG chunks, in versions.

Each run (first upload, more files, re-index, retry, a replaced or deleted file) is a CurriculumVersion.
Re-reading a document keeps its lessons' ids wherever the same chapter/topic path is still there, so
students' progress, lesson plans and assignments stay attached; a lesson that disappeared is archived (kept,
not taught) when anything refers to it, and deleted otherwise. Chunks are semantic (a question with its
answer, a worked example whole) and carry the metadata retrieval filters on.
"""
import hashlib
import logging
import os
import re
import threading
import time
import traceback

from sqlalchemy import delete, func, inspect, select

from ..db import session_scope, utcnow
from ..models import (Assignment, Attempt, Chunk, Curriculum, CurriculumNode, CurriculumVersion, Document, LessonPlan,
                      Material, Progress, TeachingSession)
from . import extraction, pipeline_log, rag, review, structuring, topic_parts

log = logging.getLogger("mabcat.curriculum")
SECTION_LEVELS = ("chapter", "topic", "subtopic")
VALIDATE_LESSONS = 30  # lessons checked by the retrieval self-test after each version

_busy = set()
_busy_lock = threading.Lock()


class Busy(Exception):
    """This curriculum is being read already."""


def busy(curriculum_id):
    with _busy_lock:
        return curriculum_id in _busy


def tenant_of(cur):
    """The isolation key of a curriculum's content: its center (school), else its owner."""
    return cur.center_id or f"owner:{cur.owner_id}"


def checksum(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _fill_node(n, sec, doc):
    src = {"document_id": doc.id, "filename": doc.filename}
    n.objectives = sec["objectives"]
    n.definitions = [d | src for d in sec["definitions"]]
    n.examples = [e | src for e in sec["examples"]]
    n.activities = [a | src for a in sec["activities"]]
    n.questions = [q | src for q in sec["questions"]]
    n.sources = [src | {"page": sec["page"]}]
    n.parts = sec.get("parts") or None


def _add_node(db, cur, parent_id, level, title, pos, sec=None, doc=None):
    n = CurriculumNode(curriculum_id=cur.id, parent_id=parent_id, level=level, title=title[:290], position=pos)
    if sec:
        _fill_node(n, sec, doc)
    db.add(n)
    db.flush()
    return n


def _root(db, cur, meta):
    """subject → grade nodes (created once per curriculum)."""
    subject = db.scalar(select(CurriculumNode).where(CurriculumNode.curriculum_id == cur.id,
                                                     CurriculumNode.level == "subject"))
    if not subject:
        subject = _add_node(db, cur, None, "subject", cur.subject or meta.get("subject") or "General", 0)
    grade = db.scalar(select(CurriculumNode).where(CurriculumNode.parent_id == subject.id, CurriculumNode.level == "grade"))
    if not grade:
        g = cur.grade or meta.get("grade") or ""
        grade = _add_node(db, cur, subject.id, "grade", f"Grade {g}" if g else "All grades", 0)
    return grade


def _norm(title):
    return re.sub(r"\W+", " ", re.sub(r"^\s*\d+(\.\d+)*\s+", "", title or "").casefold()).strip()


def _doc_nodes(db, cur, doc_id):
    """This document's chapter/topic/subtopic nodes by their path ((level, title) from the chapter down)."""
    nodes = db.scalars(select(CurriculumNode).where(CurriculumNode.curriculum_id == cur.id,
                                                    CurriculumNode.level.in_(SECTION_LEVELS))).all()
    by_id = {n.id: n for n in nodes}
    mine = [n for n in nodes if any(s.get("document_id") == doc_id for s in n.sources or [])]
    out = {}
    for n in mine:
        path, p = [], n
        while p is not None:
            path.append((p.level, _norm(p.title)))
            p = by_id.get(p.parent_id)
        out.setdefault(tuple(reversed(path)), []).append(n)
    return out


def referenced(db, node_id):
    """Students' progress or answers, lesson plans, materials, assignments or sessions point at this lesson."""
    for model, col in ((Progress, Progress.node_id), (LessonPlan, LessonPlan.node_id), (Assignment, Assignment.node_id),
                       (Material, Material.node_id), (Attempt, Attempt.node_id), (TeachingSession, TeachingSession.node_id)):
        if db.scalar(select(func.count()).select_from(model).where(col == node_id)):
            return True
    return False


def retire(db, nodes):
    """Lessons no longer in the document: archived when anything refers to them (or to a lesson under them that
    is kept), deleted otherwise. Deepest first, so a parent is only deleted once its children are gone."""
    out = {"archived": 0, "deleted": 0}

    def depth(n):
        d, p = 0, n
        while p.parent_id:
            d += 1
            p = db.get(CurriculumNode, p.parent_id)
            if p is None:
                break
        return d
    for n in sorted(nodes, key=depth, reverse=True):
        kids = db.scalar(select(func.count()).select_from(CurriculumNode).where(CurriculumNode.parent_id == n.id))
        if kids or referenced(db, n.id):
            if not n.archived:
                n.archived = True
                out["archived"] += 1
        else:
            db.delete(n)
            out["deleted"] += 1
        db.flush()
    return out


def _stage(db, doc, stage, progress):
    """Where reading this document is (shown on the admin page while it runs)."""
    doc.stage, doc.progress = stage, progress
    db.commit()


def section_chunks(sec, node_id):
    """A topic with part headings is chunked by its parts (topic_parts.chunks: objective, procedure, each
    step, examples, hints, misconceptions, each problem without its answer…); other text by meaning
    (structuring.semantic_chunks)."""
    parts = sec.get("parts") or {}
    if any(k != "body" for k in parts):
        out = topic_parts.chunks(parts, sec["title"], node_id)
        for c in out:
            c["difficulty"] = structuring.difficulty("exercise" if c["content_type"] in ("problem", "assessment")
                                                     else c["content_type"], c["text"])
        return out
    return [c | {"problem_id": None} for c in structuring.semantic_chunks(sec)]


def outline_counts(outline):
    """What reading one document found: chapters, topics, problems and answers, and the topic parts."""
    c = {"chapters": 0, "topics": 0, "practice": 0, "practice_answered": 0, "assessment": 0, "objectives": 0,
         "procedures": 0, "examples": 0, "standards": 0, "hints": 0, "misconceptions": 0}

    def walk(sec):
        c["chapters" if sec["level"] == "chapter" else "topics"] += 1
        parts = sec.get("parts") or {}
        key = topic_parts.answer_key(parts.get("answers") or [])
        for kind in ("practice", "assessment"):
            got = topic_parts.items(parts.get(kind) or [])["items"]
            c[kind] += len(got)
            if kind == "practice":
                c["practice_answered"] += sum(bool(it["answer"] or key["practice"].get(it["n"])) for it in got)
        c["objectives"] += bool(sec.get("objectives") or parts.get("objective"))
        c["procedures"] += bool(parts.get("procedure"))
        c["examples"] += len(topic_parts.worked_examples(parts.get("examples") or []))
        c["standards"] += bool(parts.get("standards"))
        c["hints"] += bool(parts.get("hints"))
        c["misconceptions"] += bool(parts.get("misconceptions"))
        for ch in sec["children"]:
            walk(ch)
    for ch in outline["chapters"]:
        walk(ch)
    return c


def ingest_document(db, cur, doc, version=None, plog=None):
    """Read one document into the curriculum (again): nodes kept by path, chunks rebuilt with metadata.
    plog (pipeline_log.PipelineLog): each stage is logged with its counts."""
    plog = plog or pipeline_log.PipelineLog(None, cur.title)
    _stage(db, doc, "extracting", 5)
    t = time.monotonic()
    pages = extraction.extract(doc.path)
    doc.pages = len(pages)
    methods = {p["method"] for p in pages if p["text"].strip()}
    doc.method = "mixed" if len(methods) > 1 else (methods.pop() if methods else "")
    chars = sum(len(p["text"]) for p in pages)
    plog.add("extracted", "done" if chars else "warning",
             f"{len(pages)} pages read ({doc.method or 'no text'})" + ("" if chars else ": no text found"),
             doc.filename, pages=len(pages), characters=chars, seconds=round(time.monotonic() - t, 1))
    _stage(db, doc, "structuring", 40)
    outline = structuring.structure(pages, title_hint=os.path.splitext(doc.filename)[0].replace("_", " "))
    oc = outline_counts(outline)
    gaps = []
    if not oc["topics"]:
        gaps.append("no topics found")
    if oc["practice"] > oc["practice_answered"]:
        gaps.append(f"{oc['practice'] - oc['practice_answered']} practice problems without an answer")
    plog.add("structured", "warning" if gaps else "done",
             f"{oc['chapters']} chapters, {oc['topics']} topics, {oc['practice']} practice problems "
             f"({oc['practice_answered']} with answers), {oc['assessment']} assessment questions"
             + (f"; {'; '.join(gaps)}" if gaps else ""), doc.filename, **oc)
    meta = outline["meta"]
    if not cur.subject and meta.get("subject"):
        cur.subject = meta["subject"]
    if not cur.grade and meta.get("grade"):
        cur.grade = meta["grade"]
    review.reading(cur, review.STRUCTURED)
    _stage(db, doc, "chunking", 55)
    grade = _root(db, cur, meta)
    old = _doc_nodes(db, cur, doc.id)
    top = db.scalar(select(func.max(CurriculumNode.position)).where(CurriculumNode.parent_id == grade.id))
    next_pos = (top + 1) if top is not None else 0
    stats = {"nodes_added": 0, "nodes_kept": 0, "chunks": 0}
    kinds = {}
    db.execute(delete(Chunk).where(Chunk.document_id == doc.id))
    tenant, lang = tenant_of(cur), (cur.language or "en")

    def walk(sec, parent_id, pos, path, chapter):
        nonlocal next_pos
        key = path + ((sec["level"], _norm(sec["title"])),)
        found = old.get(key)
        if found:
            node = found.pop(0)
            if not found:
                old.pop(key)
            node.parent_id, node.title, node.archived = parent_id, sec["title"][:290], None
            if sec["level"] != "chapter":
                node.position = pos  # a chapter keeps its place among the curriculum's chapters
            _fill_node(node, sec, doc)
            stats["nodes_kept"] += 1
        else:
            if sec["level"] == "chapter":
                pos, next_pos = next_pos, next_pos + 1
            node = _add_node(db, cur, parent_id, sec["level"], sec["title"], pos, sec, doc)
            stats["nodes_added"] += 1
        chapter = chapter or (node if sec["level"] == "chapter" else None)
        topic = node if sec["level"] != "chapter" else None
        goal = "; ".join((sec["objectives"] or (chapter_objectives(chapter) if chapter else []))[:3])[:1000] or None
        for ch in section_chunks(sec, node.id):
            kinds[ch["content_type"]] = kinds.get(ch["content_type"], 0) + 1
            db.add(Chunk(curriculum_id=cur.id, document_id=doc.id, node_id=node.id, page=ch["page"], text=ch["text"],
                         problem_id=ch.get("problem_id"), approval_status=review.state(cur),
                         tenant_id=tenant, grade=cur.grade or None, board=cur.board or None, subject=cur.subject or None,
                         chapter_id=chapter.id if chapter else None, chapter_name=chapter.title if chapter else None,
                         topic_id=topic.id if topic else None, topic_name=topic.title if topic else None,
                         learning_objective=goal, language=structuring.script_language(ch["text"], lang),
                         content_type=ch["content_type"], difficulty_level=ch["difficulty"], pages=ch["pages"],
                         version=version))
            stats["chunks"] += 1
        for i, child in enumerate(sec["children"]):
            walk(child, node.id, i, key, chapter)

    def chapter_objectives(chapter):
        return list(chapter.objectives or [])

    for i, ch in enumerate(outline["chapters"]):
        walk(ch, grade.id, i, (), None)
    db.flush()
    stats.update(retire(db, [n for ns in old.values() for n in ns]))
    plog.add("chunks", "done" if stats["chunks"] else "warning",
             f"{stats['chunks']} chunks: " + (", ".join(f"{v} {k}" for k, v in sorted(kinds.items(), key=lambda x: -x[1]))
                                              or "none"), doc.filename, chunks=stats["chunks"], **kinds)
    rows = db.scalars(select(Chunk).where(Chunk.document_id == doc.id)).all()
    if not rag.EMBEDDINGS:
        plog.add("embeddings", "skipped", "no embedding model set (MABCAT_EMBEDDINGS, e.g. ollama:nomic-embed-text): "
                 "keyword search only", doc.filename)
    elif rows:
        doc.stage = "embedding"
        t = time.monotonic()
        vecs = rag.embed([rag.context_text(r) for r in rows])
        if vecs and len(vecs) == len(rows):
            for r, v in zip(rows, vecs):
                r.embedding, r.embedding_model = v, rag.EMBEDDINGS
            stats["vectors"] = len(rows)
            plog.add("embeddings", "done", f"{len(rows)} vectors made by {rag.EMBEDDINGS}", doc.filename,
                     vectors=len(rows), dimensions=len(vecs[0]), seconds=round(time.monotonic() - t, 1))
        else:
            plog.add("embeddings", "failed", f"the embedding model {rag.EMBEDDINGS} did not answer: these chunks are "
                     "found by keyword search only (read the curriculum again once it runs)", doc.filename,
                     vectors=0, chunks=len(rows))
    rag.invalidate(cur.id)
    doc.status, doc.error, doc.stage, doc.progress, doc.version = "ready", None, "done", 100, version
    return {"pages": len(pages), "method": doc.method, **stats}


def validate_retrieval(db, cur, limit=VALIDATE_LESSONS, plog=None):
    """Can retrieval find each lesson by its own words? For up to `limit` lessons: search the lesson's title and
    first objective or key word, and count it found when one of the top 5 chunks belongs to it (or a part of
    it). Lessons with no text of their own are not counted."""
    lessons = leaf_nodes_in_order(db, cur.id)[:limit]
    kids = {}
    for n in db.scalars(select(CurriculumNode).where(CurriculumNode.curriculum_id == cur.id)):
        kids.setdefault(n.parent_id, []).append(n.id)
    checked = found = 0
    missed = []
    for n in lessons:
        ids, frontier = {n.id}, [n.id]
        while frontier:
            frontier = [k for f in frontier for k in kids.get(f, [])]
            ids.update(frontier)
        if not db.scalar(select(func.count()).select_from(Chunk).where(Chunk.node_id.in_(ids))):
            continue
        extra = (n.objectives or [""])[0] if n.objectives else next((d.get("term", "") for d in n.definitions or []), "")
        hits = rag.search(db, [cur.id], f"{n.title} {extra}".strip(), k=5, min_score=0.0)
        checked += 1
        if any(h["node_id"] in ids for h in hits):
            found += 1
        elif len(missed) < 10:
            missed.append(n.title)
    out = {"checked": checked, "found": found, "hit_rate": round(found / checked, 2) if checked else None,
           "missed": missed}
    try:  # stage 8: the full evaluation (curriculum/retrieval_eval.py)
        from . import retrieval_eval
        ev = retrieval_eval.evaluate(db, cur)
        out["eval"] = ev
        bad = ev["answer_protection"]["answer_leaks"] or ev["filters"]["hits_outside_curriculum"] \
            or ev["filters"]["hits_from_inactive_version"]
        low = [k for k, m in ev["kinds"].items() if m.get("queries") and k != "semantic" and m["recall_at_k"] < 0.8]
        if plog is not None:
            plog.add("retrieval_test", "failed" if bad else "warning" if low else "done",
                     retrieval_eval.summary(ev) + (f"; below 0.80 recall: {', '.join(low)}" if low else ""),
                     **ev["counts"], seconds=ev["seconds"])
    except Exception as exc:  # noqa: BLE001 — the evaluation must not stop the curriculum from being read
        log.exception("retrieval evaluation failed for %s", cur.title)
        if plog is not None:
            plog.add("retrieval_test", "failed", f"the evaluation could not run: {exc.__class__.__name__}: {exc}")
    return out


def _snapshot(cur):
    return [{"id": d.id, "filename": d.filename, "path": d.path, "checksum": d.checksum, "status": d.status}
            for d in cur.documents]


def new_version(db, cur, reason, user_id=None):
    last = db.scalar(select(func.max(CurriculumVersion.version)).where(CurriculumVersion.curriculum_id == cur.id)) or 0
    v = CurriculumVersion(curriculum_id=cur.id, version=last + 1, reason=reason, created_by=user_id,
                          documents=_snapshot(cur))
    db.add(v)
    db.flush()
    return v


def process_curriculum(curriculum_id, document_ids=None, reason="upload", user_id=None, force=False):
    """Read the curriculum's new (or, with force, the given / all) documents as one new version."""
    with _busy_lock:
        if curriculum_id in _busy:
            log.warning("curriculum %s is being read already", curriculum_id)
            return None
        _busy.add(curriculum_id)
    try:
        return _process(curriculum_id, document_ids, reason, user_id, force)
    finally:
        with _busy_lock:
            _busy.discard(curriculum_id)


def _process(curriculum_id, document_ids, reason, user_id, force):
    with session_scope() as db:
        cur = db.get(Curriculum, curriculum_id)
        if not cur:
            return None
        docs = [d for d in cur.documents if (document_ids is None or d.id in document_ids)
                and (force or d.status != "ready")]
        cur.status = "processing"
        review.reading(cur, review.EXTRACTING)
        for d in docs:
            d.status, d.stage, d.progress = "processing", "queued", 0
            if not d.checksum and os.path.exists(d.path):
                d.checksum = checksum(d.path)
        v = new_version(db, cur, reason, user_id)
        plog = pipeline_log.PipelineLog(v, cur.title)
        for d in docs:
            size = os.path.getsize(d.path) if d.path and os.path.exists(d.path) else 0
            plog.add("uploaded", "done", f"{d.filename} ({size // 1024} KB, sha256 {(d.checksum or '')[:12]}…), "
                     f"reading as version {v.version} ({reason})", d.filename, bytes=size)
        db.commit()
        errors, totals = [], {}
        for doc in docs:
            try:  # the stages commit as they go; on an error everything since the last stage is rolled back,
                # so the document's earlier nodes and chunks stay as they were
                info = ingest_document(db, cur, doc, v.version, plog)
                log.info("ingested %s (version %s): %s", doc.filename, v.version, info)
                for k, val in info.items():
                    if isinstance(val, int):
                        totals[k] = totals.get(k, 0) + val
            except Exception as exc:
                msg = str(exc) if isinstance(exc, extraction.ExtractionError) else f"{exc.__class__.__name__}: {exc}"
                msg = msg.replace(os.path.basename(doc.path or "") or "\0", doc.filename)  # the name the admin uploaded, not the stored one
                log.error("ingest failed %s: %s\n%s", doc.filename, msg, traceback.format_exc())
                stage = {"extracting": "extracted", "structuring": "structured", "chunking": "chunks",
                         "embedding": "embeddings"}.get(doc.stage, "extracted")
                db.rollback()  # the half-read document's changes; its earlier version stays as it was
                doc.status, doc.error, doc.stage, doc.progress = "failed", msg[:1000], "failed", None
                errors.append(f"{doc.filename}: {msg}")
                plog.entries = [e for e in plog.entries]  # the rollback undid the version's log: keep ours
                plog.add(stage, "failed", msg[:500], doc.filename)
            db.commit()
        ok = any(d.status == "ready" for d in cur.documents)
        cur.status = "ready" if ok else "failed"
        review.read_done(cur, ok)  # ready for a teacher to check (a published one stays published)
        cur.error = "; ".join(errors)[:2000] if errors else None
        v.stats = totals | {"documents": len(docs), "failed": len(errors)}
        if ok:
            index_stages(db, cur, plog)
        v.validation = validate_retrieval(db, cur, plog=plog) if ok else {}
        v.status = "failed" if errors and not ok else "ready"
        v.error = cur.error
        v.documents = _snapshot(cur)
        v.finished_at = utcnow()
        if ok:
            cur.version = v.version
            rag.set_approval(db, cur)
            approval_stage(db, cur, plog)
        else:
            plog.add("awaiting_approval", "failed", "nothing could be read: " + (cur.error or "")[:300])
        log.info("[%s v%s] finished in %.1f s: %s", cur.title, v.version, time.monotonic() - plog.t0, v.status)
        return v.version


def index_stages(db, cur, plog):
    """Stages 6 and 7: the BM25 keyword index and the vector index, built now (not at the first search) so
    their size is known and logged."""
    rag.invalidate(cur.id)
    t = time.monotonic()
    idx = rag.index_for(db, [cur.id])
    plog.add("bm25", "done" if idx["items"] else "failed",
             f"{len(idx['items'])} chunks, {len(idx['bm25'].idf)} distinct terms (topic names, maths words, standard "
             f"codes, problem text)", chunks=len(idx["items"]), terms=len(idx["bm25"].idf),
             seconds=round(time.monotonic() - t, 2))
    vec = sum(1 for it in idx["items"] if rag.usable(it))
    total = len(idx["items"])
    if not rag.EMBEDDINGS and not vec:
        plog.add("vectors", "skipped", "no embedding model: semantic search is off, keyword and structured search "
                 "only")
    elif vec == total:
        plog.add("vectors", "done", f"{vec} vectors searchable ({rag.EMBEDDINGS or 'recorded model'})", vectors=vec)
    else:
        plog.add("vectors", "warning" if vec else "failed",
                 f"{vec} of {total} chunks have a vector from the current model ({rag.EMBEDDINGS or 'none'}); the "
                 "rest are found by keywords only", vectors=vec, chunks=total)


def approval_stage(db, cur, plog):
    """Stage 9: the extraction report's errors and missing content, and the review state."""
    from ..api.topics import report  # the report reads the stored curriculum like the admin page does
    r = report(db, cur)
    for i in [i for i in r["issues"] if i["severity"] == "error"][:20]:
        pipeline_log.log.error("[%s] %s%s", cur.title, f"{i['topic']}: " if i.get("topic") else "", i["message"])
    for i in [i for i in r["issues"] if i["severity"] == "warning"][:20]:
        pipeline_log.log.warning("[%s] missing: %s%s", cur.title, f"{i['topic']}: " if i.get("topic") else "",
                                 i["message"])
    state = review.state(cur)
    msg = (f"{state.replace('_', ' ').lower()}; {r['errors']} errors (block publishing), {r['warnings']} warnings; "
           f"{r['counts']['chapters']} chapters, {r['counts']['topics']} topics, {r['counts']['practice']} practice "
           "problems")
    if state == review.PUBLISHED:
        plog.add("awaiting_approval", "done", "already published: " + msg)
        plog.add("published", "done", "stays published (read again)")
    else:
        plog.add("awaiting_approval", "warning" if r["errors"] else "running", msg, errors=r["errors"],
                 warnings=r["warnings"])


def process_async(curriculum_id, document_ids=None, reason="upload", user_id=None, force=False):
    t = threading.Thread(target=process_curriculum, args=(curriculum_id, document_ids, reason, user_id, force),
                         daemon=True, name=f"ingest-{curriculum_id}")
    t.start()
    return t


def resume_interrupted():
    """At start-up: documents left half-read by a stopped server are read again (a "retry" version)."""
    with session_scope() as db:
        rows = db.execute(select(Document.curriculum_id, Document.id)
                          .where(Document.status.in_(("processing", "pending")))).all()
    todo = {}
    for cid, did in rows:
        todo.setdefault(cid, []).append(did)
    for cid, ids in todo.items():
        log.info("reading %d document(s) of curriculum %s again (the server stopped while reading them)", len(ids), cid)
        process_async(cid, ids, reason="retry", force=True)
    return todo


def remove_document(db, cur, doc, user_id=None):
    """Take one document out of a curriculum: its chunks go, its lessons are archived (when students or plans
    refer to them) or deleted, and a version records it. The file itself is deleted by the caller."""
    v = new_version(db, cur, "delete_document", user_id)
    old = _doc_nodes(db, cur, doc.id)
    db.execute(delete(Chunk).where(Chunk.document_id == doc.id))
    stats = retire(db, [n for ns in old.values() for n in ns])
    for ns in old.values():  # an archived lesson no longer names the deleted file as its source
        for n in ns:
            st = inspect(n)
            if not (st.deleted or st.detached or st.was_deleted) and n.sources:
                n.sources = [s | {"deleted": True} if s.get("document_id") == doc.id else s for s in n.sources]
    db.delete(doc)
    db.flush()
    rag.invalidate(cur.id)
    v.stats, v.status, v.finished_at = stats, "ready", utcnow()
    v.documents = [d for d in _snapshot(cur) if d["id"] != doc.id]
    remaining = [d for d in cur.documents if d.id != doc.id]
    cur.status = "ready" if any(d.status == "ready" for d in remaining) else ("empty" if not remaining else cur.status)
    cur.version = v.version
    return v


def delete_document_content(db, doc):
    db.execute(delete(Chunk).where(Chunk.document_id == doc.id))


def node_tree(db, curriculum_id):
    """The curriculum's chapters and topics. Part headings stored as nodes by older readings ("Practice
    Problems", "Answer Key"…) are not topics: they are left out here and shown inside their topic."""
    nodes = [n for n in db.scalars(select(CurriculumNode).where(CurriculumNode.curriculum_id == curriculum_id)
                                   .order_by(CurriculumNode.position)) if not n.archived]
    _, parts = topic_parts.part_nodes(nodes)
    by_parent = {}
    for n in nodes:
        if n.id not in parts:
            by_parent.setdefault(n.parent_id, []).append(n)

    def build(n):
        return {"id": n.id, "level": n.level, "title": n.title,
                "counts": {"objectives": len(n.objectives or []), "definitions": len(n.definitions or []),
                           "questions": len(n.questions or []), "activities": len(n.activities or [])},
                "children": [build(c) for c in by_parent.get(n.id, [])]}
    return [build(n) for n in by_parent.get(None, [])]


def node_context(db, node):
    """The node's own text plus its children's (used for grounding lesson plans)."""
    ids = [node.id] + [n.id for _, n in topic_parts.curriculum_parts(db, node.curriculum_id)[0].get(node.id, [])]
    frontier = [node.id]
    while frontier:
        kids = db.scalars(select(CurriculumNode.id).where(CurriculumNode.parent_id.in_(frontier))).all()
        ids += kids
        frontier = kids
    chunks = db.execute(select(Chunk, Document.filename).join(Document, Document.id == Chunk.document_id)
                        .where(Chunk.node_id.in_(ids)).order_by(Chunk.id)).all()
    return [{"chunk_id": c.id, "text": c.text, "source": {"document_id": c.document_id, "filename": fn, "page": c.page}}
            for c, fn in chunks]


def chapter_assessment(chapter, owned):
    """True when the chapter has an assessment of its own ("Chapter Assessment" in the document)."""
    return bool((chapter.parts or {}).get("assessment")) or any(p == "assessment" for p, _ in owned.get(chapter.id, []))


def has_topics(db, node):
    """The node has topics under it (part headings stored as nodes do not count)."""
    _, parts = topic_parts.curriculum_parts(db, node.curriculum_id)
    return any(not c.archived and c.id not in parts
               for c in db.scalars(select(CurriculumNode).where(CurriculumNode.parent_id == node.id)))


def leaf_nodes_in_order(db, curriculum_id):
    """Teachable nodes (topics/subtopics, or chapters without children) in document order."""
    nodes = [n for n in db.scalars(select(CurriculumNode).where(CurriculumNode.curriculum_id == curriculum_id))
             if not n.archived]  # archived lessons are kept for students' history, not taught
    owned, parts = topic_parts.part_nodes(nodes)  # "Practice Problems", "Answer Key"…: taught with their topic
    kids = {}
    for n in nodes:
        if n.id not in parts:
            kids.setdefault(n.parent_id, []).append(n)
    out = []

    def walk(n):
        children = sorted(kids.get(n.id, []), key=lambda x: x.position)
        if n.level in ("chapter", "topic", "subtopic") and (not children or n.level != "chapter"):
            out.append(n)
        for c in children:
            walk(c)
        if n.level == "chapter" and children and chapter_assessment(n, owned):
            out.append(n)  # the chapter assessment, after the chapter's topics
    for r in sorted(kids.get(None, []), key=lambda x: x.position):
        walk(r)
    return out
