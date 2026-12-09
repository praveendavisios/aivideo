"""Mab Cat's board: math problems, handwriting reading, and the board messages on the teaching socket.

Handwriting is tested with finger-style digits drawn from Mab Cat's own stroke glyphs plus random
slant, size and wobble (seeds different from the ones used for training).
"""
import json
import math

import numpy as np
import pytest
from fastapi.testclient import TestClient

from mabixai.backend.board import glyphs, handwriting, math_practice as mp
from mabixai.tests import fixtures
from mabixai.tests.test_mabcat import login, recv_spoken, recv_until, ws_auth

needs_model = pytest.mark.skipif(not handwriting.available(), reason="digit model file missing")


def child_strokes(text, box=mp.ANSWER_BOX, seed=0, slant=None):
    """How a child might write `text` in the answer box: wobbly, slanted, not quite centred."""
    rng = np.random.default_rng(seed)
    x, y, w, h = box
    height = h * rng.uniform(0.55, 0.85)
    width = glyphs.tokens_width([text]) * height
    strokes, _ = glyphs.write([text], x + (w - width) / 2 + rng.uniform(-15, 15), y + (h - height) / 2, height)
    a = math.radians(slant if slant is not None else rng.normal(0, 7))
    out = []
    for s in strokes:
        p = np.asarray(s, float)
        c = p.mean(axis=0)
        p = (p - c) @ np.array([[math.cos(a), -math.sin(a)], [math.sin(a), math.cos(a)]]).T + c
        t = np.linspace(0, 1, len(p))[:, None]
        p += rng.normal(0, 3, (1, 2)) * np.sin(t * math.pi * rng.uniform(1, 3)) + rng.normal(0, 1, p.shape)
        out.append([[float(px), float(py), i * 15.0] for i, (px, py) in enumerate(p)])
    return out


def mirror(strokes, box=mp.ANSWER_BOX):
    cx = box[0] + box[2] / 2
    return [[[2 * cx - x, y, t] for x, y, t in s] for s in strokes]


# ---------------------------------------------------------------- problems
def test_glyphs_fit_the_board():
    for tok in list("0123456789") + ["+", "-", "=", "?", "×", "÷"]:
        assert tok in glyphs.GLYPHS
    p = mp.Problem("add", 12, 7, 3, 1, 5)
    for step in p.steps() + p.solution_steps() + p.counting_dots() + p.model_digit_steps(3):
        pts = step["points"] if step["op"] == "stroke" else [[step["x"], step["y"]]]
        for x, y in pts:
            assert 0 <= x <= mp.BOARD_W and 0 <= y <= mp.BOARD_H, (step, x, y)


def test_counting_dots_stay_apart_and_out_of_the_answer_box():
    for op in ("add", "sub"):
        for a in range(1, 11):
            for b in range(1, 11 if op == "add" else a + 1):
                p = mp.Problem(op, a, b, 2, 1, 5)
                dots = [d for d in p.counting_dots() if d["op"] == "dot"]
                assert len(dots) == (a + b if op == "add" else a)
                for i, d in enumerate(dots):
                    assert d["x"] + d["r"] < mp.ANSWER_BOX[0] - 6 and d["y"] + d["r"] < 300, (op, a, b, d)
                    for e in dots[i + 1:]:
                        assert math.hypot(d["x"] - e["x"], d["y"] - e["y"]) >= d["r"] + e["r"] + 4, (op, a, b)


@pytest.mark.parametrize("level", [1, 2, 3, 4])
def test_problems_are_right_for_the_level(level):
    import random
    rng = random.Random(level)
    for _ in range(300):
        op, a, b = mp.make_problem(level, rng)
        c = a + b if op == "add" else a - b
        assert c >= 0 and a >= 1 and b >= 1
        assert c <= {1: 5, 2: 10, 3: 20, 4: 99}[level]
        if level == 1:
            assert op == "add"


def test_level_from_grade_and_words():
    class S:
        def __init__(self, grade="", age=None):
            self.grade, self.age = grade, age
    assert [mp.level_for(S(g)) for g in ("LKG", "1", "Grade 2", "3", "5")] == [1, 1, 2, 3, 4]
    assert mp.level_for(S("", 7)) == 2
    assert [mp.spoken_number(t) for t in ("3", "It's three!", "twenty one", "ഉത്തരം ൩", "७", "I don't know")] == \
        [3, 3, 21, 3, 7, None]
    assert mp.wants_math("Let's do maths!") and mp.wants_math("teach me addition") and mp.wants_math("കണക്ക് ചെയ്യാം")
    assert not mp.wants_math("What is 2 plus 3?") and mp.wants_stop("I'm done") and not mp.wants_stop("seven")


# ---------------------------------------------------------------- handwriting
@needs_model
def test_reads_each_digit():
    right, total = 0, 0
    for d in range(10):
        for seed in range(12):
            r = handwriting.read_number(child_strokes(str(d), seed=1000 + 10 * d + seed))
            right += r["text"] == str(d)
            total += 1
    assert right / total >= 0.95, f"{right}/{total}"


@needs_model
def test_reads_two_digit_numbers_and_measures_confidence():
    for n in ("12", "47", "20", "85", "39"):
        r = handwriting.read_number(child_strokes(n, seed=int(n)), max_digits=3)
        assert r["text"] == n and handwriting.prob_of(r, n) > 0.5, (n, r["text"])
    assert handwriting.read_number([])["text"] is None


@needs_model
def test_mirrored_digit_is_spotted():
    hits = sum(bool(handwriting.mirrored(handwriting.read_number(mirror(child_strokes(d, seed=s, slant=0))), d))
               for d in ("3", "7", "9", "2") for s in range(3))
    assert hits >= 8


@needs_model
def test_judging_a_problem():
    game = mp.MathPractice(None, "en", level=2, seed=1)
    p = game.next_problem()
    assert game.judge_strokes(child_strokes(str(p.answer), seed=5))[0] == "correct"
    wrong = str((p.answer + 3) % 10)
    assert game.judge_strokes(child_strokes(wrong, seed=6))[0] in ("wrong", "confirm")
    assert game.judge_strokes([])[0] == "unreadable"


def test_outcomes_hint_then_answer_and_score():
    game = mp.MathPractice(None, "en", level=2, total=2, seed=3)
    p = game.next_problem()
    msgs, text, emotion = game.outcome("wrong", "1")
    assert msgs[0]["status"] == "wrong" and msgs[0]["clear"] and msgs[1]["type"] == "board_hint"
    assert "count" in text.lower() or "start at" in text.lower()
    msgs, text, _ = game.outcome("wrong", "1")  # second miss: their own sum on the paper, one small step at a time
    assert not msgs[0].get("next") and msgs[0]["support"] == "walk" and not p.solved
    assert msgs[1]["type"] == "board_rough" and msgs[1]["walk"] and "expected" not in msgs[0]
    assert "step by step" in text and msgs[1]["lines"][-1].endswith("?")
    for _ in range(40):  # stuck on every small step: Mab Cat writes each one; the whole sum is said together last
        msgs, text, _ = game.outcome("wrong", "1")
        if msgs[0].get("next"):
            break
        assert msgs[0]["support"] == "walk" and "expected" not in msgs[0]
    assert msgs[0]["next"] and msgs[0]["expected"] == p.answer and str(p.answer) in text and p.solved
    assert "together" in text.lower() and msgs[0]["support"] == "together"
    game.next_problem()
    msgs, text, emotion = game.outcome("correct", str(game.problem.answer))
    assert msgs[0]["correct"] and emotion == "happy" and game.finished and game.correct == 1
    assert "1 out of 2" in game.summary_text()
    hi = mp.MathPractice(None, "hi", level=1, seed=1)
    hi.next_problem()
    assert "मिलाकर" in hi.question_text()


# ---------------------------------------------------------------- teaching socket
@pytest.fixture(scope="module")
def app(tmp_path_factory):
    d = tmp_path_factory.mktemp("board")
    from mabixai.backend.main import create_app
    return create_app(mount_studio=False, database_url=f"sqlite:///{d}/board.db")


@pytest.fixture(scope="module")
def client(app):
    return TestClient(app)


@pytest.fixture(scope="module")
def home(client):
    admin = login(client, "admin@mabix.local", "admin")
    client.post("/api/v1/users", headers=admin, json={"email": "p@board.test", "role": "parent", "password": "secret-pass"})
    parent = login(client, "p@board.test", "secret-pass")
    st = client.post("/api/v1/students", headers=parent, json={"display_name": "Kiran", "grade": "2", "age": 7,
                                                                "preferred_language": "en"}).json()
    client.put(f"/api/v1/students/{st['id']}/consent", headers=parent, json={"learning": True, "audio": True})
    dev = client.post("/api/v1/devices", headers=parent, json={"device_id": "mabcat-board", "student_id": st["id"]}).json()
    # practice sums come from the student's curriculum
    fixtures.add_math_curriculum(st["id"], ["What is 7 + 5?", "What is 9 - 3?", "Find 4 + 4.", "What is 12 - 5?",
                                            "What is 3 + 6?", "What is 8 - 2?"], examples=["2 + 3 = 5"])
    return {"parent": parent, "student": st, "token": dev["device_token"]}


def open_session(ws, home, features=("board",)):
    assert ws_auth(ws, home["token"])["type"] == "connected"
    ws.send_text(json.dumps({"type": "session_start", "student_id": home["student"]["id"], "tts_sample_rate": 16000,
                             "features": list(features)}))
    recv_until(ws, {"session_started"})
    recv_spoken(ws)  # greeting


def send(ws, **msg):
    ws.send_text(json.dumps(msg))


@needs_model
def test_board_practice_round_on_the_robot_socket(client, home):
    with client.websocket_connect("/ws/mabcat/mabcat-board") as ws:
        open_session(ws, home)
        send(ws, type="board_start", count=3, level=2)
        got, _ = recv_until(ws, {"board_show"})
        show = got[-1]
        assert show["item"] == 1 and show["total"] == 3 and show["answer_box"] == mp.ANSWER_BOX
        assert show["steps"] and all(s["op"] in ("stroke", "dot") for s in show["steps"])
        got, frames = recv_spoken(ws)
        assert any(g["type"] == "teacher_response" and "What is" in g["text"] for g in got) and frames
        a, b = (int(v) for v in show["expression"].replace("= ?", "").replace("+", " ").replace("-", " ").split())
        answer = a + b if show["op"] == "add" else a - b

        # 1. the right answer, handwritten
        send(ws, type="board_answer", board_id=show["board_id"], strokes=child_strokes(str(answer), seed=7))
        got, _ = recv_until(ws, {"board_result"})
        assert got[-1]["status"] == "correct" and got[-1]["next"], got[-1]
        got, _ = recv_spoken(ws)
        assert any(g["type"] == "robot_expression" and g["expression"] == "happy" for g in got)

        # 2. next problem: a wrong answer gives a hint and a second try
        send(ws, type="board_next", board_id=show["board_id"])
        show2 = recv_until(ws, {"board_show"})[0][-1]
        assert show2["item"] == 2 and show2["board_id"] != show["board_id"]
        recv_spoken(ws)
        a, b = (int(v) for v in show2["expression"].replace("= ?", "").replace("+", " ").replace("-", " ").split())
        answer2 = a + b if show2["op"] == "add" else a - b
        send(ws, type="student_message", text=f"it's {answer2 + 1}")
        got, _ = recv_until(ws, {"board_hint"})
        assert any(g["type"] == "board_result" and g["status"] == "wrong" and g["clear"] for g in got)
        recv_spoken(ws)
        send(ws, type="student_message", text=str(answer2))  # typed / spoken answers count too
        got, _ = recv_until(ws, {"board_result"})
        assert got[-1]["status"] == "correct"
        recv_spoken(ws)

        # 3. "stop" closes the board with a summary
        send(ws, type="board_next", board_id=show2["board_id"])
        recv_until(ws, {"board_show"})
        recv_spoken(ws)
        send(ws, type="student_message", text="I'm done")
        got, _ = recv_until(ws, {"board_close"})
        assert got[-1]["summary"] == {"correct": 2, "total": 2, "level": 2} and got[-1]["reason"] == "stopped"
        recv_spoken(ws)
        send(ws, type="session_end")
        got, _ = recv_until(ws, {"session_ended"})
        assert got[-1]["summary"]["answers"] >= 3  # board answers are saved as attempts


def test_lets_do_maths_by_voice_without_a_board_screen(client, home):
    """An older robot without the board: the round continues by voice alone."""
    with client.websocket_connect("/ws/mabcat/mabcat-board") as ws:
        open_session(ws, home, features=())
        send(ws, type="student_message", text="Can we practise sums?")  # "Let's do maths" offers the maths lesson
        show = recv_until(ws, {"board_show"})[0][-1]
        recv_spoken(ws)
        a, b = (int(v) for v in show["expression"].replace("= ?", "").replace("+", " ").replace("-", " ").split())
        answer = a + b if show["op"] == "add" else a - b
        send(ws, type="student_message", text=str(answer))
        got, _ = recv_until(ws, {"board_show"})  # next problem without board_next
        assert any(g["type"] == "board_result" and g["status"] == "correct" for g in got)
        got, _ = recv_spoken(ws)
        spoken = " ".join(g["text"] for g in got if g["type"] == "teacher_response")
        assert "What is" in spoken  # praise + the next question in one reply


@needs_model
def test_board_rejects_bad_input(client, home):
    with client.websocket_connect("/ws/mabcat/mabcat-board") as ws:
        open_session(ws, home)
        send(ws, type="board_answer", board_id="brd_nope", strokes=[])
        assert recv_until(ws, {"error"})[0][-1]["code"] == "board_not_open"
        send(ws, type="board_start", count=1)
        show = recv_until(ws, {"board_show"})[0][-1]
        recv_spoken(ws)
        send(ws, type="board_answer", board_id=show["board_id"], strokes=[[[1, 2]] * 7000])
        assert recv_until(ws, {"error"})[0][-1]["code"] == "bad_strokes"
        send(ws, type="board_answer", board_id=show["board_id"], strokes=[])
        got, _ = recv_until(ws, {"board_result"})
        assert got[-1]["status"] == "unreadable" and got[-1]["clear"]


# ---------------------------------------------------------------- any problem opens the board
@pytest.mark.parametrize("text, want", [
    ("7 + 5", ("add", 7, 5)), ("what is twelve minus four?", ("sub", 12, 4)), ("3 x 4", ("mul", 3, 4)),
    ("6 × 7 = ?", ("mul", 6, 7)), ("what's 9 times 9", ("mul", 9, 9)), ("15 / 3", ("div", 15, 3)),
    ("add 2 and 6", ("add", 2, 6)), ("subtract 3 from 9", ("sub", 9, 3)), ("twenty-one plus four", ("add", 21, 4)),
    ("Can you tell me what 6 plus 2 is?", ("add", 6, 2)), ("८ + २ कितना?", ("add", 8, 2)), ("൮ + ൨ എത്ര?", ("add", 8, 2)),
    # not a problem for the board: an answer given, a chain, a negative or fractional answer, dates, plain talk
    ("3 + 4 = 7", None), ("3 + 4 + 5", None), ("5 - 9", None), ("15 / 4", None), ("2.5 + 1", None),
    ("I was born on 2019-12-06", None), ("There are 3 cats and 2 dogs", None), ("let's play", None),
])
def test_problems_in_what_the_child_says(text, want):
    assert mp.parse_problem(text) == want


def test_reading_the_childs_reply():
    assert mp.read_reply("4 plus 3") == {"problem": ("add", 4, 3), "answer": None}  # reading it aloud
    assert mp.read_reply("4 plus 3 is 7") == {"problem": ("add", 4, 3), "answer": 7}
    assert mp.read_reply("4 + 3 = 7")["answer"] == 7
    assert mp.read_reply("five, six, seven")["answer"] == 7  # counting on: the last number
    assert mp.read_reply("8, no, 7")["answer"] == 7
    assert mp.read_reply("I don't know") == {"problem": None, "answer": None}
    assert mp.spoken_number("twenty one") == 21 and mp.spoken_number("३") == 3


def test_the_teachers_question_is_found():
    assert mp.asked_problem("Yes! 3 plus 4 is 7. Now, what is 5 + 2?") == ("add", 5, 2)
    assert mp.asked_problem("Can you tell me what 6 times 3 is?") == ("mul", 6, 3)
    assert mp.asked_problem("3 + 4 = 7. Well done!") is None  # no question
    assert mp.asked_problem("What do plants need to grow?") is None


def test_times_and_divide_problems():
    class Kid:
        grade, age = "3", 8
    for op, a, b, sym, ans, hint in (("mul", 3, 4, "×", 12, "3 groups of 4"), ("div", 12, 3, "÷", 4, "3 fit into 12")):
        m = mp.MathPractice(Kid(), "en", seed=1)
        p = m.set_problem(op, a, b)
        assert m.single and m.total == 1 and p.answer == ans and sym in p.show()["expression"]
        assert p.counting_dots() == []  # dots only for small sums and take-aways
        msgs, said, _ = m.outcome("wrong", "1", {"text": "1", "confidence": 0.9})
        assert hint in said and [x["steps"] for x in msgs if x["type"] == "board_hint"] == [[]]
        m.outcome("correct", str(ans), {"text": str(ans), "confidence": 0.9})
        assert m.finished and m.summary_text() == mp.PHRASES["en"]["solved_one"]


def test_a_problem_the_child_asks_goes_on_the_board(client, home):
    with client.websocket_connect("/ws/mabcat/mabcat-board") as ws:
        open_session(ws, home)
        send(ws, type="student_message", text="What is 7 + 5?")
        show = recv_until(ws, {"board_show"})[0][-1]
        assert show["expression"] == "7 + 5 = ?" and show["total"] == 1
        got, _ = recv_spoken(ws)
        assert any(g["type"] == "teacher_response" and g["text"] == "Let's solve it on my board! What is 7 plus 5?"
                   for g in got)
        send(ws, type="student_message", text="seven plus five", input="voice")  # thinking aloud: no answer
        send(ws, type="student_message", text="seven plus five is twelve", input="voice")
        got, _ = recv_until(ws, {"board_result"})
        assert got[-1]["status"] == "correct" and got[-1]["read"] == "12" and got[-1]["next"]
        assert not any(g["type"] in ("teacher_response", "board_result") for g in got[:-1])
        recv_spoken(ws)
        send(ws, type="board_next", board_id=show["board_id"])
        got, _ = recv_until(ws, {"board_close"})
        assert got[-1]["reason"] == "finished" and got[-1]["summary"]["correct"] == 1
        got, _ = recv_spoken(ws)
        assert any(g["type"] == "teacher_response" and "You did it" in g["text"] for g in got)
        send(ws, type="student_message", text="3 x 4")  # times works too
        show = recv_until(ws, {"board_show"})[0][-1]
        assert show["expression"] == "3 × 4 = ?"
        recv_spoken(ws)


def test_the_teachers_sum_opens_the_board(client, home, monkeypatch):
    from mabixai.backend.api import websocket as wsmod

    def teacher(session_id, method, *args):
        return [wsmod.expression("happy"), {"type": "teacher_response", "session_id": session_id, "engine": "llm",
                                            "text": "Good! Now, what is 5 + 2?", "emotion": "happy", "sources": []}]
    monkeypatch.setattr(wsmod, "_run_teacher", teacher)
    with client.websocket_connect("/ws/mabcat/mabcat-board") as ws:
        open_session(ws, home)
        send(ws, type="student_message", text="I like numbers")
        got, _ = recv_until(ws, {"teacher_response"})
        types = [g["type"] for g in got]
        assert "board_show" in types and types.index("board_show") < types.index("teacher_response")
        show = next(g for g in got if g["type"] == "board_show")
        assert show["expression"] == "5 + 2 = ?"
        assert got[-1]["text"] == "Good! Now, what is 5 + 2? Write your answer on my board!"
        recv_spoken(ws)
        send(ws, type="student_message", text="7")
        assert recv_until(ws, {"board_result"})[0][-1]["status"] == "correct"
        recv_spoken(ws)
    with client.websocket_connect("/ws/mabcat/mabcat-board") as ws:  # no board screen: the teacher just talks
        open_session(ws, home, features=())
        send(ws, type="student_message", text="I like numbers")
        got, _ = recv_until(ws, {"teacher_response"})
        assert "board_show" not in [g["type"] for g in got] and got[-1]["text"] == "Good! Now, what is 5 + 2?"
        recv_spoken(ws)


def test_board_speaks_every_launch_language():
    from mabixai.backend import languages

    class Kid:
        grade, age = "2", 7
    for lang in languages.codes():
        m = mp.MathPractice(Kid(), lang, seed=3)
        m.set_problem("add", 3, 4)
        said = m.say("solve") + m.question_text() + m.say("your_turn")
        assert "3" in said and "4" in said
        if lang != "en":
            assert said != mp.MathPractice(Kid(), "en", seed=3).say("solve"), lang
            assert set(mp.PHRASES[lang]) >= set(mp.PHRASES["en"]) - {"op", "more"}, lang  # nothing falls back to English
    assert [mp.yes_no(t) for t in ("yes", "అవును", "ಹೌದು", "ஆமாம்", "हाँ", "no", "లేదు", "ഇല്ല", "not right", "hmm")] == \
        [True] * 5 + [False] * 4 + [None]


def test_the_board_answers_in_the_childs_language(client, home):
    """Mab Cat answers a sum in the language the child used; bare digits keep the session's language."""
    with client.websocket_connect("/ws/mabcat/mabcat-board") as ws:
        open_session(ws, home)  # the student's language is English
        for text, want in (("७ + २ कितना?", "कितने होते हैं"), ("౭ + ౨ ఎంత?", "కలిపితే ఎంత"),
                           ("What is 7 + 2?", "What is 7 plus 2?")):
            send(ws, type="student_message", text=text)
            recv_until(ws, {"board_show"})
            got, _ = recv_spoken(ws)
            said = " ".join(g["text"] for g in got if g["type"] == "teacher_response")
            assert want in said, (text, said)
            send(ws, type="student_message", text="9")
            recv_until(ws, {"board_result"})
            recv_spoken(ws)
            send(ws, type="board_close")
            recv_until(ws, {"board_close"})
            recv_spoken(ws)


def test_curriculum_problems_are_read_from_questions_and_examples():
    from types import SimpleNamespace as N
    nodes = [N(questions=[{"question": "What is 7 + 5?"}, {"question": "Name a plant."}, "Find 9 - 3."],
               examples=["2 + 3 = 5", "3 + 4 + 5 = 12"]),
             N(questions=[{"question": "What is 7 + 5?"}], examples=None)]
    assert mp.curriculum_problems(nodes) == [("add", 7, 5), ("sub", 9, 3), ("add", 2, 3)]  # in order, no repeats
    p = mp.MathPractice(None, "en", level=1, total=5, problems=[("add", 7, 5), ("sub", 9, 3)])
    p.next_problem()
    assert p.total == 2 and (p.problem.op, p.problem.a, p.problem.b) == ("add", 7, 5)


# ---------------------------------------------------------------- stuck: a rough sheet from the curriculum
def test_stuck_on_a_sum_gets_a_rough_sheet_from_the_curriculum_never_the_answer_first(client, home):
    """"Let me think" is not a try; then a hint (take your time); then a smaller sum FROM THE CURRICULUM worked
    step by step on the rough sheet, with the child's own sum to do; then their own sum split into a step;
    only after all that is the answer worked out together."""
    curriculum = {("add", 7, 5), ("sub", 9, 3), ("add", 4, 4), ("sub", 12, 5), ("add", 3, 6), ("sub", 8, 2), ("add", 2, 3)}
    with client.websocket_connect("/ws/mabcat/mabcat-board") as ws:
        open_session(ws, home)
        send(ws, type="student_message", text="What is 7 + 5?")
        show = recv_until(ws, {"board_show"})[0][-1]
        recv_spoken(ws)
        send(ws, type="student_message", text="hmm let me think")
        got, _ = recv_spoken(ws)
        assert "take your time" in " ".join(g.get("text", "") for g in got).lower()
        assert not any(g["type"] == "board_result" for g in got)  # thinking aloud is not a try
        send(ws, type="student_message", text="it's 11")
        got, _ = recv_until(ws, {"board_hint"})
        assert any(g["type"] == "board_result" and g.get("support") == "hint" for g in got)
        assert "Take your time" in " ".join(g.get("text", "") for g in recv_spoken(ws)[0])
        send(ws, type="student_message", text="I don't know")
        got, _ = recv_until(ws, {"board_rough"})
        sheet = got[-1]
        assert tuple(sheet["example"]) in curriculum and tuple(sheet["example"]) != ("add", 7, 5)  # from the curriculum
        assert sheet["lines"] == ["2 + 3 = ?", "3: 4, 5", "2 + 3 = 5"] and sheet["your_turn"] == "7 + 5 = ?"
        assert sheet["title"] == "Rough sheet" and "12" not in " ".join(sheet["lines"])
        said = " ".join(g.get("text", "") for g in recv_spoken(ws)[0])
        assert "rough sheet" in said and "Now you try yours" in said and "12" not in said
        send(ws, type="student_message", text="I don't know")  # still stuck: their own sum, together, step by step
        got, _ = recv_until(ws, {"board_rough"})
        paper = got[-1]
        assert paper["walk"] and paper["lines"] == ["7 + 5 = ?", "7: ?"] and paper["your_turn"] == "7 + 1 = ?"
        said = " ".join(g.get("text", "") for g in recv_spoken(ws)[0])
        assert "What comes after 7?" in said and "12" not in said

        def step(text):
            send(ws, type="student_message", text=text)
            got, _ = recv_until(ws, {"board_result"})
            result = got[-1]
            more, _ = recv_spoken(ws)
            return result, [g for g in got + more if g["type"] == "board_rough"], " ".join(g.get("text", "") for g in got + more)

        result, papers, said = step("8")
        assert result["correct"] and not result.get("next") and "What comes after 8?" in said
        assert papers[-1]["lines"] == ["7 + 5 = ?", "7: 8, ?"] and papers[-1]["new_from"] == 1
        send(ws, type="student_message", text="hmm")  # thinking aloud: no try, the paper stays
        got, _ = recv_spoken(ws)
        assert not any(g["type"] in ("board_result", "board_rough") for g in got)
        result, papers, said = step("I don't know")
        assert not result["correct"] and "Think again" in said and not papers
        result, papers, said = step("I don't know")  # stuck twice on one small step: Mab Cat writes it
        assert "It's 9" in said and papers[-1]["lines"][-1] == "7: 8, 9, ?"
        for n in ("10", "11", "12"):
            result, papers, said = step(n)
        assert "Now the whole sum" in said and papers[-1]["your_turn"] == "7 + 5 = ?"
        result, papers, said = step("12")  # the whole sum: the child's own answer
        assert result["next"] and result["support"] == "walk" and "worked it out yourself" in said
        assert papers[-1]["lines"][0] == "7 + 5 = 12"
        send(ws, type="session_end")


def test_rough_sheets_are_never_made_up():
    from mabixai.backend.teaching import rough
    assert rough.math_example(("add", 7, 5), [], "en") is None  # no curriculum sums: no rough sheet
    assert rough.math_example(("add", 7, 5), [("sub", 9, 3), ("add", 7, 5)], "en") is None  # none of this kind
    assert rough.math_example(("add", 7, 5), [("add", 6, 6)], "en") is None  # its answer would be the child's
    ex = rough.math_example(("mul", 6, 7), [("mul", 3, 4)], "hi")
    assert ex["lines"] == ["3 × 4 = ?", "4, 8, 12", "3 × 4 = 12"] and "समूह" in ex["say"]
    # the fun corner's made-up sums never get a made-up example
    practice = mp.MathPractice(None, "en", level=2, seed=3)
    p = practice.next_problem()
    assert [practice.next_help(p)[0] for _ in range(3)] == ["hint", "walk", "together"]  # their own sum, not an example
    for op, a, b in [("add", 38, 25), ("sub", 61, 17), ("add", 9, 8), ("sub", 10, 10), ("mul", 7, 8), ("div", 56, 8)]:
        lines, _ = rough.worked(op, a, b, "en")
        assert lines[-1] == f"{a} {mp.SYMBOL[op]} {b} = {rough._answer(op, a, b)}"
        hidden, _ = rough.worked(op, a, b, "en", hide=True)
        assert hidden[-1].split("=")[1].strip() == "?"  # the last step is the child's


def test_i_dont_know_goes_straight_to_the_paper():
    """"I don't know" on a sum: no hint first; Mab Cat's paper at once, then the child works it out with her, one
    small step at a time (says or writes each). Worked out with help: practised, not counted as answered alone."""
    from mabixai.backend.teaching import rough
    game = mp.MathPractice(None, "en", total=1, problems=[("add", 7, 5)])  # no other sum to use as an example
    p = game.next_problem()
    msgs, text, _ = game.outcome("wrong", "", dont_know=True)
    assert msgs[0]["support"] == "walk" and msgs[1]["type"] == "board_rough" and "count" not in msgs[0]
    assert "okay" in text.lower() or "no problem" in text.lower()
    wants = [s["want"] for s in p.walk["steps"]]
    assert wants == [8, 9, 10, 11, 12, 12]
    for n in wants[:-1]:
        msgs, text, _ = game.outcome(game.judge_value(n), str(n))
        assert msgs[0]["correct"] and not msgs[0].get("next") and not p.solved
    msgs, text, _ = game.outcome(game.judge_value(12), "12")
    assert msgs[0]["next"] and p.solved and game.correct == 0 and "yourself" in text
    # with a curriculum example: the example first, then their own sum step by step
    game = mp.MathPractice(None, "en", total=1, problems=[("add", 7, 5), ("add", 2, 3)])
    p = game.next_problem()
    assert game.outcome("wrong", "", dont_know=True)[0][0]["support"] == "rough"
    assert game.outcome("wrong", "", dont_know=True)[0][0]["support"] == "walk"
    for op, a, b in [("add", 7, 5), ("sub", 12, 4), ("add", 23, 14), ("sub", 45, 20), ("mul", 3, 4), ("div", 12, 3),
                     ("add", 17, 10), ("add", 3, 8)]:
        w = rough.walk(op, a, b, "en")
        assert w["steps"][-1]["want"] == rough._answer(op, a, b) and len(w["steps"]) <= 10
        assert all(len(s["lines"]) <= rough.MAX_LINES and s["lines"][0].endswith("= ?") for s in w["steps"])
        assert str(rough._answer(op, a, b)) not in " ".join(w["steps"][0]["lines"]).replace(f"{a}", "").replace(f"{b}", "") \
            or rough._answer(op, a, b) in (a, b)
        for lang in ("ml", "hi", "ta", "kn", "te"):
            assert rough.walk(op, a, b, lang)["intro"]
    assert rough.walk("mul", 20, 30, "en") is None  # too many steps: their own sum split into a step instead


def test_patience_while_a_question_waits():
    from mabixai.backend.api import websocket as wsm

    class Voice:
        patient = None

        def set_patience(self, on):
            self.patient = on

    class Conn:
        voice = Voice()

    c = Conn()
    wsm._patience(c, [{"type": "quiz_question"}])
    assert c.voice.patient is True
    wsm._patience(c, [{"type": "teacher_response", "text": "hi"}])
    assert c.voice.patient is True  # unchanged
    wsm._patience(c, [{"type": "board_result", "next": True}, {"type": "board_show"}])
    assert c.voice.patient is True  # the next problem waits too
    wsm._patience(c, [{"type": "board_close"}])
    assert c.voice.patient is False


def _to_the_quiz(ws):
    """Through the lesson's board steps to its first question: (messages that came with the question)."""
    send(ws, type="start_lesson")
    got, _ = recv_until(ws, {"teacher_response"})
    step = next(g for g in got if g["type"] == "teach_show")["step"]
    for _ in range(20):
        send(ws, type="teach_next", step=step)
        got, _ = recv_until(ws, {"teach_show", "quiz_question"})
        if got[-1]["type"] == "quiz_question":
            more, _ = recv_until(ws, {"board_show"})
            return got + more
        step = got[-1]["step"]
    raise AssertionError("no quiz")


def test_a_lessons_sum_opens_the_board_to_write_on(client, home):
    """A sum in a lesson's quiz ("What is 7 + 5?") opens the math board, so the child writes (or says) the answer;
    "I don't know" brings the rough sheet from the curriculum there; solved, the board closes and the lesson
    asks its next question, again on the board."""
    with client.websocket_connect("/ws/mabcat/mabcat-board") as ws:
        open_session(ws, home, features=("board", "teach"))
        got = _to_the_quiz(ws)
        quiz = next(g for g in got if g["type"] == "quiz_question")
        board = got[-1]
        assert quiz["text"] == "What is 7 + 5?" and quiz["question_index"] == 1
        assert board["type"] == "board_show" and board["lesson"] is True and board["expression"].startswith("7 + 5")
        recv_spoken(ws)

        send(ws, type="student_message", text="I don't know")  # straight to a small example from the curriculum
        got, _ = recv_until(ws, {"board_rough"})
        assert got[-1]["your_turn"] == "7 + 5 = ?" and "12" not in " ".join(got[-1]["lines"])
        recv_spoken(ws)

        send(ws, type="student_message", text="12")
        got, _ = recv_until(ws, {"board_result"})
        assert got[-1]["correct"] and got[-1]["next"]
        recv_spoken(ws)
        send(ws, type="board_next", board_id=board["board_id"])  # the client, once Mab Cat has praised it
        got, _ = recv_until(ws, {"board_show"})
        types = [g["type"] for g in got]
        assert types.index("board_close") < types.index("answer_evaluation") < types.index("quiz_question")
        assert next(g for g in got if g["type"] == "board_close")["reason"] == "lesson"
        ev = next(g for g in got if g["type"] == "answer_evaluation")
        assert ev["correct"] and ev["evaluator"] == "board"
        assert next(g for g in got if g["type"] == "quiz_question")["question_index"] == 2
        assert got[-1]["expression"].startswith("9 - 3") and got[-1]["board_id"] != board["board_id"]
        recv_spoken(ws)

        send(ws, type="board_close")  # the child closes the board: the question waits for a spoken answer
        got, _ = recv_until(ws, {"board_close"})
        assert got[-1]["reason"] and not got[-1].get("summary")
        send(ws, type="student_answer", text="6")
        got, _ = recv_until(ws, {"answer_evaluation"})
        assert got[-1]["correct"]
        send(ws, type="teach_close")
        recv_until(ws, {"teach_close"})
        send(ws, type="session_end")


def test_the_lessons_attempts_count_for_the_lesson(client, home):
    from sqlalchemy import select
    from mabixai.backend.db import session_scope
    from mabixai.backend.models import Attempt
    with session_scope() as db:
        rows = db.scalars(select(Attempt).where(Attempt.evaluator == "board")).all()
        assert rows and all(r.node_id for r in rows)  # saved with the lesson, so its mastery counts


def test_i_dont_know_during_a_lesson_step_shows_it_again(client, home):
    from sqlalchemy import select
    from mabixai.backend.db import session_scope
    from mabixai.backend.models import CurriculumNode
    with session_scope() as db:  # by name: the earlier tests may have finished it already
        node = db.scalars(select(CurriculumNode.id).where(CurriculumNode.title == "Adding and taking away")).first()
    with client.websocket_connect("/ws/mabcat/mabcat-board") as ws:
        open_session(ws, home, features=("board", "teach"))
        send(ws, type="start_lesson", node_id=node)
        got, _ = recv_until(ws, {"teach_show"})
        step = got[-1]["step"]
        recv_spoken(ws)
        send(ws, type="student_message", text="I don't know")
        got, _ = recv_until(ws, {"teacher_response"})
        said = " ".join(g.get("text", "") for g in got)
        got = [g for g in got if g["type"] == "teach_show"]
        assert said.strip() and "couldn't find" not in said and got[-1]["step"] == step  # kind words, the same step
        recv_spoken(ws)
        send(ws, type="student_message", text="worksheet")  # changing her mind in the middle of a lesson
        got, _ = recv_until(ws, {"teach_show"})
        assert got[-1]["kind"] in ("worksheet", "title")
        send(ws, type="session_end")
