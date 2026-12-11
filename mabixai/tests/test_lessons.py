"""Lessons on Mab Cat's whiteboard: the lesson library, step-by-step teaching from the assigned curriculum
only, pictures, voice commands, the quiz and stars, the next lesson, and lessons started on the robot."""
import json
import os
import re
import time

import pytest
from fastapi.testclient import TestClient

from mabixai.backend.teaching import lesson_board, pictures
from mabixai.tests import fixtures
from mabixai.tests.test_mabcat import login, publish, recv_until, ws_auth


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    d = tmp_path_factory.mktemp("lessons")
    from mabixai.backend.main import create_app
    return create_app(mount_studio=False, database_url=f"sqlite:///{d}/lessons.db")


@pytest.fixture(scope="module")
def client(app):
    return TestClient(app)


def upload(client, headers, title, path, review=True):
    cur = client.post("/api/v1/curricula", headers=headers, data={"title": title, "language": "en"},
                      files=[("files", (os.path.basename(path), open(path, "rb")))]).json()
    for _ in range(150):
        detail = client.get(f"/api/v1/curricula/{cur['id']}", headers=headers).json()
        if detail["status"] != "processing":
            if detail["status"] == "ready" and review:
                assert detail["review_status"] == "NEEDS_REVIEW"
                publish(client, headers, cur["id"])
                detail = client.get(f"/api/v1/curricula/{cur['id']}", headers=headers).json()
            return detail
        time.sleep(0.2)
    raise AssertionError("curriculum never finished processing")


@pytest.fixture(scope="module")
def home(client, tmp_path_factory):
    d = tmp_path_factory.mktemp("lesson-docs")
    admin = login(client, "admin@mabix.local", "admin")
    client.post("/api/v1/users", headers=admin, json={"email": "p@lessons.test", "role": "parent", "password": "secret-pass"})
    parent = login(client, "p@lessons.test", "secret-pass")
    st = client.post("/api/v1/students", headers=parent, json={"display_name": "Asha", "grade": "5", "age": 10,
                                                                "preferred_language": "en"}).json()
    client.put(f"/api/v1/students/{st['id']}/consent", headers=parent, json={"learning": True, "audio": True})
    dev = client.post("/api/v1/devices", headers=parent, json={"device_id": "mabcat-lessons", "student_id": st["id"]}).json()
    science = upload(client, admin, "Plants", fixtures.make_docx(str(d / "plants.docx")))
    other = upload(client, admin, "Magnets", fixtures.make_pptx(str(d / "magnets.pptx")))
    r = client.post("/api/v1/assignments", headers=admin, params={"student_id": st["id"], "curriculum_id": science["id"]})
    assert r.status_code == 200, r.text
    return {"admin": admin, "parent": parent, "student": st, "token": dev["device_token"], "science": science,
            "other": other}


def lesson_ids(lib, title):
    c = next(c for c in lib if c["title"] == title)
    return {ls["title"]: ls["node_id"] for ch in c["chapters"] for ls in ch["lessons"]}


def open_session(ws, home, features=("board", "teach")):
    assert ws_auth(ws, home["token"])["type"] == "connected"
    ws.send_text(json.dumps({"type": "session_start", "student_id": home["student"]["id"], "tts": False,
                             "features": list(features)}))
    recv_until(ws, {"session_started"})
    recv_until(ws, {"teacher_response"})  # greeting


def send(ws, **msg):
    ws.send_text(json.dumps(msg))


def until(ws, pred, limit=400):
    got = []
    for _ in range(limit):
        got += recv_until(ws, {"teacher_response", "quiz_question", "lesson_update", "teach_show"})[0]
        if pred(got[-1]):
            return got
    raise AssertionError("never came")


def solve_together(ws):
    """After a hint: "I don't know" again and again -> a rough sheet example from the curriculum (when there is
    one), then their own question worked out together step by step (each step "think again", then Mab Cat
    writes it in), and only after the last step solved together; the child says it back. The answer is never
    given before every other help."""
    seen = []
    for _ in range(30):
        send(ws, type="student_answer", text="I don't know")
        got = until(ws, lambda m: m.get("support") in ("example", "again", "easier", "guided", "walk", "together"))
        seen.append(got[-1]["support"])
        if seen[-1] == "together":
            break
    assert seen[-1] == "together" and seen.count("together") == 1, seen
    assert "walk" in seen or "guided" in seen or any(k in seen for k in ("again", "easier")), seen
    send(ws, type="student_answer", text="okay")  # says it back


def shown(ws):
    """The next step on the board, read through to what Mab Cat says with it."""
    got, _ = recv_until(ws, {"teacher_response"})
    shows = [g for g in got if g["type"] == "teach_show"]
    assert shows, [(g["type"], g.get("text", "")[:80]) for g in got]
    return shows[-1]


# ---------------------------------------------------------------- pictures and steps
def test_pictures_are_valid_shapes():
    kinds = {"circle", "ellipse", "rect", "poly", "line", "arc"}
    for name in pictures.names():
        pic = pictures.get(name)
        assert pic["emoji"] and pic["shapes"], name
        for s in pic["shapes"]:
            assert s["t"] in kinds, (name, s)
            nums = s.get("pts", []) + [s.get(k, 0) for k in ("x", "y")]
            assert all(-12 <= v <= 112 for v in nums), (name, s)
            if s["t"] in ("line", "arc"):
                assert s.get("line") and s.get("lw"), (name, s)
            if s["t"] in ("poly", "line"):
                assert len(s["pts"]) % 2 == 0 and len(s["pts"]) >= 4, (name, s)
            for key in ("fill", "line"):
                assert key not in s or re.fullmatch(r"#[0-9a-f]{6}|bg", s[key]), (name, s)
    assert len(json.dumps(pictures.get("tree"))) < 3000  # small enough for the robot's messages


def test_pictures_fit_the_words():
    assert pictures.pick("Photosynthesis is how green plants make food using sunlight") == "plant"
    assert pictures.pick("Stomata are tiny openings on a leaf") == "leaf"
    assert pictures.pick("What is 7 plus 5? Let's count") == "abacus"
    assert pictures.pick("ഇലകൾ സൂര്യപ്രകാശം ഉപയോഗിക്കുന്നു") in ("leaf", "sun")
    assert pictures.pick("पानी बहुत ज़रूरी है") == "water"
    assert pictures.pick("nothing in particular", "book") == "book"


def test_offline_steps_from_a_plan():
    class Node:
        id, title = "n1", "Photosynthesis"
    plan = {"introduction": "Let's find out how plants eat!",
            "explanation": "Photosynthesis is the way green plants make their own food [S1]. They use sunlight, water "
                           "and carbon dioxide. Chlorophyll is the green pigment in leaves [S2]. It traps energy from "
                           "sunlight.",
            "key_terms": [{"term": "Chlorophyll", "meaning": "A green pigment that traps sunlight."}],
            "real_life_examples": ["A mango tree uses sunlight on its leaves to make sugar."],
            "activities": ["Cover one leaf with black paper for three days."],
            "learning_objectives": ["Explain what photosynthesis is."]}
    steps = lesson_board.offline_steps(Node, plan)
    kinds = [s["kind"] for s in steps]
    assert kinds == ["title", "explain", "explain", "words", "example", "activity", "recap"], kinds
    assert steps[0]["title"] == "Photosynthesis" and steps[0]["lines"] == ["Explain what photosynthesis is."]
    assert steps[1]["title"] == "What is Photosynthesis?"
    assert all("[S" not in line for s in steps for line in s["lines"] + [s["say"]])
    assert "Chlorophyll" in steps[2]["highlight"]
    assert steps[3]["lines"] == ["Chlorophyll means A green pigment that traps sunlight."]
    assert all(s["picture"] in pictures.PICTURES and s["say"] for s in steps)
    assert steps[0]["picture"] == "plant"  # the lesson's picture; the next step draws another one that fits
    assert steps[1]["picture"] in ("sun", "leaf", "water") and steps[4]["picture"] in ("tree", "sun", "leaf")
    # an empty plan still gives a lesson that says what is missing
    empty = lesson_board.offline_steps(Node, {})
    assert [s["kind"] for s in empty] == ["title", "explain"] and "ask your teacher" in empty[1]["say"]
    # Malayalam lesson: the board's own words are Malayalam
    ml = lesson_board.offline_steps(Node, plan, lang="ml")
    assert ml[3]["title"] == "പ്രധാന വാക്കുകൾ" and "എന്നാൽ" in ml[3]["lines"][0]


def test_lesson_commands_in_every_language():
    for text in ("okay", "next", "yes please", "ठीक है", "അടുത്തത്", "சரி", "ಮುಂದೆ", "సరే"):
        assert lesson_board.intent(text) == "next", text
    for text in ("say it again", "again", "फिर से", "വീണ്ടും", "మళ్ళీ"):
        assert lesson_board.intent(text) == "repeat", text
    assert lesson_board.intent("go back") == "back"
    assert lesson_board.intent("stop the lesson") == "close"
    assert lesson_board.intent("why do plants need water?") is None
    assert lesson_board.intent("okay so what happens to the leaf when it is covered with paper") is None


# ---------------------------------------------------------------- library
def test_library_shows_only_assigned_curricula_with_all_lessons(client, home):
    sid = home["student"]["id"]  # the fixture assigned "Plants" only
    for who in ("admin", "parent"):
        lib = client.get(f"/api/v1/students/{sid}/library", headers=home[who]).json()
        assert [c["title"] for c in lib] == ["Plants"], who  # Magnets is uploaded but not assigned
    plants = lib[0]
    assert plants["status"] == "ready" and plants["assigned"] is True and plants["lessons"] >= 2
    titles = [ls["title"] for ch in plants["chapters"] for ls in ch["lessons"]]
    assert titles.index("Photosynthesis") < titles.index("Parts of a Leaf")
    assert plants["chapters"][0]["title"].startswith("Chapter 3") and plants["next"]["title"] == "Photosynthesis"
    # a stranger cannot read the child's library
    client.post("/api/v1/users", headers=home["admin"], json={"email": "s@lessons.test", "role": "parent", "password": "secret-pass"})
    stranger = login(client, "s@lessons.test", "secret-pass")
    assert client.get(f"/api/v1/students/{sid}/library", headers=stranger).status_code == 404
    # revoking (and assigning again) keeps the child's progress
    r = client.delete("/api/v1/assignments", headers=home["admin"],
                      params={"student_id": sid, "curriculum_id": home["other"]["id"]})
    assert r.status_code == 404  # never assigned
    client.post("/api/v1/assignments", headers=home["admin"], params={"student_id": sid, "curriculum_id": home["other"]["id"]})
    assert len(client.get(f"/api/v1/students/{sid}/library", headers=home["parent"]).json()) == 2
    r = client.delete("/api/v1/assignments", headers=home["admin"], params={"student_id": sid, "curriculum_id": home["other"]["id"]})
    assert r.status_code == 200
    assert [c["title"] for c in client.get(f"/api/v1/students/{sid}/library", headers=home["parent"]).json()] == ["Plants"]


def test_dashboard_shows_what_a_curriculum_teaches_and_how(client, home):
    """The curriculum's overview (every chapter and lesson, what each is about, plan state, the child's
    progress) and a lesson preview with the same steps the robot will show."""
    cid, sid = home["science"]["id"], home["student"]["id"]
    ov = client.get(f"/api/v1/curricula/{cid}/overview", headers=home["admin"], params={"student_id": sid})
    assert ov.status_code == 200, ov.text
    ov = ov.json()
    lessons = [ls for ch in ov["chapters"] for ls in ch["lessons"]]
    titles = [ls["title"] for ls in lessons]
    assert ov["chapters"][0]["title"].startswith("Chapter 3") and titles.index("Photosynthesis") < titles.index("Parts of a Leaf")
    assert ov["totals"]["lessons"] == len(lessons) >= 2 and ov["totals"]["done"] == 0
    photo = next(ls for ls in lessons if ls["title"] == "Photosynthesis")
    assert photo["summary"] and photo["picture"]["emoji"] and "progress" in photo
    assert photo["key_terms"] or photo["objectives"]
    # the parent of an assigned child can read it; a stranger cannot
    assert client.get(f"/api/v1/curricula/{cid}/overview", headers=home["parent"]).status_code == 200
    client.post("/api/v1/users", headers=home["admin"], json={"email": "s2@lessons.test", "role": "parent", "password": "secret-pass"})
    stranger = login(client, "s2@lessons.test", "secret-pass")
    assert client.get(f"/api/v1/curricula/{cid}/overview", headers=stranger).status_code == 404
    assert client.get(f"/api/v1/curricula/{cid}/overview", headers=stranger, params={"student_id": sid}).status_code == 404

    pv = client.get(f"/api/v1/nodes/{photo['node_id']}/preview", headers=home["parent"]).json()
    assert not {"find", "draw"} & {st["kind"] for st in pv["steps"]}  # off by default: only the book
    assert client.put(f"/api/v1/curricula/{cid}/settings", headers=home["parent"], json={"picture_games": True}).status_code == 404
    assert client.put(f"/api/v1/curricula/{cid}/settings", headers=home["admin"],
                      json={"picture_games": True}).json()["picture_games"] is True
    pv = client.get(f"/api/v1/nodes/{photo['node_id']}/preview", headers=home["parent"])
    assert pv.status_code == 200, pv.text
    pv = pv.json()
    assert pv["persona"]["label"] and pv["manner"]["introduction"] and pv["steps_by"] == "plan"
    kinds = [st["kind"] for st in pv["steps"]]
    assert kinds[0] == "title" and "find" in kinds and "draw" in kinds and kinds.index("draw") == len(kinds) - 2
    assert all(st["say"] and st["picture"] is not None for st in pv["steps"])
    assert all(st["picture"]["shapes"] for st in pv["steps"] if st["kind"] != "draw")
    find = next(st for st in pv["steps"] if st["kind"] == "find")
    assert "answer" not in find["find"] and all("expected_answer" not in q for q in pv["questions"])  # a parent: no answers
    adm = client.get(f"/api/v1/nodes/{photo['node_id']}/preview", headers=home["admin"]).json()
    afind = next(st for st in adm["steps"] if st["kind"] == "find")
    assert afind["find"]["answer"] in [p["name"] for p in afind["picture"]["parts"]]  # the teacher sees the answer
    assert pv["questions"] and all(q["question"] for q in pv["questions"])
    assert client.get(f"/api/v1/nodes/{photo['node_id']}/preview", headers=stranger).status_code == 404
    ml = client.get(f"/api/v1/nodes/{photo['node_id']}/preview", headers=home["admin"], params={"lang": "ml"}).json()
    assert ml["language"] == "ml" and next(st for st in ml["steps"] if st["kind"] == "find")["title"] != find["title"]
    # a preview makes no lesson plan; preparing the steps needs one
    assert client.get(f"/api/v1/curricula/{cid}/overview", headers=home["admin"]).json()["totals"]["planned"] == 0
    assert client.post(f"/api/v1/nodes/{photo['node_id']}/preview", headers=home["admin"]).status_code == 400

    # the robot shows the same lesson
    with client.websocket_connect("/ws/mabcat/mabcat-lessons") as ws:
        open_session(ws, home)
        send(ws, type="start_lesson", node_id=photo["node_id"])
        first = shown(ws)
        assert first["total"] == len(pv["steps"])
        for st in pv["steps"][:3]:
            assert (first["kind"], first["title"], first["lines"]) == (st["kind"], st["title"], st["lines"])
            send(ws, type="teach_next", step=first["step"])
            first = shown(ws)
        send(ws, type="teach_close")
        recv_until(ws, {"teach_close"})
    plan = client.get(f"/api/v1/curricula/{cid}/overview", headers=home["admin"]).json()
    photo = next(ls for ch in plan["chapters"] for ls in ch["lessons"] if ls["title"] == "Photosynthesis")
    assert photo["plan"] and photo["plan"]["status"] == "draft"  # teaching made the plan
    prepared = client.post(f"/api/v1/nodes/{photo['node_id']}/preview", headers=home["admin"])
    assert prepared.status_code == 200 and prepared.json()["plan"]["id"] == photo["plan"]["id"]


def lesson_ids_admin(client, home):
    return lesson_ids(client.get(f"/api/v1/students/{home['student']['id']}/library", headers=home["admin"]).json(), "Plants")


def magnet_lessons(client, home):
    c = client.get(f"/api/v1/curricula/{home['other']['id']}", headers=home["admin"]).json()
    out = []

    def walk(nodes):
        for n in nodes:
            out.append(n["id"])
            walk(n["children"])
    walk(c["tree"])
    return out


# ---------------------------------------------------------------- teaching on the board
def test_lesson_taught_step_by_step_on_the_board(client, home):
    ids = lesson_ids_admin(client, home)
    with client.websocket_connect("/ws/mabcat/mabcat-lessons") as ws:
        open_session(ws, home)
        send(ws, type="start_lesson", node_id=ids["Photosynthesis"])
        got, _ = recv_until(ws, {"teacher_response"})
        upd = next(g for g in got if g["type"] == "lesson_update")
        show = next(g for g in got if g["type"] == "teach_show")
        assert upd["board_steps"] == show["total"] >= 3 and upd["steps_by"] == "plan"
        assert show["step"] == 1 and show["kind"] == "title" and show["title"] == "Photosynthesis"
        # one question, then the screen waits for the child: never on to the next step by itself
        assert show["picture"]["shapes"] and show["auto_next"] is False and show["waiting_for_student"] is True
        assert show["check"]["kind"] == "ready" and "answer" not in show["check"]
        assert got[-1]["text"].startswith("Hi Asha!") and got[-1]["teach_step"] == 1
        assert not any(g["type"] == "quiz_question" for g in got)  # the quiz comes after the steps

        send(ws, type="teach_next", step=1)
        got, _ = recv_until(ws, {"teacher_response"})
        two = next(g for g in got if g["type"] == "teach_show")
        assert two["step"] == 2 and two["kind"] == "explain" and two["lines"]
        assert "sunlight" in " ".join(two["lines"]).lower() and got[-1]["text"]

        send(ws, type="teach_next", step=1)  # late tap for a step already left: ignored
        send(ws, type="teach_repeat", step=2)
        assert shown(ws)["step"] == 2
        send(ws, type="student_message", text="say it again")  # by voice
        assert shown(ws)["step"] == 2
        send(ws, type="teach_back", step=2)
        assert shown(ws)["step"] == 1

        # a question in the middle: answered from the lesson, then the lesson goes on
        send(ws, type="student_message", text="What is chlorophyll?")
        got, _ = recv_until(ws, {"teacher_response"})
        assert "pigment" in got[-1]["text"].lower(), [(g["type"], g.get("text")) for g in got]
        got, _ = recv_until(ws, {"teacher_response"})
        assert "go on with our lesson" in got[-1]["text"]

        # the math board stays out of the lesson
        send(ws, type="student_message", text="what is 3 + 4?")
        got, _ = recv_until(ws, {"teacher_response"})
        assert not any(g["type"] == "board_show" for g in got)
        recv_until(ws, {"teacher_response"})

        # through the steps to the quiz
        step, total = 1, show["total"]
        while step <= total:
            send(ws, type="teach_next", step=step)
            got, _ = recv_until(ws, {"teach_show", "quiz_question"})
            if got[-1]["type"] == "quiz_question":
                break
            step = got[-1]["step"]
        assert got[-1]["type"] == "quiz_question" and step == total
        assert any("Quiz time" in g.get("text", "") for g in got)

        # answer every question; the end shows stars and the next lesson
        for _ in range(12):
            send(ws, type="student_answer", text="Sunlight, water and carbon dioxide")
            got, _ = recv_until(ws, {"answer_evaluation"})
            if not got[-1]["correct"]:
                assert got[-1]["support"] == "hint"
                solve_together(ws)
            got, _ = recv_until(ws, {"quiz_question", "lesson_update"})
            if got[-1]["type"] == "lesson_update":
                break
        done = next(g for g in got if g["type"] == "teach_show")
        assert done["kind"] == "done" and done["picture"]["name"] == "star" and done["stars"] >= 1
        assert done["next_lesson"]["title"] == "Parts of a Leaf" and done["auto_next"] is False
        assert got[-1]["step"] == "completed"

        send(ws, type="student_message", text="okay")  # "Say next when you're ready!"
        nxt = shown(ws)
        assert nxt["lesson_title"] == "Parts of a Leaf" and nxt["step"] == 1

        send(ws, type="teach_close")
        got, _ = recv_until(ws, {"teacher_response"})
        assert any(g["type"] == "teach_close" for g in got) and "stop here" in got[-1]["text"]


def test_lessons_by_voice_and_only_from_assigned_curricula(client, home):
    magnets = magnet_lessons(client, home)
    with client.websocket_connect("/ws/mabcat/mabcat-lessons") as ws:
        open_session(ws, home)
        send(ws, type="student_message", text="Teach me about leaves")
        assert shown(ws)["lesson_title"] == "Parts of a Leaf"
        send(ws, type="teach_close")
        recv_until(ws, {"teacher_response"})

        send(ws, type="student_message", text="Teach me about volcanoes")  # not in the lessons
        got, _ = recv_until(ws, {"teacher_response"})
        assert not any(g["type"] == "teach_show" for g in got) and got[-1]["in_curriculum"] is False

        send(ws, type="start_lesson", node_id=magnets[-1])  # not assigned to Asha
        got, _ = recv_until(ws, {"error"})
        assert got[-1]["code"] == "node_not_found"

        send(ws, type="start_lesson")  # no lesson named: the next one she has not finished
        got, _ = recv_until(ws, {"teach_show"})
        assert got[-1]["lesson_title"] in ("Photosynthesis", "Parts of a Leaf")


def test_course_mode_goes_on_to_the_next_lesson(client, home):
    ids = lesson_ids_admin(client, home)
    with client.websocket_connect("/ws/mabcat/mabcat-lessons") as ws:
        open_session(ws, home)
        send(ws, type="start_lesson", node_id=ids["Photosynthesis"], course=True)
        got, _ = recv_until(ws, {"teach_show"})
        assert next(g for g in got if g["type"] == "lesson_update")["course"] is True
        total = got[-1]["total"]
        send(ws, type="teach_next", step=total)  # not there yet: ignored
        for step in range(1, total + 1):
            send(ws, type="teach_next", step=step)
        recv_until(ws, {"quiz_question"})
        for _ in range(20):
            send(ws, type="student_answer", text="I don't know")  # a hint first
            recv_until(ws, {"teacher_response"})
            solve_together(ws)
            got, _ = recv_until(ws, {"quiz_question", "lesson_update"})
            if got[-1]["type"] == "lesson_update":
                break
        done = next(g for g in got if g["type"] == "teach_show" and g["kind"] == "done")
        assert done["auto_next"] is False and done["stars"] == 0  # never on to the next lesson by itself
        send(ws, type="teach_next", step=done["step"])  # the child taps next after the stars
        got, _ = recv_until(ws, {"teach_show"})
        assert got[-1]["lesson_title"] == "Parts of a Leaf"


def test_old_clients_keep_the_spoken_lesson(client, home):
    ids = lesson_ids_admin(client, home)
    with client.websocket_connect("/ws/mabcat/mabcat-lessons") as ws:
        open_session(ws, home, features=("board",))
        send(ws, type="start_lesson", node_id=ids["Photosynthesis"])
        got, _ = recv_until(ws, {"quiz_question"})
        assert not any(g["type"] == "teach_show" for g in got)


def test_teach_on_the_robot_from_the_dashboard(app, home):
    with TestClient(app) as c:  # one event loop for the robot's socket and the dashboard's request
        ids = lesson_ids_admin(c, home)
        r = c.post("/api/v1/devices/mabcat-lessons/teach", headers=home["parent"], json={"node_id": ids["Photosynthesis"]})
        assert r.status_code == 409  # the robot is not connected
        with c.websocket_connect("/ws/mabcat/mabcat-lessons") as ws:
            open_session(ws, home)
            r = c.post("/api/v1/devices/mabcat-lessons/teach", headers=home["parent"],
                       json={"node_id": ids["Parts of a Leaf"]})
            assert r.status_code == 200, r.text
            assert r.json()["board"] is True and r.json()["title"] == "Parts of a Leaf"
            got, _ = recv_until(ws, {"teach_show"})
            assert got[-1]["lesson_title"] == "Parts of a Leaf"
        other = login(c, "admin@mabix.local", "admin")
        c.post("/api/v1/users", headers=other, json={"email": "x@lessons.test", "role": "parent", "password": "secret-pass"})
        stranger = login(c, "x@lessons.test", "secret-pass")
        assert c.post("/api/v1/devices/mabcat-lessons/teach", headers=stranger, json={}).status_code == 404


def test_assignment_end_date_and_history(client, home):
    """An assignment can end (e.g. with the term): after that Mab Cat no longer teaches it. Who gave or took
    away what is kept."""
    from datetime import datetime, timedelta, timezone

    from mabixai.backend.db import session_scope
    from mabixai.backend.models import Assignment

    sid, mag = home["student"]["id"], home["other"]["id"]
    q = {"student_id": sid, "curriculum_id": mag}
    past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    assert client.post("/api/v1/assignments", headers=home["admin"], params=q | {"expires_at": past}).status_code == 400
    soon = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
    assert client.post("/api/v1/assignments", headers=home["admin"], params=q | {"expires_at": soon}).status_code == 200
    lib = {c["title"]: c for c in client.get(f"/api/v1/students/{sid}/library", headers=home["parent"]).json()}
    assert lib["Magnets"]["expires_at"].startswith(soon[:10]) and lib["Plants"]["expires_at"] is None
    magnets = magnet_lessons(client, home)

    with session_scope() as db:  # the term is over
        for a in db.query(Assignment).filter(Assignment.curriculum_id == mag):
            a.expires_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=1)
    lib = client.get(f"/api/v1/students/{sid}/library", headers=home["parent"]).json()
    assert [c["title"] for c in lib] == ["Plants"]
    with client.websocket_connect("/ws/mabcat/mabcat-lessons") as ws:
        open_session(ws, home)
        send(ws, type="start_lesson", node_id=magnets[0])
        got, _ = recv_until(ws, {"error"})
        assert got[-1]["code"] == "node_not_found"

    assert client.delete("/api/v1/assignments", headers=home["admin"], params=q).status_code == 200
    hist = client.get(f"/api/v1/students/{sid}/assignment-history", headers=home["parent"]).json()
    mags = [h for h in hist if h["title"] == "Magnets"]
    assert [h["action"] for h in mags][:2] == ["revoked", "assigned"] and mags[1]["expires_at"]
    assert any(h["title"] == "Plants" and h["action"] == "assigned" for h in hist)
    assert client.get(f"/api/v1/students/{sid}/assignment-history").status_code == 401  # signed in only


# ---------------------------------------------------------------- interactive pictures (teaching/scenes.py)
from mabixai.backend.teaching import scenes  # noqa: E402


def test_every_step_has_a_moving_scene_with_parts_to_tap():
    st = {"kind": "explain", "title": "Leaves make food", "lines": ["Leaves use sunlight and water"],
          "say": "Leaves use sunlight and water to make food.", "picture": "leaf"}
    pic = scenes.for_step(st, "en")
    names = [p["name"] for p in pic["parts"]]
    assert names[0] == "leaf" and "sun" in names and len(names) == 3
    assert all(0 <= p["box"][0] and p["box"][0] + p["box"][2] <= 100.5 for p in pic["parts"])
    assert {p["anim"] for p in pic["parts"]} <= {"bob", "sway", "pulse", ""}
    groups = {s.get("g") for s in pic["shapes"]}
    assert {0, 1, 2} <= groups and None in groups  # parts, and the arrows ("make": one thing becomes another)
    assert len(pic["shapes"]) <= scenes.BUDGET
    for s in pic["shapes"]:  # everything stays in the 100 x 100 box
        xs = s.get("pts", [])[0::2] + ([s["x"]] if "x" in s else [])
        assert all(-1 <= x <= 101 for x in xs)
    # a step that names nothing else still gets its own drawing
    one = scenes.for_step({"kind": "explain", "title": "x", "lines": [], "say": "", "picture": "magnet"}, "en")
    assert [p["name"] for p in one["parts"]] == ["magnet"] and one["parts"][0]["anim"] == "pulse"
    # tapping a part reads the step's own sentence (from the curriculum), in the lesson's language
    assert scenes.tap_reply(st, "sun", "en") == "Sun! Leaves use sunlight and water"
    assert scenes.tap_reply(st, "leaf", "ml").startswith("ഇല!")
    # no scene ever goes over what the robot can draw
    import itertools
    assert max(len(scenes.compose(list(c))["shapes"]) for c in itertools.combinations(pictures.PICTURES, 3)) <= scenes.BUDGET


def test_find_and_draw_steps_are_added_before_the_recap():
    # whatever the lesson, the "find it" picture has three different drawings and one is the answer
    for target in scenes.NAMES:
        for k in range(40):
            st = [{"kind": kind, "title": kind, "lines": [], "say": "", "picture": target} for kind in ("title", "explain", "recap")]
            f = next(s for s in scenes.activities(st, "en", f"nod_{k}") if s["kind"] == "find")
            names = [p["name"] for p in scenes.compose(f["scene"], "en")["parts"]]
            assert len(set(names)) == 3 and target in names, (target, k, names)
    steps = [{"kind": "title", "title": "Plants", "lines": [], "say": "Plants grow.", "picture": "plant"},
             {"kind": "explain", "title": "Leaves", "lines": ["Leaves are green"], "say": "x", "picture": "leaf"},
             {"kind": "recap", "title": "Remember", "lines": ["Plants need water"], "say": "x", "picture": "plant"}]
    out = scenes.activities(steps, "hi", "node-1")
    assert [s["kind"] for s in out] == ["title", "explain", "find", "draw", "recap"]
    find, draw = out[2], out[3]
    assert find["find"] == "plant" and "plant" in find["scene"] and len(find["scene"]) == 3
    assert find["lines"] == ["पौधा को छूओ"] and draw["lines"] == ["पौधा बनाओ"]
    assert scenes.activities(steps, "hi", "node-1") == out  # the same lesson, the same activities
    assert scenes.activities(out, "hi", "node-1") == out    # added once
    assert scenes.activities(steps[:2], "en") == steps[:2]  # short lessons: none


def picture_games(client, home, on=True):
    for c in client.get("/api/v1/curricula", headers=home["admin"]).json():
        client.put(f"/api/v1/curricula/{c['id']}/settings", headers=home["admin"], json={"picture_games": on})


def test_find_it_tap_it_and_draw_it_in_a_lesson(client, home):
    ids = lesson_ids_admin(client, home)
    picture_games(client, home)  # the teacher turned them on (curriculum settings)
    with client.websocket_connect("/ws/mabcat/mabcat-lessons") as ws:
        open_session(ws, home)
        send(ws, type="start_lesson", node_id=ids["Photosynthesis"])
        got, _ = recv_until(ws, {"teacher_response"})
        show = next(g for g in got if g["type"] == "teach_show")
        kinds, step = [], 1
        find = draw = tapped = None
        while True:
            kinds.append(show["kind"])
            assert show["picture"]["shapes"] or show["kind"] == "draw"
            assert all(set(p) >= {"name", "label", "box", "anim"} for p in show["picture"].get("parts", []))
            if show["kind"] == "explain" and len(show["picture"]["parts"]) > 1 and not find:
                part = show["picture"]["parts"][1]["name"]  # tap a part: she names it from the lesson
                send(ws, type="teach_tap", step=show["step"], part=part)
                said = recv_until(ws, {"teacher_response"})[0][-1]["text"]
                assert said.lower().startswith(scenes.name(part, "en").lower() if scenes.name(part, "en") else part)
                tapped = said
            if show["kind"] == "find":
                find = show
                assert show["auto_next"] is False and "find" in show and len(show["picture"]["parts"]) == 3
                names = [p["name"] for p in show["picture"]["parts"]]
                target = next(n for n in names if scenes.name(n, "en") == show["find"]["label"])
                wrong = next(n for n in names if n != target)
                send(ws, type="teach_tap", step=show["step"], part=wrong)
                got, _ = recv_until(ws, {"teacher_response"})
                mark = next(g for g in got if g["type"] == "teach_mark")
                assert mark["correct"] is False and mark["auto_next"] is False and "Try again" in got[-1]["text"]
                send(ws, type="teach_tap", step=show["step"], part=target)
                got, _ = recv_until(ws, {"teacher_response"})
                mark = next(g for g in got if g["type"] == "teach_mark")
                assert mark["correct"] is True and mark["auto_next"] is True and got[-1]["text"].startswith("Yes!")
            if show["kind"] == "draw":
                draw = show
                assert show["auto_next"] is False and show["draw"]["picture"]["shapes"] and not show["picture"]["shapes"]
                send(ws, type="teach_drawing", step=show["step"], strokes=[])
                got, _ = recv_until(ws, {"teacher_response"})
                assert "Draw with your finger" in got[-1]["text"]
                strokes = [{"pts": [10, 10, 50, 50, 90, 10], "color": "#16a34a"}, [20, 80, 80, 80, 500, -3, "x"]]
                send(ws, type="teach_drawing", step=show["step"], strokes=strokes)
                got, _ = recv_until(ws, {"teacher_response"})
                assert next(g for g in got if g["type"] == "teach_mark")["correct"] is True
                assert "lovely drawing" in got[-1]["text"]
            send(ws, type="teach_next", step=show["step"])
            got, _ = recv_until(ws, {"teach_show", "quiz_question"})
            if got[-1]["type"] == "quiz_question":
                break
            show = got[-1]
            recv_until(ws, {"teacher_response"})  # the step's own words
        assert tapped and find and draw and kinds.index("find") + 1 == kinds.index("draw") == len(kinds) - 2
        send(ws, type="teach_tap", step=1, part="sun")  # a step already left, or the quiz: nothing happens
        send(ws, type="teach_close")
        got, _ = recv_until(ws, {"teacher_response"})
        assert not any(g["type"] == "teach_mark" for g in got)
    # the drawing is kept for parents and teachers, with its points cleaned and kept in the box
    from mabixai.backend.db import session_scope
    from mabixai.backend.models import Turn
    with session_scope() as db:
        t = [t for t in db.query(Turn).all() if (t.meta or {}).get("kind") == "drawing"][-1]
        assert t.meta["strokes"][0] == {"pts": [10, 10, 50, 50, 90, 10], "color": "#16a34a"}
        assert t.meta["strokes"][1]["pts"] == [20, 80, 80, 80, 100, 0] and "color" not in t.meta["strokes"][1]


# ---------------------------------------------------------------- a lesson or a worksheet
def test_lesson_or_worksheet_words_in_every_language():
    from mabixai.backend.conversation import intents
    for text, want in (("worksheet", "worksheet"), ("let's do a worksheet", "worksheet"), ("test me", "worksheet"),
                       ("lesson please", "lesson"), ("വർക്ക്ഷീറ്റ്", "worksheet"), ("പാഠം", "lesson"),
                       ("वर्कशीट", "worksheet"), ("पाठ", "lesson"), ("பயிற்சி", "worksheet"), ("ಪಾಠ", "lesson"),
                       ("వర్క్‌షీట్", "worksheet"), ("yes", None)):
        assert intents.choice(text) == want, text
    assert intents.classify("let's do a worksheet")["intent"] == "start_worksheet"
    assert intents.classify("let's practise sums")["intent"] != "start_worksheet"  # the maths board
    assert intents.classify("मेरा एक सवाल है")["intent"] != "start_worksheet"  # "I have a question"


def test_greeting_offers_a_lesson_or_a_worksheet_and_the_worksheet_helps_step_by_step(client, home):
    """A child who has learned nothing yet gets the lesson first; then a worksheet from the curriculum: one
    question after another on the board, each with a picture; when stuck, a hint, the lesson's own step
    with its picture, then the answer worked out together, on the board."""
    admin = home["admin"]
    kid = client.post("/api/v1/students", headers=home["parent"], json={"display_name": "Ravi", "grade": "5", "age": 10,
                                                                        "preferred_language": "en"}).json()
    client.put(f"/api/v1/students/{kid['id']}/consent", headers=home["parent"], json={"learning": True, "audio": True})
    dev = client.post("/api/v1/devices", headers=home["parent"], json={"device_id": "mabcat-ws", "student_id": kid["id"]}).json()
    client.post("/api/v1/assignments", headers=admin, params={"student_id": kid["id"], "curriculum_id": home["science"]["id"]})

    def session(ws):
        assert ws_auth(ws, dev["device_token"])["type"] == "connected"
        send(ws, type="session_start", student_id=kid["id"], tts=False, features=["board", "teach"])
        recv_until(ws, {"session_started"})
        return recv_until(ws, {"teacher_response"})[0][-1]

    with client.websocket_connect("/ws/mabcat/mabcat-ws") as ws:
        hello = session(ws)
        assert "lesson" in hello["text"] and "worksheet" in hello["text"] and hello["offer"] == "choice"
        send(ws, type="student_message", text="worksheet", input="voice")  # nothing learned yet: the lesson first
        got, _ = recv_until(ws, {"teach_show"})
        assert any("learn" in g.get("text", "") and "first" in g.get("text", "") for g in got)
        assert got[-1]["kind"] == "title" and got[-1]["lesson_title"] == "Photosynthesis"
        step = 1
        while True:  # through the lesson to its first question, one answer, then stop
            send(ws, type="teach_next", step=step)
            got, _ = recv_until(ws, {"teach_show", "quiz_question"})
            if got[-1]["type"] == "quiz_question":
                break
            step = got[-1]["step"]
        assert got[-1]["picture"]["shapes"]  # lesson questions have a picture too
        send(ws, type="student_answer", text="blue")
        recv_until(ws, {"answer_evaluation"})
        send(ws, type="teach_close")
        recv_until(ws, {"teach_close"})

    expected = [q["expected_answer"] for q in client.get(
        f"/api/v1/nodes/{lesson_ids_admin(client, home)['Photosynthesis']}/preview", headers=admin).json()["questions"]]
    with client.websocket_connect("/ws/mabcat/mabcat-ws") as ws:
        session(ws)
        send(ws, type="student_message", text="Let's do a worksheet", input="voice")
        got, _ = recv_until(ws, {"teacher_response"})
        sheet = next(g for g in got if g["type"] == "teach_show")
        assert sheet["kind"] == "worksheet" and sheet["title"] == "Worksheet: Photosynthesis" and sheet["total"] == 1
        assert sheet["picture"]["shapes"] and sheet["auto_next"] is False and "worksheet" in got[-1]["text"]
        send(ws, type="teach_next", step=1, auto=True)  # the screen's timer: held, the child has not said yes
        assert recv_until(ws, {"teach_held"})[0][-1]["reason"] == "waiting_for_student"
        send(ws, type="teach_next", step=1)
        got, _ = recv_until(ws, {"quiz_question"})
        q = got[-1]
        assert q["question_index"] == 1 and q["picture"]["shapes"] and q["picture"]["parts"]
        assert not any("Quiz time" in g.get("text", "") for g in got)  # the worksheet already said what comes

        send(ws, type="student_answer", text="blue")  # stuck: help, one level per try, on the board
        got, _ = recv_until(ws, {"quiz_help"})
        assert got[-1]["kind"] == "hint" and got[-1]["lines"] and got[-1]["question_index"] == 1
        send(ws, type="student_answer", text="I don't know")
        got, _ = recv_until(ws, {"quiz_help"})
        sheet = got[-1]  # a small example from the book on the rough sheet, then the child's own question
        assert sheet["kind"] == "example" and sheet["title"] == "Rough sheet" and sheet["lines"]
        assert sheet["your_turn"] == q["text"] and sheet["note"] == "Now you try yours. Take your time!"
        assert expected[0].lower() not in " ".join(sheet["lines"]).lower()
        from_book = " ".join(t for _, t in fixtures.CHAPTER)  # the uploaded book: nothing made up
        assert all(line.lstrip("→ ").rstrip("…")[:30].lower() in from_book.lower() for line in sheet["lines"]), sheet["lines"]
        assert any("example from your lesson" in g.get("text", "") for g in got)
        # still stuck: their own question worked out together on the paper, one small step at a time
        from mabixai.backend.teaching import rough
        plan = rough.text_walk(expected[0], "en", q["text"])
        send(ws, type="student_answer", text="I don't know")
        got, _ = recv_until(ws, {"quiz_help"})
        paper = got[-1]
        assert paper["kind"] == "walk" and paper["walk"] and paper["new_from"] == 0 and paper["ask"]
        assert paper["lines"] == plan["steps"][0]["lines"] and "___" in paper["lines"][0]
        assert expected[0].lower() not in " ".join(paper["lines"]).lower()  # never the answer first
        assert not any(g["type"] == "quiz_question" for g in got)  # the same question stays
        recv_until(ws, {"teacher_response"})
        for k, st in enumerate(plan["steps"][:-1]):
            if k == 1:  # stuck on one small step: think again, then Mab Cat writes it in
                send(ws, type="student_answer", text="I don't know")
                said = recv_until(ws, {"teacher_response"})[0][-1]["text"]
                assert "Think again" in said and st["q"] in said
                send(ws, type="student_answer", text="I don't know")
                got, _ = recv_until(ws, {"quiz_help"})
                assert f"It's {st['want']}" in " ".join(g.get("text", "") for g in got + recv_until(ws, {"teacher_response"})[0])
            else:
                send(ws, type="student_answer", text=f"is it {st['want']}?")
                got, _ = recv_until(ws, {"quiz_help"})
                more = recv_until(ws, {"teacher_response"})[0]
                assert f"Yes, {st['want']}" in " ".join(g.get("text", "") for g in got + more)
            assert got[-1]["lines"] == plan["steps"][k + 1]["lines"]
        send(ws, type="student_answer", text=expected[0])  # the whole answer: the child's own words
        got, _ = recv_until(ws, {"quiz_question"})
        assert any("worked it out yourself" in g.get("text", "") for g in got) and got[-1]["question_index"] == 2
        send(ws, type="student_answer", text=expected[1])
        for i in range(2, 9):  # the rest, answered right, one after another
            got, _ = recv_until(ws, {"quiz_question", "lesson_update"})
            if got[-1]["type"] == "lesson_update":
                break
            send(ws, type="student_answer", text=expected[got[-1]["question_index"] - 1])
        done = next(g for g in got if g["type"] == "teach_show")
        assert done["kind"] == "done" and any("worksheet" in g.get("text", "") for g in got)


def test_fun_corner_when_no_curriculum_is_assigned(client, home):
    """No curriculum yet: Mab Cat offers sums or "What is this?" instead of lessons. The picture game asks in
    the child's language, gives a clue, then says it together; the sums are made up for the child's age.
    With a curriculum the games are its own worksheets (strict policy)."""
    from mabixai.backend.teaching import fun, scenes
    kid = client.post("/api/v1/students", headers=home["parent"], json={"display_name": "Mia", "grade": "1", "age": 6,
                                                                        "preferred_language": "en"}).json()
    client.put(f"/api/v1/students/{kid['id']}/consent", headers=home["parent"], json={"learning": True, "audio": True})
    dev = client.post("/api/v1/devices", headers=home["parent"], json={"device_id": "mabcat-fun", "student_id": kid["id"]}).json()

    with client.websocket_connect("/ws/mabcat/mabcat-fun") as ws:
        assert ws_auth(ws, dev["device_token"])["type"] == "connected"
        send(ws, type="session_start", student_id=kid["id"], tts=False, features=["board", "teach"])
        recv_until(ws, {"session_started"})
        hello = recv_until(ws, {"teacher_response"})[0][-1]
        assert hello["offer"] == "fun" and "sums" in hello["text"] and "What is this" in hello["text"]
        assert hello["in_curriculum"] is False

        send(ws, type="student_message", text="What is this game", input="voice")
        got, _ = recv_until(ws, {"teacher_response"})
        intro = next(g for g in got if g["type"] == "teach_show")
        assert intro["kind"] == "fun" and intro["title"] == "Fun corner" and intro["auto_next"] is False
        assert [p["name"] for p in intro["picture"]["parts"]] == ["star"]  # not one of the answers
        send(ws, type="teach_next", step=1, auto=True)  # held: "Ready?" waits for the child
        assert recv_until(ws, {"teach_held"})[0][-1]["reason"] == "waiting_for_student"
        send(ws, type="student_message", text="yes", input="voice")
        q = recv_until(ws, {"quiz_question"})[0][-1]
        assert q["text"] == "What is this?" and len(q["options"]) == 3 and q["total"] == fun.GAME_QS
        right = q["picture"]["parts"][0]["name"]
        label = scenes.name(right, "en")
        assert label in q["options"]
        wrong = next(o for o in q["options"] if o != label)
        send(ws, type="student_answer", text=wrong)
        got, _ = recv_until(ws, {"quiz_help"})
        assert got[-1]["kind"] == "hint" and f"starts with {label[0]}" in got[-1]["lines"][0]
        send(ws, type="student_answer", text="I don't know")
        got, _ = recv_until(ws, {"quiz_help"})
        assert got[-1]["kind"] == "guided" and got[-1]["lines"] == [fun.pattern(label)]  # "c _ _"
        send(ws, type="student_answer", text="I don't know")
        got, _ = recv_until(ws, {"quiz_help"})
        assert got[-1]["kind"] == "together" and got[-1]["lines"] == [label]
        send(ws, type="student_answer", text=label)  # says it back
        for _ in range(fun.GAME_QS):
            got, _ = recv_until(ws, {"quiz_question", "lesson_update"})
            if got[-1]["type"] == "lesson_update":
                break
            q = got[-1]
            name = q["picture"]["parts"][0]["name"]
            send(ws, type="student_answer", option_index=q["options"].index(scenes.name(name, "en")), options=q["options"],
                 input="touch")
        done = next(g for g in got if g["type"] == "teach_show")
        assert done["kind"] == "done" and done["stars"] == fun.GAME_QS - 1 and done["out_of"] == fun.GAME_QS
        assert done["fun"] and done["next_lesson"] is None and "What is this" in done["lines"][-1]
        end_text = recv_until(ws, {"teacher_response"})[0] if not any(g["type"] == "teacher_response" and "You got" in g["text"]
                                                                      for g in got) else got
        assert any(g.get("offer") == "fun" for g in end_text if g["type"] == "teacher_response")

        send(ws, type="student_message", text="some sums please", input="voice")  # made up for a 6-year-old
        got, _ = recv_until(ws, {"board_show"})
        assert got[-1]["type"] == "board_show"
        send(ws, type="session_end")

    # the same words with a curriculum: no made-up games
    sid = home["student"]["id"]  # Plants is assigned
    dev2 = client.post("/api/v1/devices", headers=home["parent"], json={"device_id": "mabcat-strict", "student_id": sid}).json()
    with client.websocket_connect("/ws/mabcat/mabcat-strict") as ws:
        assert ws_auth(ws, dev2["device_token"])["type"] == "connected"
        send(ws, type="session_start", student_id=sid, tts=False, features=["board", "teach"])
        recv_until(ws, {"session_started"})
        hello = recv_until(ws, {"teacher_response"})[0][-1]
        assert hello.get("offer") != "fun"
        send(ws, type="student_message", text="Let's play a game", input="voice")
        got, _ = recv_until(ws, {"teacher_response"})
        assert not any(g.get("kind") == "fun" or g.get("fun") for g in got)
        assert not any("What is this" in g.get("text", "") for g in got)


def test_fun_corner_answers_in_every_language():
    from mabixai.backend.conversation import intents
    from mabixai.backend.teaching import fun
    cat = {"fun": "cat"}
    for said in ("cat", "It's a cat!", "പൂച്ച", "അത് പൂച്ചയാണ്", "बिल्ली", "பூனை", "ಬೆಕ್ಕು", "పిల్లి"):
        assert fun.correct(said, cat), said
    assert not fun.correct("dog", cat) and not fun.correct("", cat)
    assert fun._first_letter("പൂച്ച") == "പൂ" and fun._first_letter("cat") == "c"
    q = fun.localize(dict(fun.questions(seed=1)[0]), "ml")
    assert q["question"] == "ഇത് എന്താണ്?" and q["expected_answer"] in q["options"]
    assert len({x["fun"] for x in fun.questions(seed=2)}) == fun.GAME_QS
    for t, want in (("sums", "sums"), ("let's add numbers", "sums"), ("What is this", "pictures"), ("കണക്ക്", "sums"),
                    ("ഇത് എന്താണ് കളി", "pictures"), ("खेल", "pictures"), ("ಲೆಕ್ಕ", "sums"), ("ఆట ఆడదాం", "pictures")):
        assert intents.fun_choice(t) == want, t
    assert intents.classify("let's play a game")["intent"] == "play_game"
    assert intents.classify("can we play?")["intent"] == "play_game"
    assert intents.classify("let's play a maths game")["intent"] == "select_subject"


def test_thinking_aloud_is_not_an_answer_in_any_language():
    from mabixai.backend.conversation import intents
    for t in ("let me think", "Umm", "hmm", "wait", "one minute", "I'm thinking", "ആലോചിക്കട്ടെ", "सोचने दो",
              "யோசிக்கிறேன்", "ಒಂದು ನಿಮಿಷ", "ఆలోచిస్తున్నా"):
        assert intents.thinking(t), t
    for t in ("it is 12", "sunlight and water", "let me think, it is 7", "wait I know the leaves make food using sunlight"):
        assert not intents.thinking(t), t


def test_i_dont_know_on_a_worksheet_sum_skips_the_hint():
    """Any lesson or worksheet question: "I don't know" goes straight to the small example on the rough sheet
    (from the curriculum), else the lesson's step again; not a hint first. A wrong answer still gets a hint."""
    from types import SimpleNamespace
    from mabixai.backend.teaching.teacher import TeacherEngine

    def stub(example):
        t = SimpleNamespace(SCAFFOLD=TeacherEngine.SCAFFOLD, FUN_HELP=TeacherEngine.FUN_HELP, state={},
                            _rough_example=lambda q: example, _guided_lines=lambda q: (["7 + 5 = ?"], "…"),
                            _walk_plan=lambda q: None, _affect=lambda: None)  # no camera reading
        return lambda q, **kw: TeacherEngine._pick_help(t, q, **kw)

    pick = stub({"lines": ["2 + 3 = 5"]})
    assert pick({"question": "What is 7 + 5?"}, dont_know=True)[0] == "example"
    pick = stub(None)
    assert pick({"question": "What is 7 + 5?"}, dont_know=True)[0] == "explain"
    assert stub({"lines": ["x"]})({"question": "What do plants need?"}, dont_know=True)[0] == "example"
    assert stub(None)({"question": "What do plants need?"}, dont_know=True)[0] == "explain"
    assert stub(None)({"question": "What is 7 + 5?"})[0] == "hint"  # a wrong answer: a hint first
