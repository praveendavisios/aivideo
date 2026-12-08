"""Curriculum review and the chapter explorer (curriculum/review.py, api/curriculum.py).

A new upload is read (UPLOADED -> EXTRACTING -> STRUCTURED -> NEEDS_REVIEW), then a teacher approves and
publishes it; only a published curriculum is assigned and taught. Curricula made before reviews existed count as
published. Topics can be corrected, added, moved and deleted; everything is in the curriculum's audit trail.

Real: the server, its database, the document pipeline, the WebSocket protocol. No language model.
"""
from types import SimpleNamespace

from sqlalchemy import select

from mabixai.backend.curriculum import review
from mabixai.tests import fixtures
from mabixai.tests.test_conversation import app, client, end, home, open_session, send, until_said  # noqa: F401
from mabixai.tests.test_lessons import upload
from mabixai.tests.test_mabcat import recv_until


def lessons(client, home, sid):
    return [c["title"] for c in client.get(f"/api/v1/students/{sid}/library", headers=home["admin"]).json()]


def test_review_states_unit():
    old = SimpleNamespace(review_status=None, status="ready")
    assert review.state(old) == review.PUBLISHED and review.teachable(old)  # made before reviews: grandfathered
    new = SimpleNamespace(review_status=review.UPLOADED, status="processing")
    review.reading(new, review.EXTRACTING)
    assert new.review_status == review.EXTRACTING
    review.reading(new, review.STRUCTURED)
    review.read_done(new, ok=True)
    assert new.review_status == review.NEEDS_REVIEW and not review.teachable(new)
    pub = SimpleNamespace(review_status=review.PUBLISHED, status="processing")
    review.reading(pub, review.EXTRACTING)  # read again: children go on learning
    review.read_done(pub, ok=True)
    assert pub.review_status == review.PUBLISHED
    bad = SimpleNamespace(review_status=review.EXTRACTING, status="failed")
    review.read_done(bad, ok=False)
    assert bad.review_status == review.EXTRACTING


def test_a_new_upload_is_taught_only_after_review_and_publishing(client, home, tmp_path):
    admin = home["admin"]
    sid = home["student"]["id"]
    cur = upload(client, admin, "Leaves (draft)", fixtures.make_docx(str(tmp_path / "leaf.docx")), review=False)
    assert cur["status"] == "ready" and cur["review_status"] == "NEEDS_REVIEW" and cur["teachable"] is False
    assert cur["review_actions"] == ["approve", "request_changes"]
    cid = cur["id"]
    r = client.post("/api/v1/assignments", headers=admin, params={"student_id": sid, "curriculum_id": cid})
    assert r.status_code == 409 and "published" in r.json()["detail"]

    act = lambda a, note="", who=admin: client.post(f"/api/v1/curricula/{cid}/review", headers=who,  # noqa: E731
                                                    json={"action": a, "note": note})
    assert act("publish").status_code == 409  # not approved yet
    assert act("request_changes").status_code == 400  # needs a note
    assert act("request_changes", "Chapter 2 title is wrong").json()["review_note"] == "Chapter 2 title is wrong"
    assert act("approve", who=home["stranger"]).status_code == 404  # another family: cannot even see it
    assert act("dance").status_code == 400
    got = act("approve").json()
    assert got["review_status"] == "APPROVED" and got["teachable"] is False and got["review_note"] is None
    got = act("publish").json()
    assert got["review_status"] == "PUBLISHED" and got["teachable"] and got["published_at"]
    assert client.post("/api/v1/assignments", headers=admin, params={"student_id": sid, "curriculum_id": cid}).status_code == 200
    assert "Leaves (draft)" in lessons(client, home, sid)

    # taken back for review: no longer in the library, no longer taught; assigning it again is refused
    assert act("unpublish").json()["review_status"] == "APPROVED"
    assert "Leaves (draft)" not in lessons(client, home, sid)
    from mabixai.backend.db import session_scope
    from mabixai.backend.models import Student
    from mabixai.backend.teaching import student_engine
    with session_scope() as db:
        assert cid not in student_engine.curricula_for(db, db.get(Student, sid))
    with client.websocket_connect("/ws/mabcat/mabcat-conv") as ws:  # the robot asks for a lesson in it
        open_session(ws, home)
        nodes = client.get(f"/api/v1/curricula/{cid}", headers=admin).json()["tree"]
        leaf = nodes[0]
        while leaf["children"]:
            leaf = leaf["children"][0]
        send(ws, type="start_lesson", node_id=leaf["id"])
        got, _ = recv_until(ws, {"teacher_response", "error"})
        assert not any(g["type"] == "teach_show" for g in got)
        end(ws)
    act("publish")

    trail = client.get(f"/api/v1/curricula/{cid}/audit", headers=admin).json()
    actions = [t["action"] for t in trail]
    for a in ("curriculum.upload", "curriculum.review.request_changes", "curriculum.review.approve",
              "curriculum.review.publish", "curriculum.review.unpublish", "assignment.create"):
        assert a in actions, (a, actions)
    note = next(t for t in trail if t["action"] == "curriculum.review.request_changes")
    assert note["by"] == "admin@mabix.local" and note["detail"]["note"] == "Chapter 2 title is wrong"
    assert note["detail"]["from"] == "NEEDS_REVIEW" and note["detail"]["to"] == "NEEDS_REVIEW"


def test_a_session_cannot_pick_a_curriculum_it_was_not_given(client, home, tmp_path):
    """session_start's curriculum_id is kept only for this child's assigned, published curricula."""
    other = upload(client, home["admin"], "Not for Asha", fixtures.make_docx(str(tmp_path / "x.docx")), review=False)
    with client.websocket_connect("/ws/mabcat/mabcat-conv") as ws:
        started, _ = open_session(ws, home, curriculum_id=other["id"])
        from mabixai.backend.db import session_scope
        from mabixai.backend.models import TeachingSession
        with session_scope() as db:
            assert db.get(TeachingSession, started["session_id"]).curriculum_id is None
        end(ws)


def test_the_chapter_explorer_adds_moves_edits_and_deletes_topics(client, home):
    admin = home["admin"]
    cid = client.get(f"/api/v1/students/{home['student']['id']}/library", headers=admin).json()[0]["curriculum_id"]
    tree = client.get(f"/api/v1/curricula/{cid}", headers=admin).json()["tree"]

    def find(nodes, title):
        for n in nodes:
            if n["title"] == title:
                return n
            got = find(n["children"], title)
            if got:
                return got
    chapter = next(n for n in _walk(tree) if n["level"] == "chapter")
    before = [c["title"] for c in chapter["children"]]

    # add a topic at the top of the chapter
    r = client.post(f"/api/v1/curricula/{cid}/nodes", headers=admin, json={
        "title": "Why leaves are green", "level": "topic", "parent_id": chapter["id"], "position": 0,
        "objectives": ["Say why leaves look green"], "definitions": [{"term": "Pigment", "meaning": "a colour in a living thing"}],
        "questions": [{"question": "What colour is chlorophyll?", "answer": "green"}]})
    assert r.status_code == 200, r.text
    new = r.json()["id"]
    kids = [c["title"] for c in find(r.json()["tree"], chapter["title"])["children"]]
    assert kids == ["Why leaves are green"] + before
    assert client.post(f"/api/v1/curricula/{cid}/nodes", headers=admin, json={"title": "x", "level": "lesson"}).status_code == 400
    assert client.post(f"/api/v1/curricula/{cid}/nodes", headers=home["stranger"], json={"title": "x"}).status_code == 404
    assert client.post(f"/api/v1/curricula/{cid}/nodes", headers=admin,
                       json={"title": "x", "parent_id": "nod_notthere"}).status_code == 404

    # it is taught in that order
    from mabixai.backend.curriculum import service
    from mabixai.backend.db import session_scope
    with session_scope() as db:
        order = [n.title for n in service.leaf_nodes_in_order(db, cid)]
    assert order.index("Why leaves are green") < order.index(before[0])

    # move it to the end; it cannot go under itself
    r = client.post(f"/api/v1/nodes/{new}/move", headers=admin, json={"position": 99})
    assert r.json()["position"] == len(before)
    assert [c["title"] for c in find(r.json()["tree"], chapter["title"])["children"]][-1] == "Why leaves are green"
    assert client.post(f"/api/v1/nodes/{chapter['id']}/move", headers=admin,
                       json={"parent_id": new, "position": 0}).status_code == 400

    # correct it
    r = client.patch(f"/api/v1/nodes/{new}", headers=admin, json={"title": "Why are leaves green?",
                                                                    "examples": ["Spinach leaves are dark green."]})
    assert r.status_code == 200
    node = client.get(f"/api/v1/nodes/{new}", headers=admin).json()
    assert node["title"] == "Why are leaves green?" and node["examples"][0]["text"].startswith("Spinach")
    assert node["definitions"][0]["term"] == "Pigment" and node["questions"][0]["answer"] == "green"
    assert client.patch(f"/api/v1/nodes/{new}", headers=admin, json={"title": "  "}).status_code == 400
    pv = client.get(f"/api/v1/nodes/{new}/preview", headers=admin).json()  # a lesson can be made from it
    assert pv["steps"] and pv["steps"][0]["title"]

    # delete it: nothing refers to it, so it is gone
    r = client.delete(f"/api/v1/nodes/{new}", headers=admin)
    assert r.json()["deleted"] == 1 and not find(r.json()["tree"], "Why are leaves green?")
    # a topic the child has learned is archived instead (its history stays)
    learned = find(tree, "Photosynthesis")
    from mabixai.backend.models import Progress
    with session_scope() as db:
        db.add(Progress(student_id=home["student"]["id"], node_id=learned["id"], mastery=0.5, attempts=2))
    r = client.delete(f"/api/v1/nodes/{learned['id']}", headers=admin)
    assert r.json()["archived"] == 1 and not find(r.json()["tree"], "Photosynthesis")
    with session_scope() as db:
        assert "Photosynthesis" not in [n.title for n in service.leaf_nodes_in_order(db, cid)]
        from mabixai.backend.models import Chunk
        assert not db.scalars(select(Chunk).where(Chunk.node_id == learned["id"])).first()  # no longer answers

    actions = [t["action"] for t in client.get(f"/api/v1/curricula/{cid}/audit", headers=admin).json()]
    for a in ("curriculum.node.add", "curriculum.node.move", "curriculum.node.edit", "curriculum.node.delete"):
        assert a in actions


def _walk(nodes):
    for n in nodes:
        yield n
        yield from _walk(n["children"])


def test_a_lesson_plan_has_every_part_from_the_book(client, home):
    """Introduction, objectives, prerequisites, a procedure in small units (one idea, one question), examples,
    guided practice, questions, misconceptions, re-teaching, independent exercises, assessment and completion
    criteria; what the book does not have is listed as a gap, never made up."""
    admin = home["admin"]
    plan = client.post(f"/api/v1/nodes/{home['ids']['Parts of a Leaf']}/plans", headers=admin).json()
    c = plan["content"]
    for k in ("introduction", "learning_objectives", "prerequisites", "procedure", "real_life_examples", "guided_practice",
              "questions", "common_misunderstandings", "re_teaching", "independent_exercises", "assessment",
              "completion_criteria", "gaps"):
        assert k in c, k
    from mabixai.backend.curriculum import service
    from mabixai.backend.db import session_scope
    with session_scope() as db:  # the lesson before it in teaching order (an earlier test archived one)
        nid = home["ids"]["Parts of a Leaf"]
        order = [n for n in service.leaf_nodes_in_order(db, db.get(service.CurriculumNode, nid).curriculum_id)]
        i = [n.id for n in order].index(nid)
        before = order[i - 1].title if i else None
    assert c["prerequisites"] == ([f"The lesson before: {before}"] if before else [])
    unit = c["procedure"][0]
    assert unit["unit"] == 1 and unit["teach"] and unit["check"] and unit["answer"] and unit["answer"] not in unit["check"]
    assert all(len(u["teach"].split()) < 40 for u in c["procedure"])  # small units
    assert c["assessment"] == [q["question"] for q in c["questions"]] and "75%" in c["completion_criteria"]
    assert c["re_teaching"] and "common_misunderstandings" in c["gaps"]  # the book has none: said, not invented
    # the teacher edits and approves it; both are in the curriculum's history
    c["common_misunderstandings"] = ["Stomata are not on the top of the leaf only"]
    r = client.patch(f"/api/v1/plans/{plan['id']}", headers=admin, json={"content": c, "status": "approved"})
    assert r.status_code == 200 and r.json()["content"]["common_misunderstandings"]
    cid = client.get(f"/api/v1/nodes/{home['ids']['Parts of a Leaf']}", headers=admin).json()["curriculum_id"]
    assert "curriculum.plan.approve" in [t["action"] for t in client.get(f"/api/v1/curricula/{cid}/audit", headers=admin).json()]
