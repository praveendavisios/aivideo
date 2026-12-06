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
    msgs, text, _ = game.outcome("wrong", "1")
    assert msgs[0]["next"] and msgs[0]["expected"] == p.answer and str(p.answer) in text and p.solved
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
        send(ws, type="student_message", text="Let's do maths!")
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
