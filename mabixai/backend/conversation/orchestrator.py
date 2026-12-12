"""ConversationOrchestrator: what Mab Cat does with each thing the child says, before the AI teacher.

It runs in the same worker thread and database transaction as TeacherEngine (websocket.py `_run_teacher`
with a "conv." method) and keeps its own small state under the session's "conv" key:

    language        the conversation language (LanguageManager; websocket.py switches it)
    offer           what Mab Cat just offered and is waiting for a yes or no to:
                      {"kind": "lesson", "node_id", "title"}   "Shall we learn subtraction?"
                      {"kind": "choice", "node_id", "title"}   "Shall we start a lesson, or do a worksheet?"
                      {"kind": "resume", "session_id", ...}     "Shall we continue where we stopped?"
                      {"kind": "continue"}                      "Shall we continue with our lesson?"
                      {"kind": "math"}                          "Shall we practise sums?"
                      {"kind": "chat", "step"}                  a little friendly talk first ("How are you today?")
    chatted         the friendly talk is done for this session: the next greeting goes straight to learning
    paused          the child said "wait": the lesson waits (the robot's step timer is ignored)
    interrupted     the step that was being spoken when the child talked over Mab Cat
    memory          which phrase variants were used last (so she does not repeat herself)

Decisions are rules (intents.py). The lesson itself - which lesson, which step, which question, scores -
only ever changes through TeacherEngine methods; no language model output changes it.

Messages whose type starts with "_" are instructions for websocket.py (not sent to the client):
    {"type": "_do", "action": "math_practice" | "end_session" | "camera" (what: camera_game | notebook | show_tell)}
"""
import datetime as dt
import logging
import os
import re
import time

from sqlalchemy import select

from ..db import utcnow
from ..models import Curriculum, CurriculumNode, Progress, TeachingSession, Turn
from ..curriculum import service
from ..history import log as hlog
from ..teaching import lesson_board, student_engine
from ..teaching.teacher import expression
from . import intents, phrases

log = logging.getLogger("mabcat.conversation")

RESUME_HOURS = float(os.environ.get("MABCAT_RESUME_HOURS", "12"))
# the same robot back within this many minutes (Wi-Fi dropped, the server restarted): the lesson or worksheet
# goes on where it was, with no new greeting
REJOIN_MINUTES = float(os.environ.get("MABCAT_REJOIN_MINUTES", "10"))
OFFER_TTL = float(os.environ.get("MABCAT_OFFER_TTL_S", "180"))


def small_talk_on():
    """A little friendly talk before learning (MABCAT_SMALL_TALK=0: straight to "a lesson or a worksheet?")."""
    return os.environ.get("MABCAT_SMALL_TALK", "1").strip() not in ("0", "false", "off", "no")


# what the child may say during the friendly talk that means "let's get going": handled as usual
CHAT_ACTIONS = ("start_learning", "start_worksheet", "play_game", "select_subject", "change_language", "end_session",
                "resume_learning", "stop_learning")
LESSON_KEYS = ("mode", "phase", "node_id", "plan_id", "persona", "q_index", "attempts", "questions", "correct",
               "difficulty", "course", "steps", "step", "lang", "steps_by", "image", "hints", "say_back", "greeted_step",
               "worksheet", "help_i", "find_misses")
SUBJECT_WORDS = {
    "math": ("math", "maths", "mathematics", "arithmetic", "numeracy", "ഗണിത", "गणित", "கணித", "ಗಣಿತ", "గణిత"),
    "science": ("science", "evs", "environment", "biology", "physics", "chemistry", "ശാസ്ത്ര", "विज्ञान", "அறிவியல்",
                "ವಿಜ್ಞಾನ", "విజ్ఞాన"),
    "english": ("english",), "malayalam": ("malayalam", "മലയാള"), "hindi": ("hindi", "हिंदी", "हिन्दी"),
    "tamil": ("tamil", "தமிழ்"), "kannada": ("kannada", "ಕನ್ನಡ"), "telugu": ("telugu", "తెలుగు"),
    "social": ("social", "history", "geography", "civics"), "computer": ("computer", "coding", "ict"),
}
SUBJECT_NAMES = {"math": "maths", "science": "science", "english": "English", "malayalam": "Malayalam", "hindi": "Hindi",
                 "tamil": "Tamil", "kannada": "Kannada", "telugu": "Telugu", "social": "social studies",
                 "computer": "computer"}


def _tz():
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(os.environ.get("MABCAT_TIMEZONE", "Asia/Kolkata"))
    except Exception:  # pragma: no cover - no time zone data: UTC
        return dt.timezone.utc


def time_of_day(now=None):
    h = (now or dt.datetime.now(_tz())).hour
    return "good_morning" if 4 <= h < 12 else "good_afternoon" if 12 <= h < 17 else "good_evening"


def _aware(t):
    return t.replace(tzinfo=dt.timezone.utc) if t is not None and t.tzinfo is None else t


# Asking for practice, not a lesson ("can we practise sums?", "കണക്ക് പരിശീലിക്കാം", "अभ्यास")
PRACTICE = re.compile(r"\b(practi[cs]e|practi[cs]ing|sums|drill|quiz me)\b|പരിശീലി|अभ्यास|பயிற்சி|ಅಭ್ಯಾಸ|సాధన", re.I)

class ConversationOrchestrator:
    def __init__(self, engine):
        self.e = engine
        self.db, self.session, self.student = engine.db, engine.session, engine.student

    # ---------------------------------------------------------------- state helpers
    @property
    def st(self):
        return self.e.state

    @property
    def conv(self):
        return self.e.state.setdefault("conv", {})

    @property
    def lang(self):
        return self.conv.get("language") or self.student.preferred_language or "en"

    def _p(self, key, **kw):
        return phrases.pick(self.lang, key, self.conv.setdefault("memory", {}), name=self.student.display_name, **kw)

    def say(self, text, emotion="happy", **extra):
        return self.e.say(text, emotion, "conversation", **extra)

    def _log_student(self, text, language, meta, intent):
        self.db.add(Turn(session_id=self.session.id, role="student", text=text, language=language,
                         meta={**(meta or {}), "intent": intent}))

    def _done(self):
        self.e._save()
        return self.e.out

    def _offer(self, offer):
        self.conv["offer"] = {**offer, "at": time.time()}

    def _live_offer(self):
        """The pending offer; one not answered within OFFER_TTL seconds lapses ("continue" offers wait)."""
        offer = self.conv.get("offer")
        if offer and offer.get("kind") != "continue" and time.time() - float(offer.get("at") or 0) > OFFER_TTL:
            self.conv.pop("offer", None)
            return None
        return offer

    def _do(self, action, **kw):
        self.e.out.append({"type": "_do", "action": action, **kw})

    def _in_lesson(self):
        return self.st.get("mode") == "lesson" and self.st.get("phase") in ("teaching", "awaiting_answer")

    # ---------------------------------------------------------------- memory
    def last_learned(self, subject=None):
        """The lesson the child worked on most recently (title), optionally in one subject."""
        rows = self.db.execute(select(Progress, CurriculumNode).join(CurriculumNode, CurriculumNode.id == Progress.node_id)
                               .where(Progress.student_id == self.student.id)
                               .order_by(Progress.updated_at.desc()).limit(20)).all()
        allowed = set(self.e._curricula())
        for p, n in rows:
            if n.curriculum_id in allowed and (not subject or n.curriculum_id in self._subject_curricula(subject)):
                return n.title
        return None

    def resumable(self):
        """An unfinished lesson from an earlier session of this child (the connection dropped, or the robot was
        switched off) in the last MABCAT_RESUME_HOURS hours, else None."""
        since = utcnow() - dt.timedelta(hours=RESUME_HOURS)
        rows = self.db.scalars(select(TeachingSession).where(TeachingSession.student_id == self.student.id,
                                                             TeachingSession.id != self.session.id,
                                                             TeachingSession.status == "active",  # not ended by "bye"
                                                             TeachingSession.updated_at >= since)
                               .order_by(TeachingSession.updated_at.desc()).limit(5)).all()
        for s in rows:
            state = s.state if isinstance(s.state, dict) else {}
            if state.get("mode") == "lesson" and state.get("phase") in ("teaching", "awaiting_answer") \
                    and not state.get("resumed_by") and state.get("node_id"):
                node = self.db.get(CurriculumNode, state["node_id"])
                if node and not node.archived and node.curriculum_id in self.e._curricula():
                    return s, node
        return None

    def rejoinable(self):
        """The lesson or worksheet this same robot was in a few minutes ago (a dropped connection), else None."""
        res = self.resumable()
        if not res or not self.session.device_id or res[0].device_id != self.session.device_id:
            return None
        at = res[0].updated_at
        if at is None or (at.replace(tzinfo=None) if at.tzinfo else at) < \
                (utcnow().replace(tzinfo=None) - dt.timedelta(minutes=REJOIN_MINUTES)):
            return None
        return res

    # ---------------------------------------------------------------- session start / wake
    def start(self, language, manager=None, greet=True):
        """session_start: the conversation language (not "chosen" yet: lessons keep their curriculum's
        language until the child asks for another), then the greeting."""
        self.conv["language"] = language
        self.conv.pop("language_set", None)  # a language chosen in an earlier session does not carry over
        if manager:
            self.conv["lm"] = manager
        if greet:
            back = self.rejoinable()
            if back:  # no "Hi again": the same question or step comes back, as if nothing happened
                return self.resume_from(back[0].id, quiet=True)
        return self.greet() if greet else self._done()

    def wake(self):
        """Only the wake phrase ("Hey Mab Cat"): she answers and listens."""
        self.say(self._p("wake"), "happy")
        return self._done()

    def clear_interrupt(self):
        """The interruption was a cough or a noise: carry on as if nothing happened."""
        self.conv.pop("interrupted", None)
        return self._done()

    # ---------------------------------------------------------------- greeting
    def greet(self):
        """The first words of a session: the child's name, the time of day, a little friendly talk (the very first
        time, Mab Cat introduces herself), then what to do now (continue an unfinished lesson, or the next lesson
        after the last one)."""
        if small_talk_on() and not self.conv.get("chatted"):
            return self._chat_start()
        return self._greet_offer(f"{self._p('hello')} {phrases.text(self.lang, time_of_day())}")

    # ---------------------------------------------------------------- friendly talk before learning
    def first_time(self):
        """No earlier session for this child: Mab Cat has never met them."""
        from sqlalchemy import func
        return not self.db.scalar(select(func.count(TeachingSession.id))
                                  .where(TeachingSession.student_id == self.student.id,
                                         TeachingSession.id != self.session.id))

    def _chat_start(self):
        if self.first_time():  # "Hello Asha! I'm Mab Cat, your learning friend… What do you like to do for fun?"
            self._offer({"kind": "chat", "step": 1, "first": True})
            self.say(self._p("intro_first"), "excited", offer="chat", small_talk=True)
        else:  # "Hi Asha! Good morning! How are you today?"
            self._offer({"kind": "chat", "step": 2})
            self.say(f"{self._p('hello')} {phrases.text(self.lang, time_of_day())} {self._p('how_are_you')}", "happy",
                     offer="chat", small_talk=True)
        self.e.out.append(expression("listening"))
        return self._done()

    def _chat_reply(self, text, language, meta, offer):
        """The child's answer during the friendly talk; None: they asked to start something (handled as usual)."""
        it = intents.classify(text, in_lesson=False, phase=None, offer=True, paused=False)
        picked = intents.choice(text) if not intents.NO.search(text) else None
        if picked:  # "let's start the lesson" / "a worksheet": no need to chat first
            self.conv["chatted"] = True
            self.conv.pop("offer", None)
            self._log_student(text, language, meta, "choose_" + picked)
            if picked == "worksheet":
                return self.worksheet()
            nxt = student_engine.next_node(self.db, self.student)
            if nxt:
                return self.e.start_lesson(nxt["node_id"])
            return self._greet_offer(self._p("chat_ok"))
        if it["intent"] in CHAT_ACTIONS:
            self.conv["chatted"] = True
            self.conv.pop("offer", None)
            return None
        self._log_student(text, language, meta, "small_talk")
        me = self._p("chat_me") + " " if intents.ASK_ABOUT_YOU.search(text) else ""
        if offer.get("step") == 1:  # what they like to do: a kind word, then "How are you today?"
            self.conv["likes"] = text[:120]
            self._offer({"kind": "chat", "step": 2})
            self.say(f"{me}{self._p('chat_like')} {self._p('how_are_you')}", "happy", offer="chat", small_talk=True)
            self.e.out.append(expression("listening"))
            return self._done()
        feel = intents.feeling(text)
        lead = self._p({"good": "chat_glad", "bad": "chat_sorry"}.get(feel, "chat_ok"))
        self.conv["chatted"] = True
        self.conv["feeling"] = feel
        self.conv.pop("offer", None)
        return self._greet_offer(f"{me}{lead}", emotion="empathetic" if feel == "bad" else "happy")

    def _greet_offer(self, hello, emotion="happy"):
        """What to do now, after the greeting (or the friendly talk)."""
        res = self.resumable()
        if res:
            s, node = res
            self._offer({"kind": "resume", "session_id": s.id, "node_id": node.id, "title": node.title})
            self.say(f"{hello} {self._p('resume_offer', title=node.title)}", emotion)
            return self._done()
        nxt = student_engine.next_node(self.db, self.student)
        if not nxt and self.fun_ok():
            self._offer({"kind": "fun"})
            self.say(f"{hello} {self._p('fun_offer')}", emotion, offer="fun", mode="fun", in_curriculum=False)
            return self._done()
        if not nxt:
            self.say(f"{hello} {self._p('ready')}", emotion)
            return self._done()
        last = self.last_learned()
        self._offer({"kind": "choice", "node_id": nxt["node_id"], "title": nxt["title"]})
        line = self._p("choice_last", last=last, next=nxt["title"]) if last and last != nxt["title"] else \
            self._p("choice_next", next=nxt["title"])
        self.say(f"{hello} {line}", emotion, offer="choice")
        return self._done()

    # ---------------------------------------------------------------- the entry point
    def handle(self, text, language=None, meta=None, ctx=None):
        """What the child said (typed or transcribed, wake phrase already removed)."""
        text = (text or "").strip()
        if not text:
            return self.e.out
        ctx = ctx or {}
        offer = self._live_offer()
        if offer and offer.get("kind") == "chat" and not self._in_lesson():
            out = self._chat_reply(text, language, meta, offer)
            if out is not None:
                return out
        if offer and offer.get("kind") == "fun" and not intents.NO.search(text):
            picked = intents.fun_choice(text)
            if picked:
                self.conv.pop("offer", None)
                self._log_student(text, language, meta, "fun_" + picked)
                return self.fun_game(sums=picked == "sums")
        if offer and offer.get("kind") == "choice" and not intents.NO.search(text):
            picked = intents.choice(text)
            if picked == "lesson" and self.e._lesson_named(text) is not None:
                picked = None  # "teach me about leaves": that lesson, not the one offered
            if picked:
                self.conv.pop("offer", None)
                self._log_student(text, language, meta, "choose_" + picked)
                if picked == "worksheet":
                    return self.worksheet()
                self.st.pop("after", None)
                return self.e.start_lesson(offer["node_id"])
        if self.st.get("phase") == "awaiting_answer" and self._in_lesson() and intents.thinking(text):
            self._log_student(text, language, meta, "thinking")  # thinking aloud: not a try, Mab Cat waits
            self.say(self._p("thinking_ok"), "happy", support="wait")
            self.e.out.append(expression("listening"))
            return self._done()
        it = intents.classify(text, in_lesson=self._in_lesson(), phase=self.st.get("phase"), offer=bool(offer),
                              paused=bool(self.conv.get("paused")))
        name = it["intent"]
        if offer and offer.get("kind") == "feel" and name in ("statement", "friendly", "yes") and intents.feeling(text) \
                and it.get("kind") not in ("wish", "birthday", "love", "thanks"):
            # the answer to Mab Cat's "How are you?" in free time: "good!" / "not so good"
            self.conv.pop("offer", None)
            self._log_student(text, language, meta, "friendly_feeling")
            bad = intents.feeling(text) == "bad"
            self.say(self._p("f_share_bad" if bad else "chat_glad"), "empathetic" if bad else "happy", small_talk=True)
            self.e.out.append(expression("listening"))
            return self._done()
        if self.st.get("say_back") and name in ("statement", "yes", "no"):
            return self._pass(text, language, meta)  # the child repeats the answer we worked out together
        if name in ("yes", "no"):
            self.conv.pop("offer", None)
            self._log_student(text, language, meta, name)
            self.e.out.append(expression("thinking"))
            return self._offer_answer(offer, name == "yes")
        if offer and not (offer.get("kind") == "continue" and name in ("ask_question", "statement")):
            self.conv.pop("offer", None)  # the conversation moved on
        handler = getattr(self, "_i_" + name, None)
        if handler is None:
            return self._pass(text, language, meta)
        return handler(text, language, meta, it, ctx)

    def _pass(self, text, language, meta):
        """To the AI teacher as before: answers, questions, chat, lesson commands."""
        return self.e.student_message(text, language, meta)

    # ---------------------------------------------------------------- offers
    def _offer_answer(self, offer, yes):
        kind = (offer or {}).get("kind")
        if not yes:
            if kind == "continue":
                self.conv["paused"] = True
                self.say(self._p("pause"), "happy")
                self.e.out.append({"type": "lesson_paused", "session_id": self.session.id})
            else:
                if kind == "resume":
                    self._close_old(offer.get("session_id"))
                self.say(self._p("declined"), "happy")
            return self._done()
        if kind in ("lesson", "choice"):  # "yes" to "a lesson or a worksheet?": the lesson
            self.st.pop("after", None)
            return self.e.start_lesson(offer["node_id"], bool(offer.get("course")))
        if kind == "resume":
            return self.resume_from(offer["session_id"])
        if kind == "continue":
            return self.continue_lesson()
        if kind == "math":
            self._do("math_practice")
            return self._done()
        if kind == "fun":  # "yes" to "sums, or What is this?": the picture game
            return self.fun_game()
        self.say(self._p("declined"), "happy")
        return self._done()

    # ---------------------------------------------------------------- the fun corner (teaching/fun.py)
    def fun_ok(self):
        """Games only while no curriculum is assigned: with one, Mab Cat teaches strictly from it."""
        return not self.e._curricula()

    def nothing_assigned(self, **extra):
        """No lesson to teach: the fun corner when nothing is assigned, else say so."""
        if self.fun_ok():
            self._offer({"kind": "fun"})
            self.say(self._p("fun_offer"), "happy", offer="fun", mode="fun", in_curriculum=False)
        else:
            self.say(self._p("nothing_assigned"), "thinking", **extra)
        return self._done()

    def fun_game(self, sums=False):
        """Sums on the maths board (made up for the child's age: websocket._board_start), or "What is this?"
        on the lesson board (a client without it gets the sums)."""
        if not self.fun_ok():
            return self.worksheet()  # a curriculum is assigned: its own practice
        if sums or not self.st.get("teach"):
            self._do("math_practice")
            return self._done()
        self.st.pop("after", None)
        return self.e.start_fun(self.lang)

    # ---------------------------------------------------------------- worksheets
    def practice_node(self):
        """The lesson to practise: the one the child worked on most recently (in an assigned curriculum)."""
        rows = self.db.execute(select(Progress, CurriculumNode).join(CurriculumNode, CurriculumNode.id == Progress.node_id)
                               .where(Progress.student_id == self.student.id)
                               .order_by(Progress.updated_at.desc()).limit(20)).all()
        allowed = set(self.e._curricula())
        return next((n for _, n in rows if n.curriculum_id in allowed), None)

    def worksheet(self):
        """Questions from the curriculum, one after another on the board, on the lesson learned last. Nothing
        learned yet: the next lesson first. A maths lesson without questions: the maths practice board."""
        node = self.practice_node()
        nxt = student_engine.next_node(self.db, self.student)
        if not node:
            if not nxt:
                return self.nothing_assigned()
            self.say(self._p("worksheet_learn_first", title=nxt["title"]), "happy")
            return self.e.start_lesson(nxt["node_id"])
        out = self.e.start_worksheet(node.id, lead=self._p("worksheet_go", title=node.title))
        if out is not None:
            return out
        cur = self.db.get(Curriculum, node.curriculum_id)
        if cur and "math" in (cur.subject or "").lower():
            self._do("math_practice")
            return self._done()
        if nxt:
            self._offer({"kind": "lesson", "node_id": nxt["node_id"], "title": nxt["title"]})
            self.say(self._p("worksheet_none", title=node.title, next=nxt["title"]), "thinking", offer="lesson")
        else:
            self.say(self._p("worksheet_none", title=node.title, next=node.title), "thinking")
        return self._done()

    # ---------------------------------------------------------------- intents
    FRIENDLY_EMOTION = {"ask_you": "happy", "wish": "excited", "birthday": "excited", "thanks": "happy", "love": "happy",
                        "share_good": "excited", "share_bad": "empathetic"}

    def _i_friendly(self, text, language, meta, it, ctx):
        """Free time: Mab Cat just talks with the child ("How are you?", "Happy Christmas!", "My teacher scolded me").
        Every third happy exchange in a row she gently offers to learn something; never after a sad one."""
        kind = it.get("kind")
        self._log_student(text, language, meta, "friendly_" + kind)
        wish = it.get("wish") or ""
        if kind == "wish" and wish.lower() == "same to you":
            line = self._p("f_same")
        elif kind == "wish" and re.search(r"birthday|जन्मदिन|ജന്മദിന|பிறந்தநாள்|ಹುಟ್ಟುಹಬ್ಬ|పుట్టినరోజు", wish, re.I):
            line = self._p("f_thanks")  # they wished Mab Cat a happy birthday
        else:
            line = self._p("f_" + kind, wish=wish)
        emotion = self.FRIENDLY_EMOTION.get(kind, "happy")
        if kind == "ask_you":
            self._offer({"kind": "feel"})
        if kind == "share_bad":
            self.conv["friendly_n"] = 0
        else:
            self.conv["friendly_n"] = self.conv.get("friendly_n", 0) + 1
            if self.conv["friendly_n"] % 3 == 0 and kind != "ask_you":
                return self._greet_offer(line, emotion=emotion)
        self.say(line, emotion, small_talk=True)
        self.e.out.append(expression("listening"))
        return self._done()

    def _i_worry(self, text, language, meta, it, ctx):
        """The child says someone hurt, hit or bullied them: listen, say it is not their fault, tell a trusted
        grown-up. Recorded for parents and teachers as WELLBEING_CONCERN (the category only; the words are in the
        session's turns as always). A lesson in progress waits."""
        self._log_student(text, language, meta, "worry")
        hlog.event(self.db, self.session, "WELLBEING_CONCERN", self.st.get("node_id"), None, kind="hurt_or_bullied")
        line = self._p("f_worry")
        if self._in_lesson():
            line += " " + self._p("f_worry_lesson")
        self.say(line, "empathetic", small_talk=True)
        self.e.out.append(expression("listening"))
        return self._done()

    # ---------------------------------------------------------------- the camera (with the parent's consent)
    def _camera(self, text, language, meta, ctx, name, **do):
        """Games, the notebook and show and tell need the camera: the socket does them (api/camera.py)."""
        self._log_student(text, language, meta, name)
        if (ctx or {}).get("camera"):
            self._do("camera", what=name, **do)
        else:
            self.say(self._p("camera_needed"), "happy")
        return self._done()

    def free_time(self):
        """Syllabus first: games only when the child is free: no lesson going on, and either nothing assigned or
        a lesson already finished in this session."""
        from ..teaching import stages
        if self._in_lesson():
            return False
        return self.fun_ok() or self.st.get("stage") == stages.LESSON_COMPLETED or bool(self.st.get("after"))

    def _i_camera_game(self, text, language, meta, it, ctx):
        if not self.free_time():
            self._log_student(text, language, meta, "camera_game")
            self.say(self._p("game_lesson_first" if self._in_lesson() else "game_after_lesson"), "happy")
            return self._done()
        return self._camera(text, language, meta, ctx, "camera_game", kind=it.get("kind"))

    def _i_notebook(self, text, language, meta, it, ctx):
        return self._camera(text, language, meta, ctx, "notebook")

    def _i_show_tell(self, text, language, meta, it, ctx):
        if not (ctx or {}).get("camera"):
            return self._pass(text, language, meta)  # without the camera "what is this?" is just a question
        return self._camera(text, language, meta, ctx, "show_tell")

    def _i_play_game(self, text, language, meta, it, ctx):
        self._log_student(text, language, meta, "play_game")
        if self.fun_ok():
            return self.fun_game(sums=bool(intents.SUMS.search(text)))
        return self.worksheet()  # "let's play" with a curriculum: a worksheet from it

    def _i_start_worksheet(self, text, language, meta, it, ctx):
        self._log_student(text, language, meta, "start_worksheet")
        return self.worksheet()

    def _i_greeting(self, text, language, meta, it, ctx):
        self._log_student(text, language, meta, "greeting")
        if self._in_lesson():
            self._offer({"kind": "continue"})
            self.say(f"{self._p('hello')} {self._p('continue_q')}", "happy")
            return self._done()
        return self.greet()

    def _i_start_learning(self, text, language, meta, it, ctx):
        if self._in_lesson():
            self._log_student(text, language, meta, "start_learning")
            self.say(self._p("continue_lesson"), "happy")
            return self.continue_lesson(lead=False)
        after = self.st.get("after")
        if after and after.get("next") and re.search(r"\bnext\b", text, re.I):
            return self.e.student_message(text, language, meta)  # "next lesson" after the stars
        named = self.e._lesson_named(text)
        if named:
            return self.e.student_message(text, language, meta)  # "teach me about leaves": that one now
        self._log_student(text, language, meta, "start_learning")
        nxt = student_engine.next_node(self.db, self.student)
        if named == "":  # they named something that is not in their lessons
            if nxt:
                self._offer({"kind": "lesson", "node_id": nxt["node_id"], "title": nxt["title"]})
                self.say(self._p("topic_not_assigned", next=nxt["title"]), "thinking", in_curriculum=False)
            else:
                return self.nothing_assigned(in_curriculum=False)
            return self._done()
        res = self.resumable()
        if res:
            s, node = res
            self._offer({"kind": "resume", "session_id": s.id, "node_id": node.id, "title": node.title})
            self.say(self._p("resume_offer", title=node.title), "happy")
            return self._done()
        if not nxt:
            return self.nothing_assigned()
        self._offer({"kind": "lesson", "node_id": nxt["node_id"], "title": nxt["title"]})
        last = self.last_learned()
        self.say(self._p("subject_offer", last=last, next=nxt["title"]) if last and last != nxt["title"] else
                 self._p("subject_first", next=nxt["title"]), "happy", offer="lesson")
        return self._done()

    def _subject_curricula(self, subject):
        words = SUBJECT_WORDS.get(subject, (subject,))
        out = []
        for cid in self.e._curricula():
            c = self.db.get(Curriculum, cid)
            blob = f"{c.subject or ''} {c.title or ''}".lower() if c else ""
            if c and any(w in blob for w in words):
                out.append(cid)
        return out

    def _next_in(self, cids):
        done = {p.node_id: p for p in self.db.scalars(select(Progress).where(Progress.student_id == self.student.id))}
        first = None
        for cid in cids:
            for n in service.leaf_nodes_in_order(self.db, cid):
                first = first or n
                p = done.get(n.id)
                if not p or not p.completed:
                    return n, False
        return first, True

    def _i_select_subject(self, text, language, meta, it, ctx):  # noqa: C901
        subject = it.get("subject")
        cids = self._subject_curricula(subject)
        if subject == "math" and not self._in_lesson() and PRACTICE.search(text or ""):
            return self._pass_math(text, language, meta)  # "practise sums": the board, with the curriculum's sums
        if not cids:
            if self._in_lesson():
                return self._pass(text, language, meta)  # the lesson goes on; no board over it
            if subject == "math":
                return self._pass_math(text, language, meta)
            self._log_student(text, language, meta, "select_subject")
            titles = [self.db.get(Curriculum, c).title for c in self.e._curricula()][:4]
            if titles:
                self.say(self._p("subject_none", subject=SUBJECT_NAMES.get(subject, subject), list=", ".join(titles)),
                         "thinking", in_curriculum=False)
            else:
                return self.nothing_assigned(in_curriculum=False)
            return self._done()
        self._log_student(text, language, meta, "select_subject")
        node, all_done = self._next_in(cids)
        if not node:
            self.say(self._p("nothing_assigned"), "thinking")
            return self._done()
        self._offer({"kind": "lesson", "node_id": node.id, "title": node.title})
        if all_done:
            self.say(self._p("subject_done", subject=SUBJECT_NAMES.get(subject, subject), next=node.title), "happy")
            return self._done()
        last = self.last_learned(subject)
        self.say(self._p("subject_offer", last=last, next=node.title) if last and last != node.title else
                 self._p("subject_first", next=node.title), "happy", offer="lesson")
        return self._done()

    def _pass_math(self, text, language, meta):
        """The practice board. Its sums come from the student's curricula (websocket._board_start); with none
        there, Mab Cat says so (made-up sums only in curiosity mode)."""
        self._log_student(text, language, meta, "select_subject")
        self._do("math_practice")
        return self._done()

    def _i_pause_learning(self, text, language, meta, it, ctx):
        self._log_student(text, language, meta, "pause_learning")
        self.conv["paused"] = True
        self.e.out.append({"type": "lesson_paused", "session_id": self.session.id})
        self.say(self._p("pause"), "happy")
        return self._done()

    def _i_resume_learning(self, text, language, meta, it, ctx):
        self._log_student(text, language, meta, "resume_learning")
        if self._in_lesson():
            return self.continue_lesson()
        res = self.resumable()
        if res:
            return self.resume_from(res[0].id)
        nxt = student_engine.next_node(self.db, self.student)
        if nxt:
            self._offer({"kind": "lesson", "node_id": nxt["node_id"], "title": nxt["title"]})
        self.say(self._p("nothing_to_resume"), "thinking")
        return self._done()

    def _helpless(self, text):
        """ "Can you help me, I have no idea" (not "give me a hint"): smaller pieces / a small example at once."""
        from ..teaching.teacher import DONT_KNOW
        return bool(DONT_KNOW.search(text)) and not re.search(r"\b(hint|clue)\b", text, re.I)

    def _i_request_hint(self, text, language, meta, it, ctx):
        if self._in_lesson() and self.st.get("phase") == "awaiting_answer":
            if self._helpless(text):  # the question's own help, from a small worked example
                return self._pass(text, language, meta)
            self._log_student(text, language, meta, "request_hint")
            self.e.give_hint()
            return self._done()
        if self._in_lesson():
            self._log_student(text, language, meta, "request_hint")
            self.e.smaller_steps() if self.st.get("steps") else self.e.explain_step_again()
            return self._done()
        return self._pass(text, language, meta)

    def _i_request_explanation(self, text, language, meta, it, ctx):
        if self._in_lesson():
            self._log_student(text, language, meta, "request_explanation")
            if self.st.get("phase") == "awaiting_answer":
                self.e.explain_question_again()
            elif self.st.get("steps"):
                self.e.smaller_steps()
            else:
                self.e.explain_step_again()
            return self._done()
        return self._pass(text, language, meta)

    def _lesson_cmd(self, text, language, meta, it, ctx):
        if self._in_lesson() and self.st.get("phase") == "awaiting_answer":
            if it["intent"] == "stop_learning":
                self._log_student(text, language, meta, "stop_learning")
                return self.e._close_lesson()
            if it["intent"] in ("repeat_explanation", "previous_step"):
                self._log_student(text, language, meta, it["intent"])
                self.e.repeat_question()
                return self._done()
        self.conv.pop("paused", None)
        self.conv.pop("interrupted", None)
        return self.e.student_message(text, language, meta)

    _i_repeat_explanation = _i_next_step = _i_previous_step = _i_stop_learning = _lesson_cmd

    def _i_end_session(self, text, language, meta, it, ctx):
        self._log_student(text, language, meta, "end_session")
        self.say(self._p("bye"), "happy")
        self._do("end_session")
        return self._done()

    def _i_ask_question(self, text, language, meta, it, ctx):
        return self._pass(text, language, meta)

    def _i_statement(self, text, language, meta, it, ctx):
        if not self._in_lesson() and not self.st.get("after") and lesson_board.wants_lesson(text) is False \
                and self._wants_math(text):
            return self._pass_math(text, language, meta)
        return self._pass(text, language, meta)

    @staticmethod
    def _wants_math(text):
        from ..board import math_practice
        return math_practice.wants_math(text)

    # ---------------------------------------------------------------- continuing
    def continue_lesson(self, lead=True):
        """Back to the lesson after a pause, a question or an interruption: the step that was being taught
        (said again from its start), or the question that is waiting for an answer."""
        self.conv.pop("paused", None)
        self.conv.pop("offer", None)
        self.conv.pop("interrupted", None)
        self.e.out.append({"type": "lesson_resumed", "session_id": self.session.id})
        if not self._in_lesson():
            self.say(self._p("nothing_to_resume"), "thinking")
            return self._done()
        if lead:
            self.say(self._p("resume"), "happy")
        if self.st.get("phase") == "teaching":
            self.e._show_step()
        else:
            self.e.repeat_question()
        return self._done()

    def resume_from(self, session_id, quiet=False):
        """Carry an unfinished lesson over from an earlier session (same student; still assigned)."""
        old = self.db.get(TeachingSession, session_id)
        state = old.state if old and old.student_id == self.student.id and isinstance(old.state, dict) else {}
        node = self.db.get(CurriculumNode, state.get("node_id")) if state.get("node_id") else None
        if not node or node.archived or node.curriculum_id not in self.e._curricula():
            self.say(self._p("nothing_to_resume"), "thinking")
            return self._done()
        board = bool(state.get("steps"))
        if board and self._lesson_changed(old, state, node):
            # the teacher approved another plan or edited this one since: the new lesson, from its first step
            self._close_old(session_id)
            return self.e.start_lesson(node.id, bool(state.get("course")))
        if board and not self.st.get("teach"):  # the lesson was on a board this client cannot show
            self._close_old(session_id)
            return self.e.start_lesson(node.id, bool(state.get("course")))
        keep = {k: self.st[k] for k in ("teach", "conv") if k in self.st}
        self.e.state = {**{k: state[k] for k in LESSON_KEYS if k in state}, **keep}
        self.conv.pop("offer", None)
        self.session.node_id, self.session.curriculum_id = node.id, node.curriculum_id
        self._close_old(session_id)
        if not quiet:
            self.say(self._p("continue_lesson"), "happy")
        st = self.e.state
        msg = {"type": "lesson_update", "session_id": self.session.id, "node_id": node.id, "title": node.title,
               "plan_id": st.get("plan_id"), "questions": len(st.get("questions") or []), "step": "resumed",
               "resumed_from": session_id}
        if board:
            msg.update(board_steps=len(st["steps"]), steps_by=st.get("steps_by"), course=bool(st.get("course")))
        self.e.out.append(msg)
        if st.get("phase") == "teaching" and board:
            self.e.refresh_steps(node)  # the same plan, built again: settings such as picture games apply now
            self.e._show_step()
        else:
            self.e.repeat_question()
        return self._done()

    def _lesson_changed(self, old, state, node):
        """Was the lesson changed since this session saved it? Another plan is taught now (approved, or the
        unreviewed draft is no longer used), or the plan was edited after the session last moved."""
        from ..curriculum import lesson_planner
        plan = lesson_planner.taught_plan(self.db, node)
        if plan is None or plan.id != state.get("plan_id"):
            return True
        at, upd = old.updated_at, plan.updated_at
        if at is None or upd is None:
            return False
        strip = lambda d: d.replace(tzinfo=None) if d.tzinfo else d  # noqa: E731
        return strip(upd) > strip(at)

    def _close_old(self, session_id):
        old = self.db.get(TeachingSession, session_id) if session_id else None
        if old and old.student_id == self.student.id:
            old.state = {**(old.state or {}), "resumed_by": self.session.id}
            if old.status == "active":
                old.status, old.ended_at = "ended", utcnow()

    # ---------------------------------------------------------------- interruptions
    def interrupted(self, info):
        """The child talked over Mab Cat (or tapped her). Remember what she was saying."""
        if self._in_lesson():
            self.conv["interrupted"] = {"phase": self.st.get("phase"), "step": self.st.get("step"),
                                        "q_index": self.st.get("q_index"), **(info or {})}
        return self._done()

    def held(self):
        """True while the lesson must not move on by itself (paused, or waiting after an interruption)."""
        return bool(self.conv.get("paused") or self.conv.get("interrupted") or
                    (self.conv.get("offer") or {}).get("kind") == "continue")
