"""Structured maths curricula: chapters → topics → objective, explanation, procedure, worked examples, practice
problems, answer key, assessment and standards (curriculum/topic_parts.py), the dashboard and topic APIs
(api/topics.py), answers kept from anyone who may not see them, practice answers marked by the maths checker
(teaching/math_eval.py), the extraction report and the publish gate, and Mab Cat teaching the topic's own
problems. A small Grade 2 maths book is made here as DOCX, PDF and TXT."""
import json
import time

import pytest

from mabixai.backend.curriculum import rag, structuring, topic_parts
from mabixai.backend.teaching import math_eval
from mabixai.tests.test_conversation import app, client  # noqa: F401
from mabixai.tests.test_mabcat import login, publish, recv_until, ws_auth

BOOK = [
    ("h1", "Chapter 1: Counting and Number Patterns"),
    ("h2", "Topic 1.1: Count within 1,000"),
    ("h3", "Learning Objective"), ("p", "Count within 1,000 by ones, tens and hundreds."),
    ("h3", "Teaching Explanation"), ("p", "We count on from any number. Each step adds one more."),
    ("h3", "Step-by-Step Teaching Procedure"), ("p", "Step 1: Say the starting number aloud."),
    ("p", "Step 2: Say the number that comes next."),
    ("h3", "Worked Examples"), ("p", "Example 1: Count from 245 to 250."), ("p", "245, 246, 247, 248, 249, 250."),
    ("h3", "Practice Problems"), ("p", "1. What number comes after 246?"), ("p", "2. Count by tens: 310, 320, ___"),
    ("p", "3. 199 + 1 = ___"),
    ("h3", "Answer Key"), ("p", "1. 247"), ("p", "2. 330"), ("p", "3. 200"),
    ("h3", "Topic Assessment"), ("p", "1. What number comes after 399?"), ("p", "Answer: 400"),
    ("h3", "Curriculum Standards"), ("p", "2.NBT.A.2"),
    ("h2", "Topic 1.2: Skip-count by 5s"),
    ("h3", "Learning Objective"), ("p", "Skip-count by 5s within 100."),
    ("h3", "Practice Problems"), ("p", "1. 5, 10, 15, ___"), ("p", "2. 20 + 5 = ___"),
    ("h3", "Answer Key"), ("p", "1. 20"), ("p", "2. 25"),
    ("h1", "Chapter 2: Addition Within 100"),
    ("h2", "Topic 2.1: Add two-digit numbers"),
    ("h3", "Learning Objective"), ("p", "Add within 100 using place value."),
    ("h3", "Teaching Procedure"), ("p", "Step 1: Add the ones."), ("p", "Step 2: Add the tens."),
    ("h3", "Practice Problems"), ("p", "1. 35 + 42 = ___"), ("p", "2. 21 + 16 = ___"), ("p", "3. 50 + 23 = ___"),
    ("h3", "Answer Key"), ("p", "1. 77 — 30 + 40 = 70 and 5 + 2 = 7"), ("p", "2. 37"), ("p", "3. 73"),
    ("h3", "Curriculum Standards"), ("p", "2.NBT.B.5"),
    ("h2", "Chapter Assessment"), ("p", "1. 40 + 30 = ___"), ("p", "Answer: 70"),
]


def make_txt(path, book=BOOK):
    marks = {"h1": "# ", "h2": "## ", "h3": "### ", "p": ""}
    with open(path, "w") as f:
        f.write("Grade 2 Mathematics\n\n" + "\n".join(marks[k] + t for k, t in book) + "\n")
    return path


def make_docx(path):
    import docx
    d = docx.Document()
    d.add_paragraph("Grade 2 Mathematics")
    for kind, t in BOOK:
        if kind == "p":
            d.add_paragraph(t)
        else:
            d.add_heading(t, level=int(kind[1]))
    d.save(path)
    return path


def make_pdf(path):
    """Headings as plain bold lines: the reader has to recognise them from their words."""
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
    c = canvas.Canvas(path, pagesize=A4)
    y = 800
    for kind, t in [("p", "Grade 2 Mathematics")] + BOOK:
        if y < 60:
            c.showPage()
            y = 800
        c.setFont("Helvetica-Bold" if kind != "p" else "Helvetica", 11)
        c.drawString(50, y, t.replace("—", "-"))
        y -= 18
    c.save()
    return path


def _upload(client, headers, path, title):
    cur = client.post("/api/v1/curricula", headers=headers, data={"title": title, "subject": "Mathematics",
                                                                  "grade": "2", "language": "en"},
                      files=[("files", (path.split("/")[-1], open(path, "rb")))]).json()
    for _ in range(150):
        if client.get(f"/api/v1/curricula/{cur['id']}", headers=headers).json()["status"] != "processing":
            break
        time.sleep(0.2)
    return cur["id"]


@pytest.fixture(scope="module")
def maths(client, tmp_path_factory):
    d = tmp_path_factory.mktemp("maths")
    admin = login(client, "admin@mabix.local", "admin")
    for email, role in (("p@maths.test", "parent"), ("t@maths.test", "teacher")):
        client.post("/api/v1/users", headers=admin, json={"email": email, "role": role, "password": "secret-pass"})
    parent = login(client, "p@maths.test", "secret-pass")
    st = client.post("/api/v1/students", headers=parent, json={"display_name": "Ravi", "grade": "2", "age": 7,
                                                                "preferred_language": "en"}).json()
    other = client.post("/api/v1/students", headers=parent, json={"display_name": "Mia", "grade": "2", "age": 7}).json()
    client.put(f"/api/v1/students/{st['id']}/consent", headers=parent, json={"learning": True, "audio": True})
    dev = client.post("/api/v1/devices", headers=parent, json={"device_id": "mabcat-maths", "student_id": st["id"]}).json()
    ids = {fmt: _upload(client, admin, make(str(d / f"g2.{fmt}")), f"Grade 2 Maths {fmt}")
           for fmt, make in (("docx", make_docx), ("pdf", make_pdf), ("txt", make_txt))}
    publish(client, admin, ids["docx"])
    client.post("/api/v1/assignments", headers=admin, params={"student_id": st["id"], "curriculum_id": ids["docx"]})
    return {"admin": admin, "parent": parent, "student": st, "other": other, "token": dev["device_token"], "ids": ids,
            "dir": d}


def _topics(dash):
    return {t["label"]: t for ch in dash["chapters"] for t in ch["topics"]}


# ---------------------------------------------------------------- reading: the real hierarchy
@pytest.mark.parametrize("fmt", ["docx", "pdf", "txt"])
def test_chapters_and_topics_not_every_heading(client, maths, fmt):
    cid = maths["ids"][fmt]
    dash = client.get(f"/api/v1/curricula/{cid}/dashboard", headers=maths["admin"])
    assert dash.status_code == 200, dash.text
    dash = dash.json()
    assert dash["totals"] == {"chapters": 2, "topics": 3}
    assert [ch["label"] for ch in dash["chapters"]] == ["Chapter 1: Counting and Number Patterns",
                                                        "Chapter 2: Addition Within 100"]
    labels = [t["label"] for ch in dash["chapters"] for t in ch["topics"]]
    assert labels == ["Topic 1.1: Count within 1,000", "Topic 1.2: Skip-count by 5s", "Topic 2.1: Add two-digit numbers",
                      "Chapter assessment"]
    t = _topics(dash)
    assert (t["Topic 1.1: Count within 1,000"]["practice"], t["Topic 1.1: Count within 1,000"]["assessment"]) == (3, 1)
    assert t["Chapter assessment"]["kind"] == "chapter_assessment" and t["Chapter assessment"]["assessment"] == 1
    tree = json.dumps(client.get(f"/api/v1/curricula/{cid}", headers=maths["admin"]).json()["tree"])
    for part in ("Practice Problems", "Answer Key", "Worked Examples", "Teaching Procedure", "Learning Objective"):
        assert f'"title": "{part}' not in tree  # parts of a topic, never lessons
    lib = client.get(f"/api/v1/curricula/{cid}/overview", headers=maths["admin"]).json()
    assert lib["totals"]["chapters"] == 2


def test_old_part_nodes_are_folded_into_their_topic():
    """Records read before topic parts existed: "Practice Problems" stored as a node is not a lesson."""
    from types import SimpleNamespace as N
    ch = N(id="c", parent_id="g", level="chapter", title="Chapter 1", position=0, archived=None)
    t1 = N(id="t1", parent_id="c", level="topic", title="Topic 1.1: Count", position=0, archived=None)
    pp = N(id="pp", parent_id="t1", level="subtopic", title="Practice Problems", position=0, archived=None)
    ak = N(id="ak", parent_id="c", level="topic", title="Answer Key", position=1, archived=None)
    ca = N(id="ca", parent_id="c", level="topic", title="Chapter Review", position=2, archived=None)
    real = N(id="r", parent_id="t1", level="subtopic", title="1.1.1 Ones and tens", position=1, archived=None)
    owned, parts = topic_parts.part_nodes([ch, t1, pp, ak, ca, real])
    assert parts == {"pp", "ak", "ca"} and [n.id for _, n in owned["t1"]] == ["pp", "ak"]
    assert owned["c"] == [("assessment", ca)]  # "Chapter Review": the chapter's own assessment
    assert topic_parts.heading("Chapter Assessment") == ("assessment", "chapter")
    assert topic_parts.heading("Answer: 69") is None and topic_parts.heading("Example 1: Find 23 + 45.") is None
    assert topic_parts.heading("Examples of plants") is None and topic_parts.heading("Introduction") is None


def test_practice_problems_keep_their_words_and_answers():
    out = structuring.structure([{"page": 1, "text": make_txt("/dev/null") and "\n".join(
        ("#" * int(k[1]) + " " if k != "p" else "") + t for k, t in BOOK)}], "g2")
    t21 = out["chapters"][1]["children"][0]
    qs = [(q["question"], q["answer"], q["part"], q["n"]) for q in t21["questions"]]
    assert qs == [("35 + 42 = ___", "77 — 30 + 40 = 70 and 5 + 2 = 7", "practice", 1),
                  ("21 + 16 = ___", "37", "practice", 2), ("50 + 23 = ___", "73", "practice", 3)]
    assert out["chapters"][1]["questions"] == [{"question": "40 + 30 = ___", "answer": "70", "page": 1,
                                                "part": "assessment", "n": 1}]
    kinds = {c["content_type"] for c in structuring.semantic_chunks(t21)}
    assert "answer_key" in kinds and "exercise" in kinds


# ---------------------------------------------------------------- one topic, and who sees answers
def test_topic_content_grouped_and_answers_only_for_teachers(client, maths):
    cid = maths["ids"]["docx"]
    t = _topics(client.get(f"/api/v1/curricula/{cid}/dashboard", headers=maths["admin"]).json())
    tid = t["Topic 1.1: Count within 1,000"]["id"]
    v = client.get(f"/api/v1/nodes/{tid}/topic", headers=maths["admin"]).json()
    assert v["answers_visible"] is True
    assert v["objectives"] == ["Count within 1,000 by ones, tens and hundreds."]
    assert v["explanation"]["lines"] == ["We count on from any number. Each step adds one more."]
    assert v["procedure"]["lines"] == ["Step 1: Say the starting number aloud.", "Step 2: Say the number that comes next."]
    assert v["examples"] == [{"text": "Example 1: Count from 245 to 250.\n245, 246, 247, 248, 249, 250.", "page": 1}]
    probs = v["practice"]["problems"]
    assert [(p["n"], p["text"], p["expected_answer"]) for p in probs] == [
        (1, "What number comes after 246?", "247"), (2, "Count by tens: 310, 320, ___", "330"), (3, "199 + 1 = ___", "200")]
    assert probs[0]["problem_id"] == f"{tid}:p1" and probs[0]["curriculum_id"] == cid and probs[0]["chapter_id"]
    assert v["answer_key"] == ["1. 247", "2. 330", "3. 200"]
    assert [(p["text"], p["expected_answer"]) for p in v["assessment"]["problems"]] == [("What number comes after 399?", "400")]
    assert v["standards"] == ["2.NBT.A.2"]

    # a parent who does not own the curriculum: the same topic, no answers anywhere
    pv = client.get(f"/api/v1/nodes/{tid}/topic", headers=maths["parent"]).json()
    blob = json.dumps(pv)
    assert pv["answers_visible"] is False and pv["answer_key"] == [] and "expected_answer" not in blob
    assert "330" not in blob and "400" not in blob and pv["practice"]["problems"][0]["text"] == "What number comes after 246?"
    nd = client.get(f"/api/v1/nodes/{tid}", headers=maths["parent"]).json()
    assert all("answer" not in q for q in nd["questions"]) and nd["answers_visible"] is False
    hits = client.get(f"/api/v1/curricula/{cid}/search", headers=maths["parent"], params={"q": "answer key 247 330"}).json()
    assert not any("330" in h["text"] for h in hits["results"])
    hits = client.get(f"/api/v1/curricula/{cid}/search", headers=maths["admin"], params={"q": "247 330 200"}).json()
    assert any("330" in h["text"] for h in hits["results"])  # the teacher's search finds the answer key


def test_retrieval_for_a_child_never_returns_the_answer_key(client, maths):
    from mabixai.backend.db import session_scope
    cid = maths["ids"]["docx"]  # published: a child's search only ever covers published curricula
    with session_scope() as db:
        assert rag.search(db, [maths["ids"]["txt"]], "35 + 42", k=20, min_score=0.0, student=True) == []
        everything = rag.search(db, [cid], "1. 77 2. 37 3. 73", k=20, min_score=0.0)
        child = rag.search(db, [cid], "1. 77 2. 37 3. 73", k=20, min_score=0.0, student=True)
        assert any("77 —" in h["text"] for h in everything)
        assert child and not any("77 —" in h["text"] for h in child)
        probs = rag.search(db, [cid], "35 + 42 = ___", k=5, min_score=0.0, student=True)
        assert probs[0]["problem_id"].endswith(":p1") and "sql" in probs[0]["via"]  # found by its exact text
        assert "77" not in probs[0]["text"]  # the problem alone, never its answer
        tid = probs[0]["node_id"]
        only = rag.search(db, [cid], "add count tens", k=20, min_score=0.0, only_nodes=[tid], student=True)
        assert only and all(h["node_id"] == tid for h in only)  # the topic being taught, nothing else


# ---------------------------------------------------------------- practice answers and the four states
def test_practice_attempts_are_marked_without_giving_the_answer(client, maths):
    cid, sid = maths["ids"]["docx"], maths["student"]["id"]
    t = _topics(client.get(f"/api/v1/curricula/{cid}/dashboard", headers=maths["admin"],
                           params={"student_id": sid}).json())
    topic = t["Topic 2.1: Add two-digit numbers"]
    assert topic["status"] == "not_started"
    tid = topic["id"]
    url = f"/api/v1/nodes/{tid}/practice/attempt"
    r = client.post(url, headers=maths["parent"], json={"student_id": sid, "problem_id": f"{tid}:p1", "answer": "76"})
    assert r.status_code == 200, r.text
    r = r.json()
    assert r["correct"] is False and r["evaluator"] == "math" and "77" not in json.dumps(r)
    assert r["status"] == "in_progress"
    for pid, said in (("p1", "seventy-seven"), ("p2", "3 tens 7 ones"), ("p3", "73")):
        r = client.post(url, headers=maths["parent"], json={"student_id": sid, "problem_id": f"{tid}:{pid}", "answer": said}).json()
        assert r["correct"] is True, (pid, said)
    assert r["status"] in ("completed", "mastered")
    dash = client.get(f"/api/v1/curricula/{cid}/dashboard", headers=maths["parent"], params={"student_id": sid}).json()
    assert _topics(dash)["Topic 2.1: Add two-digit numbers"]["status"] in ("completed", "mastered")
    assert dash["progress"]["percent"] == 33  # one of three topics
    v = client.get(f"/api/v1/nodes/{tid}/topic", headers=maths["parent"], params={"student_id": sid}).json()
    assert [p["right"] for p in v["practice"]["problems"]] == [True, True, True]
    # not this child's curriculum, or not one of its problems
    assert client.post(url, headers=maths["parent"], json={"student_id": maths["other"]["id"], "problem_id": f"{tid}:p1",
                                                           "answer": "77"}).status_code == 409
    assert client.post(url, headers=maths["parent"], json={"student_id": sid, "problem_id": "nope:p9",
                                                           "answer": "77"}).status_code == 404


def test_opening_a_lesson_is_not_mastery(client, maths):
    """Started is "In progress"; only answers make it Completed or Mastered."""
    from mabixai.backend.db import session_scope
    from mabixai.backend.models import Student
    from mabixai.backend.teaching import student_engine
    cid, sid = maths["ids"]["docx"], maths["student"]["id"]
    tid = _topics(client.get(f"/api/v1/curricula/{cid}/dashboard", headers=maths["admin"]).json())[
        "Topic 1.2: Skip-count by 5s"]["id"]
    with session_scope() as db:
        student_engine.start(db, db.get(Student, sid), tid)
        student_engine.mark_finished(db, db.get(Student, sid), tid)
    t = _topics(client.get(f"/api/v1/curricula/{cid}/dashboard", headers=maths["admin"], params={"student_id": sid}).json())
    assert t["Topic 1.2: Skip-count by 5s"]["status"] == "in_progress"


# ---------------------------------------------------------------- the extraction report and the publish gate
def test_report_counts_against_expected_and_blocks_publishing(client, maths):
    cid = maths["ids"]["txt"]
    rep = client.get(f"/api/v1/curricula/{cid}/report", headers=maths["admin"]).json()
    c = rep["counts"]
    assert (c["chapters"], c["topics"], c["practice"], c["practice_answered"], c["chapter_assessments"]) == (2, 3, 8, 8, 1)
    assert rep["errors"] == 0 and rep["ready_to_publish"] is True and rep["chunks"] > 0
    assert {s["key"] for s in rep["stages"] if s["done"]} >= {"uploaded", "structured", "indexed"}
    r = client.put(f"/api/v1/curricula/{cid}/settings", headers=maths["admin"],
                   json={"expected_counts": {"chapters": 12, "topics": 24, "practice_per_topic": 20}})
    assert r.status_code == 200 and r.json()["expected_counts"]["topics"] == 24
    rep = client.get(f"/api/v1/curricula/{cid}/report", headers=maths["admin"]).json()
    msgs = " | ".join(i["message"] for i in rep["issues"] if i["severity"] == "error")
    assert "2 chapters found, 12 expected" in msgs and "3 topics found, 24 expected" in msgs
    assert "8 practice problems found, 480 expected" in msgs and rep["ready_to_publish"] is False
    r = client.post(f"/api/v1/curricula/{cid}/review", headers=maths["admin"], json={"action": "approve"})
    assert r.status_code == 409 and "expected" in r.text
    client.put(f"/api/v1/curricula/{cid}/settings", headers=maths["admin"], json={"expected_counts": {"chapters": 2, "topics": 3}})
    publish(client, maths["admin"], cid)


def test_report_flags_an_answer_key_that_disagrees_with_its_sum(client, maths):
    bad = [("h1", "Chapter 1: Adding"), ("h2", "Topic 1.1: Add tens"), ("h3", "Practice Problems"),
           ("p", "1. 35 + 42 = ___"), ("p", "2. 10 + 10 = ___"), ("h3", "Answer Key"), ("p", "1. 78"), ("p", "2. 20")]
    cid = _upload(client, maths["admin"], make_txt(str(maths["dir"] / "bad.txt"), bad), "Bad key")
    rep = client.get(f"/api/v1/curricula/{cid}/report", headers=maths["admin"]).json()
    errs = [i["message"] for i in rep["issues"] if i["severity"] == "error"]
    assert errs == ["Answer key says '78' for '35 + 42 = ___': the sum gives 77"]
    assert client.post(f"/api/v1/curricula/{cid}/review", headers=maths["admin"], json={"action": "approve"}).status_code == 409


# ---------------------------------------------------------------- Mab Cat teaches the topic's own problems
def test_mab_cat_asks_the_original_problems_and_marks_them_exactly(client, maths):
    cid, sid = maths["ids"]["docx"], maths["student"]["id"]
    tid = _topics(client.get(f"/api/v1/curricula/{cid}/dashboard", headers=maths["admin"]).json())[
        "Topic 1.1: Count within 1,000"]["id"]
    with client.websocket_connect("/ws/mabcat/mabcat-maths") as ws:
        assert ws_auth(ws, maths["token"])["type"] == "connected"
        ws.send_text(json.dumps({"type": "session_start", "student_id": sid, "tts": False}))
        recv_until(ws, {"session_started"})
        recv_until(ws, {"teacher_response"})
        ws.send_text(json.dumps({"type": "start_lesson", "node_id": tid}))
        got, _ = recv_until(ws, {"quiz_question"})
        lesson = next(g for g in got if g["type"] == "lesson_update")
        assert lesson["questions"] == 4  # 3 practice problems + 1 assessment problem, nothing made up
        q = got[-1]
        assert q["text"] == "What number comes after 246?" and q["problem_id"] == f"{tid}:p1"
        assert q["part"] == "practice" and q["curriculum_id"] == cid and q["topic_id"] == tid
        assert "247" not in json.dumps(got)  # the answer is never sent before the child tries
        ws.send_text(json.dumps({"type": "student_answer", "text": "two hundred forty-seven"}))
        got, _ = recv_until(ws, {"answer_evaluation"})
        ev = got[-1]
        assert ev["correct"] is True and ev["evaluator"] == "math"
        ws.send_text(json.dumps({"type": "session_end"}))
        recv_until(ws, {"session_ended"})


# ---------------------------------------------------------------- the maths checker
@pytest.mark.parametrize("answer,expected,question,right", [
    ("77", "77", "", True), ("seventy-seven", "77", "", True), ("7 tens 7 ones", "77", "", True),
    ("35 + 42 = 77", "77", "", True), ("76", "77", "", False), ("two hundred and forty six", "246", "", True),
    ("3 hundreds 4 tens 6 ones", "346", "", True), ("१२", "12", "", True),
    ("125 cents", "$1.25", "", True), ("1 dollar 25 cents", "$1.25", "", True), ("$1.52", "$1.25", "", False),
    ("half past three", "3:30", "", True), ("quarter to four", "3:45", "", True), ("3:15", "3:45", "", False),
    ("greater than", ">", "", True), ("<", "less than", "", True), ("less", ">", "", False),
    ("246, 247, 248", "246, 247, 248", "", True), ("246, 248, 247", "246, 247, 248", "", False),
    ("one half", "1/2", "", True), ("2/4", "1/2", "", True),
    ("77", "", "35 + 42 = ___", True), ("8", "", "What is twelve minus four?", True),
])
def test_maths_checker(answer, expected, question, right):
    r = math_eval.check(answer, expected, question)
    assert r is not None and r["correct"] is right and r["evaluator"] == "math"


def test_maths_checker_leaves_words_to_the_usual_marking():
    assert math_eval.check("a triangle", "triangle") is None
    assert math_eval.consistent("35 + 42 = ___", "77") and not math_eval.consistent("35 + 42 = ___", "78")


# ---------------------------------------------------------------- acceptance: a full Grade 2 book, 12 × 2 × 20
def grade2_book(drop=None):
    """12 chapters, 2 topics each, 20 practice problems per topic with an answer key (480 problems), 3 topic
    assessment questions, standards, and an assessment for each chapter. drop=(chapter, topic, n) leaves one
    practice problem out, as a misread page would."""
    book = []
    for c in range(1, 13):
        book.append(("h1", f"Chapter {c}: Numbers and Operations {c}"))
        for t in (1, 2):
            book += [("h2", f"Topic {c}.{t}: Add and subtract set {c}.{t}"),
                     ("h3", "Learning Objective"), ("p", f"Add and subtract within {100 * c} using place value."),
                     ("h3", "Teaching Procedure"), ("p", "Step 1: Line up the ones and the tens."),
                     ("p", "Step 2: Add the ones, then the tens."),
                     ("h3", "Worked Examples"), ("p", f"Example 1: {10 * c} + {t} = {10 * c + t}"),
                     ("h3", "Practice Problems")]
            nums = [(n, 3 * c + n, 2 * t + n) for n in range(1, 21) if drop != (c, t, n)]
            book += [("p", f"{n}. {a} + {b} = ___") if n % 4 else ("p", f"{n}. Sam has {a} marbles and finds {b} more. "
                                                                         "How many marbles does Sam have now?")
                     for n, a, b in nums]
            book += [("h3", "Answer Key")] + [("p", f"{n}. {a + b}") for n, a, b in nums]
            book += [("h3", "Topic Assessment")] + [x for n in (1, 2, 3) for x in
                                                    (("p", f"{n}. {c + n} + {t} = ___"), ("p", f"Answer: {c + n + t}"))]
            book += [("h3", "Curriculum Standards"), ("p", "2.NBT.B.5")]
        book += [("h2", "Chapter Assessment"), ("p", f"1. {c} + {c} = ___"), ("p", f"Answer: {2 * c}")]
    return book


def _make_docx_book(path, book):
    import docx
    d = docx.Document()
    d.add_paragraph("US Grade 2 Mathematics")
    for kind, t in book:
        d.add_paragraph(t) if kind == "p" else d.add_heading(t, level=int(kind[1]))
    d.save(path)
    return path


EXPECTED = {"chapters": 12, "topics": 24, "practice_per_topic": 20}


def _make_pdf_book(path, book):
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
    c, y = canvas.Canvas(path, pagesize=A4), 800
    for kind, t in [("p", "US Grade 2 Mathematics")] + book:
        if y < 60:
            c.showPage()
            y = 800
        c.setFont("Helvetica-Bold" if kind != "p" else "Helvetica", 11)
        c.drawString(50, y, t)
        y -= 18
    c.save()
    return path


@pytest.mark.parametrize("fmt", ["docx", "pdf"])
def test_acceptance_grade2_book_480_problems(client, maths, fmt):
    admin = maths["admin"]
    make = _make_docx_book if fmt == "docx" else _make_pdf_book
    cid = _upload(client, admin, make(str(maths["dir"] / f"us_g2.{fmt}"), grade2_book()), f"US Grade 2 Maths {fmt}")
    assert client.put(f"/api/v1/curricula/{cid}/settings", headers=admin,
                      json={"expected_counts": EXPECTED}).status_code == 200
    rep = client.get(f"/api/v1/curricula/{cid}/report", headers=admin).json()
    c = rep["counts"]
    assert (c["chapters"], c["topics"], c["practice"], c["practice_answered"]) == (12, 24, 480, 480), c
    assert (c["assessment"], c["assessment_answered"], c["chapter_assessments"]) == (12 * 2 * 3 + 12, 84, 12), c
    assert (c["with_objective"], c["with_procedure"], c["with_standards"]) == (24, 24, 24), c
    assert rep["errors"] == 0 and rep["ready_to_publish"], rep["issues"]
    dash = client.get(f"/api/v1/curricula/{cid}/dashboard", headers=admin).json()
    assert dash["totals"] == {"chapters": 12, "topics": 24}
    assert [len([t for t in ch["topics"] if t["kind"] == "topic"]) for ch in dash["chapters"]] == [2] * 12
    t = dash["chapters"][11]["topics"][1]
    v = client.get(f"/api/v1/nodes/{t['id']}/topic", headers=admin).json()
    probs = v["practice"]["problems"]
    assert [p["n"] for p in probs] == list(range(1, 21))
    assert probs[3]["text"].startswith("Sam has") and probs[0]["expected_answer"] == str(3 * 12 + 1 + 2 * 2 + 1)
    assert len({p["problem_id"] for p in probs}) == 20 and all(p["problem_id"].startswith(t["id"] + ":p") for p in probs)
    publish(client, admin, cid)


def test_acceptance_missing_problem_blocks_publishing(client, maths):
    admin = maths["admin"]
    path = _make_docx_book(str(maths["dir"] / "us_g2_short.docx"), grade2_book(drop=(5, 2, 17)))
    cid = _upload(client, admin, path, "US Grade 2 Maths (one problem missing)")
    client.put(f"/api/v1/curricula/{cid}/settings", headers=admin, json={"expected_counts": EXPECTED})
    rep = client.get(f"/api/v1/curricula/{cid}/report", headers=admin).json()
    assert rep["counts"]["practice"] == 479 and not rep["ready_to_publish"]
    msgs = [i["message"] for i in rep["issues"] if i["severity"] == "error"]
    assert "19 practice problems found, 20 expected" in msgs and "479 practice problems found, 480 expected" in msgs
    assert [i["topic"] for i in rep["issues"] if i["message"].startswith("19 practice")] == ["Topic 5.2: Add and subtract set 5.2"]
    r = client.post(f"/api/v1/curricula/{cid}/review", headers=admin, json={"action": "approve"})
    assert r.status_code == 409 and "479 practice problems found" in r.text


# ---------------------------------------------------------------- vectors are compared only with their own model
def test_vectors_from_another_embedding_model_are_not_compared(client, maths, monkeypatch):
    from mabixai.backend.db import SessionLocal
    from mabixai.backend.models import Chunk
    cid = maths["ids"]["txt"]
    with SessionLocal() as db:
        rows = db.query(Chunk).filter(Chunk.curriculum_id == cid).all()
        for n, r in enumerate(rows):  # half made by an old model, half by the current one
            r.embedding, r.embedding_model = [1.0, 0.0], ("ollama:old" if n % 2 else "ollama:new")
        db.commit()
    rag.invalidate(cid)
    monkeypatch.setattr(rag, "EMBEDDINGS", "ollama:new")
    monkeypatch.setattr(rag, "embed", lambda texts: [[1.0, 0.0]])
    with SessionLocal() as db:
        hits = rag.search(db, [cid], "zzzz nothing matches these words", k=50, min_score=0.01)
        ids = {r.id: r.embedding_model for r in db.query(Chunk).filter(Chunk.curriculum_id == cid)}
    assert hits and all(ids[h["chunk_id"]] == "ollama:new" for h in hits)  # only the current model's vectors scored
    rep = client.get(f"/api/v1/curricula/{cid}/report", headers=maths["admin"]).json()
    assert set(rep["embedding_models"]) == {"ollama:old", "ollama:new"}
    assert any("another embedding model (ollama:old)" in i["message"] for i in rep["issues"])
    with SessionLocal() as db:
        for r in db.query(Chunk).filter(Chunk.curriculum_id == cid):
            r.embedding = r.embedding_model = None
        db.commit()
    rag.invalidate(cid)
