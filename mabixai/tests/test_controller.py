"""The conversation controller (teaching/stages.py, teaching/checks.py): the spec's interactive tests 1-10.

Each lesson step explains one idea, asks ONE question and waits for the child. Only the child's words or a
tap move the lesson on; the screen's timer ("teach_next" with auto) is refused with `teach_held`. Every stage
move is checked against stages.TRANSITIONS (MABCAT_STRICT_STAGES=1 in conftest: a wrong move fails the test).

Real: the server, its database, the WebSocket protocol, the offline lesson steps. No language model (offline).
"""
from sqlalchemy import select

from mabixai.backend.teaching import checks, stages
from mabixai.tests.test_conversation import app, client, end, home, open_session, said, send, until_said  # noqa: F401
from mabixai.tests.test_mabcat import recv_until, ws_auth

DEVICE = "/ws/mabcat/mabcat-conv"


def state(client, home, session_id):
    r = client.get(f"/api/v1/sessions/{session_id}/state", headers=home["parent"])
    assert r.status_code == 200, r.text
    return r.json()


def start(ws, home, title="Photosynthesis"):
    """A session and a lesson: returns (session id, the first step shown)."""
    started, _ = open_session(ws, home)
    send(ws, type="start_lesson", node_id=home["ids"][title])
    got, _ = recv_until(ws, {"teach_show"})
    until_said(ws)
    return started["session_id"], got[-1]


def to_step(ws, n):
    """Tap Next until step n is on the screen (a tap is the child's own move)."""
    for step in range(1, n):
        send(ws, type="teach_next", step=step)
        show = recv_until(ws, {"teach_show"})[0][-1]
        until_said(ws)
    return show


def quiet(ws, sid):
    """Nothing more for this turn: a heartbeat's answer comes next, not a new step."""
    send(ws, type="heartbeat")
    got, _ = recv_until(ws, {"heartbeat_ack", "pong"})
    assert not any(g["type"] in ("teach_show", "quiz_question") for g in got), got
    return got


# ---------------------------------------------------------------- unit
def test_the_stage_machine_refuses_moves_that_skip_the_child():
    st = {}
    stages.to(st, stages.LOADING_CURRICULUM)
    stages.to(st, stages.EXPLAINING_CONCEPT)
    stages.to(st, stages.ASKING_QUESTION)
    stages.to(st, stages.WAITING_FOR_STUDENT)
    for bad in (stages.EVALUATING_ANSWER, stages.RE_EXPLAINING, stages.GUIDED_PRACTICE):
        assert not stages.allowed(stages.WAITING_FOR_STUDENT, bad)  # only through the child's input
    try:
        stages.to(st, stages.EVALUATING_ANSWER, "test")
        raise AssertionError("an answer was evaluated with no answer")
    except stages.InvalidTransition:
        pass
    assert st["stage"] == stages.WAITING_FOR_STUDENT and st["stage_log"][-1] == stages.WAITING_FOR_STUDENT
    for src in stages.ALL:  # every stage can be left (no dead ends) and pausing is always possible
        assert stages.TRANSITIONS.get(src) or src in stages.ALWAYS
        assert stages.allowed(src, stages.PAUSED)


def test_checks_never_show_the_answer_and_judge_the_childs_words():
    step = {"kind": "explain", "lines": ["Chlorophyll is a green pigment that traps energy from sunlight."],
            "say": "Chlorophyll is a green pigment that traps energy from sunlight."}
    other = {"kind": "explain", "lines": ["Stomata are tiny openings on a leaf."], "say": "Stomata are tiny openings."}
    chk = checks.make(step, "en", [step, other])
    assert chk["kind"] == "cloze" and chk["answer"] == "Chlorophyll" and "answer" not in checks.public(chk)
    assert "Chlorophyll" not in chk["question"] and "____" in chk["board"]
    assert checks.judge(chk, "it is chlorophyll") == "correct" and checks.judge(chk, "banana") == "wrong"
    one = checks.help_ladder(chk, 1, "en")
    two = checks.help_ladder(chk, 2, "en")
    three = checks.help_ladder(chk, 3, "en")
    assert "C" in one[0] and not one[2]  # the idea again and the first letter
    assert "chlorophyll" in two[0].lower() and not two[2]  # a choice of two
    assert "Chlorophyll" in three[0] and three[2]  # said by Mab Cat, then the child says it back
    assert checks.make({"kind": "find", "lines": ["x"]}, "en", []) is None
    s = checks.make({"kind": "explain", "lines": ["7 + 5 = 12"], "say": "Seven plus five"}, "en", [])
    # a worked example shows its answer: the child tries one just like it
    assert s["kind"] == "sum" and s["answer"] == "13" and s["question"].startswith("Now you try")
    assert checks.judge(s, "thirteen") == "correct" and checks.judge(s, "12") == "wrong"
    s = checks.make({"kind": "explain", "lines": ["What is 9 - 4?"], "say": ""}, "en", [])
    assert s["answer"] == "5" and not s["question"].startswith("Now")


# ---------------------------------------------------------------- 1. it waits after asking
def test_1_it_asks_one_question_and_waits(client, home):
    with client.websocket_connect(DEVICE) as ws:
        sid, show = start(ws, home)
        assert show["step"] == 1 and show["waiting_for_student"] is True and show["auto_next"] is False
        assert show["check"]["question"] in show["lines"][-1] or show["check"]["question"]
        s = state(client, home, sid)
        assert s["stage"] == stages.WAITING_FOR_STUDENT and s["step"] == 1 and s["check"]["kind"] == "ready"
        assert s["stage_log"][-3:] == [stages.EXPLAINING_CONCEPT, stages.ASKING_QUESTION, stages.WAITING_FOR_STUDENT]
        quiet(ws, sid)
        assert state(client, home, sid)["step"] == 1  # still there: nothing moved by itself
        end(ws)


# ---------------------------------------------------------------- 2. "I don't know"
def test_2_i_dont_know_teaches_the_same_step_again(client, home):
    with client.websocket_connect(DEVICE) as ws:
        sid, _ = start(ws, home)
        to_step(ws, 2)
        send(ws, type="student_message", text="I don't know", input="voice")
        got = until_said(ws)
        r = got[-1]
        assert r["support"] == "smaller" and r["waiting_for_student"] is True  # smaller pieces at once, no clue
        assert "one small piece" in r["text"] and "green plants make their own food" in r["text"]
        board = next(g for g in got if g["type"] == "teach_show")
        assert board["step"] == 2 and board["support"] == "smaller" and board["lines"][0].startswith("1. ")
        s = state(client, home, sid)
        assert s["step"] == 2 and s["help_level"] >= 1 and s["stage"] == stages.WAITING_FOR_STUDENT
        assert stages.RE_EXPLAINING in s["stage_log"]
        end(ws)


# ---------------------------------------------------------------- 3. wrong: easier each time, never skipped
def test_3_a_wrong_answer_gets_an_easier_question(client, home):
    from mabixai.backend.db import session_scope
    from mabixai.backend.models import Attempt, Progress
    with client.websocket_connect(DEVICE) as ws:
        sid, _ = start(ws, home)
        to_step(ws, 3)  # "____ is a green pigment that traps energy from sunlight."
        with session_scope() as db:
            before = db.scalar(select(Progress.mastery).where(Progress.student_id == home["student"]["id"],
                                                              Progress.node_id == home["ids"]["Photosynthesis"]))
        send(ws, type="student_message", text="banana", input="voice")
        one = until_said(ws)[-1]
        assert one["support"] == "reteach" and "C" in one["text"]  # the idea again with its first letter
        send(ws, type="student_message", text="mango", input="voice")
        two = until_said(ws)[-1]
        assert "chlorophyll" in two["text"].lower() and " or " in two["text"]  # a choice of two
        assert stages.GUIDED_PRACTICE in state(client, home, sid)["stage_log"]
        send(ws, type="student_message", text="apple", input="voice")
        three = until_said(ws)[-1]
        assert "Chlorophyll" in three["text"] and state(client, home, sid)["step"] == 3  # told, said back next
        send(ws, type="student_message", text="Chlorophyll", input="voice")
        got = recv_until(ws, {"teach_show"})[0]
        assert got[-1]["step"] == 4  # only now, after the child said it
        until_said(ws)
        with session_scope() as db:
            tries = db.scalars(select(Attempt).where(Attempt.session_id == sid, Attempt.evaluator == "check")).all()
            after = db.scalar(select(Progress.mastery).where(Progress.student_id == home["student"]["id"],
                                                             Progress.node_id == home["ids"]["Photosynthesis"]))
        assert len(tries) == 3 and not any(t.correct for t in tries)  # every answer recorded...
        assert after == before  # ...but a step's small check does not count as mastery (the quiz does)
        end(ws)


# ---------------------------------------------------------------- 4. correct: praise, why, next step
def test_4_a_correct_answer_moves_on(client, home):
    with client.websocket_connect(DEVICE) as ws:
        sid, _ = start(ws, home)
        to_step(ws, 3)
        send(ws, type="student_message", text="It is chlorophyll", input="voice")
        got = recv_until(ws, {"teach_show"})[0]
        praise = next(g for g in got if g["type"] == "teacher_response")
        assert "green pigment" in praise["text"]  # why it is right: the curriculum's own line
        assert got[-1]["step"] == 4 and got[-1]["check"]["kind"] == "term"
        until_said(ws)
        s = state(client, home, sid)
        assert s["step"] == 4 and s["stage"] == stages.WAITING_FOR_STUDENT and s["help_level"] == 0
        assert stages.EVALUATING_ANSWER in s["stage_log"] and stages.ADVANCING_STEP in s["stage_log"]
        end(ws)


# ---------------------------------------------------------------- 5. barge-in
def test_5_talking_over_mab_cat_stops_her_and_the_step_waits(client, home):
    with client.websocket_connect(DEVICE) as ws:
        sid, _ = start(ws, home)
        to_step(ws, 2)
        send(ws, type="interrupt", reason="voice")
        assert recv_until(ws, {"interrupt_ack"})[0][-1]["reason"] == "voice"
        assert state(client, home, sid)["interrupted"] is True
        send(ws, type="teach_next", step=2, auto=True)  # her screen's timer
        assert recv_until(ws, {"teach_held"})[0][-1]["reason"] == "interrupted"
        send(ws, type="student_message", text="Photosynthesis", input="voice")  # what the child said
        got = recv_until(ws, {"teach_show"})[0]
        assert got[-1]["step"] == 3
        until_said(ws)
        assert state(client, home, sid)["interrupted"] is False
        end(ws)


# ---------------------------------------------------------------- 6. Malayalam keeps the lesson where it is
def test_6_switching_to_malayalam_keeps_the_step_and_its_question(client, home):
    with client.websocket_connect(DEVICE) as ws:
        sid, _ = start(ws, home)
        to_step(ws, 3)
        send(ws, type="student_message", text="banana", input="voice")  # one help already
        until_said(ws)
        send(ws, type="student_message", text="Can we speak in Malayalam?", input="voice")
        got = recv_until(ws, {"teach_show"})[0]
        show = got[-1]
        assert show["step"] == 3 and show["language"] == "ml" and show["check"] and show["waiting_for_student"]
        until_said(ws)
        s = state(client, home, sid)
        assert s["step"] == 3 and s["language"] == "ml" and s["help_level"] == 1
        assert s["stage"] == stages.WAITING_FOR_STUDENT
        send(ws, type="teach_next", step=3, auto=True)
        assert recv_until(ws, {"teach_held"})[0][-1]["reason"] == "waiting_for_student"
        send(ws, type="student_message", text="English please")
        recv_until(ws, {"teach_show"})
        until_said(ws)
        end(ws)


# ---------------------------------------------------------------- 7. silence
def test_7_silence_never_moves_the_lesson_on(client, home):
    with client.websocket_connect(DEVICE) as ws:
        sid, _ = start(ws, home)
        to_step(ws, 4)  # "What does Photosynthesis mean?"
        for _ in range(3):  # the screen's timer, again and again
            send(ws, type="teach_next", step=4, auto=True)
            held = recv_until(ws, {"teach_held"})[0][-1]
            assert held["reason"] == "waiting_for_student" and held["step"] == 4
        quiet(ws, sid)
        s = state(client, home, sid)
        assert s["step"] == 4 and s["stage"] == stages.WAITING_FOR_STUDENT and s["stage_errors"] == 0
        end(ws)


# ---------------------------------------------------------------- 8. a question of their own
def test_8_an_unrelated_question_is_answered_then_the_same_step(client, home):
    with client.websocket_connect(DEVICE) as ws:
        sid, show = start(ws, home)
        show = to_step(ws, 3)
        q = show["check"]["question"]
        send(ws, type="student_message", text="Why is the sky blue?", input="voice")
        got = until_said(ws)
        got += until_said(ws)
        assert q in said(got) and got[-1]["waiting_for_student"] is True  # back to the same question
        assert not any(g["type"] == "teach_show" for g in got)
        s = state(client, home, sid)
        assert s["step"] == 3 and s["check"]["question"] == q and s["help_level"] == 0
        end(ws)


# ---------------------------------------------------------------- 9. the connection drops
def test_9_a_reconnect_comes_back_to_the_same_step_and_question(client, home):
    with client.websocket_connect(DEVICE) as ws:
        sid, _ = start(ws, home, "Parts of a Leaf")
        show = to_step(ws, 2)
        q = show["check"]["question"]
        send(ws, type="student_message", text="I don't know", input="voice")
        until_said(ws)
    with client.websocket_connect(DEVICE) as ws:  # the Wi-Fi dropped: no session_end
        started, got = open_session(ws, home)
        shown = [g for g in got if g["type"] == "teach_show"]
        assert shown and shown[-1]["step"] == 2 and shown[-1]["check"]["question"] == q
        s = state(client, home, started["session_id"])
        assert s["step"] == 2 and s["stage"] == stages.WAITING_FOR_STUDENT
        send(ws, type="student_message", text="Stomata", input="voice")
        got = recv_until(ws, {"teach_show"})[0]
        assert got[-1]["step"] == 3
        until_said(ws)
        end(ws)


# ---------------------------------------------------------------- 10. two children, two robots
def test_10_two_students_keep_their_own_lessons(client, home):
    parent = home["parent"]
    kid = client.post("/api/v1/students", headers=parent, json={"display_name": "Ravi", "grade": "5", "age": 10,
                                                                "preferred_language": "en"}).json()
    client.put(f"/api/v1/students/{kid['id']}/consent", headers=parent, json={"learning": True, "audio": True})
    dev = client.post("/api/v1/devices", headers=parent, json={"device_id": "mabcat-two", "student_id": kid["id"]}).json()
    cur = client.get(f"/api/v1/students/{home['student']['id']}/library", headers=home["admin"]).json()
    for c in cur:
        cid = c.get("curriculum_id") or c.get("id")
        if cid:
            client.post("/api/v1/assignments", headers=home["admin"], params={"student_id": kid["id"], "curriculum_id": cid})
    with client.websocket_connect(DEVICE) as a, client.websocket_connect("/ws/mabcat/mabcat-two") as b:
        sid_a, _ = start(a, home)
        assert ws_auth(b, dev["device_token"])["type"] == "connected"
        send(b, type="session_start", student_id=kid["id"], tts=False, features=["board", "teach"])
        sid_b = recv_until(b, {"session_started"})[0][-1]["session_id"]
        until_said(b)
        send(b, type="start_lesson", node_id=home["ids"]["Parts of a Leaf"])
        assert recv_until(b, {"teach_show"})[0][-1]["lesson_title"] == "Parts of a Leaf"
        until_said(b)
        to_step(a, 3)
        send(b, type="student_message", text="I don't know", input="voice")
        until_said(b)
        sa, sb = state(client, home, sid_a), state(client, home, sid_b)
        assert sid_a != sid_b and sa["node_id"] != sb["node_id"]
        assert (sa["step"], sa["help_level"]) == (3, 0) and (sb["step"], sb["help_level"]) == (1, 1)
        assert sb["stage"] == sa["stage"] == stages.WAITING_FOR_STUDENT
        r = client.get(f"/api/v1/sessions/{sid_b}/state", headers=home["stranger"])
        assert r.status_code in (403, 404)  # another family cannot see this child's lesson
        end(a)
        end(b)


# ---------------------------------------------------------------- a step's sum: on the writing board
def test_a_steps_sum_opens_the_board_and_the_written_answer_moves_on(client, home):
    """A worked example ("3 + 4 = 7") asks one just like it ("Now you try one! What is 3 plus 5?") on the maths
    board; the child writes or says it; solved, the board closes and only then the lesson goes on."""
    from mabixai.backend.db import session_scope
    from mabixai.backend.models import Attempt, CurriculumNode
    from mabixai.tests import fixtures
    cid = fixtures.add_math_curriculum(home["student"]["id"], ["What is 7 + 5?"],
                                       examples=["3 + 4 = 7. Three plus four makes seven."], title="Counting on")
    with session_scope() as db:
        nid = db.scalars(select(CurriculumNode.id).where(CurriculumNode.curriculum_id == cid)).first()
    with client.websocket_connect(DEVICE) as ws:
        started, _ = open_session(ws, home)
        sid = started["session_id"]
        send(ws, type="start_lesson", node_id=nid)
        recv_until(ws, {"teach_show"})
        until_said(ws)
        send(ws, type="student_message", text="yes", input="voice")
        got, _ = recv_until(ws, {"board_show"})
        show = next(g for g in got if g["type"] == "teach_show")
        assert show["check"]["kind"] == "sum" and "3 plus 5" in show["check"]["question"] and "8" not in show["check"]["question"]
        board = got[-1]
        assert board["lesson"] is True and board["expression"].startswith("3 + 5")
        assert any(g["type"] == "teacher_response" for g in got)  # Mab Cat asked it before the board opened
        send(ws, type="teach_next", step=2, auto=True)  # the timer cannot answer for the child
        assert recv_until(ws, {"teach_held"})[0][-1]["reason"] == "waiting_for_student"
        send(ws, type="student_message", text="8")
        got, _ = recv_until(ws, {"board_result"})
        assert got[-1]["correct"]
        until_said(ws)
        send(ws, type="board_next", board_id=board["board_id"])
        got, _ = recv_until(ws, {"quiz_question"})
        types = [g["type"] for g in got]
        assert "board_close" in types and types.index("board_close") < types.index("quiz_question")
        with session_scope() as db:
            tries = db.scalars(select(Attempt).where(Attempt.session_id == sid, Attempt.evaluator == "check-board")).all()
        assert len(tries) == 1 and tries[0].correct
        assert stages.EVALUATING_ANSWER in state(client, home, sid)["stage_log"]
        send(ws, type="teach_close")
        recv_until(ws, {"teach_close"})
        end(ws)


# ---------------------------------------------------------------- "I don't know" by meaning, and "help me"
def test_help_me_or_no_idea_in_any_words_gets_smaller_pieces_at_once(client, home):
    from mabixai.backend.teaching import teacher
    for t in ("can you help me, I don't have any idea", "I didn't understand", "hmm", "no", "nothing",
              "I'm stuck", "too hard", "എനിക്ക് മനസ്സിലായില്ല", "मदद करो"):
        assert teacher.means_dont_know(t, use_llm=False), t
    for t in ("chlorophyll", "it is the green pigment", "Is it the sun?"):
        assert not teacher.means_dont_know(t, use_llm=False), t
    assert not teacher._nothing("No", expected="no")  # "No" is the answer wanted: an answer
    for words in ("Can you help me? I don't have any idea", "hmm"):
        with client.websocket_connect(DEVICE) as ws:
            sid, _ = start(ws, home)
            to_step(ws, 3)  # "____ is a green pigment ..."
            send(ws, type="student_message", text=words, input="voice")
            r = until_said(ws)[-1]
            assert r["support"] == "smaller" and "one small piece" in r["text"], (words, r["text"])
            assert "green pigment" in r["text"] and " or " in r["text"]  # its own words, then a choice of two
            assert "starts with" not in r["text"]  # no first-letter hint
            assert state(client, home, sid)["step"] == 3
            end(ws)


def test_with_a_model_a_reply_that_means_i_dont_know_is_not_a_wrong_answer(client, home, monkeypatch):
    from mabixai.backend.teaching import llm, teacher
    monkeypatch.setattr(llm, "available", lambda: True)
    monkeypatch.setattr(llm, "chat_json", lambda msgs, **kw: {"meaning": "dont_know"} if "trying to answer" in
                        msgs[-1]["content"] else (_ for _ in ()).throw(llm.LLMUnavailable("off")))
    assert teacher.means_dont_know("my brain is empty today", "What is chlorophyll?")
    with client.websocket_connect(DEVICE) as ws:
        sid, _ = start(ws, home)
        to_step(ws, 3)
        send(ws, type="student_message", text="my brain is empty today", input="voice")
        r = until_said(ws)[-1]
        assert r["support"] == "smaller"
        end(ws)
