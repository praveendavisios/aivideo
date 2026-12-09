"""Mab Cat teaches the approved lesson plan word for word (lesson_planner.taught_plan, lesson_board.steps_for).

Without an approved plan she teaches only the book's own sentences, never an unreviewed draft from the language
model, and no fill-in-the-blank question is ever made from a sentence about herself ("I am your AI teacher")."""
from mabixai.backend.teaching import checks
from mabixai.tests.test_conversation import app, client, end, home, open_session, send, until_said  # noqa: F401
from mabixai.tests.test_mabcat import recv_until


def _plan(node_id, status, generator, explanation):
    from mabixai.backend.db import session_scope
    from mabixai.backend.models import LessonPlan
    with session_scope() as db:
        p = LessonPlan(node_id=node_id, status=status, generator=generator,
                       content={"introduction": "Hello! I am Mab Cat, your AI teacher.", "explanation": explanation})
        db.add(p)
        db.flush()
        return p.id


def _drop(*ids):
    from mabixai.backend.db import session_scope
    from mabixai.backend.models import LessonPlan
    with session_scope() as db:
        db.query(LessonPlan).filter(LessonPlan.id.in_(ids)).delete()


def _lesson(ws, home, node):
    open_session(ws, home)
    send(ws, type="start_lesson", node_id=node)
    show = recv_until(ws, {"teach_show"})[0][-1]
    texts, checks_seen = [" ".join(g.get("text", "") for g in until_said(ws))], [show.get("check")]
    for step in range(1, show["total"]):
        send(ws, type="teach_next", step=step)
        s = recv_until(ws, {"teach_show"})[0][-1]
        checks_seen.append(s.get("check"))
        texts.append(" ".join(" ".join(s.get("lines") or []) for _ in [0]) + " " +
                     " ".join(g.get("text", "") for g in until_said(ws)))
    end(ws)
    return " ".join(texts), [c for c in checks_seen if c]


def test_no_blank_in_a_sentence_about_mab_cat():
    step = {"kind": "explain", "lines": ["I am your AI teacher and robot friend."], "say": "x"}
    assert checks.make(step, "en", [step])["kind"] != "cloze"
    step = {"kind": "explain", "lines": ["Chlorophyll is the green pigment in leaves."], "say": "x"}
    assert checks.make(step, "en", [step])["kind"] == "cloze"


def test_an_unreviewed_model_draft_is_not_taught(client, home):
    node = home["ids"]["Photosynthesis"]
    draft = _plan(node, "draft", "llm:test", "Hi! I am Mab Cat, your AI teacher. Plants are tiny magic factories.")
    try:
        with client.websocket_connect("/ws/mabcat/mabcat-conv") as ws:
            said, _ = _lesson(ws, home, node)
        assert "magic factories" not in said and "AI teacher" not in said
        assert "chlorophyll" in said.lower()  # the book's own sentences
    finally:
        _drop(draft)


def test_the_approved_plan_is_taught_word_for_word(client, home):
    node = home["ids"]["Photosynthesis"]
    ok = _plan(node, "approved", "llm:test", "I am your AI teacher today. Leaves have a green pigment called "
               "chlorophyll. Chlorophyll traps the energy of sunlight. Plants use that energy to make sugar.")
    try:
        with client.websocket_connect("/ws/mabcat/mabcat-conv") as ws:
            said, chks = _lesson(ws, home, node)
        assert "Chlorophyll traps the energy of sunlight" in said and "make sugar" in said
        assert not any("AI teacher" in (c.get("question", "") + c.get("board", "")) for c in chks)
        cid = client.get(f"/api/v1/nodes/{node}", headers=home["admin"]).json()
        cid = cid.get("curriculum_id") or cid.get("node", {}).get("curriculum_id")
        flat, todo = {}, list(client.get(f"/api/v1/curricula/{cid}", headers=home["admin"]).json()["tree"])
        while todo:
            n = todo.pop()
            flat[n["id"]] = n
            todo += n["children"]
        assert flat[node]["plan"] == "approved"  # the structure shows it as approved
        pv = client.get(f"/api/v1/nodes/{node}/preview", headers=home["admin"]).json()
        assert pv["plan"]["id"] == ok and pv["steps_by"] == "plan" and not pv["will_rewrite"]
    finally:
        _drop(ok)


def _stop_mid_lesson(client, home, title):
    with client.websocket_connect("/ws/mabcat/mabcat-conv") as ws:
        open_session(ws, home)
        send(ws, type="start_lesson", node_id=home["ids"][title])
        recv_until(ws, {"teach_show"})
        until_said(ws)
        send(ws, type="teach_next", step=1)
        assert recv_until(ws, {"teach_show"})[0][-1]["step"] == 2
        until_said(ws)  # the connection drops here (no session_end)


def test_a_lesson_changed_since_is_started_again_not_resumed_from_the_old_copy(client, home):
    node = home["ids"]["Parts of a Leaf"]
    _stop_mid_lesson(client, home, "Parts of a Leaf")
    ok = _plan(node, "approved", "teacher", "Stomata are tiny holes under a leaf. The veins carry water to every part.")
    try:
        with client.websocket_connect("/ws/mabcat/mabcat-conv") as ws:  # a quick reconnect: it would go on at step 2
            _, got = open_session(ws, home)
            shown = [g for g in got if g["type"] == "teach_show"]
            assert shown and shown[-1]["step"] == 1  # the new approved lesson, from the start
            upd = [g for g in got if g["type"] == "lesson_update"]
            assert upd[-1].get("plan_id") == ok
            end(ws)
    finally:
        _drop(ok)


def test_a_removed_lesson_is_not_resumed(client, home):
    from mabixai.backend.db import session_scope
    from mabixai.backend.models import CurriculumNode
    _stop_mid_lesson(client, home, "Parts of a Leaf")
    with session_scope() as db:
        db.get(CurriculumNode, home["ids"]["Parts of a Leaf"]).archived = True
    try:
        with client.websocket_connect("/ws/mabcat/mabcat-conv") as ws:
            _, got = open_session(ws, home)
            text = " ".join(g.get("text", "") for g in got)
            assert not [g for g in got if g["type"] == "teach_show"] and "stopped in the middle" not in text
            end(ws)
    finally:
        with session_scope() as db:
            db.get(CurriculumNode, home["ids"]["Parts of a Leaf"]).archived = None


def test_a_finished_lesson_does_not_hold_up_the_next_chapter(client, home):
    from mabixai.backend.db import session_scope, utcnow
    from mabixai.backend.models import Progress, Student
    from mabixai.backend.teaching import mastery, student_engine
    sid, first = home["student"]["id"], home["ids"]["Photosynthesis"]
    with session_scope() as db:
        db.query(Progress).filter(Progress.student_id == sid).delete()
        db.add(Progress(student_id=sid, node_id=first, mastery=0.6, attempts=3, correct=2, status=mastery.PRACTICING))
    with session_scope() as db:
        kid = db.get(Student, sid)
        assert student_engine.next_node(db, kid)["title"] == "Photosynthesis"  # not gone through yet
        p = db.query(Progress).filter(Progress.student_id == sid, Progress.node_id == first).one()
        p.finished_at = utcnow()
        db.flush()
        assert student_engine.next_node(db, kid)["title"] == "Parts of a Leaf"  # finished once: on to the next
        p.status = mastery.NEEDS_HELP
        db.flush()
        assert student_engine.next_node(db, kid)["title"] == "Photosynthesis"  # stuck: taught again first
        db.query(Progress).filter(Progress.student_id == sid).delete()
