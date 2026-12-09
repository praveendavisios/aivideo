"""The curriculum dashboard as teachers use it: chapters → topics → one topic's content, practice, answer key,
assessment and standards; students' progress in four states; a child's answer to a practice problem marked
without giving the answer away; and the extraction report (what was found against what was expected).

Who sees answers is decided here, on the server (can_see_answers), never by the page or a prompt."""
import re

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..curriculum import review, service, topic_parts
from ..db import get_db
from ..models import (Assignment, Attempt, Chunk, Curriculum, CurriculumNode, CurriculumVersion, LessonPlan, Progress,
                      Student, TeachingSession)
from ..security import current_user, get_student_for, visible_student_ids
from ..teaching import mastery, math_eval, student_engine
from ..teaching.student_engine import in_force
from .curriculum import _chapters, _cur_out, get_curriculum, get_node, teaching_plan

router = APIRouter(prefix="/api/v1")

# ------------------------------------------------------------------ who may see answers
def can_see_answers(db, user, cur):
    """Answer keys, worked solutions and expected answers: admins, teachers who can open the curriculum, and
    the curriculum's own owner (a parent teaching at home with their own book). Never other parents or a
    child's screen."""
    return user.role in ("admin", "teacher") or cur.owner_id == user.id


# ------------------------------------------------------------------ four progress states
STATES = {"not_started": "Not started", "in_progress": "In progress", "completed": "Completed", "mastered": "Mastered"}


def state_of(p, rules):
    """Not started · In progress (opened, practising or needing help) · Completed (understood: enough right
    answers) · Mastered (right answers in a row without help). Opening or playing a lesson is never more than
    In progress: only answers move it on (teaching/mastery.py)."""
    s = mastery.status(p, rules)
    return {mastery.NOT_STARTED: "not_started", mastery.UNDERSTOOD: "completed",
            mastery.MASTERED: "mastered"}.get(s, "in_progress")


def _combine(states):
    if not states:
        return "not_started"
    if all(s == "mastered" for s in states):
        return "mastered"
    if all(s in ("completed", "mastered") for s in states):
        return "completed"
    return "not_started" if all(s == "not_started" for s in states) else "in_progress"


# ------------------------------------------------------------------ numbering as the document numbers them
_CH_NUM = re.compile(r"^\s*(?:chapter|unit|module|part)\s+(\d+)\b", re.I)
_TOPIC_NUM = re.compile(r"^\s*(?:topic|lesson)?\s*(\d+(?:\.\d+)+)\b", re.I)
_NAMED = re.compile(r"^\s*(?:chapter|unit|module|part|topic|lesson)\s+[\dIVXivx]+|^\s*\d+(?:\.\d+)+\s", re.I)


def _chapter_label(title, i):
    m = _CH_NUM.match(title or "")
    num = int(m.group(1)) if m else i
    return num, title if _NAMED.match(title or "") else f"Chapter {num}: {title}"


def _topic_label(title, ch_num, j):
    m = _TOPIC_NUM.match(title or "")
    num = m.group(1) if m else f"{ch_num}.{j}"
    return num, title if _NAMED.match(title or "") else f"Topic {num}: {title}"


def _students(db, user, cur, student_id):
    """The students whose progress is shown: the one asked for, else those the curriculum is assigned to (that
    this user may see)."""
    if student_id:
        return [get_student_for(db, user, student_id)]
    ids = set(db.scalars(select(Assignment.student_id).where(Assignment.curriculum_id == cur.id, in_force())))
    seen = visible_student_ids(db, user)
    if seen is not None:
        ids &= seen
    return db.scalars(select(Student).where(Student.id.in_(ids or {""}))).all()


@router.get("/curricula/{cid}/dashboard", tags=["curriculum"])
def curriculum_dashboard(cid: str, student_id: str | None = None, db: Session = Depends(get_db),
                         user=Depends(current_user)):
    """Only what the dashboard shows: the curriculum (name, grade, subject, language), how many chapters and
    topics, overall progress, and each chapter's topics in teaching order with their progress. Part headings
    such as "Practice Problems" or "Answer Key" are inside their topic, never topics of their own. With
    student_id: that child's progress; without: the children it is assigned to, together."""
    c = get_curriculum(db, user, cid)
    nodes = db.scalars(select(CurriculumNode).where(CurriculumNode.curriculum_id == c.id)).all()
    owned, _ = topic_parts.part_nodes(nodes)
    plans = {}
    ids = [n.id for n in nodes]
    for nid, st in db.execute(select(LessonPlan.node_id, LessonPlan.status).where(LessonPlan.node_id.in_(ids or [""]))):
        if plans.get(nid) != "approved":
            plans[nid] = st
    kids = _students(db, user, c, student_id)
    prog = {}
    for p in db.scalars(select(Progress).where(Progress.node_id.in_(ids or [""]),
                                               Progress.student_id.in_([k.id for k in kids] or [""]))):
        prog[(p.student_id, p.node_id)] = p
    rules = {k.id: mastery.rules_for(db, k) for k in kids}

    def lesson(n):
        probs = topic_parts.problems(db, n, owned)
        states = [state_of(prog.get((k.id, n.id)), rules[k.id]) for k in kids]
        return {"id": n.id, "title": n.title, "level": n.level, "plan": plans.get(n.id),
                "objective": (n.objectives or [None])[0],
                "practice": sum(p["kind"] in ("practice", "book") for p in probs),
                "assessment": sum(p["kind"] == "assessment" for p in probs),
                "states": states}

    chapters = _chapters(db, c, lesson) if c.status == "ready" else []
    out, all_states, total = [], [], 0
    for i, ch in enumerate(chapters, 1):
        num, label = _chapter_label(ch["title"], i)
        topics, j = [], 0
        for ls in ch["lessons"]:
            assess = ls["level"] == "chapter" and ls["id"] == ch["id"] and len(ch["lessons"]) > 1
            if not assess:
                j += 1
                total += 1
            tnum, tlabel = ("", "Chapter assessment") if assess else _topic_label(ls["title"], num, j)
            st = _combine(ls.pop("states"))
            counts = {k: 0 for k in STATES}
            for k in kids:
                counts[state_of(prog.get((k.id, ls["id"])), rules[k.id])] += 1
            topics.append(ls | {"number": tnum, "label": tlabel, "kind": "chapter_assessment" if assess else "topic",
                                "status": st, "status_label": STATES[st], "students": counts})
            if not assess:
                all_states.append(st if student_id else counts)
        done = sum(1 for t in topics if t["kind"] == "topic" and (t["status"] in ("completed", "mastered")
                                                                   if student_id else False))
        if not student_id and kids:
            done = sum((t["students"]["completed"] + t["students"]["mastered"]) / len(kids) for t in topics
                       if t["kind"] == "topic")
        n_topics = sum(t["kind"] == "topic" for t in topics)
        st = _combine([t["status"] for t in topics]) if student_id else None
        out.append({"id": ch["id"], "number": num, "title": ch["title"], "label": label, "topics": topics,
                    "progress": {"done": round(done, 1), "total": n_topics,
                                 "percent": round(100 * done / n_topics) if n_topics else 0,
                                 "status": st, "status_label": STATES[st] if st else None}})
    done_all = sum(ch["progress"]["done"] for ch in out)
    return {"curriculum": {k: v for k, v in _cur_out(c).items() if k in (
                "id", "title", "grade", "subject", "language", "board", "status", "review_status", "version",
                "busy", "edits_since_publish", "review_actions")},
            "totals": {"chapters": len(out), "topics": total},
            "progress": {"scope": "student" if student_id else "students", "students": len(kids),
                         "percent": round(100 * done_all / total) if total and kids else 0,
                         "done": round(done_all, 1)},
            "chapters": out}


# ------------------------------------------------------------------ one topic
def _chapter_of(db, node):
    ch = node
    while ch is not None and ch.level != "chapter":
        ch = db.get(CurriculumNode, ch.parent_id) if ch.parent_id else None
    return ch


@router.get("/nodes/{node_id}/topic", tags=["curriculum"])
def topic_content(node_id: str, student_id: str | None = None, db: Session = Depends(get_db),
                  user=Depends(current_user)):
    """One topic, grouped under it: learning objective, teaching explanation, step-by-step procedure, worked
    examples, practice problems (numbered, in the document's own words), answer key, topic assessment and
    standard codes. Answers and the answer key only for those who may see them (answers_visible). With
    student_id: that child's progress on the topic and which problems they have answered right."""
    n = get_node(db, user, node_id)
    c = db.get(Curriculum, n.curriculum_id)
    plan = teaching_plan(db, n)
    see = can_see_answers(db, user, c)
    v = topic_parts.view(db, n, plan)
    if not see:
        v = topic_parts.strip_answers(v)
    ch = _chapter_of(db, n)
    out = {"id": n.id, "title": n.title, "level": n.level, "curriculum": {"id": c.id, "title": c.title},
           "chapter": {"id": ch.id, "title": ch.title} if ch else None, "answers_visible": see,
           "plan": {"id": plan.id, "status": plan.status} if plan else None, **v}
    if student_id:
        st = get_student_for(db, user, student_id)
        p = db.scalar(select(Progress).where(Progress.student_id == st.id, Progress.node_id == n.id))
        state = state_of(p, mastery.rules_for(db, st))
        tried = {}
        for a in db.scalars(select(Attempt).where(Attempt.student_id == st.id, Attempt.node_id == n.id)
                            .order_by(Attempt.id)):
            tried[a.question] = bool(a.correct) or tried.get(a.question, False)
        for sec in ("practice", "assessment"):
            for pr in out[sec]["problems"]:
                pr["tried"] = pr["text"] in tried
                pr["right"] = tried.get(pr["text"], False)
        out["progress"] = {"status": state, "label": STATES[state], **mastery.out(p, mastery.rules_for(db, st))}
    return out


class PracticeAttempt(BaseModel):
    student_id: str
    problem_id: str
    answer: str


@router.post("/nodes/{node_id}/practice/attempt", tags=["curriculum"])
def practice_attempt(node_id: str, body: PracticeAttempt, db: Session = Depends(get_db), user=Depends(current_user)):
    """A child's answer to one of the topic's practice or assessment problems, marked against the answer key
    (maths by teaching/math_eval.py, never by a language model) and counted towards their progress like an
    answer given to Mab Cat. The reply says only whether it is right: never the answer."""
    n = get_node(db, user, node_id)
    st = get_student_for(db, user, body.student_id)
    if not db.scalar(select(func.count()).select_from(Assignment).where(
            Assignment.student_id == st.id, Assignment.curriculum_id == n.curriculum_id, in_force())):
        raise HTTPException(409, "This curriculum is not assigned to this student")
    prob = next((p for p in topic_parts.problems(db, n) if p["problem_id"] == body.problem_id), None)
    if not prob:
        raise HTTPException(404, "No such problem in this topic")
    answer = body.answer.strip()[:500]
    if not answer:
        raise HTTPException(422, "Write an answer first")
    from ..teaching.teacher import evaluate_offline
    ev = math_eval.check(answer, prob["expected_answer"], prob["text"]) \
        or evaluate_offline(answer, prob["expected_answer"], prob["text"])
    if ev.get("evaluator") == "ungraded":
        raise HTTPException(409, "This problem has no answer in the answer key yet: a teacher marks it")
    s = db.scalar(select(TeachingSession).where(TeachingSession.student_id == st.id, TeachingSession.device_id == "dashboard",
                                                TeachingSession.node_id == n.id, TeachingSession.status == "active"))
    if not s:
        s = TeachingSession(student_id=st.id, device_id="dashboard", curriculum_id=n.curriculum_id, node_id=n.id,
                            state={"mode": "practice"})
        db.add(s)
        db.flush()
    p = student_engine.record_attempt(db, s, st, n.id, prob["text"], answer, prob["expected_answer"], ev["score"],
                                      ev["correct"], ev["evaluator"])
    db.commit()
    state = state_of(p, mastery.rules_for(db, st))
    return {"problem_id": prob["problem_id"], "correct": bool(ev["correct"]), "score": ev["score"],
            "evaluator": ev["evaluator"], "status": state, "status_label": STATES[state]}


# ------------------------------------------------------------------ the extraction report
class Expected(BaseModel):
    chapters: int | None = None
    topics: int | None = None
    practice_per_topic: int | None = None


def report(db, c):
    """What reading found against what the curriculum should have (Curriculum.expected_counts, set by its
    teacher), and every problem a person should look at. errors block approving and publishing; warnings
    do not."""
    nodes = db.scalars(select(CurriculumNode).where(CurriculumNode.curriculum_id == c.id)).all()
    owned, _ = topic_parts.part_nodes(nodes)
    lessons = service.leaf_nodes_in_order(db, c.id)
    topics = [n for n in lessons if not (n.level == "chapter" and service.has_topics(db, n))]
    chapters = {(_chapter_of(db, n) or n).id for n in lessons}
    issues, ids = [], {}
    counts = {"chapters": len(chapters), "topics": len(topics), "practice": 0, "practice_answered": 0,
              "assessment": 0, "assessment_answered": 0, "with_objective": 0, "with_procedure": 0,
              "with_standards": 0, "chapter_assessments": len(lessons) - len(topics)}
    exp = c.expected_counts or {}
    for n in lessons:
        v = topic_parts.view(db, n, None, owned)
        is_topic = n in topics
        name = n.title if is_topic else f"{n.title} (chapter assessment)"
        practice = [p for p in v["practice"]["problems"] if p["kind"] == "practice"]
        assessment = v["assessment"]["problems"]
        counts["practice"] += len(practice)
        counts["practice_answered"] += sum(bool(p["expected_answer"]) for p in practice)
        counts["assessment"] += len(assessment)
        counts["assessment_answered"] += sum(bool(p["expected_answer"]) for p in assessment)
        if is_topic:
            counts["with_objective"] += bool(v["objectives"])
            counts["with_procedure"] += v["procedure"]["from"] == "document"
            counts["with_standards"] += bool(v["standards"])
            if not v["objectives"]:
                issues.append({"severity": "warning", "topic_id": n.id, "topic": name, "message": "No learning objective found"})
            if v["procedure"]["from"] != "document":
                issues.append({"severity": "warning", "topic_id": n.id, "topic": name, "message": "No teaching procedure found"})
            if exp.get("practice_per_topic") and len(practice) != exp["practice_per_topic"]:
                issues.append({"severity": "error", "topic_id": n.id, "topic": name,
                               "message": f"{len(practice)} practice problems found, {exp['practice_per_topic']} expected"})
        missing = [p["n"] for p in practice + assessment if not p["expected_answer"]]
        if missing:
            issues.append({"severity": "warning", "topic_id": n.id, "topic": name,
                           "message": f"No answer in the answer key for problem(s) {', '.join(map(str, missing[:12]))}"})
        for p in practice + assessment:
            if p["problem_id"] in ids:
                issues.append({"severity": "error", "topic_id": n.id, "topic": name,
                               "message": f"Problem number {p['n']} appears twice ({p['kind']})"})
            ids[p["problem_id"]] = True
            if p["expected_answer"] and not math_eval.consistent(p["text"], p["expected_answer"]):
                issues.append({"severity": "error", "topic_id": n.id, "topic": name,
                               "message": f"Answer key says {p['expected_answer']!r} for {p['text']!r}: "
                                          f"the sum gives {math_eval.solve(p['text'])}"})
    for key in ("chapters", "topics"):
        if exp.get(key) and counts[key] != exp[key]:
            issues.append({"severity": "error", "topic_id": None, "topic": None,
                           "message": f"{counts[key]} {key} found, {exp[key]} expected"})
    if exp.get("practice_per_topic") and exp.get("topics"):
        want = exp["practice_per_topic"] * exp["topics"]
        if counts["practice"] != want:
            issues.append({"severity": "error", "topic_id": None, "topic": None,
                           "message": f"{counts['practice']} practice problems found, {want} expected"})
    chunks = db.scalar(select(func.count()).select_from(Chunk).where(Chunk.curriculum_id == c.id)) or 0
    vectors = db.scalar(select(func.count()).select_from(Chunk).where(Chunk.curriculum_id == c.id,
                                                                     Chunk.embedding.is_not(None))) or 0
    models = dict(db.execute(select(Chunk.embedding_model, func.count()).where(
        Chunk.curriculum_id == c.id, Chunk.embedding.is_not(None)).group_by(Chunk.embedding_model)).all())
    from ..curriculum import rag
    stale = sum(n for m, n in models.items() if m and m != rag.EMBEDDINGS)
    if stale:
        issues.append({"severity": "warning", "topic_id": None, "topic": None,
                       "message": f"{stale} vectors were made by another embedding model "
                                  f"({', '.join(sorted(m for m in models if m and m != rag.EMBEDDINGS))}); they are "
                                  "searched by their words only until the curriculum is read again"})
    last = db.scalar(select(CurriculumVersion).where(CurriculumVersion.curriculum_id == c.id)
                     .order_by(CurriculumVersion.version.desc()))
    val = (last.validation or {}) if last else {}
    errors = sum(i["severity"] == "error" for i in issues)
    rs = review.state(c)
    failed = c.status == "failed" or (last is not None and last.status == "failed")
    from ..curriculum import pipeline_log
    live = {"published": ("done", "Published") if review.published(c) else ("pending", "Not published")}
    if rs in ("NEEDS_REVIEW", "STRUCTURED"):
        live["awaiting_approval"] = ("warning" if errors else "running",
                                     f"{errors} errors to fix first" if errors else "Waiting for a teacher to approve")
    elif rs == "APPROVED":
        live["awaiting_approval"] = ("done", "Approved; publish it to teach it")
    elif rs == "PUBLISHED":
        live["awaiting_approval"] = ("done", "Approved")
    if service.busy(c.id) or c.status == "processing":
        live["awaiting_approval"] = ("pending", "Reading the files")
    pipeline = pipeline_log.stages(last.log if last else [], live)
    failed_docs = [{"filename": d.filename, "error": d.error, "stage": d.stage} for d in c.documents
                   if d.status == "failed"]
    stages = [("uploaded", "Uploaded", True),
              ("processing", "Processing" if c.status == "processing" or service.busy(c.id) else "Processed",
               c.status in ("processing", "ready") or service.busy(c.id)),
              ("structured", "Structured extraction complete", c.status == "ready"),
              ("indexed", "Vector indexing complete" if vectors else "Keyword index complete (no embedding model)",
               c.status == "ready" and chunks > 0),
              ("validated", "Retrieval validation complete", bool(val.get("checked"))),
              ("awaiting", "Awaiting approval", rs in ("NEEDS_REVIEW", "STRUCTURED", "APPROVED")),
              ("published", "Published", review.published(c)),
              ("failed", "Failed", failed)]
    return {"counts": counts, "expected": exp, "chunks": chunks, "vectors": vectors,
            "embedding_model": rag_model(), "embedding_models": {m or "not recorded": n for m, n in models.items()},
            "retrieval": {"checked": val.get("checked", 0), "found": val.get("found", 0),
                                                          "hit_rate": val.get("hit_rate")},
            "issues": issues, "errors": errors, "warnings": len(issues) - errors,
            "stages": [{"key": k, "label": lbl, "done": bool(d)} for k, lbl, d in stages],
            "pipeline": pipeline, "log": (last.log or [])[-200:] if last else [], "version": last.version if last else None,
            "failed_documents": failed_docs, "evaluation": val.get("eval"),
            "ready_to_publish": errors == 0 and c.status == "ready" and not failed}


def rag_model():
    from ..curriculum import rag
    return rag.EMBEDDINGS or "keyword search only (no embedding model set: MABCAT_EMBEDDINGS)"


@router.get("/curricula/{cid}/report", tags=["curriculum"])
def extraction_report(cid: str, db: Session = Depends(get_db), user=Depends(current_user)):
    """The extraction report: chapters, topics, practice problems and linked answers found (against the
    expected numbers when set), learning objectives, procedures and standards per topic, vector records,
    the retrieval check, the pipeline stages, and every issue for a person to review. Nothing is corrected
    automatically."""
    c = get_curriculum(db, user, cid)
    r = report(db, c)
    if not can_see_answers(db, user, c):  # an issue can quote an answer
        r["issues"] = [i for i in r["issues"] if "Answer key says" not in i["message"]]
    return r


@router.get("/curricula/{cid}/retrieval-eval", tags=["curriculum"])
def retrieval_evaluation(cid: str, k: int = 5, max_problems: int | None = None, db: Session = Depends(get_db),
                         user=Depends(current_user)):
    """Run the retrieval evaluation now (curriculum/retrieval_eval.py): Recall@K, Precision@K and MRR for topic,
    keyword, semantic, standard-code, problem and procedure lookups, curriculum and version filtering, answer-key
    protection, and the counts extracted / indexed / retrievable. Teachers and admins."""
    c = get_curriculum(db, user, cid)
    if user.role not in ("admin", "teacher") and c.owner_id != user.id:
        raise HTTPException(403, "Teachers and admins only")
    from ..curriculum import retrieval_eval
    return retrieval_eval.evaluate(db, c, k=max(1, min(k, 20)), max_problems=max_problems)
