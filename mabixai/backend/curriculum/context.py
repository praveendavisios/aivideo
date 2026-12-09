"""The context package the language model gets while it talks to a child about a topic.

Built from SQL first (the curriculum, chapter, topic, objective, procedure, worked examples, the question being
asked, the child's learning state) and from hybrid retrieval inside the topic for explanations. Never an answer
key or an expected answer: answers are marked by the teaching controller (teaching/math_eval.py), not by the
model. Every retrieved piece is numbered [S1], [S2]… so the reply can cite it.
"""
from sqlalchemy import select

from ..models import Curriculum, CurriculumNode, Progress
from . import rag, topic_parts


def build(db, node, query, student=None, question=None, step=None, misconceptions=None, k=4, trace=None):
    owned, _ = topic_parts.curriculum_parts(db, node.curriculum_id)
    v = topic_parts.view(db, node, None, owned)
    cur = db.get(Curriculum, node.curriculum_id)
    ch = node
    while ch is not None and ch.level != "chapter":
        ch = db.get(CurriculumNode, ch.parent_id) if ch.parent_id else None
    ids = [node.id] + [n.id for part, n in owned.get(node.id, []) if part != "answers"]
    hits = rag.search(db, [node.curriculum_id], query, k=k, node_id=node.id, only_nodes=ids, student=True,
                      filters={"content_types": ["description", "explanation", "procedure", "step", "example", "hint",
                                                 "misconception", "objective", "definition", "activity"]}, trace=trace)
    state = None
    if student is not None:
        p = db.scalar(select(Progress).where(Progress.student_id == student.id, Progress.node_id == node.id))
        state = {"status": p.status if p else "NOT_STARTED", "attempts": p.attempts if p else 0,
                 "correct": p.correct if p else 0, "hints": p.hints if p else 0}
    return {
        "curriculum": {"id": cur.id, "title": cur.title, "grade": cur.grade, "subject": cur.subject,
                       "version": cur.version} if cur else None,
        "chapter": {"id": ch.id, "title": ch.title} if ch else None,
        "topic": {"id": node.id, "title": node.title},
        "objective": v["objectives"][:2],
        "procedure": (v["procedure"]["lines"] or [])[:8],
        "examples": [e["text"] for e in v["examples"][:2]],
        "retrieved": [{"ref": f"S{i + 1}", "chunk_id": h["chunk_id"], "type": h["content_type"], "text": h["text"],
                       "page": h["source"]["page"]} for i, h in enumerate(hits)],
        "current_question": question,  # its wording only
        "current_step": step,
        "student_state": state,
        "misconceptions": misconceptions or [],
        "hits": hits,
    }


def render(ctx):
    """The package as prompt text."""
    lines = []
    if ctx.get("curriculum"):
        c = ctx["curriculum"]
        lines.append(f"Curriculum: {c['title']} (grade {c.get('grade') or '?'}, {c.get('subject') or ''}, version {c.get('version')})")
    if ctx.get("chapter"):
        lines.append(f"Chapter: {ctx['chapter']['title']}")
    lines.append(f"Topic: {ctx['topic']['title']}")
    if ctx.get("objective"):
        lines.append("Learning objective: " + "; ".join(ctx["objective"]))
    if ctx.get("procedure"):
        lines.append("Approved teaching procedure:\n" + "\n".join(f"- {x}" for x in ctx["procedure"]))
    if ctx.get("examples"):
        lines.append("Worked examples from the curriculum:\n" + "\n".join(f"- {x}" for x in ctx["examples"]))
    if ctx.get("retrieved"):
        lines.append("Curriculum excerpts:\n" + "\n".join(f"[{r['ref']}] {r['text']}" for r in ctx["retrieved"]))
    if ctx.get("current_step"):
        lines.append(f"Current teaching step: {ctx['current_step']}")
    if ctx.get("current_question"):
        lines.append(f"The question the child is working on: {ctx['current_question']}")
    if ctx.get("student_state"):
        s = ctx["student_state"]
        lines.append(f"The child's learning state in this topic: {s['status']}, {s['correct']} right of {s['attempts']} "
                     f"tries, {s['hints']} hints")
    if ctx.get("misconceptions"):
        lines.append("Likely misconceptions (address gently): " + "; ".join(ctx["misconceptions"]))
    return "\n".join(lines)
