"""The conversation stage: where Mab Cat is in a lesson, and which moves are allowed.

Only the backend moves the lesson on (TeacherEngine through `to()`); the language model only writes words.
The stage is kept in the teaching session's state (`state["stage"]`), so it survives a reconnect or a
server restart, and every move is checked against TRANSITIONS. A move that is not allowed is a bug: it is
logged with both stages and counted in `state["stage_errors"]`; with MABCAT_STRICT_STAGES=1 (the tests) it
raises instead.

WAITING_FOR_STUDENT is a real wait: in it the lesson moves on only on the child's words or a tap — never on a
timer (a screen's automatic "next" is refused with `teach_held`, see TeacherEngine.teach).
"""
import logging
import os

log = logging.getLogger("mabcat.stages")

GREETING = "GREETING"
LESSON_SELECTION = "LESSON_SELECTION"
LOADING_CURRICULUM = "LOADING_CURRICULUM"
EXPLAINING_CONCEPT = "EXPLAINING_CONCEPT"
ASKING_QUESTION = "ASKING_QUESTION"
WAITING_FOR_STUDENT = "WAITING_FOR_STUDENT"
PROCESSING_STUDENT_INPUT = "PROCESSING_STUDENT_INPUT"
EVALUATING_ANSWER = "EVALUATING_ANSWER"
RE_EXPLAINING = "RE_EXPLAINING"
GUIDED_PRACTICE = "GUIDED_PRACTICE"
CONFIRMING_UNDERSTANDING = "CONFIRMING_UNDERSTANDING"
ADVANCING_STEP = "ADVANCING_STEP"
LESSON_COMPLETED = "LESSON_COMPLETED"
INTERRUPTED = "INTERRUPTED"
PAUSED = "PAUSED"

ALL = (GREETING, LESSON_SELECTION, LOADING_CURRICULUM, EXPLAINING_CONCEPT, ASKING_QUESTION, WAITING_FOR_STUDENT,
       PROCESSING_STUDENT_INPUT, EVALUATING_ANSWER, RE_EXPLAINING, GUIDED_PRACTICE, CONFIRMING_UNDERSTANDING,
       ADVANCING_STEP, LESSON_COMPLETED, INTERRUPTED, PAUSED)

# from -> the stages it may go to. Any stage may go to LOADING_CURRICULUM (a new lesson, a worksheet), to
# PAUSED / INTERRUPTED, to LESSON_COMPLETED (the lesson stopped) and to GREETING (a new session); those are
# added below.
TRANSITIONS = {
    GREETING: {LESSON_SELECTION, PROCESSING_STUDENT_INPUT},
    LESSON_SELECTION: {PROCESSING_STUDENT_INPUT},
    LOADING_CURRICULUM: {EXPLAINING_CONCEPT, ASKING_QUESTION},
    EXPLAINING_CONCEPT: {ASKING_QUESTION, WAITING_FOR_STUDENT},  # find/draw steps wait for a tap, no question
    ASKING_QUESTION: {WAITING_FOR_STUDENT},
    WAITING_FOR_STUDENT: {PROCESSING_STUDENT_INPUT, EXPLAINING_CONCEPT, ASKING_QUESTION, ADVANCING_STEP},  # a tap: Again / Back / Next; the question again
    PROCESSING_STUDENT_INPUT: {EVALUATING_ANSWER, ASKING_QUESTION, WAITING_FOR_STUDENT, EXPLAINING_CONCEPT,
                               ADVANCING_STEP, LESSON_SELECTION, RE_EXPLAINING, GUIDED_PRACTICE},
    EVALUATING_ANSWER: {ADVANCING_STEP, RE_EXPLAINING, GUIDED_PRACTICE, CONFIRMING_UNDERSTANDING, ASKING_QUESTION,
                        WAITING_FOR_STUDENT},
    RE_EXPLAINING: {EXPLAINING_CONCEPT, ASKING_QUESTION, WAITING_FOR_STUDENT, GUIDED_PRACTICE},
    GUIDED_PRACTICE: {ASKING_QUESTION, WAITING_FOR_STUDENT},
    CONFIRMING_UNDERSTANDING: {ADVANCING_STEP, WAITING_FOR_STUDENT},
    ADVANCING_STEP: {EXPLAINING_CONCEPT, ASKING_QUESTION, WAITING_FOR_STUDENT},
    LESSON_COMPLETED: {LESSON_SELECTION, PROCESSING_STUDENT_INPUT},
    INTERRUPTED: {PROCESSING_STUDENT_INPUT, EXPLAINING_CONCEPT, ASKING_QUESTION, WAITING_FOR_STUDENT},
    PAUSED: {PROCESSING_STUDENT_INPUT, EXPLAINING_CONCEPT, ASKING_QUESTION, WAITING_FOR_STUDENT},
}
ALWAYS = {LOADING_CURRICULUM, PAUSED, INTERRUPTED, LESSON_COMPLETED, GREETING}


class InvalidTransition(RuntimeError):
    pass


def strict():
    return os.environ.get("MABCAT_STRICT_STAGES") == "1"


def allowed(src, dst):
    return src is None or src == dst or dst in ALWAYS or dst in TRANSITIONS.get(src, ())


def to(state, dst, why=""):
    """Move the stage kept in `state` (a teaching session's state dict) to `dst`. Returns `dst`."""
    if dst not in ALL:
        raise ValueError(f"unknown stage {dst}")
    src = state.get("stage")
    if not allowed(src, dst):
        msg = f"stage {src} -> {dst} is not allowed ({why})"
        if strict():
            raise InvalidTransition(msg)
        log.error(msg)
        state["stage_errors"] = state.get("stage_errors", 0) + 1
    state["stage"] = dst
    hist = state.setdefault("stage_log", [])
    hist.append(dst)
    del hist[:-12]  # the last few moves, for the trace and for debugging
    return dst


def waiting(state):
    return state.get("stage") == WAITING_FOR_STUDENT
