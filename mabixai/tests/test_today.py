"""The child's day (GET /students/{id}/today) and video materials approved before children see them."""
from sqlalchemy import select

from mabixai.backend.teaching import mastery
from mabixai.tests.test_conversation import app, client, home  # noqa: F401
from mabixai.tests.test_mabcat import login


def _video(node_id, approval="pending", status="ready"):
    from mabixai.backend.db import session_scope
    from mabixai.backend.models import Material
    with session_scope() as db:
        m = Material(node_id=node_id, kind="video", status=status, approval=approval,
                     content={"media_url": "/media/video/1"})
        db.add(m)
        db.flush()
        return m.id


def test_today_says_what_we_learn_and_shows_the_road(client, home):
    sid = home["student"]["id"]
    r = client.get(f"/api/v1/students/{sid}/today", headers=home["parent"])
    assert r.status_code == 200, r.text
    t = r.json()
    assert t["lesson"]["title"] == "Photosynthesis" and "Today we will learn about Photosynthesis" in t["say"]
    assert t["lesson"]["key_terms"] and t["lesson"]["status"] == mastery.NOT_STARTED and t["lesson"]["videos"] == []
    road = t["road"][0]
    assert [ls["title"] for ls in road["lessons"]] == ["Photosynthesis", "Parts of a Leaf"]
    assert road["lessons"][0]["today"] and road["done"] == 0 and road["total"] == 2
    assert client.get(f"/api/v1/students/{sid}/today", headers=home["stranger"]).status_code == 404  # not their child


def test_a_stuck_lesson_is_practised_first(client, home):
    from mabixai.backend.db import session_scope
    from mabixai.backend.models import Progress
    sid, node = home["student"]["id"], home["ids"]["Parts of a Leaf"]
    with session_scope() as db:
        db.add(Progress(student_id=sid, node_id=node, mastery=0.1, attempts=3, wrong_streak=2,
                        status=mastery.NEEDS_HELP, completed=False))
    t = client.get(f"/api/v1/students/{sid}/today", headers=home["parent"]).json()
    assert t["practise_first"][0]["title"] == "Parts of a Leaf" and t["say"].startswith("First, let's practise")
    assert next(ls for ls in t["road"][0]["lessons"] if ls["node_id"] == node)["status"] == mastery.NEEDS_HELP
    with session_scope() as db:
        db.query(Progress).filter(Progress.student_id == sid, Progress.node_id == node).delete()


def test_a_video_reaches_children_only_after_a_teacher_approves_it(client, home):
    sid, node = home["student"]["id"], home["ids"]["Photosynthesis"]
    mid = _video(node)
    videos = lambda: client.get(f"/api/v1/students/{sid}/today", headers=home["parent"]).json()["lesson"]["videos"]
    assert videos() == []  # pending: not shown
    url = f"/api/v1/materials/{mid}/review"
    assert client.post(url, headers=home["parent"], json={"action": "approve"}).status_code == 403
    assert client.post(url, headers=home["admin"], json={"action": "reject"}).status_code == 400  # needs a note
    assert client.post(url, headers=home["admin"], json={"action": "maybe"}).status_code == 400
    r = client.post(url, headers=home["admin"], json={"action": "approve", "note": "clear and correct"})
    assert r.status_code == 200 and r.json()["approval"] == "approved" and r.json()["approved_at"]
    assert [v["id"] for v in videos()] == [mid]
    r = client.post(url, headers=home["admin"], json={"action": "reject", "note": "a wrong diagram"})
    assert r.json()["approval"] == "rejected" and videos() == []
    busy = _video(node, status="processing")
    assert client.post(f"/api/v1/materials/{busy}/review", headers=home["admin"],
                       json={"action": "approve"}).status_code == 409  # not ready yet
    cur = client.get(f"/api/v1/nodes/{node}", headers=home["admin"]).json()["curriculum_id"]
    log = client.get(f"/api/v1/curricula/{cur}/audit", headers=home["admin"]).json()
    rows = log if isinstance(log, list) else log.get("entries", log.get("items", []))
    assert any("material.approve" in str(e) for e in rows)


def test_the_next_lesson_being_the_stuck_one_is_said_once(client, home):
    from mabixai.backend.db import session_scope
    from mabixai.backend.models import Progress
    sid, node = home["student"]["id"], home["ids"]["Photosynthesis"]
    with session_scope() as db:
        db.add(Progress(student_id=sid, node_id=node, mastery=0.1, attempts=3, wrong_streak=2,
                        status=mastery.NEEDS_HELP, completed=False))
    t = client.get(f"/api/v1/students/{sid}/today", headers=home["parent"]).json()
    assert t["say"] == "Today we will practise Photosynthesis again, slowly, one small piece at a time."
    with session_scope() as db:
        db.query(Progress).filter(Progress.student_id == sid, Progress.node_id == node).delete()
