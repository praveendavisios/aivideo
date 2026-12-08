"""Teaching-plan generation for a curriculum node.

LLM mode: grounded on the node's own chunks; the model must cite [S#] and
mark gaps instead of inventing syllabus content.
Offline mode: assembled strictly from what extraction found in the document
(objectives, definitions, examples, activities, questions).
"""
import logging
import re

from ..teaching import llm
from ..teaching.personas import persona_for_subject, system_prompt
from . import service

log = logging.getLogger("mabcat.planner")

PLAN_KEYS = ["introduction", "explanation", "real_life_examples", "story", "questions", "common_misunderstandings",
             "activities", "revision_questions", "assessment_criteria"]
# The full plan (master spec §9): introduction, learning_objectives, prerequisites, procedure (small units: teach one
# idea, check it), real_life_examples, guided_practice, questions, common_misunderstandings, re_teaching,
# independent_exercises, assessment, completion_criteria. Filled from the document (offline) or by the model from
# the document's excerpts; `enrich` fills what is missing from what the document has.
DETAIL_KEYS = ["prerequisites", "procedure", "guided_practice", "re_teaching", "independent_exercises", "assessment",
               "completion_criteria"]


def _sentences(text):
    return [x.strip() for x in re.split(r"(?<=[.!?])\s+", text or "") if len(x.split()) > 3]


def enrich(plan, node, prev_title=None):
    """Fill the detailed fields the plan does not have yet, only from what the plan and the document hold."""
    from ..teaching import checks, student_engine
    plan.setdefault("learning_objectives", node.objectives or [])
    pre = list(plan.get("prerequisites") or [])
    for p in node.prerequisites or []:
        if p and p not in pre:
            pre.append(str(p))
    if prev_title and not pre:
        pre.append(f"The lesson before: {prev_title}")
    plan["prerequisites"] = pre
    if not plan.get("procedure"):  # small units: one idea, one question about it
        units = []
        for i, sent in enumerate(_sentences(plan.get("explanation"))[:6]):
            step = {"kind": "explain", "lines": [sent], "say": sent, "highlight": [k["term"] for k in plan.get("key_terms") or []]}
            chk = checks.make(step, "en", [step])
            units.append({"unit": i + 1, "teach": sent, "check": (chk or {}).get("question", ""),
                          "answer": (chk or {}).get("answer") or ""})
        plan["procedure"] = units
    if not plan.get("guided_practice"):
        plan["guided_practice"] = [f"Let's do this one together: {e}" for e in (plan.get("real_life_examples") or [])[:2]]
    if not plan.get("re_teaching"):
        first = (plan.get("real_life_examples") or [None])[0]
        plan["re_teaching"] = ["Say the idea again in fewer words, with the key word's first letter as a clue",
                               "Give a choice of two answers", "Say it together, then the child says it back",
                               "Show the step's picture again"] + ([f"Use the example: {first}"] if first else [])
    if not plan.get("independent_exercises"):
        used = {q.get("question") for q in plan.get("questions") or []}
        plan["independent_exercises"] = ([q["question"] for q in node.questions or [] if q.get("question") not in used]
                                         + list(plan.get("activities") or []))[:6]
    if not plan.get("assessment"):
        plan["assessment"] = [q["question"] for q in plan.get("questions") or []]
    if not plan.get("completion_criteria"):
        plan["completion_criteria"] = (f"At least {int(student_engine.MASTERY_DONE * 100)}% of the lesson's questions right, "
                                       "over at least 2 answers; every step's question answered (with help if needed)")
    gaps = list(plan.get("gaps") or [])
    for k in ("guided_practice", "common_misunderstandings"):
        if not plan.get(k) and k not in gaps:
            gaps.append(k)
    plan["gaps"] = gaps
    return plan


def _sources(ctx, limit=8):
    return ctx[:limit]


def offline_plan(node, ctx):
    defs = node.definitions or []
    qs = []
    for q in node.questions or []:
        qs.append({"question": q["question"], "expected_answer": q.get("answer", ""), "source": {"page": q.get("page"), "filename": q.get("filename")}})
    for d in defs:
        if len(qs) >= 6:
            break
        qs.append({"question": f"What is {d['term'].lower()}?", "expected_answer": d["meaning"],
                   "source": {"page": d.get("page"), "filename": d.get("filename")}})
    # Explanation = explanatory sentences only: no questions, answers, bullets or activity instructions.
    skip = {re.sub(r"\W+", " ", x).strip().lower() for x in
            [q["question"] for q in node.questions or []] + [q.get("answer", "") for q in node.questions or []] +
            [a["text"] for a in node.activities or []] + list(node.objectives or [])}
    sentences = []
    for c in ctx:
        body = re.sub(r"^[^:]{1,120}:\s+", "", c["text"])  # drop "Section title:" prefixes
        for sent in re.split(r"(?<=[.!?])\s+|\s+-\s+", body):
            sent = sent.strip(" -")
            key = re.sub(r"\W+", " ", sent).strip().lower()
            if (len(sent.split()) > 4 and not sent.endswith("?") and not re.match(r"^(answer|ans)\b", sent, re.I)
                    and key not in skip and sent not in sentences):
                sentences.append(sent)
    explanation = " ".join(sentences[:4])
    return {
        "introduction": f"Today we are going to learn about {node.title}!",
        "explanation": explanation,
        "key_terms": [{"term": d["term"], "meaning": d["meaning"]} for d in defs],
        "real_life_examples": [e["text"] for e in (node.examples or [])][:4],
        "story": "",
        "questions": qs,
        "common_misunderstandings": [],
        "activities": [a["text"] for a in (node.activities or [])][:4],
        "revision_questions": [q["question"] for q in qs[:3]],
        "assessment_criteria": node.objectives or [],
        "learning_objectives": node.objectives or [],
        "gaps": [k for k, v in (("explanation", explanation), ("questions", qs)) if not v],
        "sources": [c["source"] for c in _sources(ctx)],
    }


def llm_plan(node, ctx, persona, grade, language):
    excerpts = "\n\n".join(f"[S{i + 1}] (p.{c['source']['page']}) {c['text']}" for i, c in enumerate(_sources(ctx)))
    found = {"objectives": node.objectives, "definitions": [f"{d['term']}: {d['meaning']}" for d in node.definitions or []],
             "questions_in_book": [q["question"] for q in node.questions or []]}
    prompt = f"""Prepare a teaching plan for the topic "{node.title}" (grade {grade or 'unknown'}).
Write it in {language or 'English'}.

Curriculum excerpts (the ONLY source of syllabus facts):
{excerpts or '(no excerpts found)'}

Already extracted from the document: {found}

Return JSON with exactly these keys:
{{"introduction": str, "explanation": str (simple, cite [S#]),
  "prerequisites": [str] (what the child must already know),
  "procedure": [{{"unit": int, "teach": str (ONE small idea), "check": str (one question about it), "answer": str}}],
  "guided_practice": [str] (worked together, step by step), "re_teaching": [str] (another way if not understood),
  "independent_exercises": [str], "assessment": [str], "completion_criteria": str,
  "key_terms": [{{"term": str, "meaning": str}}],
  "real_life_examples": [str], "story": str (short story explaining the idea),
  "questions": [{{"question": str, "expected_answer": str, "hint": str, "source": "S#"}}] (4-6, easy→harder),
  "common_misunderstandings": [str], "activities": [str] (safe, simple),
  "revision_questions": [str], "assessment_criteria": [str], "learning_objectives": [str],
  "gaps": [str] (what the excerpts do NOT cover that a teacher should add)}}
Do not invent facts that are not supported by the excerpts; put such needs in "gaps"."""
    data = llm.chat_json([{"role": "system", "content": system_prompt(persona)}, {"role": "user", "content": prompt}])
    plan = {k: data.get(k, [] if k != "introduction" and k not in ("explanation", "story") else "") for k in PLAN_KEYS}
    plan["key_terms"] = data.get("key_terms", [])
    plan["learning_objectives"] = data.get("learning_objectives") or node.objectives or []
    plan["gaps"] = data.get("gaps", [])
    for k in DETAIL_KEYS:
        if data.get(k):
            plan[k] = data[k]
    srcs = _sources(ctx)
    for q in plan["questions"]:
        m = re.match(r"S(\d+)", str(q.get("source", "")))
        q["source"] = srcs[int(m.group(1)) - 1]["source"] if m and int(m.group(1)) <= len(srcs) else None
    plan["sources"] = [c["source"] for c in srcs]
    return plan


def _previous(db, node):
    order = service.leaf_nodes_in_order(db, node.curriculum_id)
    ids = [n.id for n in order]
    return order[ids.index(node.id) - 1].title if node.id in ids and ids.index(node.id) > 0 else None


def taught_plan(db, node):
    """The plan Mab Cat teaches this lesson from: the newest APPROVED plan. Without one, a plan built only from
    the book (generator "offline"), never an unreviewed draft written by the language model. None when neither
    exists yet (the teacher engine then builds the book-only plan)."""
    from sqlalchemy import select
    from ..models import LessonPlan
    q = select(LessonPlan).where(LessonPlan.node_id == node.id).order_by(LessonPlan.updated_at.desc())
    return (db.scalar(q.where(LessonPlan.status == "approved"))
            or db.scalar(q.where(LessonPlan.status == "draft", LessonPlan.generator == "offline")))


def generate(db, node, persona=None, grade="", language="en", subject="", use_llm=True):
    ctx = service.node_context(db, node)
    persona = persona or persona_for_subject(subject)
    prev = _previous(db, node)
    if use_llm and llm.available():
        try:
            return enrich(llm_plan(node, ctx, persona, grade, language), node, prev), \
                f"llm:{llm.provider()}:{llm.model_name()}", persona
        except llm.LLMUnavailable as exc:
            log.warning("LLM plan failed, using offline plan: %s", exc)
    return enrich(offline_plan(node, ctx), node, prev), "offline", persona
