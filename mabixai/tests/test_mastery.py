"""Lesson statuses (teaching/mastery.py): NOT_STARTED … MASTERED from the child's answers and the help they needed,
partly right answers, rules a centre can change, and lessons that start differently for a stuck child.

Real: the server, its database, the WebSocket protocol, the offline evaluator. No language model.
"""
from types import SimpleNamespace

from sqlalchemy import select

from mabixai.backend.teaching import mastery
from mabixai.tests.test_conversation import app, client, end, home, open_session, said, send, until_said  # noqa: F401
from mabixai.tests.test_mabcat import login, recv_until

# the book's questions and a partly right / right answer for each (fixtures.CHAPTER)
ANSWERS = {"photosynthesis": ("sunlight and water", "green plants make their own food using sunlight, water and carbon dioxide"),
           "need to make food": ("sunlight", "sunlight, water and carbon dioxide"),
           "chlorophyll": ("green", "a green pigment that traps sunlight")}


def row(**kw):
    base = dict(attempts=0, mastery=0.0, correct=0, partial=0, hints=0, reteaches=0, streak=0, wrong_streak=0,
                help_run=0)
    return SimpleNamespace(**(base | kw))


def lessons(client, home):
    lib = client.get(f"/api/v1/students/{home['student']['id']}/library", headers=home["parent"]).json()
    return {ls["title"]: ls for c in lib for ch in c["chapters"] for ls in ch["lessons"]}


def progress(node_id, student_id):
    from mabixai.backend.db import session_scope
    from mabixai.backend.models import Progress
    with session_scope() as db:
        p = db.scalar(select(Progress).where(Progress.student_id == student_id, Progress.node_id == node_id))
        return None if p is None else {k: getattr(p, k) for k in
                                       ("status", "attempts", "correct", "partial", "hints", "reteaches", "streak",
                                        "wrong_streak", "help_run", "mastery", "completed")}


# ---------------------------------------------------------------- unit
def test_each_status_comes_from_the_evidence():
    assert mastery.status(None) == mastery.NOT_STARTED
    assert mastery.status(row()) == mastery.IN_PROGRESS
    assert mastery.status(row(attempts=1, mastery=0.5)) == mastery.PRACTICING
    assert mastery.status(row(attempts=2, mastery=0.8, streak=2)) == mastery.UNDERSTOOD
    assert mastery.status(row(attempts=1, mastery=1.0, streak=1)) == mastery.PRACTICING  # one answer is not enough
    assert mastery.status(row(attempts=3, mastery=0.95, streak=3)) == mastery.MASTERED
    assert mastery.status(row(attempts=3, mastery=0.95, streak=2)) == mastery.UNDERSTOOD  # a right answer had help
    assert mastery.status(row(attempts=2, mastery=0.5, wrong_streak=2)) == mastery.NEEDS_HELP
    assert mastery.status(row(attempts=2, mastery=0.3)) == mastery.NEEDS_HELP
    assert mastery.status(row(help_run=3)) == mastery.NEEDS_HELP  # kept needing help before any answer
    assert mastery.verdict(1.0, True) == "correct" and mastery.verdict(0.5, False) == "partial"
    assert mastery.verdict(0.2, False) == "wrong"
    assert set(mastery.out(None)) >= {"status", "label", "hints", "reteaches", "partial", "done"}


def test_rules_are_checked_and_a_centre_can_change_them(monkeypatch):
    for bad in ({"nope": 1}, {"understood_score": 2}, {"mastered_in_a_row": "x"}, {"needs_help_answers": 0}):
        try:
            mastery.clean(bad)
            raise AssertionError(bad)
        except ValueError:
            pass
    centre = SimpleNamespace(settings={"mastery": {"mastered_in_a_row": 2, "understood_score": 0.6}})
    r = mastery.rules(centre)
    assert r["mastered_in_a_row"] == 2 and r["understood_score"] == 0.6 and r["partial_from"] == 0.4
    assert mastery.status(row(attempts=2, mastery=0.92, streak=2), r) == mastery.MASTERED
    assert mastery.status(row(attempts=2, mastery=0.92, streak=2)) == mastery.UNDERSTOOD  # the defaults
    monkeypatch.setenv("MABCAT_MASTERY_RULES", '{"needs_help_wrong_in_a_row": 3}')
    assert mastery.rules()["needs_help_wrong_in_a_row"] == 3
    assert mastery.status(row(attempts=2, mastery=0.5, wrong_streak=2), mastery.rules()) == mastery.PRACTICING
    monkeypatch.setenv("MABCAT_MASTERY_RULES", "not json")  # a broken setting never stops lessons
    assert mastery.rules() == mastery.DEFAULTS


# ---------------------------------------------------------------- the engine
def test_answers_and_help_move_the_status(client, home):
    from mabixai.backend.db import session_scope
    from mabixai.backend.models import Student, TeachingSession
    from mabixai.backend.teaching import student_engine as se
    sid, node = home["student"]["id"], home["ids"]["Parts of a Leaf"]
    with session_scope() as db:
        st = db.get(Student, sid)
        ts = TeachingSession(student_id=sid, device_id=None)
        db.add(ts)
        db.flush()
        assert se.start(db, st, node).status == mastery.IN_PROGRESS
        for _ in range(3):
            p = se.note_help(db, st, node, "hint")
        assert p.status == mastery.NEEDS_HELP and p.hints == 3  # three hints and still no right answer
        p = se.record_attempt(db, ts, st, node, "q", "a", "a", 1.0, True, "t", helped=True)
        assert p.status == mastery.PRACTICING and p.help_run == 0 and p.streak == 0  # right, with help
        p = se.record_attempt(db, ts, st, node, "q", "a", "a", 0.5, False, "t")
        assert p.partial == 1 and p.status == mastery.UNDERSTOOD  # (1.0, then 0.5): average 0.8 over 2 answers
        p = se.record_attempt(db, ts, st, node, "q", "x", "a", 0.0, False, "t")
        p = se.record_attempt(db, ts, st, node, "q", "x", "a", 0.0, False, "t")
        assert p.wrong_streak == 2 and p.status == mastery.NEEDS_HELP and not p.completed
        assert se.difficulty(st, p) == 1
        assert any(r["node_id"] == node for r in se.revision_list(db, st))
        for _ in range(5):
            p = se.record_attempt(db, ts, st, node, "q", "a", "a", 1.0, True, "t")
        assert p.status == mastery.MASTERED and p.completed and p.streak == 5
        summary = se.summary(db, st)
        item = next(i for i in summary["topics"] if i["node_id"] == node)
        assert item["status"] == mastery.MASTERED and item["hints"] == 3 and item["partial"] == 1
        assert summary["by_status"][mastery.MASTERED] >= 1
        db.rollback()  # leave the shared student as it was


# ---------------------------------------------------------------- a real lesson
def test_a_lesson_starts_in_progress_and_a_partly_right_answer_is_named(client, home):
    sid, node = home["student"]["id"], home["ids"]["Photosynthesis"]
    before = progress(node, sid)
    assert before is None or before["attempts"] == 0
    if before is None:
        assert lessons(client, home)["Photosynthesis"]["status"] == mastery.NOT_STARTED
    with client.websocket_connect("/ws/mabcat/mabcat-conv") as ws:
        open_session(ws, home)
        send(ws, type="start_lesson", node_id=node)
        show = recv_until(ws, {"teach_show"})[0][-1]
        until_said(ws)
        assert progress(node, sid)["status"] == mastery.IN_PROGRESS
        assert lessons(client, home)["Photosynthesis"]["status"] == mastery.IN_PROGRESS
        for step in range(1, show["total"] + 1):
            send(ws, type="teach_next", step=step)
        q = recv_until(ws, {"quiz_question"})[0][-1]
        part, full = next(v for k, v in ANSWERS.items() if k in q["text"].lower() or k in q.get("question", "").lower())
        send(ws, type="student_answer", text=part)
        got = recv_until(ws, {"answer_evaluation"})[0]
        ev = got[-1]
        assert ev["correct"] is False and ev["verdict"] == "partial" and ev["mastery_status"] == mastery.PRACTICING
        got = until_said(ws)
        assert "part of it" in said(got)  # named as partly right, not "wrong"
        p = progress(node, sid)
        assert p["partial"] == 1 and p["hints"] >= 1 and p["attempts"] == 1
        send(ws, type="student_answer", text=full)
        ev = recv_until(ws, {"answer_evaluation"})[0][-1]
        assert ev["correct"] is True and ev["verdict"] == "correct"
        p = progress(node, sid)
        assert p["correct"] == 1 and p["streak"] == 0 and p["help_run"] == 0  # right after a hint: not "without help"
        end(ws)
    assert lessons(client, home)["Photosynthesis"]["status"] in (mastery.PRACTICING, mastery.UNDERSTOOD)


def test_a_child_who_was_stuck_starts_slowly_and_gets_an_example_first(client, home):
    from mabixai.backend.db import session_scope
    from mabixai.backend.models import Progress
    sid, node = home["student"]["id"], home["ids"]["Parts of a Leaf"]
    with session_scope() as db:
        p = db.scalar(select(Progress).where(Progress.student_id == sid, Progress.node_id == node))
        if p is None:
            p = Progress(student_id=sid, node_id=node, mastery=0.0, attempts=0)
            db.add(p)
        p.attempts, p.mastery, p.wrong_streak, p.status, p.completed = 2, 0.2, 2, mastery.NEEDS_HELP, False
    with client.websocket_connect("/ws/mabcat/mabcat-conv") as ws:
        open_session(ws, home)
        send(ws, type="start_lesson", node_id=node)
        show = recv_until(ws, {"teach_show"})[0][-1]
        got = until_said(ws)  # said with the first step: the board and the words still come together
        assert "go slowly" in said(got) and got[-1].get("support") == "gentle" and got[-1]["teach_step"] == 1
        for step in range(1, show["total"] + 1):
            send(ws, type="teach_next", step=step)
        recv_until(ws, {"quiz_question"})
        send(ws, type="student_answer", text="blue")
        ev = recv_until(ws, {"answer_evaluation"})[0][-1]
        assert ev["support"] not in (None, "hint")  # a worked example (or working it out together) before a bare hint
        end(ws)
    progress_out = client.get(f"/api/v1/students/{sid}/progress", headers=home["parent"]).json()
    assert "Parts of a Leaf" in progress_out["needs_help"] and "Parts of a Leaf" in progress_out["needs_practice"]
    assert progress_out["by_status"][mastery.NEEDS_HELP] >= 1
    assert any(r["node_id"] == node and r["status"] == mastery.NEEDS_HELP for r in progress_out["revision"])


def test_mastery_rules_api(client, home):
    admin = home["admin"]
    r = client.get("/api/v1/mastery/rules", headers=home["parent"])
    assert r.status_code == 200 and r.json()["rules"] == mastery.DEFAULTS
    assert [s["status"] for s in r.json()["statuses"]] == list(mastery.STATUSES)
    centre = client.post("/api/v1/centers", headers=admin, json={"name": "Rules Centre"}).json()
    other = client.post("/api/v1/centers", headers=admin, json={"name": "Other Centre"}).json()
    client.post("/api/v1/users", headers=admin, json={"email": "rt@conv.test", "role": "teacher", "password": "secret-pass",
                                                      "center_id": other["id"]})
    teacher = login(client, "rt@conv.test", "secret-pass")
    url = f"/api/v1/centers/{centre['id']}/mastery-rules"
    assert client.put(url, headers=teacher, json={"rules": {"mastered_in_a_row": 2}}).status_code == 404  # not theirs
    assert client.put(url, headers=home["parent"], json={"rules": {}}).status_code == 403
    assert client.put(url, headers=admin, json={"rules": {"bogus": 1}}).status_code == 422
    assert client.put(url, headers=admin, json={"rules": {"understood_score": 1.5}}).status_code == 422
    r = client.put(url, headers=admin, json={"rules": {"mastered_in_a_row": 2}})
    assert r.status_code == 200 and r.json()["rules"]["mastered_in_a_row"] == 2
    got = client.get("/api/v1/mastery/rules", headers=admin, params={"center_id": centre["id"]}).json()
    assert got["own"] == {"mastered_in_a_row": 2} and got["rules"]["understood_score"] == 0.75
    assert client.get("/api/v1/mastery/rules", headers=admin, params={"center_id": "nope"}).status_code == 404
