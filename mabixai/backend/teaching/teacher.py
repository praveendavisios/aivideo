"""AI Teacher engine and the teacher–student interaction loop.

Loop: introduce topic → explain → ask question → student answers (voice/touch)
→ evaluate → friendly feedback → if wrong: hint / re-explain with another
example and ask again → next question → save progress → summary.

The engine is transport-independent: every call returns a list of outgoing
protocol messages (dicts); the WebSocket / REST layers deliver them.

Two modes, chosen per call and reported in every response's "engine" field:
  llm      — Ollama / OpenAI / Gemini, grounded on curriculum excerpts with [S#] citations
  offline  — deterministic, uses only content extracted from the uploaded documents
"""
import json
import logging
import random
import re
import time
from types import SimpleNamespace

from sqlalchemy import select

from ..curriculum import context as cur_context, lesson_planner, rag, service, topic_parts
from ..models import CurriculumNode, Curriculum, LessonPlan, Material, Progress, Turn
from ..speech.language import code_switching
from .. import languages
from ..conversation import phrases
from ..history import learner as history_learner, log as hlog, misconceptions as hmis
from . import accessibility, checks, fun, lesson_board, llm, mastery, math_eval, rough, scenes, stages, student_engine
from .personas import persona_for_subject, system_prompt

log = logging.getLogger("mabcat.teacher")
HISTORY = 10
EXPRESSIONS = {  # emotion → robot expression + ear angles (0 = down, 90 = straight up)
    "happy": ("happy", 70, 70), "excited": ("excited", 85, 85), "thinking": ("thinking", 45, 60),
    "encouraging": ("happy", 60, 60), "empathetic": ("concerned", 35, 35), "listening": ("listening", 25, 25),
    "speaking": ("speaking", 60, 60), "neutral": ("neutral", 50, 50), "sleeping": ("sleeping", 5, 5),
}
_DONT_KNOW = re.compile(
    r"\b(?:do\s*n[o']?t|dont|do\s+not)\s+(?:really\s+|even\s+)?know\b|\bdunno\b|\bno\s+idea\b|\bnot\s+sure\b|"
    r"\bi\s+forg[eo]t\b|\bdon'?t\s+remember\b|\bno\s+clue\b|\bcan'?t\s+(?:do|solve|answer)\b"
    # Indian languages: no \b (a word may end in a vowel sign, which is not a "word" character)
    r"|അറിയില്ല|അറിയൂല|അറിഞ്ഞൂട|അറിയത്തില്ല|ഓർമ്മയില്ല"
    r"|पता\s*नहीं|नहीं\s*पता|मालूम\s*नहीं|नहीं\s*मालूम|नहीं\s*आता|याद\s*नहीं"
    r"|தெரியாது|தெரியல|தெரியவில்லை|ஞாபகம்\s*இல்லை"
    r"|ಗೊತ್ತಿಲ್ಲ|ಗೊತ್ತಾಗ್ತಿಲ್ಲ|ಗೊತ್ತಾಗುತ್ತಿಲ್ಲ|ನೆನಪಿಲ್ಲ"
    r"|తెలియదు|తెలీదు|తెలియట్లేదు|తెలియడం\s*లేదు|గుర్తులేదు"
    # asking for help / not understanding: the same as "I don't know" -- she explains in smaller pieces at once
    r"|\b(?:do\s*n[o']?t|did\s*n[o']?t|do\s+not)\s+(?:have\s+)?(?:any\s+)?(?:idea|clue)\b"
    r"|\bhelp\s+me\b|\bcan\s+(?:you|u)\s+help\b|\bi\s+need\s+help\b|\bplease\s+help\b|\bi'?m\s+stuck\b|\bi\s+am\s+stuck\b"
    r"|\btoo\s+(?:hard|difficult)\b|\b(?:do\s*n[o']?t|did\s*n[o']?t|do\s+not)\s+(?:understand|get\s+it)\b"
    r"|\bi'?m\s+confused\b|\bwhat\s+do\s+i\s+(?:do|say)\b"
    r"|സഹായിക്ക|മനസ്സിലായില്ല|മനസിലായില്ല|मदद\s*करो|मदद\s*कीजिए|समझ\s*नहीं|உதவி\s*செய்|புரியவில்லை|புரியல"
    r"|ಸಹಾಯ\s*ಮಾಡಿ|ಅರ್ಥವಾಗಲಿಲ್ಲ|సహాయం\s*చేయ|అర్థం\s*కాలేదు", re.I)


class _DontKnow:
    """ "I don't know" in any launch language, however speech-to-text writes it (’ or ', "dunno", "नहीं पता")."""
    def search(self, text):
        return _DONT_KNOW.search(re.sub(r"[’‘`´]", "'", text or ""))


DONT_KNOW = _DontKnow()
# a reply that is not an answer at all: a sound, "no", "nothing", a shrug in words
_NOTHING = re.compile(r"^\W*(?:h+m+|u+m+|u+h+|e+r+m*|a+h+|o+h+|no+|nope|nothing|none|idk|pass|skip|i\s+don'?t|"
                      r"no\s+answer|not\s+really|i\s+can'?t|\?+|\.+)?\W*$", re.I)


def _nothing(text, expected=None):
    """A non-answer ("hmm", "no", "nothing") -- unless that is the very answer wanted."""
    t = (text or "").strip()
    return bool(_NOTHING.match(t)) and re.sub(r"\W", "", t.lower()) != re.sub(r"\W", "", str(expected or "").lower())


def means_dont_know(text, question="", use_llm=True):
    """Does the child's reply MEAN "I don't know" or "help me", however it is said? The usual ways in every
    launch language (DONT_KNOW), an empty or non-answer reply ("hmm", "no", "nothing"), and -- when a language
    model is available -- its reading of what the child meant (only for replies the first two did not settle)."""
    t = (text or "").strip()
    if DONT_KNOW.search(t) or _NOTHING.match(t):
        return True
    if not use_llm or not llm.available() or len(t.split()) > 25:
        return False
    try:
        data = llm.chat_json([{"role": "user", "content":
            "A child in a lesson was asked: " + json.dumps(question or "", ensure_ascii=False) + "\nThe child said: "
            + json.dumps(t, ensure_ascii=False) + "\nIs the child trying to answer, or saying they do not know / need "
            "help / do not understand (in any words or language)? Return JSON {\"meaning\": \"answer\"|\"dont_know\"}"}])
        return str((data or {}).get("meaning", "")).lower() == "dont_know"
    except (llm.LLMUnavailable, ValueError, TypeError):
        return False
QUESTION_START = re.compile(r"^(what|why|how|when|where|who|which|can you|could you|tell me|explain|is it|are|does|do)\b", re.I)
PRAISE = ["Great job", "Wonderful", "Well done", "Super", "Excellent thinking"]
TRY_AGAIN = ["Good try", "Nice effort", "You're close", "Almost there"]


def expression(emotion):
    e, l, r = EXPRESSIONS.get(emotion, EXPRESSIONS["neutral"])
    return {"type": "robot_expression", "expression": e, "ear_left": l, "ear_right": r}


def _tokens(text):
    return {t for t in rag.tokenize(text) if len(t) > 2 or not t.isascii()}


def _title_words(text):
    """Whole words, lightly stemmed, for matching a lesson's title (the search tokenizer cuts "leaves" to "leav")."""
    return {_stem(w) for w in re.findall(r"\w+", (text or "").lower()) if len(w) > 2 or not w.isascii()}


def _stem(w):
    """leaves -> leaf, plants -> plant, stories -> story (enough to match a lesson's title)."""
    if not w.isascii() or len(w) < 4:
        return w
    for end, put in (("ves", "f"), ("ies", "y"), ("ches", "ch"), ("shes", "sh"), ("sses", "ss"), ("s", "")):
        if w.endswith(end) and not w.endswith("ss"):
            return w[: -len(end)] + put
    return w


# ----------------------------------------------------------- evaluation
def evaluate_offline(answer, expected, question=""):
    """Key-word overlap with the curriculum's reference answer.

    Words already in the question don't count (for "What is stomata?" saying "stomata" proves nothing).
    Long book definitions need ~a third of their key words; short answers need half.
    Maths answers are marked by teaching/math_eval.py (77 = seventy-seven = 7 tens 7 ones; $1.25 = 125 cents).
    """
    m = math_eval.check(answer, expected, question)
    if m is not None:
        return m
    exp = _tokens(expected) - _tokens(question)
    if not exp:
        return {"score": 0.5, "correct": True, "evaluator": "ungraded",
                "note": "No reference answer in the curriculum — answer accepted without grading."}
    got = _tokens(answer)
    overlap = len(exp & got)
    needed = len(exp) if len(exp) <= 2 else max(2, -(-len(exp) * (5 if len(exp) <= 4 else 3) // 10))
    return {"score": round(min(1.0, overlap / needed), 2), "correct": overlap >= needed, "evaluator": "keyword-overlap"}


def evaluate_llm(question, expected, answer, student, persona, language):
    prompt = f"""A child (grade {student.grade or '?'}) answered a question. Grade it fairly and kindly.
Question: {question}
Reference answer from the curriculum: {expected or '(none — judge if the answer is reasonable)'}
Child's answer (original words, may mix languages): {answer}

Return JSON: {{"score": 0.0-1.0, "correct": true/false, "feedback": "1-2 encouraging sentences to the child, written in {_lang_name(language)}",
"hint": "a hint that helps without giving the answer away", "misconception": "what the child may have misunderstood, or empty"}}
Accept answers that are correct in meaning even with spelling mistakes, simple words or another language."""
    data = llm.chat_json([{"role": "system", "content": system_prompt(persona, student, language)},
                          {"role": "user", "content": prompt}])
    score = float(data.get("score", 0) or 0)
    return {"score": max(0.0, min(1.0, score)), "correct": bool(data.get("correct", score >= 0.6)),
            "feedback": data.get("feedback", ""), "hint": data.get("hint", ""),
            "misconception": data.get("misconception", ""), "evaluator": f"llm:{llm.model_name()}"}


def _lang_name(code):
    return (languages.LANGUAGES.get(languages.base(code) or "en") or {}).get("name", "English")


# --------------------------------------------------------------- engine
class TeacherEngine:
    def __init__(self, db, session, student):
        self.db, self.session, self.student = db, session, student
        self.state = dict(session.state or {})
        self.out = []

    # -- helpers
    def _curricula(self):
        # assigned and published only: the session's own curriculum_id is one of these (checked at session_start)
        return student_engine.curricula_for(self.db, self.student)

    def _where(self, node):
        """Where this lesson sits in the curriculum, for the child's screen: curriculum › chapter › topic, and
        the topic's learning objective (never an answer)."""
        cur = self.db.get(Curriculum, node.curriculum_id)
        ch = node
        while ch is not None and ch.level != "chapter":
            ch = self.db.get(CurriculumNode, ch.parent_id) if ch.parent_id else None
        return {"curriculum": {"id": cur.id, "title": cur.title} if cur else None,
                "chapter": {"id": ch.id, "title": ch.title} if ch else None,
                "topic": {"id": node.id, "title": node.title}, "objective": next(iter(node.objectives or []), None)}

    def _topic_nodes(self, node):
        """The topic and the part headings stored as nodes under it ("Teaching Procedure", "Worked Examples")."""
        owned, _ = topic_parts.curriculum_parts(self.db, node.curriculum_id)
        return [node.id] + [n.id for part, n in owned.get(node.id, []) if part != "answers"]

    def _persona(self):
        if self.state.get("persona"):
            return self.state["persona"]
        cur = self.db.get(Curriculum, self.session.curriculum_id) if self.session.curriculum_id else None
        return self.student.persona if self.student.persona != "friendly" or not cur else persona_for_subject(cur.subject)

    def _history(self):
        rows = self.db.scalars(select(Turn).where(Turn.session_id == self.session.id).order_by(Turn.id.desc())
                               .limit(HISTORY * 2)).all()
        rows = [t for t in rows if (t.meta or {}).get("kind") != "curiosity"][:HISTORY]  # curiosity stays apart
        return [{"role": "assistant" if t.role == "teacher" else "user", "content": t.text} for t in reversed(rows)]

    def say(self, text, emotion="happy", engine="offline", sources=None, kind="teacher_response", **extra):
        msg = {"type": kind, "session_id": self.session.id, "text": text.strip(), "emotion": emotion,
               "engine": engine, "sources": sources or [], **extra}
        self.out.append(expression(emotion))
        self.out.append(msg)
        self.db.add(Turn(session_id=self.session.id, role="teacher", text=msg["text"], message_type="speech",
                         topic_id=self.state.get("node_id"), teaching_state=self.state.get("stage"),
                         meta={"emotion": emotion, "engine": engine, "sources": msg["sources"], "kind": kind}))
        return msg

    def _begin_history(self, node, mode, assessment=False):
        """The session's place in the curriculum, the start event and decision, and the history Mab Cat uses:
        a likely misconception is revised in one line first. The topic itself is never changed by history."""
        ch = node
        while ch is not None and ch.level != "chapter":
            ch = self.db.get(CurriculumNode, ch.parent_id) if ch.parent_id else None
        cur = self.db.get(Curriculum, node.curriculum_id)
        s = self.session
        s.chapter_id, s.curriculum_version, s.teaching_mode = (ch.id if ch else None), (cur.version if cur else None), mode
        s.language, s.completion_status = self.state.get("lang") or self.student.preferred_language, None
        nxt = student_engine.next_node(self.db, self.student)
        why = "the next lesson in the curriculum order" if nxt and nxt["node_id"] == node.id else "chosen by the teacher or child"
        hlog.event(self.db, s, "ASSESSMENT_STARTED" if assessment else "CONCEPT_INTRODUCED", node.id, mode=mode)
        hlog.decision(self.db, s, f"start_{mode}", f"{node.title}: {why}", self.state.get("stage"), stages.LOADING_CURRICULUM,
                      node.id, {"next_in_order": nxt and nxt["node_id"]})
        if self.state.get("revised"):
            return None
        op = history_learner.opening(self.db, self.student, node)
        if op:
            self.state["revised"] = op["kind"]
            hlog.event(self.db, s, "HISTORY_USED", node.id, misconception=op["kind"], confidence=op["confidence"])
            hlog.decision(self.db, s, "revise_first", f"a likely misconception from earlier ({op['kind']}, seen "
                          f"{op['evidence']} times): revise it in one line, then teach {node.title} as planned",
                          topic_id=node.id, context=op)
        return op

    def _save(self):
        self.session.state = self.state
        self.db.flush()

    def _plan(self, node):
        # the teacher's approved plan; without one, only the book (lesson_planner.taught_plan): never an
        # unreviewed draft from the language model
        plan = lesson_planner.taught_plan(self.db, node)
        if not plan:
            cur = self.db.get(Curriculum, node.curriculum_id)
            content, gen, persona = lesson_planner.generate(self.db, node, None, cur.grade, cur.language, cur.subject,
                                                            use_llm=False)
            plan = LessonPlan(node_id=node.id, persona=persona, content=content, generator=gen)
            self.db.add(plan)
            self.db.flush()
        return plan

    def _curriculum_questions(self, node, plan):
        """The questions Mab Cat asks, from the curriculum only: a lesson plan a teacher approved (they checked
        every question), else the uploaded book's own questions (with the book's answer, or the plan's answer to
        that same question), then the book's definitions ("What is chlorophyll?"). Never a question a language
        model made up for an unchecked plan.
        A topic whose document has practice problems or a topic assessment (curriculum/topic_parts.py) is
        taught from exactly those, practice first, each traceable by its problem id: the original problems
        come before anything else."""
        doc = [p for p in topic_parts.problems(self.db, node) if p["kind"] in ("practice", "assessment")]
        content = plan.content or {}
        norm = lambda t: " ".join(re.findall(r"\w+", (t or "").lower()))  # noqa: E731
        if doc:
            out = [{"question": p["text"], "expected_answer": p["expected_answer"], "explanation": p["explanation"],
                    "problem_id": p["problem_id"], "part": p["kind"], "difficulty": p["difficulty"],
                    "curriculum_id": p["curriculum_id"], "chapter_id": p["chapter_id"], "topic_id": p["topic_id"],
                    "source": p["source"]} for p in doc]
            if plan.status == "approved":  # a teacher's own extra questions on this topic: after the practice
                seen = {norm(q["question"]) for q in out}
                extra = [q for q in content.get("questions") or [] if isinstance(q, dict) and q.get("question")
                         and norm(q["question"]) not in seen]
                at = next((i for i, q in enumerate(out) if q["part"] == "assessment"), len(out))
                out[at:at] = [{**q, "part": "teacher", "topic_id": node.id, "curriculum_id": node.curriculum_id}
                              for q in extra]
            return out
        if plan.status == "approved":
            return [q for q in content.get("questions") or [] if isinstance(q, dict) and q.get("question")]
        planned = {norm(q.get("question")): q for q in content.get("questions") or [] if isinstance(q, dict)}
        out, seen = [], set()
        for q in node.questions or []:
            if not isinstance(q, dict) or not q.get("question") or norm(q["question"]) in seen:
                continue
            seen.add(norm(q["question"]))
            same = planned.get(norm(q["question"])) or {}
            item = {"question": q["question"], "expected_answer": q.get("answer") or same.get("expected_answer", ""),
                    "source": {"page": q.get("page"), "filename": q.get("filename")}}
            if same.get("hint"):
                item["hint"] = same["hint"]
            out.append(item)
        for d in node.definitions or []:
            if len(out) >= 6:
                break
            if d.get("term") and d.get("meaning"):
                out.append({"question": f"What is {d['term'].lower()}?", "expected_answer": d["meaning"],
                            "source": {"page": d.get("page"), "filename": d.get("filename")}})
        return out

    # -- lesson flow
    KEEP = ("teach", "conv")  # survive a new lesson: the client shows the lesson board; the conversation layer

    @property
    def conv(self):
        return self.state.setdefault("conv", {})

    def _lang(self, node):
        """The language the lesson is explained in: the conversation language once the child chose one
        ("Can we speak in Malayalam?"), else the curriculum's. The curriculum itself never changes."""
        if self.conv.get("language_set") and self.conv.get("language"):
            return self.conv["language"]
        cur = self.db.get(Curriculum, node.curriculum_id)
        return (cur.language if cur and cur.language else None) or self.student.preferred_language or "en"

    def reply_language(self):
        """The language Mab Cat answers in: the conversation language (it changes only when the child asks
        or clearly keeps speaking another language, never because of one foreign word)."""
        return languages.base(self.conv.get("language")) or languages.base(self.student.preferred_language) or "en"

    def _p(self, key, **kw):
        return phrases.pick(self.reply_language(), key, self.conv.setdefault("memory", {}),
                            name=self.student.display_name, **kw)

    def _illustration(self, node):
        m = self.db.scalar(select(Material).where(Material.node_id == node.id, Material.kind == "illustration",
                                                  Material.status == "ready").order_by(Material.updated_at.desc()))
        return f"/api/v1/materials/{m.id}/file" if m and m.path else None

    def start_lesson(self, node_id=None, course=False):
        """Teach a lesson from an assigned curriculum. No node_id: the next lesson the student has not finished.
        course: then go on through the curriculum's lessons one after another."""
        if not node_id:
            nxt = student_engine.next_node(self.db, self.student)
            if not nxt:
                self.say("Your teacher hasn't given me a lesson for you yet. Ask me anything meanwhile!", "thinking")
                self._save()
                return self.out
            node_id = nxt["node_id"]
        node = self.db.get(CurriculumNode, node_id)
        if not node or node.curriculum_id not in self._curricula():
            self.out.append({"type": "error", "code": "node_not_found", "message": "That lesson is not assigned to this student."})
            return self.out
        if node.level == "chapter" and service.has_topics(self.db, node):  # the chapter assessment, after its topics
            return self.start_worksheet(node.id)
        plan = self._plan(node)
        c = plan.content
        for k in ("offer", "paused", "interrupted"):
            self.conv.pop(k, None)
        self.session.node_id, self.session.curriculum_id = node.id, node.curriculum_id
        progress = student_engine.start(self.db, self.student, node.id)  # NOT_STARTED -> IN_PROGRESS
        diff = student_engine.difficulty(self.student, progress)
        if self._acc()["small_steps"]:  # accessibility: fewer questions, a worked example before any hint
            diff = 1
        qs = self._curriculum_questions(node, plan)
        if diff == 1:  # a few practice problems, then the whole topic assessment (it decides the mastery)
            qs = [q for q in qs if q.get("part") != "assessment"][:4] + [q for q in qs if q.get("part") == "assessment"]
        qs = self._with_options(qs)
        keep = {k: self.state[k] for k in self.KEEP if k in self.state}
        self.state = {"mode": "lesson", "phase": "awaiting_answer" if qs else "done", "node_id": node.id,
                      "plan_id": plan.id, "persona": plan.persona, "q_index": 0, "attempts": 0, "questions": qs,
                      "correct": 0, "difficulty": diff, "status": progress.status,
                      "gentle": self._acc()["small_steps"], **keep}
        if course:
            self.state["course"] = node.curriculum_id
        op = self._begin_history(node, "lesson")
        if op:
            self.say(op["say"], "encouraging", support="revise")
        if self.state.get("teach"):
            return self._start_board_lesson(node, plan, qs)
        self.out.append({"type": "lesson_update", "session_id": self.session.id, "node_id": node.id, "title": node.title, "where": self._where(node),
                         "plan_id": plan.id, "plan_generator": plan.generator, "questions": len(qs),
                         "objectives": c.get("learning_objectives", []), "step": "introduction"})
        name = self.student.display_name
        self._adapt_start()
        intro = c.get("introduction") or f"Today we are going to learn about {node.title}!"
        self.say(f"Hi {name}! {intro}", "excited", plan.generator, c.get("sources", [])[:2])
        explanation = c.get("story") if self._persona() == "storyteller" and c.get("story") else c.get("explanation")
        if explanation:
            self.say(explanation, "speaking", plan.generator, c.get("sources", [])[:3])
        if c.get("real_life_examples"):
            self.say(f"Here's an example: {c['real_life_examples'][0]}", "happy", plan.generator)
        if not (explanation or c.get("real_life_examples")):
            self.say("I couldn't find an explanation for this topic in your uploaded lessons yet, so let's go "
                     "through what is there together.", "thinking", plan.generator)
        if qs:
            self._ask()
        else:
            self.say("Your teacher hasn't added questions for this topic yet. Ask me anything about it!", "happy")
            self.state["mode"] = "chat"
        self._save()
        return self.out

    # -- the lesson on the whiteboard, step by step (clients that sent features: ["teach"])
    def _start_board_lesson(self, node, plan, qs):
        cur = self.db.get(Curriculum, node.curriculum_id)
        lang = self._lang(node)
        steps, gen, cache = lesson_board.steps_for(plan, node, self._persona(), lang, cur.grade if cur else "",
                                                   cur.language if cur else None)
        if cache is not None:
            plan.content = cache  # the model's board steps, kept until the plan changes
        if self._acc()["skip_drawing"]:  # accessibility: no "draw it" / "find it" for this child
            steps = [s for s in steps if s.get("kind") not in ("find", "draw")]
        else:
            steps = scenes.for_curriculum(steps, cur, lang, node.id)  # picture games, if the teacher turned them on
        steps = checks.attach([dict(st) for st in steps], lang)  # one small question after each step
        stages.to(self.state, stages.LOADING_CURRICULUM, "lesson")
        self.state.update(phase="teaching", steps=steps, step=0, lang=lang, steps_by=gen,
                          image=self._illustration(node))
        self.out.append({"type": "lesson_update", "session_id": self.session.id, "node_id": node.id, "title": node.title, "where": self._where(node),
                         "plan_id": plan.id, "plan_generator": plan.generator, "questions": len(qs),
                         "objectives": plan.content.get("learning_objectives", []), "step": "introduction",
                         "board_steps": len(steps), "steps_by": gen, "course": bool(self.state.get("course"))})
        self._adapt_start()
        self._show_step()
        self._save()
        return self.out

    # -- worksheets: the curriculum's questions one after another on the board
    WORKSHEET_QS = 8

    def _lesson_picture(self, node):
        return scenes.pictures.pick(" ".join([node.title] * 3 + list(node.objectives or [])), "book")

    def start_worksheet(self, node_id, lead=None):
        """A worksheet on a lesson: its questions, asked one by one with a picture each, with the same help as
        in a lesson (a hint, the lesson's step again on the board, then solving it together). None when the
        lesson has no questions (the caller offers something else)."""
        node = self.db.get(CurriculumNode, node_id)
        if not node or node.curriculum_id not in self._curricula():
            return None
        plan = self._plan(node)
        qs = self._curriculum_questions(node, plan)
        if not qs:
            return None
        for k in ("offer", "paused", "interrupted"):
            self.conv.pop(k, None)
        self.session.node_id, self.session.curriculum_id = node.id, node.curriculum_id
        progress = student_engine.start(self.db, self.student, node.id)  # NOT_STARTED -> IN_PROGRESS
        diff = student_engine.difficulty(self.student, progress)
        if self._acc()["small_steps"]:
            diff = 1
        whole = node.level == "chapter" or any(q.get("part") == "assessment" for q in qs)  # an assessment: all of it
        qs = self._with_options(qs if whole else qs[:4] if diff == 1 else qs[:self.WORKSHEET_QS])
        keep = {k: self.state[k] for k in self.KEEP if k in self.state}
        lang = self._lang(node)
        self.state = {"mode": "lesson", "phase": "teaching", "node_id": node.id, "plan_id": plan.id,
                      "persona": plan.persona, "q_index": 0, "attempts": 0, "questions": qs, "correct": 0,
                      "difficulty": diff, "worksheet": True, "lang": lang, "status": progress.status,
                      "gentle": self._acc()["small_steps"], **keep}
        op = self._begin_history(node, "worksheet", assessment=whole)
        if op:
            self.say(op["say"], "encouraging", support="revise")
        say = lead or phrases.text(lang, "worksheet_go", title=node.title)
        self.out.append({"type": "lesson_update", "session_id": self.session.id, "node_id": node.id, "title": node.title, "where": self._where(node),
                         "plan_id": plan.id, "plan_generator": plan.generator, "questions": len(qs), "worksheet": True,
                         "objectives": (plan.content or {}).get("learning_objectives", []), "step": "worksheet"})
        if self.state.get("teach"):
            step = {"kind": "worksheet", "title": f"{phrases.text(lang, 'worksheet_title')}: {node.title}",
                    "lines": [phrases.text(lang, "worksheet_line", n=len(qs), title=node.title)], "say": say,
                    "picture": self._lesson_picture(node), "highlight": []}
            stages.to(self.state, stages.LOADING_CURRICULUM, "worksheet")
            self.state.update(steps=checks.attach([step], lang), step=0, steps_by="worksheet", greeted_step=True, image=None)
            self._show_step()  # then the board asks for the next step: the first question
        else:
            self.state["phase"] = "awaiting_answer"
            self.say(say, "excited")
            self._ask()
        self._save()
        return self.out

    # -- the fun corner (fun.py): "What is this?" for a child with no curriculum assigned yet
    def _node(self):
        """The lesson being taught; for a fun corner game, a stand-in with its title."""
        if self.state.get("fun"):
            return SimpleNamespace(id=None, title=phrases.text(self.state.get("lang", "en"), "fun_title"),
                                   curriculum_id=None, objectives=[])
        return self.db.get(CurriculumNode, self.state["node_id"])

    def _fun_step(self, lang):
        return {"kind": "fun", "title": phrases.text(lang, "fun_title"), "lines": [phrases.text(lang, "fun_line")],
                "say": phrases.text(lang, "fun_go"), "picture": "star", "scene": ["star"], "highlight": []}  # not the answers

    def start_fun(self, lang=None, seed=None):
        """The picture game on the board: GAME_QS pictures, "What is this?", three names to tap or say. Only
        for a child with no curriculum (the orchestrator checks) and a client with the lesson board."""
        lang = languages.base(lang or self.reply_language()) or "en"
        for k in ("offer", "paused", "interrupted"):
            self.conv.pop(k, None)
        keep = {k: self.state[k] for k in self.KEEP if k in self.state}
        self.state = {"mode": "lesson", "phase": "teaching", "node_id": None, "fun": True, "lang": lang,
                      "q_index": 0, "attempts": 0, "questions": fun.questions(seed), "correct": 0, "difficulty": 1,
                      **keep}
        self.out.append({"type": "lesson_update", "session_id": self.session.id, "node_id": None,
                         "title": phrases.text(lang, "fun_title"), "questions": len(self.state["questions"]),
                         "fun": True, "step": "fun"})
        stages.to(self.state, stages.LOADING_CURRICULUM, "fun")
        self.state.update(steps=checks.attach([self._fun_step(lang)], lang), step=0, steps_by="fun", greeted_step=True,
                          image=None)
        self._show_step()
        self._save()
        return self.out

    def _show_step(self):
        """One step: explain one small idea, ask ONE question about it, then wait for the child (stages.py).
        The screen is told not to move on by itself (auto_next false); only the child's answer, "next" or a tap
        moves the lesson on (TeacherEngine.teach refuses the screen's automatic "next" while a question waits)."""
        i, steps = self.state["step"], self.state["steps"]
        node = self._node()
        lang = self.state.get("lang", "en")
        stages.to(self.state, stages.EXPLAINING_CONCEPT, f"step {i + 1}")
        msg = lesson_board.show_message(self.session.id, node, steps, i, lang, self.state.get("image"))
        st = steps[i]
        chk = st.get("check")
        self.out.append(msg)
        for k in ("check_help", "check_say_back", "check_nudged"):
            self.state.pop(k, None)
        say = st["say"]
        if i == 0 and not self.state.get("greeted_step"):
            say = lesson_board.phrase(lang, "hello", name=self.student.display_name) + " " + say
            self.state["greeted_step"] = True
        opening = self.state.pop("opening", None)  # _adapt_start: "we'll go slowly" / "no help this time"
        if opening:
            say = f"{opening} {say}"
        if self._acc()["describe_board"]:  # accessibility (vision): what is written on the board, said aloud
            unsaid = [str(l).strip() for l in st.get("lines") or []
                      if str(l).strip() and str(l).strip().lower() not in say.lower()]
            if unsaid:
                say = f"{say} {self._p('on_board', x='; '.join(unsaid))}"
        if chk:
            stages.to(self.state, stages.ASKING_QUESTION, "check")
            say = f"{say} {chk['question']}"
            opts = self._check_options(chk, steps)
            if opts:  # accessibility: answer buttons under the step's question
                msg["check"]["options"] = opts
                if self._acc()["read_options"]:
                    say = f"{say} {self._choices_said(opts)}"
        extra = {"support": self.state.pop("opening_support")} if self.state.get("opening_support") else {}
        self.say(say, lesson_board.EMOTION.get(st["kind"], "speaking"), self.state.get("steps_by", "offline"),
                 teach_step=i + 1, waiting_for_student=bool(chk), **extra)
        stages.to(self.state, stages.WAITING_FOR_STUDENT, "step shown")

    # -- the step's question: the child's reply (checks.py)
    def _check(self):
        if self.state.get("mode") != "lesson" or self.state.get("phase") != "teaching" or not self.state.get("steps"):
            return None
        return self.state["steps"][self.state["step"]].get("check")

    def _advance(self):
        stages.to(self.state, stages.ADVANCING_STEP, "next step")
        st = self.state
        st["step"] += 1
        if st["step"] >= len(st["steps"]):
            st["step"] = len(st["steps"]) - 1
            self._begin_quiz()
        else:
            self._show_step()

    def _check_reply(self, text, lang):
        """The child answered (or did not know) the step's question. Correct: praise, why, and the next step.
        Wrong or "I don't know": the same idea again with a clue, then a choice, then Mab Cat says it and the
        child says it back — the step is never skipped because the child could not answer."""
        chk = self._check()
        st_lang = self.state.get("lang", "en")
        from ..conversation import intents
        self.conv.pop("interrupted", None)  # the child is talking with us again: back on this step's question
        if self.state.get("check_say_back"):  # the child says back the word we worked out together
            self.say(self._p("check_said_back"), "happy")
            return self._advance()
        asking = (text.endswith("?") or QUESTION_START.match(text)) and not DONT_KNOW.search(text)
        if asking:  # a question of their own: answer it, then back to the same step and its question
            self.chat(text, lang)
            back = (lesson_board.phrase(st_lang, "go_on") + " " + chk["question"] if chk["kind"] == "ready"
                    else self._p("back_to_question", q=chk["question"]))
            self.say(back, "encouraging", kind="teacher_response", waiting_for_student=True)
            return
        if chk["kind"] == "ready":
            if DONT_KNOW.search(text):  # unsure / "help me": the step again in smaller pieces, at once
                return self.smaller_steps()
            if intents.NO.search(text) or re.search(r"\b(wait|not yet|later)\b", text, re.I):
                self.say(self._p("check_not_ready"), "happy", waiting_for_student=True)
                return
            return self._advance()
        if DONT_KNOW.search(text) or _nothing(text, chk.get("answer")):
            if not self.state.get("check_help"):  # first "I don't know" / "help me": smaller pieces, not a clue
                return self.smaller_steps()
            stages.to(self.state, stages.RE_EXPLAINING, "dont know")
            return self._check_help(self._p("dont_know"), "dont_know")
        stages.to(self.state, stages.EVALUATING_ANSWER, chk["kind"])
        verdict = checks.judge(chk, text)
        if verdict == "wrong" and means_dont_know(text, chk.get("question")):  # said another way: not a wrong answer
            stages.to(self.state, stages.RE_EXPLAINING, "dont know (meaning)")
            if not self.state.get("check_help"):
                return self.smaller_steps()
            return self._check_help(self._p("dont_know"), "dont_know")
        node_id = self.state.get("node_id")
        if node_id and chk["kind"] not in ("recall",):
            student_engine.record_attempt(self.db, self.session, self.student, node_id, chk["question"], text,
                                          chk.get("answer", ""), 1.0 if verdict == "correct" else 0.5 if verdict == "partial" else 0.0,
                                          verdict == "correct", "check", mastery=False)
        if verdict == "correct":
            if chk["kind"] == "recall":
                self.say(self._p("check_any"), "happy")
            else:
                why = chk.get("line") or chk.get("question")
                if self._acc()["key_points"] and chk.get("line"):  # accessibility (learning): the key point again
                    tail = self._p("key_point", x=chk["line"])
                else:
                    tail = self._p("check_why", line=why) if chk["kind"] in ("cloze", "term") else ""
                self.say(self._p("praise") + " " + tail, "happy")
            return self._advance()
        if verdict == "partial":
            stages.to(self.state, stages.RE_EXPLAINING, "partial")
            return self._check_help(self._p("check_partial", line=""), "partial")
        stages.to(self.state, stages.RE_EXPLAINING, "wrong")
        return self._check_help(self._p("try_again"), "wrong")

    # -- accessibility (teaching/accessibility.py): set by the child's parent or teacher
    def _acc(self):
        return accessibility.effective(self.student)

    def _with_options(self, qs):
        """Answer buttons on every question for a child who answers by tapping (or listens to the choices)."""
        acc = self._acc()
        if not (acc["tap_answers"] or acc["read_options"]):
            return qs
        answers = [q.get("expected_answer") for q in qs]
        out = []
        for q in qs:
            if not q.get("options") and q.get("expected_answer"):
                opts = accessibility.options_for(q, answers)
                q = {**q, "options": opts} if opts else q
            out.append(q)
        return out

    def _check_options(self, chk, steps):
        acc = self._acc()
        if not (acc["tap_answers"] or acc["read_options"]):
            return None
        lang = self.state.get("lang", "en")
        if chk["kind"] == "ready":
            return [phrases.text(lang, "opt_yes"), phrases.text(lang, "opt_not_yet")]
        if chk["kind"] == "recall" or not chk.get("answer"):
            return None
        others = [(s.get("check") or {}).get("answer") for s in steps]
        opts = accessibility.options_for({"answer": chk["answer"]}, others) or [chk["answer"]]
        return opts + [phrases.text(lang, "opt_dont_know")]

    def _choices_said(self, opts):
        lang = self.state.get("lang", "en")
        words = [str(o) for o in opts]
        joined = words[0] if len(words) == 1 else ", ".join(words[:-1]) + f" {phrases.text(lang, 'or_word')} {words[-1]}"
        return phrases.text(lang, "is_it", x=joined)

    def _noted(self, kind):
        """Mab Cat helped on this lesson (teaching/mastery.py counts hints and explaining again)."""
        if self.state.get("node_id") and not self.state.get("fun"):
            p = student_engine.note_help(self.db, self.student, self.state["node_id"], kind)
            self.state["status"] = p.status

    def _adapt_start(self):
        """How the lesson begins follows how it went before (teaching/mastery.py): stuck last time -> slowly, with
        a worked example before any hint and fewer questions (difficulty 1); mastered -> a challenge, no help offered
        first."""
        st = self.state.get("status")
        line = self._p("gentle_start") if st == mastery.NEEDS_HELP else \
            self._p("mastered_start") if st == mastery.MASTERED else None
        if not line:
            return
        self.state["gentle"] = bool(self.state.get("gentle")) or st == mastery.NEEDS_HELP  # an example before any hint
        if self.state.get("teach"):  # said with the first step, so the board and the words still come together
            self.state["opening"] = line
            if st == mastery.NEEDS_HELP:
                self.state["opening_support"] = "gentle"
        else:
            self.say(line, "encouraging" if st == mastery.NEEDS_HELP else "excited",
                     **({"support": "gentle"} if st == mastery.NEEDS_HELP else {}))

    def _helped(self):
        """This question already had a try or a hint: a right answer now is not one "without help"."""
        return self.state.get("attempts", 0) > 1 or bool(self.state.get("hints"))

    def _check_help(self, lead, why):
        chk = self._check()
        level = self.state.get("check_help", 0) + 1
        self.state["check_help"] = level
        self.state["reteach"] = self.state.get("reteach", 0) + 1
        self._noted("reteach")
        if level >= 2:
            stages.to(self.state, stages.GUIDED_PRACTICE, why)
        said, _line, say_back = checks.help_ladder(chk, level, self.state.get("lang", "en"))
        if say_back and self._acc()["no_repeat_after"] and chk.get("line"):
            # accessibility (speech): no "say it after me"; she says the sentence and the lesson goes on
            self.say(f"{lead} {self._p('key_point', x=chk['line'])} {self._p('well_tried')}".strip(), "encouraging",
                     support="reteach")
            stages.to(self.state, stages.WAITING_FOR_STUDENT, "told, no repeat")
            return self._advance()
        if say_back:
            self.state["check_say_back"] = True
        stages.to(self.state, stages.ASKING_QUESTION, "help")
        self.say(f"{lead} {said}".strip(), "encouraging", support="reteach", waiting_for_student=True)
        self.out.append(expression("listening"))

    def settle_stage(self):
        """After every turn: where the conversation is now (a lesson waiting for the child, paused, or done)."""
        st = self.state
        was = st.get("stage")
        out = self._settle(st)
        if was == stages.PAUSED and out != stages.PAUSED:
            hlog.event(self.db, self.session, "SESSION_RESUMED", st.get("node_id"))
        return out

    def _settle(self, st):
        if self.conv.get("paused"):
            if st.get("stage") != stages.PAUSED:
                hlog.event(self.db, self.session, "SESSION_PAUSED", st.get("node_id"))
            stages.to(st, stages.PAUSED, "paused")
        elif st.get("mode") == "lesson" and st.get("phase") in ("teaching", "awaiting_answer"):
            if st.get("stage") != stages.WAITING_FOR_STUDENT:
                if not stages.allowed(st.get("stage"), stages.WAITING_FOR_STUDENT):
                    stages.to(st, stages.ASKING_QUESTION, "settle")
                stages.to(st, stages.WAITING_FOR_STUDENT, "settle")
        elif st.get("stage") not in (None, stages.GREETING, stages.LESSON_SELECTION, stages.LESSON_COMPLETED):
            stages.to(st, stages.LESSON_COMPLETED, "lesson over")
        return st.get("stage")

    def _following_lesson(self, node):
        """The lesson after this one in its curriculum (None at the end)."""
        order = service.leaf_nodes_in_order(self.db, node.curriculum_id)
        ids = [n.id for n in order]
        if node.id in ids and ids.index(node.id) + 1 < len(ids):
            n = order[ids.index(node.id) + 1]
            return {"node_id": n.id, "title": n.title, "curriculum_id": n.curriculum_id}
        return None

    def teach(self, action, step=None, auto=False):
        """teach_next / teach_back / teach_repeat / teach_close from the board (or the child's words).
        `step` is the step the screen shows: a late "next" for a step already left is ignored.
        `auto`: the screen's timer moved on by itself. Ignored while the lesson waits (the child said "wait",
        or talked over Mab Cat and has not said "continue" yet); a tap or a spoken command always counts."""
        st = self.state
        conv = self.conv
        if auto and (conv.get("paused") or conv.get("interrupted") or (conv.get("offer") or {}).get("kind") == "continue"):
            self.out.append({"type": "teach_held", "session_id": self.session.id, "step": (st.get("step") or 0) + 1,
                             "reason": "paused" if conv.get("paused") else "interrupted"})
            return self.out
        if not auto:
            for k in ("paused", "interrupted"):
                conv.pop(k, None)
            if (conv.get("offer") or {}).get("kind") == "continue":
                conv.pop("offer", None)
        after = st.get("after")
        if st.get("mode") != "lesson":
            if after and action == "next" and after.get("next"):
                return self.start_lesson(after["next"]["node_id"], bool(after.get("course")))
            if action == "close" and after:
                self.state.pop("after", None)
                self.out.append({"type": "teach_close", "session_id": self.session.id, "reason": "closed"})
                self._save()
            return self.out
        if action == "close":
            return self._close_lesson()
        if st.get("phase") != "teaching":
            return self.out  # quiz time: answers move the lesson on
        if step is not None and str(step).isdigit() and int(step) != st["step"] + 1:
            return self.out
        if action == "next" and auto and self._check():  # a question waits: only the child moves the lesson on
            self.out.append({"type": "teach_held", "session_id": self.session.id, "step": st["step"] + 1,
                             "reason": "waiting_for_student"})
            return self.out
        if action == "next":
            hlog.event(self.db, self.session, "TEACHING_STEP_COMPLETED", st.get("node_id"), step=st["step"] + 1)
            self._advance()
        elif action == "back":
            st["step"] = max(0, st["step"] - 1)
            self._show_step()
        elif action == "repeat":
            self._show_step()
        self._save()
        return self.out

    # -- the child taps the picture or draws on it (scenes.py)
    MAX_STROKES, MAX_POINTS = 60, 4000

    def _on_step(self, step):
        st = self.state
        if st.get("mode") != "lesson" or st.get("phase") != "teaching" or not st.get("steps"):
            return None
        if step is not None and str(step).isdigit() and int(step) != st["step"] + 1:
            return None  # a tap on a step already left
        return st["steps"][st["step"]]

    def _mark(self, correct, auto_next, part=None):
        self.out.append({"type": "teach_mark", "session_id": self.session.id, "step": self.state["step"] + 1,
                         "correct": correct, "auto_next": auto_next, **({"part": part} if part else {})})

    def teach_tap(self, part, step=None):
        """A part of the step's picture was tapped: name it (and read the step's sentence about it), or, on a
        "find it" step, mark the answer."""
        cur = self._on_step(step)
        part = str(part or "")[:40]
        if not cur or part not in scenes.pictures.PICTURES:
            return self.out
        lang = self.state.get("lang", "en")
        if cur.get("find"):
            target = cur["find"]
            x = scenes.name(target, lang)
            if part == target:
                self.state.pop("find_misses", None)
                self._mark(True, True, part)
                self.say(scenes.phrase(lang, "find_yes", x=x), "excited")
            else:
                misses = self.state["find_misses"] = self.state.get("find_misses", 0) + 1
                if misses >= 2:  # show it, and go on
                    self.state.pop("find_misses", None)
                    self._mark(False, True, target)
                    self.say(scenes.phrase(lang, "find_show", x=x), "encouraging")
                else:
                    self._mark(False, False, part)
                    self.say(scenes.phrase(lang, "find_no", y=scenes.name(part, lang) or part), "encouraging")
            self.db.add(Turn(session_id=self.session.id, role="student", text=f"(tapped {part})",
                             meta={"kind": "find", "part": part, "target": target}))
        elif not cur.get("draw"):
            self.say(scenes.tap_reply(cur, part, lang), "happy")
        self._save()
        return self.out

    def teach_drawing(self, strokes, step=None):
        """The child's drawing for a "draw it" step: points in the picture's 100 x 100 box, kept with the
        session's turns so parents and teachers can see it."""
        cur = self._on_step(step)
        if not cur or not cur.get("draw"):
            return self.out
        lang = self.state.get("lang", "en")
        clean, total = [], 0
        for stroke in (strokes if isinstance(strokes, list) else [])[:self.MAX_STROKES]:
            pts = stroke.get("pts") if isinstance(stroke, dict) else stroke
            if not isinstance(pts, list):
                continue
            nums = [max(0.0, min(100.0, round(float(v), 1))) for v in pts[:2 * (self.MAX_POINTS - total)]
                    if isinstance(v, (int, float))]
            nums = nums[:len(nums) // 2 * 2]
            if len(nums) >= 2:
                color = stroke.get("color") if isinstance(stroke, dict) else None
                ok = isinstance(color, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", color)
                clean.append({"pts": nums, **({"color": color} if ok else {})})
                total += len(nums) // 2
        if not clean:
            self._mark(False, False)
            self.say(scenes.phrase(lang, "draw_empty"), "encouraging")
            return self.out
        self.db.add(Turn(session_id=self.session.id, role="student", text=f"(drew a {cur['draw']})",
                         meta={"kind": "drawing", "of": cur["draw"], "strokes": clean, "points": total}))
        self._mark(True, True)
        self.say(scenes.phrase(lang, "draw_yes"), "excited")
        self._save()
        return self.out

    def _begin_quiz(self):
        lang = self.state.get("lang", "en")
        if self.state.get("questions"):
            self.state["phase"] = "awaiting_answer"
            if not (self.state.get("worksheet") or self.state.get("fun")):
                self.say(lesson_board.phrase(lang, "quiz_say"), "excited")
            self._ask()
        else:
            self.state["phase"] = "done"
            self._finish_lesson()

    def _close_lesson(self):
        self.session.completion_status = "stopped"
        hlog.decision(self.db, self.session, "stop_lesson", "the child or the teacher stopped the lesson",
                      self.state.get("stage"), stages.LESSON_COMPLETED, self.state.get("node_id"))
        self.out.append({"type": "teach_close", "session_id": self.session.id, "reason": "stopped"})
        self.say(lesson_board.phrase(self.state.get("lang", "en"), "stopped"), "happy")
        self.state = {"mode": "chat", **{k: self.state[k] for k in self.KEEP if k in self.state}}
        self._save()
        return self.out

    def _ask(self, announce=True):
        stages.to(self.state, stages.ASKING_QUESTION, "quiz")
        q = self.state["questions"][self.state["q_index"]]
        n, total = self.state["q_index"] + 1, len(self.state["questions"])
        text = self._question_text(q)
        self.out.append(expression("thinking"))
        msg = self._quiz_msg(q, text)
        if q.get("options") and self._acc()["read_options"] and not q.get("fun"):
            msg["text"] = f"{text} {self._choices_said(q['options'])}"  # said aloud; the buttons stay the same
        if not announce:
            msg["repeat"] = True
            msg["silent"] = True  # already said by the line before it
        self.out.append(msg)
        if announce:
            self.db.add(Turn(session_id=self.session.id, role="teacher", text=text, message_type="speech",
                             topic_id=self.state.get("node_id"), teaching_state=stages.ASKING_QUESTION,
                             meta={"kind": "quiz_question", "problem_id": q.get("problem_id")}))
            self.state["q_hints"] = 0
            hlog.event(self.db, self.session, "QUESTION_ASKED", self.state.get("node_id"), q.get("problem_id"),
                       index=n, total=total, part=q.get("part"))
        self.out.append(expression("listening"))
        stages.to(self.state, stages.WAITING_FOR_STUDENT, "quiz")

    def _quiz_msg(self, q, text):
        n, total = self.state["q_index"] + 1, len(self.state["questions"])
        msg = {"type": "quiz_question", "session_id": self.session.id, "question_index": n, "total": total,
               "text": text, "input": "voice_or_touch", "options": q.get("options") or None}
        if q.get("problem_id"):  # which curriculum problem this is (never its answer)
            msg.update(problem_id=q["problem_id"], part=q.get("part"), topic_id=q.get("topic_id"),
                       chapter_id=q.get("chapter_id"), curriculum_id=q.get("curriculum_id"))
        if self.state.get("teach"):
            msg["picture"] = fun.picture(q, self.state.get("lang", "en")) if q.get("fun") else self._question_picture(text)
        return msg

    def _question_picture(self, text):
        """A moving picture for the question: the drawings its words name, else the lesson's own. Never the
        answer's words (the picture would give it away)."""
        lang = self.state.get("lang", "en")
        node = self._node()
        named = scenes._named(text)
        st = {"kind": "quiz", "title": text, "lines": [], "say": "", "picture": None if named else self._lesson_picture(node)}
        return scenes.for_step(st, lang)

    def _help(self, kind, lines, highlight=(), picture=None, your_turn=None):
        """Help under the question on the board (quiz_help): a hint, the lesson's own step with its picture,
        or the answer worked out together. The question stays the same."""
        if not self.state.get("teach") or self.state.get("phase") != "awaiting_answer":
            return
        q = self.state["questions"][self.state["q_index"]]
        lang = self.state.get("lang", "en")
        msg = {"type": "quiz_help", "session_id": self.session.id, "question_index": self.state["q_index"] + 1,
               "kind": kind, "title": phrases.text(lang, "help_" + kind), "lines": [x for x in lines if x][:rough.MAX_LINES],
               "highlight": list(highlight), "text": self._question_text(q)}
        if picture:
            msg["picture"] = picture
        if your_turn:  # the rough sheet ends with the child's own question, theirs to do
            msg["your_turn"] = your_turn
            msg["note"] = phrases.text(lang, "rough_your_turn")
        self.out.append(msg)

    def _teaching_step(self, q):
        """The lesson's own board step that teaches what the question asks (most words in common), else its
        first explanation step."""
        steps = [s for s in self.state.get("steps") or [] if s.get("kind") in ("explain", "words", "example", "recap", "activity")]
        if not steps:
            node = self.db.get(CurriculumNode, self.state["node_id"])
            plan = self.db.get(LessonPlan, self.state.get("plan_id")) if self.state.get("plan_id") else None
            if not plan:
                return None
            cur = self.db.get(Curriculum, node.curriculum_id)
            all_steps, _, _ = lesson_board.steps_for(plan, node, self._persona(), self.state.get("lang", "en"),
                                                     cur.grade if cur else "", cur.language if cur else None, use_llm=False)
            steps = [s for s in all_steps if s.get("kind") in ("explain", "words", "example", "recap", "activity")]
        if not steps:
            return None
        want = {w for w in re.findall(r"\w+", f"{q.get('question', '')} {q.get('expected_answer', '')}".lower()) if len(w) > 2}
        score = lambda s: len(want & {w for w in re.findall(r"\w+", scenes.step_text(s).lower()) if len(w) > 2})  # noqa: E731
        best = max(steps, key=lambda s: (score(s), s.get("kind") == "explain"))
        return best if score(best) else next((s for s in steps if s.get("kind") == "explain"), steps[0])

    def _next_question(self):
        stages.to(self.state, stages.ADVANCING_STEP, "next question")
        self.state["q_index"] += 1
        self.state["attempts"] = 0
        self.state.pop("hints", None)
        self.state.pop("say_back", None)
        self.state.pop("help_i", None)
        self.state.pop("walk", None)
        if self.state["q_index"] < len(self.state["questions"]):
            self._ask()
            return
        self.state["phase"] = "done"
        self._finish_lesson()

    def _finish_fun(self):
        lang = self.state.get("lang", "en")
        total, right = len(self.state["questions"]), self.state["correct"]
        node = self._node()
        if self.state.get("teach"):
            done = lesson_board.done_message(self.session.id, node, len(self.state.get("steps") or [1]), right, total, lang)
            done["lines"][-1] = phrases.text(lang, "fun_which")  # not "you finished all the lessons"
            self.out.append({**done, "fun": True})
        self.state = {"mode": "chat", **{k: self.state[k] for k in self.KEEP if k in self.state}}
        self.conv["offer"] = {"kind": "fun", "at": time.time()}  # "again, or some sums?"
        self.say(phrases.text(lang, "fun_done", right=right, total=total), "excited", kind="teacher_response",
                 lesson_complete=True, offer="fun", mode="fun", in_curriculum=False)
        self.out.append({"type": "lesson_update", "session_id": self.session.id, "node_id": None, "step": "completed",
                         "fun": True, "score": f"{right}/{total}"})

    def _finish_lesson(self):
        stages.to(self.state, stages.LESSON_COMPLETED, "finished")
        if self.state.get("fun"):
            return self._finish_fun()
        self.state["mode"] = "chat"
        total, right = len(self.state["questions"]), self.state["correct"]
        node = self.db.get(CurriculumNode, self.state["node_id"])
        lang = self.state.get("lang", "en")
        cheer = "You're a superstar!" if right == total else "You worked really hard today!" if right else \
            "Learning takes practice — we'll try again soon!"
        board = self.state.get("teach") and "steps" in self.state
        worksheet = bool(self.state.get("worksheet"))
        if not worksheet:  # gone through to the end: the next chapter is not held up by it (student_engine.next_node)
            student_engine.mark_finished(self.db, self.student, node.id)
        assessed = worksheet and any(q.get("part") == "assessment" for q in self.state["questions"])
        hlog.event(self.db, self.session, "ASSESSMENT_COMPLETED" if assessed else "TOPIC_COMPLETED", node.id,
                   right=right, total=total)
        self.session.completion_status = "completed"
        following = (student_engine.next_node(self.db, self.student) if worksheet else self._following_lesson(node)) if board else None
        if following:
            following = {"node_id": following["node_id"], "title": following["title"],
                         "curriculum_id": following.get("curriculum_id")}
        text = (phrases.text(lang, "worksheet_done", title=node.title) + " " if worksheet else f"We finished {node.title}! ") + (f"You got {right} out of {total}. {cheer}" if total else "")
        if board and following:
            text += " " + lesson_board.phrase(lang, "next_say", x=following["title"])
        if board:
            course = bool(self.state.get("course"))
            self.out.append(lesson_board.done_message(self.session.id, node, len(self.state["steps"]), right, total, lang,
                                                      following, auto=False))  # the child says "next": never on by itself
            self.state = {"mode": "chat", "after": {"next": following, "course": course},
                          **{k: self.state[k] for k in self.KEEP if k in self.state}}
        self.say(text.strip(), "excited", kind="teacher_response", lesson_complete=True)
        nxt = student_engine.next_node(self.db, self.student)
        self.out.append({"type": "lesson_update", "session_id": self.session.id, "node_id": node.id, "step": "completed",
                         "score": f"{right}/{total}", "next": following or nxt,
                         "revision": student_engine.revision_list(self.db, self.student)})

    def _hint(self, q, evaluation, more=False):
        if q.get("fun"):
            return fun.hint(q, self.state.get("lang", "en"))
        if evaluation.get("hint"):
            return evaluation["hint"]
        exp = q.get("expected_answer", "")
        words = exp.split()
        if len(words) > 3 or (more and len(words) > 1):
            n = max(2, len(words) // (2 if more else 3)) if len(words) > 3 else 1
            return self._p("hint_starts", start=" ".join(words[:n]) + "…")
        return self._p("hint_default")

    # -- answers: Mab Cat does not tell the answer. One help per try, the child taking their time:
    # a hint; a small example from the curriculum worked on her rough sheet; the lesson's own step again and an
    # easier question; finishing it together (the child does the last step); only then the answer, said together.
    SCAFFOLD = ("hint", "example", "guided", "explain", "together")  # guided: worked out together, step by step
    FUN_HELP = ("hint", "guided", "together")

    def _affect(self):
        """The learning state from the camera, or None (no camera, no consent, a fault, or no fresh reading).
        Only ever makes the help gentler; it never changes what is right or the curriculum. The state's name is
        not kept in history: a decision records only that the camera made the help gentler (camera_gentler)."""
        try:
            from ..vision import state as vstate
            return vstate.current(self.session.id)
        except Exception:  # noqa: BLE001
            return None

    def _pick_help(self, q, dont_know=False):
        """The next help for this question: (kind, rough sheet or None). Skips a rough sheet when the curriculum
        has no example for it, and "finish it together" when there is nothing to leave for the child. "I don't
        know" skips the hint: straight to the small example on the rough sheet (a fun game keeps its clue)."""
        order = self.FUN_HELP if q.get("fun") else self.SCAFFOLD
        i = self.state.get("help_i", 0)
        # "I don't know", or a lesson begun stuck (NEEDS_HELP, _adapt_start): no bare hint, a worked example first
        # the camera reads the child as confused or frustrated (vision/state.py; None without a fresh reading):
        # the same gentler path, never said out loud
        skip_hint = (dont_know or self.state.get("gentle") or self._affect() in ("confused", "frustrated")) \
            and not q.get("fun")
        while i < len(order):
            kind, ex = order[i], None
            i += 1
            if kind == "hint" and skip_hint:
                continue
            if kind == "example":
                ex = self._rough_example(q)
                if not ex:
                    continue
            if kind == "guided" and not (self._guided_lines(q) if q.get("fun") else self._walk_plan(q)):
                continue
            self.state["help_i"] = i
            return kind, ex
        self.state["help_i"] = len(order)
        return "together", None

    def _sums_in_curricula(self):
        """The sums in the student's assigned curricula, this lesson's curriculum first."""
        from ..board import math_practice
        cids = self._curricula()
        if self.session.curriculum_id in cids:
            cids = [self.session.curriculum_id] + [c for c in cids if c != self.session.curriculum_id]
        return math_practice.curriculum_problems([n for cid in cids for n in service.leaf_nodes_in_order(self.db, cid)])

    def _rough_example(self, q):
        """A small example from the curriculum for the rough sheet (rough.py), in the child's language."""
        from ..board import math_practice
        if q.get("fun"):
            return None
        lang = self.state.get("lang") or self.reply_language()
        prob = math_practice.parse_problem(q.get("question", ""))
        if prob:
            return rough.math_example(prob, self._sums_in_curricula(), lang)
        node = self.db.get(CurriculumNode, self.state["node_id"]) if self.state.get("node_id") else None
        ex = rough.book_example(node, q, lang) if node else None
        if ex:
            lines = [self._translated(x) for x in ex["lines"]]
            if lines != ex["lines"]:
                ex.update(lines=lines, say=f"{phrases.text(lang, 'rough_lesson')} {' '.join(lines)} "
                                           f"{phrases.text(lang, 'rough_your_turn')}")
            ex["your_turn"] = self._question_text(q)
        return ex

    def _translated(self, text):
        """Curriculum text in the conversation language (the model translates it once; kept), else as written."""
        lang = self.state.get("lang") or self.reply_language()
        cur = self.db.get(Curriculum, self.session.curriculum_id) if self.session.curriculum_id else None
        if not self.conv.get("language_set") or not cur or languages.base(cur.language) == languages.base(lang) \
                or not llm.available():
            return text
        cache = self.state.setdefault("tr_cache", {})
        key = f"{lang}:{text}"
        if key not in cache:
            try:
                name = (languages.LANGUAGES.get(lang) or {}).get("name", "English")
                data = llm.chat_json([{"role": "user", "content": f"Translate this for a child into {name}. Keep its "
                                       f"meaning exactly. Return JSON {{\"text\": str}}\n{text}"}])
                cache[key] = str(data.get("text") or "").strip() or text
            except llm.LLMUnavailable:
                return text
        return cache[key]

    def _guided_lines(self, q):
        """(lines, what to finish) for doing it together: the child's own sum worked up to its last step, or
        the answer with its end left blank ("Sunlight, water and ___")."""
        from ..board import math_practice
        lang = self.state.get("lang") or self.reply_language()
        if q.get("fun"):
            pat = fun.pattern(q.get("expected_answer"))
            return ([pat], pat) if pat else None
        prob = math_practice.parse_problem(q.get("question", ""))
        if prob:
            w = rough.worked(*prob, lang, hide=True)
            return (w[0], w[0][-1].replace("?", "…")) if w else None
        b = rough.blanks(q.get("expected_answer"))
        return ([b], b.replace("___", "…")) if b else None

    # -- worked out together, one small step at a time (rough.walk for a sum, rough.text_walk for a word answer)
    def _walk_plan(self, q):
        """The steps to work this question out with the child, from its own sum or the curriculum's answer."""
        from ..board import math_practice
        lang = self.state.get("lang") or self.reply_language()
        prob = math_practice.parse_problem(q.get("question", ""))
        if prob:
            w = rough.walk(*prob, lang)
            if w:
                return {**w, "math": True}
        return rough.text_walk(q.get("expected_answer"), lang, q.get("question", ""))

    def _walk_paper(self, q, lines, ask=None, turn=None):
        """The paper on the board (quiz_help kind "walk"): lines before new_from are already written."""
        if not self.state.get("teach") or self.state.get("phase") != "awaiting_answer":
            return
        w = self.state.get("walk") or {}
        shown = w.get("shown") or []
        new_from = next((i for i, (x, y) in enumerate(zip(lines, shown)) if x != y), min(len(lines), len(shown)))
        if w:
            w["shown"] = list(lines)
        lang = self.state.get("lang", "en")
        msg = {"type": "quiz_help", "session_id": self.session.id, "question_index": self.state["q_index"] + 1,
               "kind": "walk", "title": phrases.text(lang, "help_walk"), "lines": list(lines)[:rough.MAX_LINES],
               "highlight": [], "text": self._question_text(q), "walk": True, "new_from": new_from}
        if ask:
            msg["ask"] = ask
        if turn:
            msg["your_turn"] = turn
        self.out.append(msg)

    def _walk_start(self, q, lead, engine="offline"):
        w = self._walk_plan(q)
        if not w:
            return self._together(q)
        self.state["walk"] = {"steps": w["steps"], "done": w["done"], "i": 0, "miss": 0, "math": bool(w.get("math")),
                              "shown": []}
        step = w["steps"][0]
        self._walk_paper(q, step["lines"], step["q"], step.get("turn"))  # the paper first, then Mab Cat says it
        self.say(f"{lead} {w['intro']} {step['q']}", "encouraging", engine, support="walk")
        self.out.append(expression("listening"))

    def _walk_answer(self, q, text):
        """One small step: right -> the next; wrong -> think again; wrong twice -> Mab Cat fills that step in. The
        last step (the whole answer) is the child's: stuck there too, it is said together."""
        from ..board import math_practice
        w = self.state["walk"]
        step = w["steps"][w["i"]]
        last = w["i"] == len(w["steps"]) - 1
        if DONT_KNOW.search(text):
            right = False
        elif w["math"]:
            right = math_practice.read_reply(text)["answer"] == step["want"]
        elif step.get("whole"):
            right = rough.part_said(text, step["want"]) or \
                evaluate_offline(text, q.get("expected_answer", ""), q["question"])["correct"]
        else:
            right = rough.part_said(text, step["want"])
        if right and last:  # finished by the child, with help: practised, not mastered
            self._walk_paper(q, w["done"])
            student_engine.record_attempt(self.db, self.session, self.student, self.state["node_id"], q["question"], text,
                                          q.get("expected_answer", ""), 0.5, False, "worked-together", helped=True)
            self.say(f"{self._p('walk_yes', n=step['want'])} {self._p('walk_done')}", "happy", support="walk")
            self._next_question()
            return
        if right:
            lead = self._p("walk_yes", n=step["want"])
        else:
            w["miss"] += 1
            if w["miss"] < 2:
                self.say(f"{self._p('walk_try')} {step['q']}", "encouraging", support="walk")
                self.out.append(expression("listening"))
                return
            if last:
                self.state.pop("walk", None)
                return self._together(q)
            lead = self._p("walk_tell", n=step["want"])
        w["i"] += 1
        w["miss"] = 0
        nxt = w["steps"][w["i"]]
        self._walk_paper(q, nxt["lines"], nxt["q"], nxt.get("turn"))
        self.say(f"{lead} {nxt['q']}", "happy" if right else "encouraging", support="walk")
        self.out.append(expression("listening"))

    def _guided(self, q, lead):
        lines, start = self._guided_lines(q)
        self.say(f"{lead} {self._p('guided_say', start=start)}", "encouraging", support="guided")
        self._help("guided", lines)
        self.out.append(expression("listening"))

    def answer(self, text, language=None):
        stages.to(self.state, stages.PROCESSING_STUDENT_INPUT, "answer")
        stages.to(self.state, stages.EVALUATING_ANSWER, "answer")
        q = self.state["questions"][self.state["q_index"]]
        from ..conversation import intents
        if intents.thinking(text):  # "let me think", "umm" (typed or said): not a try; Mab Cat waits
            self.say(self._p("thinking_ok"), "happy", support="wait")
            self.out.append(expression("listening"))
            return
        if self.state.get("say_back"):  # the child says the answer we worked out together
            return self._said_back(q, text)
        if self.state.get("walk"):  # working it out together: the answer to this small step
            return self._walk_answer(q, text)
        if q.get("fun"):
            return self._fun_answer(q, text)
        dont_know = bool(DONT_KNOW.search(text) or _nothing(text, q.get("expected_answer")))
        if not dont_know and llm.available() and not evaluate_offline(text, q.get("expected_answer", ""), q["question"])["correct"]:
            dont_know = means_dont_know(text, q["question"])  # "I have no clue what that is", in any words
        nid, pid = self.state["node_id"], q.get("problem_id")
        if dont_know:
            self.state["attempts"] += 1
            if self.state["attempts"] >= len(self.SCAFFOLD):  # a try (score 0): the lesson shows as started, not mastered
                student_engine.record_attempt(self.db, self.session, self.student, nid, q["question"],
                                              text, q.get("expected_answer", ""), 0.0, False, "dont_know",
                                              problem_id=pid, hint_count=self.state.get("q_hints", 0))
            kind, ex = self._pick_help(q, dont_know=True)
            hlog.event(self.db, self.session, "STUDENT_RESPONDED", nid, pid, dont_know=True)
            hlog.decision(self.db, self.session, f"help_{kind}", f"the child does not know yet (try {self.state['attempts']}): "
                          "a smaller piece of help, never the answer", stages.EVALUATING_ANSWER, stages.WAITING_FOR_STUDENT,
                          nid, {"attempts": self.state["attempts"], "hints": self.state.get("q_hints", 0),
                                "camera_gentler": self._affect() in ("confused", "frustrated")})
            return self._scaffold(q, {}, self._p("dont_know"), kind=kind, ex=ex)
        persona, engine = self._persona(), "offline"
        ev = math_eval.check(text, q.get("expected_answer", ""), q["question"])  # maths: never the model's guess
        if ev is None and llm.available():
            try:
                ev = evaluate_llm(q["question"], q.get("expected_answer", ""), text, self.student, persona,
                                  self.reply_language())
                engine = ev["evaluator"]
            except llm.LLMUnavailable as exc:
                log.warning("LLM evaluation failed: %s", exc)
        ev = ev or evaluate_offline(text, q.get("expected_answer", ""), q["question"])
        self.state["attempts"] += 1
        mis = None if ev["correct"] else math_eval.misconception(q["question"], text, q.get("expected_answer", ""))
        p = student_engine.record_attempt(self.db, self.session, self.student, nid, q["question"], text,
                                          q.get("expected_answer", ""), ev["score"], ev["correct"], ev["evaluator"],
                                          helped=self._helped(), problem_id=pid, misconception=mis and mis["kind"],
                                          hint_count=self.state.get("q_hints", 0))
        hlog.event(self.db, self.session, "STUDENT_RESPONDED", nid, pid, attempt=self.state["attempts"])
        hlog.event(self.db, self.session, "ANSWER_CORRECT" if ev["correct"] else "ANSWER_INCORRECT", nid, pid,
                   evaluator=ev["evaluator"], score=ev["score"])
        seen = None
        if mis:  # one wrong answer is a suspicion: the evidence and its confidence are kept (history/misconceptions)
            seen = hmis.note_wrong(self.db, self.student.id, nid, mis, pid, q["question"], text)
            hlog.event(self.db, self.session, "MISCONCEPTION_DETECTED", nid, pid, kind=mis["kind"],
                       evidence=seen.evidence, confidence=seen.confidence)
            ev = {**ev, "misconception": mis["label"], "hint": ev.get("hint") or mis["hint"]}
        elif ev["correct"]:
            hmis.note_right(self.db, self.student.id, nid)
        verdict = mastery.verdict(ev["score"], ev["correct"], mastery.rules_for(self.db, self.student))
        if p is not None:
            self.state["status"] = p.status
        kind, ex = (None, None) if ev["correct"] else self._pick_help(q)
        if seen is not None and seen.evidence >= 2 and kind == "hint":
            kind, ex = "explain", None  # the same mistake again: the topic's procedure again, simpler, then an easier question
        if not ev["correct"]:
            hlog.decision(self.db, self.session, f"help_{kind}",
                          f"wrong answer (try {self.state['attempts']})" + (f"; suspected misconception {mis['kind']} "
                          f"(seen {seen.evidence}x, confidence {seen.confidence})" if mis else ""),
                          stages.EVALUATING_ANSWER, stages.WAITING_FOR_STUDENT, nid,
                          {"correct": False, "attempts": self.state["attempts"], "hints": self.state.get("q_hints", 0),
                           "misconception": mis["kind"] if mis else None, "status": p.status if p is not None else None,
                           "camera_gentler": self._affect() in ("confused", "frustrated")})
        else:
            hlog.decision(self.db, self.session, "next_question", "right answer: go on in the curriculum order",
                          stages.EVALUATING_ANSWER, stages.ADVANCING_STEP, nid,
                          {"correct": True, "attempts": self.state["attempts"],
                           "status": p.status if p is not None else None})
        self.out.append({"type": "answer_evaluation", "session_id": self.session.id, "question_index": self.state["q_index"] + 1,
                         "score": ev["score"], "correct": ev["correct"], "verdict": verdict, "evaluator": ev["evaluator"],
                         "attempt": self.state["attempts"], "support": kind,
                         "mastery_status": p.status if p is not None else None})
        if ev["correct"]:
            self.state["correct"] += 1
            fb = ev.get("feedback") or self._p("praise") + (
                f" {q['expected_answer']}" if q.get("expected_answer") and ev["evaluator"] != "ungraded" else "")
            self.say(fb, "happy", engine)
            self._next_question()
            return
        if verdict == "partial":  # part of it is right: said so, then help with the rest (never "wrong")
            lead = ev.get("feedback") or self._p("check_partial", line="").strip()
        elif self._affect() == "frustrated":  # a kinder, slower start; the child is never told why
            lead = self._p("smaller_start")
        else:
            lead = ev.get("feedback") or self._p("try_again")
        self._scaffold(q, ev, lead, engine, kind, ex)

    def board_answered(self, index, answer, correct):
        """The lesson's sum was solved on the math board (websocket._lesson_sum_board): the board already
        praised or worked it out together; save it with this lesson and go on (index: the quiz question number,
        or "step:<n>" for a step's own question)."""
        if isinstance(index, str) and index.startswith("step:"):
            chk = self._check()
            if chk and int(index[5:]) == self.state["step"] + 1:
                stages.to(self.state, stages.PROCESSING_STUDENT_INPUT, "board")
                stages.to(self.state, stages.EVALUATING_ANSWER, "board")
                if self.state.get("node_id"):
                    student_engine.record_attempt(self.db, self.session, self.student, self.state["node_id"],
                                                  chk["question"], str(answer if answer is not None else ""),
                                                  chk.get("answer", ""), 1.0 if correct else 0.0, bool(correct),
                                                  "check-board", mastery=False)
                self._advance()
                self._save()
            return self.out
        if self.state.get("phase") != "awaiting_answer" or not self.state.get("questions") \
                or self.state.get("q_index", -1) + 1 != index:
            return self.out
        q = self.state["questions"][self.state["q_index"]]
        self.state["attempts"] = self.state.get("attempts", 0) + 1
        if not q.get("fun"):
            student_engine.record_attempt(self.db, self.session, self.student, self.state["node_id"], q["question"],
                                          str(answer if answer is not None else ""), q.get("expected_answer", ""),
                                          1.0 if correct else 0.0, bool(correct), "board", helped=self._helped())
        self.out.append({"type": "answer_evaluation", "session_id": self.session.id, "question_index": index,
                         "score": 1.0 if correct else 0.0, "correct": bool(correct), "evaluator": "board",
                         "attempt": self.state["attempts"], "support": None if correct else "walk"})
        if correct:
            self.state["correct"] = self.state.get("correct", 0) + 1
        self._next_question()
        self._save()
        return self.out

    def _fun_answer(self, q, text):
        """A fun corner answer: the picture's name in any launch language. Stuck: a clue, then together."""
        lang = self.state.get("lang", "en")
        ok = not DONT_KNOW.search(text) and fun.correct(text, q)
        self.state["attempts"] += 1
        kind, ex = (None, None) if ok else self._pick_help(q)
        self.out.append({"type": "answer_evaluation", "session_id": self.session.id, "question_index": self.state["q_index"] + 1,
                         "score": 1.0 if ok else 0.0, "correct": ok, "evaluator": "fun", "attempt": self.state["attempts"],
                         "support": kind})
        if ok:
            self.state["correct"] += 1
            self.say(phrases.text(lang, "fun_right", x=q["expected_answer"]), "happy", mode="fun", in_curriculum=False)
            self._next_question()
            return
        lead = self._p("dont_know") if DONT_KNOW.search(text) else self._p("try_again")
        self._scaffold(q, {}, lead, kind=kind, ex=ex)

    def _scaffold(self, q, ev, lead, engine="offline", kind=None, ex=None):
        """The next help after a wrong answer or "I don't know" (_pick_help), then Mab Cat listens."""
        if kind is None:
            kind, ex = self._pick_help(q)
        if not q.get("fun"):
            self._noted(kind)
        if kind == "hint":
            hint = self._hint(q, ev)
            self.state["q_hints"] = self.state.get("q_hints", 0) + 1
            hlog.event(self.db, self.session, "HINT_PROVIDED", self.state.get("node_id"), q.get("problem_id"),
                       misconception=ev.get("misconception"))
            self.say(f"{lead} {hint} {self._p('take_time')}", "encouraging", engine, support="hint")
            self._help("hint", [hint])
        elif kind == "example":  # a small example from the curriculum, step by step on the rough sheet
            self.say(f"{lead} {ex['say']}", "encouraging", engine, support="example")
            self._help("example", ex["lines"], your_turn=ex.get("your_turn"))
        elif kind == "explain":
            self.say(f"{lead} {self._p('explain_again')}", "encouraging", engine, support="explain")
            self._reteach(q, ev)
            self._easier_question(q)
        elif kind == "guided":
            return self._guided(q, lead) if q.get("fun") else self._walk_start(q, lead, engine)
        else:
            return self._together(q)
        self.out.append(expression("listening"))

    def _easier_question(self, q):
        """The same question asked more simply (the model, from the question and its answer only), else
        the question again."""
        if llm.available() and q.get("expected_answer"):
            try:
                name = (languages.LANGUAGES.get(self.reply_language()) or {}).get("name", "English")
                data = llm.chat_json([{"role": "system", "content": system_prompt(self._persona(), self.student,
                                                                                  self.reply_language())},
                                      {"role": "user", "content": f"Question: {q['question']}\nAnswer: {q['expected_answer']}\n"
                                       f"Ask an EASIER version of this question for a child who is stuck (a yes/no or "
                                       f"either-or question that leads to the same answer). Do not say the answer. "
                                       f"Write it in {name}. Return JSON {{\"question\": str}}"}])
                easy = str(data.get("question") or "").strip()
                if easy:
                    self.say(f"{self._p('simpler')} {easy}", "thinking", f"llm:{llm.model_name()}", support="easier")
                    return
            except llm.LLMUnavailable:
                pass
        self.say(self._p("back_to_question", q=self._question_text(q)), "thinking", support="again")

    def _together(self, q):
        exp = q.get("expected_answer")
        if not exp:
            self.say(f"{self._p('together')} {self._p('insufficient')}", "empathetic", support="together")
            self._next_question()
            return
        self.say(f"{self._p('together')} {self._p('answer_was', answer=exp)} {self._p('say_with_me')}", "empathetic",
                 support="together")
        self._help("together", [exp], highlight=exp.split()[:6])
        self.state["say_back"] = True
        self.out.append(expression("listening"))

    def _said_back(self, q, text):
        self.state.pop("say_back", None)
        ok = fun.correct(text, q) if q.get("fun") else evaluate_offline(text, q.get("expected_answer", ""), q["question"])["correct"]
        self.say(self._p("said_back_ok") if ok else self._p("said_back_try"), "happy")
        self._next_question()

    def _reveal(self, q, lead):  # kept for callers outside the answer flow
        self.say(f"{lead} {self._p('answer_was', answer=q.get('expected_answer') or '?')}", "empathetic")
        self._next_question()

    def give_hint(self):
        """The child asked for a hint ("give me a hint", "സൂചന തരാമോ"): it does not count as a try."""
        if self.state.get("phase") != "awaiting_answer":
            return self.explain_step_again()
        q = self.state["questions"][self.state["q_index"]]
        self.state["hints"] = self.state.get("hints", 0) + 1
        if not q.get("fun"):
            self._noted("hint")
        self.say(self._hint(q, {}, more=self.state["hints"] > 1), "encouraging", support="hint")
        self.out.append(expression("listening"))
        return self.out

    def explain_question_again(self):
        q = self.state["questions"][self.state["q_index"]]
        self.say(self._p("explain_again"), "speaking")
        if not q.get("fun"):
            self._noted("explain")
        self._reteach(q, {})
        return self.repeat_question()

    def smaller_steps(self):
        """The child does not know, asks for help or did not understand: this step at once in smaller pieces --
        its own sentences cut into a few words each (checks.pieces), written on the board one under the other
        and said one at a time -- then an easier question (a choice of two when there is one). Only the lesson's
        own words: nothing is made up."""
        steps, i = self.state.get("steps") or [], self.state.get("step", 0)
        if not steps:
            return self.explain_step_again()
        st, lang = steps[i], self.state.get("lang", "en")
        chk = st.get("check") or {}
        stages.to(self.state, stages.RE_EXPLAINING, "smaller steps")
        self.state["reteach"] = self.state.get("reteach", 0) + 1
        self._noted("reteach")
        bits = checks.pieces(st.get("lines") or [st.get("say") or ""]) or [st.get("say") or ""]
        if chk.get("kind") == "cloze" and chk.get("choice"):
            a, b = sorted([chk["answer"].lower(), chk["choice"]], key=lambda w: (len(w), w))
            ask, level = phrases.text(lang, "check_choice", a=a, b=b), 2  # next help: she says it
        elif chk.get("kind") == "ready" or not chk:
            ask, level = self._p("smaller_ready"), 1
        else:
            ask, level = chk.get("question") or self._p("smaller_ready"), 1
        self.state["check_help"] = level
        node = self._node()
        msg = lesson_board.show_message(self.session.id, node, steps, i, lang, self.state.get("image"))
        msg["lines"] = [f"{n}. {b}" for n, b in enumerate(bits, 1)] + ([chk["board"]] if chk.get("board") else [])
        msg["support"] = "smaller"
        if chk.get("kind") and chk["kind"] != "recall":
            opts = self._check_options(chk, steps)
            if opts:
                msg.setdefault("check", {})["options"] = opts
        self.out.append(msg)
        stages.to(self.state, stages.ASKING_QUESTION, "smaller steps")
        self.say(f"{self._p('smaller_start')} {' '.join(bits)} {self._p('smaller_ask')} {ask}", "encouraging",
                 support="smaller", waiting_for_student=True, teach_step=i + 1)
        self.out.append(expression("listening"))
        stages.to(self.state, stages.WAITING_FOR_STUDENT, "smaller steps")
        return self.out

    def explain_step_again(self):
        """ "I don't understand" during a step: the step again in simpler words (the model, from the step's
        own text only), else the step again."""
        steps, i = self.state.get("steps") or [], self.state.get("step", 0)
        if steps and llm.available():
            st = steps[i]
            name = (languages.LANGUAGES.get(self.state.get("lang") or self.reply_language()) or {}).get("name", "English")
            try:
                data = llm.chat_json([{"role": "system", "content": system_prompt(self._persona(), self.student,
                                                                                  self.reply_language())},
                                      {"role": "user", "content": f"The child did not understand this part of the lesson: "
                                       f"{json.dumps({'title': st['title'], 'lines': st['lines'], 'say': st['say']}, ensure_ascii=False)}\n"
                                       f"Explain it again in simpler words with an everyday example (2-3 short sentences), "
                                       f"using only these facts. Write it in {name}. Return JSON {{\"text\": str}}"}])
                if str(data.get("text") or "").strip():
                    self.say(f"{self._p('explain_again')} {data['text']}", "speaking", f"llm:{llm.model_name()}")
                    return self.out
            except llm.LLMUnavailable:
                pass
        self.say(self._p("explain_again"), "speaking")
        if steps:
            self._show_step()
        return self.out

    def repeat_question(self):
        q = self.state["questions"][self.state["q_index"]]
        self.say(self._p("back_to_question", q=self._question_text(q)), "thinking", kind="teacher_response")
        self._ask(announce=False)
        return self.out

    def _question_text(self, q):
        """The quiz question in the conversation language (translated by the model once and kept), else as written."""
        lang = self.state.get("lang") or self.reply_language()
        if q.get("fun"):
            return fun.localize(q, lang)["question"]
        cur = self.db.get(Curriculum, self.session.curriculum_id) if self.session.curriculum_id else None
        if not self.conv.get("language_set") or not cur or languages.base(cur.language) == languages.base(lang):
            return q["question"]
        tr = q.setdefault("tr", {})
        if lang not in tr and llm.available():
            name = (languages.LANGUAGES.get(lang) or {}).get("name", "English")
            try:
                data = llm.chat_json([{"role": "user", "content": f"Translate this question for a child into {name}. "
                                       f"Keep its meaning exactly. Return JSON {{\"text\": str}}\n{q['question']}"}])
                if str(data.get("text") or "").strip():
                    tr[lang] = str(data["text"]).strip()
            except llm.LLMUnavailable:
                pass
        return tr.get(lang) or q["question"]

    def refresh_steps(self, node):
        """The lesson's steps built again from its plan (after a resume): the step the child was on is kept."""
        st = self.state
        plan = self.db.get(LessonPlan, st.get("plan_id")) if st.get("plan_id") else None
        if not plan or not st.get("steps"):
            return
        cur = self.db.get(Curriculum, node.curriculum_id)
        lang = st.get("lang", "en")
        steps, gen, cache = lesson_board.steps_for(plan, node, self._persona(), lang, cur.grade if cur else "",
                                                   cur.language if cur else None)
        if cache is not None:
            plan.content = cache
        if self._acc()["skip_drawing"]:
            steps = [s for s in steps if s.get("kind") not in ("find", "draw")]
        else:
            steps = scenes.for_curriculum(steps, cur, lang, node.id)
        steps = checks.attach([dict(x) for x in steps], lang)
        if [s.get("say") for s in steps] != [s.get("say") for s in st["steps"]]:
            st.update(steps=steps, step=min(st.get("step", 0), len(steps) - 1), steps_by=gen)
            for k in ("check_help", "check_say_back"):
                st.pop(k, None)

    def set_language(self, lang, manager=None, same=False):
        """The child asked for another language (or clearly kept speaking it). The lesson, its step and its
        questions stay; only the language they are explained in changes."""
        lang = languages.base(lang) or "en"
        self.conv.update(language=lang, language_set=True)
        if manager:
            self.conv["lm"] = manager
        self.say(self._p("already" if same else "switched"), "happy", "conversation", language=lang)
        if same:
            self._save()
            return self.out
        st = self.state
        if st.get("fun") and st.get("mode") == "lesson" and st.get("phase") == "teaching":
            st.update(lang=lang, steps=checks.attach([self._fun_step(lang)], lang), step=0)
            self._show_step()
        elif st.get("mode") == "lesson" and st.get("phase") == "teaching" and st.get("steps"):
            node = self.db.get(CurriculumNode, st["node_id"])
            plan = self.db.get(LessonPlan, st.get("plan_id")) if st.get("plan_id") else None
            if node and plan:
                cur = self.db.get(Curriculum, node.curriculum_id)
                steps, gen, cache = lesson_board.steps_for(plan, node, self._persona(), lang, cur.grade if cur else "",
                                                           cur.language if cur else None)
                if cache is not None:
                    plan.content = cache
                steps = checks.attach([dict(x) for x in scenes.for_curriculum(steps, cur, lang, node.id)], lang)
                st.update(steps=steps, step=min(st.get("step", 0), len(steps) - 1), lang=lang, steps_by=gen,
                          greeted_step=True)
                self.out.append({"type": "lesson_update", "session_id": self.session.id, "node_id": node.id,
                                 "title": node.title, "plan_id": plan.id, "step": "language", "language": lang,
                                 "board_steps": len(steps), "steps_by": gen, "course": bool(st.get("course"))})
                help_level = st.get("check_help")  # the same step, its question and the help so far: only the words change
                self._show_step()
                if help_level:
                    st["check_help"] = help_level
        elif st.get("mode") == "lesson" and st.get("phase") == "awaiting_answer":
            st["lang"] = lang
            self.repeat_question()
        self._save()
        return self.out

    def _reteach(self, q, ev):
        """Explain again differently: the lesson's own step on the board (picture and words), said again from
        the curriculum, or explained another way by the model from the curriculum."""
        if q.get("fun"):
            self._help("hint", [fun.hint(q, self.state.get("lang", "en"))])
            return
        node = self.db.get(CurriculumNode, self.state["node_id"])
        hlog.event(self.db, self.session, "RETEACH_TRIGGERED", node.id, q.get("problem_id"),
                   misconception=ev.get("misconception"))
        step = self._teaching_step(q) if self.state.get("teach") else None
        if step:
            exp_words = set(str(q.get("expected_answer") or "").lower().split())
            self._help("explain", list(step.get("lines") or []),
                       highlight=[h for h in step.get("highlight") or [] if h.lower() not in exp_words],
                       picture=scenes.for_step(step, self.state.get("lang", "en")))
        if llm.available():
            trace = {}  # this topic only, never an answer key; the search is logged (history/log.py)
            pack = cur_context.build(self.db, node, q["question"], self.student, question=q["question"],
                                     step=(step or {}).get("title"), k=3, trace=trace,
                                     misconceptions=[ev["misconception"]] if ev.get("misconception") else [])
            hits = pack["hits"]
            hlog.retrieval(self.db, trace, "reteach", self.session.id, node.id)
            ctx = cur_context.render(pack)
            try:
                data = llm.chat_json([
                    {"role": "system", "content": system_prompt(self._persona(), self.student, self.reply_language())},
                    {"role": "user", "content": f"The child is stuck on: {q['question']}\nMisunderstanding: "
                     f"{ev.get('misconception') or 'unknown'}\nCurriculum:\n{ctx}\nExplain the idea again in a DIFFERENT way "
                     f"(new everyday example, 2-3 sentences) using only the curriculum, WITHOUT giving the answer. "
                     f"Write it in {_lang_name(self.reply_language())}. "
                     f'Return JSON {{"text": str}}'}])
                self.say(data.get("text", ""), "speaking", f"llm:{llm.model_name()}", rag.cite(hits))
                return
            except llm.LLMUnavailable:
                pass
        if step and step.get("say"):
            self.say(step["say"], "speaking", support="explain")
            return
        examples = [e["text"] for e in (node.examples or [])]
        plan = self.db.get(LessonPlan, self.state.get("plan_id")) if self.state.get("plan_id") else None
        content = (plan.content or {}) if plan else {}
        if examples:
            self.say(random.choice(examples), "speaking", support="example")
        elif content.get("real_life_examples"):
            self.say(str(content["real_life_examples"][0]), "speaking", support="example")
        elif content.get("explanation"):
            self.say(" ".join(lesson_board.sentences(str(content["explanation"]))[:2]), "speaking", support="explain")

    # -- free conversation (curriculum mode: only the assigned curricula; curiosity mode only when a parent
    #    or teacher switched it on, always announced, kept apart from the lesson context)
    def _curiosity_on(self):
        return bool(getattr(self.student, "curiosity_mode", False))

    def chat(self, text, language=None):
        node_id = self.state.get("node_id")
        # in a lesson: only the active curriculum; never an answer key (the child has not answered yet)
        active = [self.session.curriculum_id] if node_id and self.session.curriculum_id in self._curricula() \
            else self._curricula()
        trace = {}
        hits = rag.search(self.db, active, text, k=4, node_id=node_id, student=True, trace=trace)
        hlog.retrieval(self.db, trace, "chat", self.session.id, node_id)
        reply = self.reply_language()
        if llm.available():
            ctx = "\n\n".join(f"[S{i + 1}] ({h['source']['filename']} p.{h['source']['page']}) {h['text']}" for i, h in enumerate(hits))
            lang_note = code_switching.describe(language) if language else ""
            msgs = [{"role": "system", "content": system_prompt(self._persona(), self.student, reply)}] + self._history() + [{
                "role": "user", "content": f"Curriculum excerpts:\n{ctx or '(none found)'}\n\nChild says ({lang_note}): {text}\n\n"
                f"Reply as Mab Cat in 1-4 short sentences, in {_lang_name(reply)}, using ONLY the excerpts. If they don't "
                f"cover it, or say too little to answer it, say kindly that it is not in their lessons yet and their "
                f"teacher can help; do not answer it from general knowledge and do not guess. "
                f"End with a small question to keep them thinking. "
                f'Return JSON {{"text": str, "emotion": "happy|excited|thinking|encouraging|empathetic", "used_sources": ["S1"], "in_curriculum": bool}}'}]
            try:
                data = llm.chat_json(msgs)
                used = [int(s[1:]) - 1 for s in data.get("used_sources", []) if re.fullmatch(r"S\d+", str(s))]
                srcs = [hits[i]["source"] for i in used if 0 <= i < len(hits)]
                inside = bool(data.get("in_curriculum", bool(srcs)))
                if not inside and self._curiosity_on() and self._curious(text, reply):
                    return
                self.say(data.get("text", ""), data.get("emotion", "happy"), f"llm:{llm.model_name()}", srcs,
                         in_curriculum=inside, mode="curriculum")
                return
            except llm.LLMUnavailable as exc:
                log.warning("LLM chat failed: %s", exc)
        if hits:
            q = _tokens(text)
            cands = []
            for h in hits[:3]:
                body = re.sub(r"^[^:]{1,120}:\s+", "", h["text"])  # drop the "Section title: " chunk prefix
                for sent in re.split(r"(?<=[.!?])\s+|\s+-\s+", body):
                    sent = sent.strip(" -")
                    if len(sent.split()) < 5 or not sent[-1:] in ".!?":
                        continue  # headings, bullets, fragments
                    score = len(_tokens(sent) & q) + (1.5 if re.search(r"\b(is|are|means)\b", sent) else 0) + h["score"]
                    cands.append((score, sent, h["source"]))
            cands.sort(key=lambda c: -c[0])
            lead = self._p("lesson_says")
            if cands:
                picked = cands[:2]
                self.say(f"{lead} " + " ".join(c[1] for c in picked), "happy", "offline",
                         list({json.dumps(c[2], sort_keys=True): c[2] for c in picked}.values()), in_curriculum=True,
                         mode="curriculum")
            else:
                self.say(f"{lead} {hits[0]['text'][:300]}", "happy", "offline", [hits[0]["source"]],
                         in_curriculum=True, mode="curriculum")
        else:
            self.say(self._p("not_found"), "thinking", "offline", in_curriculum=False, mode="curriculum")

    def _curious(self, text, reply):
        """Curiosity mode: a short general answer, said to be outside the lessons, with no lesson context.
        Only with a language model; False when it cannot answer."""
        if not llm.available():
            return False
        try:
            data = llm.chat_json([
                {"role": "system", "content": system_prompt(self._persona(), self.student, reply, curiosity=True)},
                {"role": "user", "content": f"Child asks: {text}\nGive a short, correct, age-appropriate answer "
                 f"(1-3 sentences) in {_lang_name(reply)}. If it is not suitable for a child, gently say that a parent "
                 f"or teacher can help instead. Return JSON {{\"text\": str}}"}])
        except llm.LLMUnavailable:
            return False
        body = str(data.get("text") or "").strip()
        if not body:
            return False
        msg = {"type": "teacher_response", "session_id": self.session.id, "text": f"{self._p('curiosity_lead')} {body}",
               "emotion": "excited", "engine": f"llm:{llm.model_name()}", "sources": [], "in_curriculum": False,
               "mode": "curiosity"}
        self.out.append(expression("excited"))
        self.out.append(msg)
        self.db.add(Turn(session_id=self.session.id, role="teacher", text=msg["text"],
                         meta={"kind": "curiosity", "engine": msg["engine"]}))
        return True

    # -- entry point
    def student_message(self, text, language=None, meta=None):
        text = (text or "").strip()
        if not text:
            return self.out
        lang = language or code_switching.label(text)  # e.g. "ml-en" keeps the mix
        self.db.add(Turn(session_id=self.session.id, role="student", text=text, language=lang, meta=meta or {},
                         message_type="voice" if (meta or {}).get("stt") or (meta or {}).get("source") == "voice" else "text",
                         topic_id=self.state.get("node_id"), teaching_state=self.state.get("stage")))
        self.out.append(expression("thinking"))
        lesson = self.state.get("mode") == "lesson"
        awaiting = lesson and self.state.get("phase") == "awaiting_answer"
        if lesson and self.state.get("phase") == "teaching":
            act = lesson_board.intent(text)
            chk = self._check()
            stages.to(self.state, stages.PROCESSING_STUDENT_INPUT, "words")
            if act in ("back", "repeat", "close") or (act and not chk):  # "say it again", "go back", "stop the lesson"
                self.teach(act)
            elif act == "next" and chk["kind"] in ("cloze", "term", "sum") and not self.state.get("check_nudged") \
                    and not self.state.get("check_say_back"):
                self.state["check_nudged"] = True  # "okay" / "next" before answering: ask once more, then go on
                self.say(self._p("check_before", q=chk["question"]), "encouraging", waiting_for_student=True)
            elif act == "next" and not self.state.get("check_say_back"):
                self._advance()
            elif chk:
                self._check_reply(text, lang)
            else:  # a question in the middle of the lesson: answer it from the lessons, then go on
                self.chat(text, lang)
                if self.conv.get("interrupted") or self.conv.get("paused"):
                    self.conv["offer"] = {"kind": "continue", "at": time.time()}  # "Shall we continue?" - yes: the step again
                    self.say(self._p("continue_q"), "happy", offer="continue")
                else:
                    self.say(lesson_board.phrase(self.state.get("lang", "en"), "go_on"), "happy")
        elif self.state.get("after") and lesson_board.intent(text) == "next" and self.state["after"].get("next"):
            self.teach("next")
        elif not lesson and lesson_board.wants_lesson(text) and self._lesson_named(text) != "":
            self.state.pop("after", None)  # "teach me about leaves", "next lesson"
            self.start_lesson(self._lesson_named(text))
            return self.out
        elif awaiting and (text.endswith("?") or QUESTION_START.match(text)) and not DONT_KNOW.search(text) \
                and not (self.state.get("walk") and not re.match(r"^\W*(what|why|how|when|where|who|which|can you|could you|"
                                                                  r"tell me|explain)\b", text, re.I)):  # "is it water?": an answer
            self.chat(text, lang)  # a question instead of an answer: help, then repeat the pending question
            q = self.state["questions"][self.state["q_index"]]
            self.say(self._p("back_to_question", q=self._question_text(q)), "encouraging", kind="teacher_response")
            self.out.append(expression("listening"))
        elif awaiting:
            self.answer(text, lang)
        else:
            self.state.pop("after", None)
            self.chat(text, lang)
        self._save()
        return self.out

    def _lesson_named(self, text):
        """The assigned lesson the child named ("teach me about leaves"): its id; None when they named none
        ("start the lesson": the next one); "" when they named something that is not in their lessons."""
        stop = {"teach", "lesson", "lessons", "learn", "about", "start", "class", "please", "next", "want", "study", "can",
                "you", "me", "let", "lets", "let's", "our", "the", "today", "now", "new", "some", "something"}
        words = _title_words(text) - {_stem(w) for w in stop}
        if not words:
            return None
        best, score = None, 0
        for cid in self._curricula():
            for n in service.leaf_nodes_in_order(self.db, cid):
                got = len(words & _title_words(n.title))
                if got > score:
                    best, score = n.id, got
        return best or ""
