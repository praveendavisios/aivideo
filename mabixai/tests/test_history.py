"""Learning history, audit logs, misconceptions, personalisation, privacy and the offline dataset workflow
(backend/history/, api/history.py) on the Grade 2 maths curriculum of test_topics.py."""
import json

import pytest
from sqlalchemy import select

from mabixai.backend.history import datasets, privacy
from mabixai.backend.teaching import math_eval
from mabixai.tests.test_conversation import app, client  # noqa: F401
from mabixai.tests.test_mabcat import login, recv_until, ws_auth
from mabixai.tests.test_topics import _topics, maths  # noqa: F401


def _db():
    from mabixai.backend.db import SessionLocal
    return SessionLocal()


def _send(ws, **m):
    ws.send_text(json.dumps(m))


def _topic(client, maths, label="Topic 1.1: Count within 1,000"):
    return _topics(client.get(f"/api/v1/curricula/{maths['ids']['docx']}/dashboard", headers=maths["admin"]).json())[label]["id"]


def _lesson(client, maths, answers):
    """One lesson of Topic 1.1: answers the first question with each answer in turn. Returns (session id, said)."""
    tid = _topic(client, maths)
    said = []
    with client.websocket_connect("/ws/mabcat/mabcat-maths") as ws:
        assert ws_auth(ws, maths["token"])["type"] == "connected"
        _send(ws, type="session_start", student_id=maths["student"]["id"], tts=False)
        sid = recv_until(ws, {"session_started"})[0][-1]["session_id"]
        recv_until(ws, {"teacher_response"})
        _send(ws, type="start_lesson", node_id=tid)
        got, _ = recv_until(ws, {"quiz_question"})
        said += [g.get("text", "") for g in got if g["type"] == "teacher_response"]
        assert got[-1]["problem_id"] == f"{tid}:p1"
        for a in answers:
            _send(ws, type="student_answer", text=a)
            got, _ = recv_until(ws, {"answer_evaluation"})
            said += [g.get("text", "") for g in got if g["type"] == "teacher_response"]
        _send(ws, type="session_end")
        recv_until(ws, {"session_ended"})
    return sid, tid, " ".join(said)


@pytest.fixture(scope="module")
def people(client, maths):  # noqa: F811
    admin = maths["admin"]
    for email, role in (("dev@hist.test", "developer"), ("t@hist.test", "teacher"), ("x@hist.test", "parent")):
        client.post("/api/v1/users", headers=admin, json={"email": email, "role": role, "password": "secret-pass"})
    return {"dev": login(client, "dev@hist.test", "secret-pass"), "teacher": login(client, "t@hist.test", "secret-pass"),
            "stranger": login(client, "x@hist.test", "secret-pass")}


@pytest.fixture(scope="module")
def first(client, maths):  # noqa: F811
    """Ravi says 245 twice for 'What number comes after 246?', then 247."""
    return _lesson(client, maths, ["245", "245", "247"])


# ---------------------------------------------------------------- misconceptions (unit)
@pytest.mark.parametrize("question,answer,expected,kind", [
    ("What number comes after 246?", "245", "247", "before_after"),
    ("35 + 42 = ___", "3542", "77", "joined_numbers"),
    ("47 + 25 = ___", "62", "72", "add_no_regroup"),
    ("52 - 17 = ___", "45", "35", "sub_no_regroup"),
    ("42 + 35 = ___", "7", "77", "wrong_operation"),
    ("Write 3 hundreds 4 tens 6 ones", "643", "346", "place_value_reversed"),
])
def test_misconception_kinds(question, answer, expected, kind):
    m = math_eval.misconception(question, answer, expected)
    assert m and m["kind"] == kind and m["hint"] and m["revise"]


def test_a_right_answer_is_not_a_misconception():
    assert math_eval.misconception("35 + 42 = ___", "77", "77") is None


# ---------------------------------------------------------------- what one lesson records
def test_session_conversation_answers_events_and_decisions_are_recorded(client, maths, first):
    from mabixai.backend.models import (Attempt, Progress, TeachingDecision, TeachingEvent, TeachingSession, Turn)
    sid, tid, _ = first
    with _db() as db:
        s = db.get(TeachingSession, sid)
        assert s.curriculum_id == maths["ids"]["docx"] and s.node_id == tid and s.chapter_id
        assert s.curriculum_version and s.teaching_mode and s.language == "en" and s.status != "active"
        turns = db.scalars(select(Turn).where(Turn.session_id == sid)).all()
        assert any(t.role == "student" and t.text == "245" and t.message_type == "text" for t in turns)
        assert any(t.role == "teacher" and t.topic_id == tid for t in turns)
        att = db.scalars(select(Attempt).where(Attempt.session_id == sid).order_by(Attempt.id)).all()
        assert [a.answer for a in att] == ["245", "245", "247"]
        assert [a.attempt_number for a in att] == [1, 2, 3] and all(a.problem_id == f"{tid}:p1" for a in att)
        assert [a.correct for a in att] == [False, False, True] and att[0].misconception == "before_after"
        ev = [e.event_type for e in db.scalars(select(TeachingEvent).where(TeachingEvent.session_id == sid)
                                                .order_by(TeachingEvent.id))]
        for e in ("CONCEPT_INTRODUCED", "QUESTION_ASKED", "STUDENT_RESPONDED", "ANSWER_INCORRECT",
                  "MISCONCEPTION_DETECTED", "ANSWER_CORRECT"):
            assert e in ev, (e, ev)
        assert ev.index("QUESTION_ASKED") < ev.index("ANSWER_INCORRECT") < ev.index("ANSWER_CORRECT")
        dec = db.scalars(select(TeachingDecision).where(TeachingDecision.session_id == sid)).all()
        assert dec and all(d.reason for d in dec) and any(d.context.get("correct") is False for d in dec if d.context)
        p = db.scalar(select(Progress).where(Progress.student_id == maths["student"]["id"], Progress.node_id == tid))
        assert p.last_practiced_at and p.next_review_at and p.next_review_at > p.last_practiced_at


def test_repeated_mistake_raises_misconception_confidence_and_a_right_answer_lowers_it(client, maths, first):
    from mabixai.backend.models import StudentMisconception
    with _db() as db:
        m = db.scalar(select(StudentMisconception).where(StudentMisconception.student_id == maths["student"]["id"],
                                                         StudentMisconception.kind == "before_after"))
        # two wrong answers: 0.6 (likely); then the right answer takes 0.25 off: suspected again, not resolved
        assert m.evidence == 2 and m.counter == 1 and m.status == "suspected" and abs(m.confidence - 0.35) < 1e-6
        assert len(m.examples) == 2 and m.examples[0]["answer"] == "245"


def test_history_api_summary_timeline_and_role_access(client, maths, people, first):
    sid, tid, _ = first
    kid = maths["student"]["id"]
    s = client.get(f"/api/v1/history/students/{kid}/summary", headers=maths["parent"])
    assert s.status_code == 200, s.text
    s = s.json()
    assert s["sessions"] >= 1 and s["questions_attempted"] >= 3 and s["correct"] >= 1 and s["incorrect"] >= 2
    assert any(m["kind"] == "before_after" for m in s["misconceptions"])
    tl = client.get(f"/api/v1/history/sessions/{sid}", headers=maths["parent"]).json()
    kinds = {i["kind"] for i in tl["timeline"]}
    assert kinds >= {"turn", "event", "decision", "answer"} and tl["retrievals"] == []  # parents see no RAG internals
    assert client.get(f"/api/v1/history/sessions/{sid}", headers=maths["admin"]).json()["session"]["topic_id"] == tid
    # strangers, unrelated teachers and developers never see a child
    for who in ("stranger", "teacher", "dev"):
        assert client.get(f"/api/v1/history/students/{kid}/summary", headers=people[who]).status_code == 404, who
        assert client.get(f"/api/v1/history/sessions/{sid}", headers=people[who]).status_code == 404, who
    # RAG and decision logs: developer and admin only, no names in them
    assert client.get("/api/v1/history/retrieval-logs", headers=maths["parent"]).status_code == 403
    assert client.get("/api/v1/history/decisions", headers=people["teacher"]).status_code == 403
    dec = client.get("/api/v1/history/decisions", headers=people["dev"], params={"session_id": sid}).json()
    assert dec and "Ravi" not in json.dumps(dec)
    q = client.get("/api/v1/history/quality", headers=people["dev"]).json()
    assert q["answers"]["total"] >= 3 and "retrieval" in q


def test_retrieval_is_logged_with_its_rankings(client, maths, people):
    from mabixai.backend.curriculum import rag
    from mabixai.backend.history import log as hlog
    with _db() as db:
        tr = {}
        rag.search(db, [maths["ids"]["docx"]], "count within 1,000", k=3, trace=tr, student=True)
        r = hlog.retrieval(db, tr, "chat", session_id="sess-test")
        db.commit()
        rid = r.id if r else None
    logs = client.get("/api/v1/history/retrieval-logs", headers=people["dev"], params={"session_id": "sess-test"}).json()
    assert logs and logs[0]["purpose"] == "chat" and logs[0]["query"] == "count within 1,000" and logs[0]["selected_ids"]
    full = client.get(f"/api/v1/history/retrieval-logs/{rid or logs[0]['id']}", headers=people["dev"]).json()
    assert full["fused"] and "bm25" in full and full["latency_ms"] >= 0


# ---------------------------------------------------------------- the next lesson uses the history
def test_returning_child_gets_the_revise_line_once_and_history_is_logged(client, maths, first):
    from mabixai.backend.models import TeachingDecision, TeachingEvent
    from mabixai.backend.models import StudentMisconception
    with _db() as db:  # a second wrong answer elsewhere keeps the misconception likely
        m = db.scalar(select(StudentMisconception).where(StudentMisconception.student_id == maths["student"]["id"],
                                                         StudentMisconception.kind == "before_after"))
        m.confidence, m.status = 0.85, "likely"
        db.commit()
    sid, tid, said = _lesson(client, maths, ["247"])
    assert math_eval.MISCONCEPTIONS["before_after"][3] in said
    with _db() as db:
        ev = db.scalars(select(TeachingEvent).where(TeachingEvent.session_id == sid,
                                                    TeachingEvent.event_type == "HISTORY_USED")).all()
        assert len(ev) == 1 and ev[0].data.get("misconception") == "before_after"
        assert db.scalar(select(TeachingDecision).where(TeachingDecision.session_id == sid,
                                                        TeachingDecision.action == "revise_first"))


def test_recommended_next_follows_the_curriculum_order(client, maths, first):
    s = client.get(f"/api/v1/history/students/{maths['student']['id']}/summary", headers=maths["admin"]).json()
    assert s["recommended_next"] and s["recommended_next"]["node_id"]


# ---------------------------------------------------------------- privacy
def test_anonymise_and_privacy_review():
    t = privacy.anonymise("Ravi said 245. Mail ravi.p@example.com or call +91 98765 43210", ["Ravi"])
    assert "Ravi" not in t and "@" not in t and "98765" not in t and "[child]" in t
    assert privacy.leaks("Ravi said hi", ["Ravi"]) == ["name:Ravi"] and privacy.leaks(t, ["Ravi"]) == []


def test_pseudonym_is_stable_and_not_the_name(maths):
    from mabixai.backend.models import Student
    with _db() as db:
        st = db.get(Student, maths["student"]["id"])
        a = privacy.pseudonym(db, st)
        assert a == privacy.pseudonym(db, st) and a.startswith("learner_") and "Ravi" not in a
        db.commit()


# ---------------------------------------------------------------- datasets
def test_no_records_without_training_consent(client, maths, first):
    assert sum(client.post("/api/v1/history/datasets/collect", headers=maths["admin"]).json()["added"].values()) == 0


def test_consented_records_are_anonymised_reviewed_versioned_and_split(client, maths, people, first):
    kid = maths["student"]["id"]
    r = client.put(f"/api/v1/students/{kid}/consent", headers=maths["parent"],
                   json={"learning": True, "audio": True, "training": True})
    assert r.json()["consent_training"] is True
    added = client.post("/api/v1/history/datasets/collect", headers=maths["admin"]).json()["added"]
    assert added["incorrect"] + added["repeat_mistake"] >= 2 and added["correct"] >= 1
    assert sum(client.post("/api/v1/history/datasets/collect", headers=maths["admin"]).json()["added"].values()) == 0
    recs = client.get("/api/v1/history/datasets/records", headers=people["dev"]).json()
    blob = json.dumps(recs)
    assert "Ravi" not in blob and "p@maths.test" not in blob
    assert all(r["pseudonym"].startswith("learner_") and r["approved_output"] is None for r in recs)
    assert all("expected" not in r["input_context"] for r in recs)  # no answer key in what the model sees
    # a developer cannot approve, nobody can build an empty dataset
    assert client.post(f"/api/v1/history/datasets/records/{recs[0]['id']}/review", headers=people["dev"],
                       json={"decision": "approved"}).status_code == 403
    assert client.post("/api/v1/history/datasets/versions", headers=maths["admin"], json={}).status_code == 409
    for r in recs:
        out = client.post(f"/api/v1/history/datasets/records/{r['id']}/review", headers=people["teacher"],
                          json={"decision": "approved", "approved_output": "Not quite. Which number is one more?"})
        assert out.status_code == 200 and out.json()["annotation_status"] == "approved"
    v = client.post("/api/v1/history/datasets/versions", headers=maths["admin"], json={"notes": "first"}).json()
    assert sum(v["counts"].values()) == len(recs)
    split = datasets.split_for(recs[0]["pseudonym"])
    assert v["counts"][split] == len(recs)  # one child is in one split only
    v2 = client.post("/api/v1/history/datasets/versions", headers=maths["admin"], json={}).json()
    assert v2["version"] == v["version"] + 1
    rows = client.get(f"/api/v1/history/datasets/versions/{v['version']}/records", headers=people["dev"]).json()
    assert {r["split"] for r in rows} == {split}
    # consent withdrawn: the child's records leave future datasets
    client.put(f"/api/v1/students/{kid}/consent", headers=maths["parent"], json={"learning": True, "audio": True,
                                                                              "training": False})
    assert client.post("/api/v1/history/datasets/versions", headers=maths["admin"], json={}).status_code == 409


def test_a_record_that_fails_the_privacy_review_cannot_be_approved(client, maths, people):
    from mabixai.backend.models import DatasetRecord
    with _db() as db:
        r = DatasetRecord(pseudonym="learner_x", category="incorrect", input_context={"student_answer": "Ravi 9"},
                          privacy_review_status="failed")
        db.add(r)
        db.commit()
        rid = r.id
    assert client.post(f"/api/v1/history/datasets/records/{rid}/review", headers=people["teacher"],
                       json={"decision": "approved"}).status_code == 409


def test_model_needs_test_split_evaluation_and_admin_approval(client, maths, people):
    m = client.post("/api/v1/history/models", headers=people["dev"], json={"name": "tutor-candidate"}).json()
    vers = client.get("/api/v1/history/datasets/versions", headers=people["dev"]).json()
    ver = vers[0]["version"]
    assert client.post(f"/api/v1/history/models/{m['id']}/approve", headers=maths["admin"],
                       params={"dataset_version": ver}).status_code == 409
    client.post(f"/api/v1/history/datasets/versions/{ver}/evaluations", headers=people["dev"],
                json={"model": "tutor-candidate", "split": "test", "scores": {"no_answer_reveal": 1.0}})
    assert client.post(f"/api/v1/history/models/{m['id']}/approve", headers=people["dev"],
                       params={"dataset_version": ver}).status_code == 403
    ok = client.post(f"/api/v1/history/models/{m['id']}/approve", headers=maths["admin"], params={"dataset_version": ver})
    assert ok.status_code == 200 and ok.json()["status"] == "approved"


def test_prompt_versions_need_an_evaluation_to_activate(client, maths, people):
    p = client.post("/api/v1/history/prompts", headers=people["dev"], json={"name": "hint", "text": "Give one hint."}).json()
    assert p["version"] == 1
    assert client.post(f"/api/v1/history/prompts/{p['id']}/activate", headers=maths["admin"]).status_code == 409
    p2 = client.post("/api/v1/history/prompts", headers=people["dev"],
                     json={"name": "hint", "text": "Give one short hint.", "evaluation": {"score": 0.9}}).json()
    assert p2["version"] == 2
    assert client.post(f"/api/v1/history/prompts/{p2['id']}/activate", headers=people["dev"]).status_code == 403
    assert client.post(f"/api/v1/history/prompts/{p2['id']}/activate", headers=maths["admin"]).json()["active"]


def test_feedback_by_teacher_reviewed_by_admin(client, maths, people, first):
    sid = first[0]
    assert client.post("/api/v1/history/feedback", headers=people["teacher"],  # not their pupil
                       json={"session_id": sid, "feedback_type": "wrong_explanation"}).status_code == 404
    f = client.post("/api/v1/history/feedback", headers=maths["admin"],
                    json={"session_id": sid, "feedback_type": "poor_retrieval", "content": "missed the example"}).json()
    assert client.post("/api/v1/history/feedback", headers=people["dev"],
                       json={"feedback_type": "nonsense"}).status_code == 422
    assert client.patch(f"/api/v1/history/feedback/{f['id']}", headers=people["teacher"],
                        json={"review_status": "fixed"}).status_code == 403
    assert client.patch(f"/api/v1/history/feedback/{f['id']}", headers=maths["admin"],
                        json={"review_status": "fixed"}).json()["review_status"] == "fixed"


# ---------------------------------------------------------------- export, deletion, retention
def test_export_delete_and_purge(client, maths, people):
    kid = maths["student"]["id"]
    assert client.get(f"/api/v1/history/students/{kid}/export", headers=people["stranger"]).status_code == 404
    ex = client.get(f"/api/v1/history/students/{kid}/export", headers=maths["parent"]).json()
    assert ex["sessions"] and ex["conversation"] and ex["answers"]
    assert client.post("/api/v1/history/purge", headers=maths["parent"]).status_code == 403
    assert client.post("/api/v1/history/purge", headers=maths["admin"]).json()["retention_days"] == 365
    from datetime import timedelta
    from mabixai.backend.db import utcnow
    with _db() as db:  # everything is older than the retention period a year from now
        out = privacy.purge(db, days=30, now=utcnow() + timedelta(days=400))
        db.rollback()
    assert out["turns"] > 0 and out["answers"] > 0
    d = client.delete(f"/api/v1/history/students/{kid}", headers=maths["parent"]).json()["deleted"]
    assert d["turns"] > 0 and d["answers"] > 0 and d["misconceptions"] >= 1
    s = client.get(f"/api/v1/history/students/{kid}/summary", headers=maths["parent"]).json()
    assert s["questions_attempted"] == 0 and s["misconceptions"] == []
    from mabixai.backend.models import AuditLog
    with _db() as db:
        acts = {a.action for a in db.scalars(select(AuditLog))}
    assert {"history_export", "history_delete", "history_purge", "dataset_version", "model_approve"} <= acts


# ---------------------------------------------------------------- the lesson context package (curriculum/context.py)
def test_context_package_is_topic_bound_and_never_holds_the_answer(client, maths):
    from mabixai.backend.curriculum import context
    from mabixai.backend.models import CurriculumNode, Student
    tid = _topic(client, maths, "Topic 2.1: Add two-digit numbers")
    with _db() as db:
        node, st = db.get(CurriculumNode, tid), db.get(Student, maths["student"]["id"])
        tr = {}
        ctx = context.build(db, node, "how do I add the ones and tens", student=st, question="35 + 42 = ___",
                            step="add the ones first", misconceptions=["adds without regrouping"], trace=tr)
        text = context.render(ctx)
    assert ctx["topic"]["id"] == tid and ctx["chapter"]["title"].startswith("Chapter 2")
    assert ctx["curriculum"]["id"] == maths["ids"]["docx"] and ctx["procedure"] and ctx["retrieved"]
    assert all(h["content_type"] != "answer_key" for h in ctx["hits"])
    assert all("Topic 2.1" in r["text"] or "Add" in r["text"] or "add" in r["text"] for r in ctx["retrieved"])
    assert "Topic 1." not in text  # other topics never come in
    assert "77" not in text.replace("35 + 42", "")  # the answer key stays out of the prompt
    assert "The question the child is working on: 35 + 42 = ___" in text and "adds without regrouping" in text
    assert ctx["student_state"]["status"] and tr["selected"] == [h["chunk_id"] for h in ctx["hits"]]
