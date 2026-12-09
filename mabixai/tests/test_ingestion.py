"""Curriculum ingestion (phase 2 of the hybrid RAG upgrade).

Real: PDF/DOCX/PPTX/JSON/TXT parsing, page rendering + Tesseract OCR (skipped where tesseract is missing),
SQLite, the FastAPI routes, the background reader. Checks: formats, chapter detection, semantic chunks that
keep a question with its answer and a worked example whole, chunk metadata, versions, re-index / replace /
delete that keep students' progress, retry, restart recovery, safe curriculum delete, tenant isolation.
"""
import json
import os
import shutil
import time

import pytest
from fastapi.testclient import TestClient

from mabixai.backend.curriculum import extraction, structuring
from mabixai.tests import fixtures

TESSERACT = shutil.which("tesseract") is not None


# ------------------------------------------------------------------ extraction and chunking (no server)
def _outline(pages, title="Book"):
    return structuring.structure(pages, title_hint=title)


def _sections(outline):
    out = []

    def walk(s):
        out.append(s)
        for c in s["children"]:
            walk(c)
    for ch in outline["chapters"]:
        walk(ch)
    return out


def test_pdf_pages_chapters_and_semantic_chunks(tmp_path):
    pages = extraction.extract(fixtures.make_pdf(str(tmp_path / "science.pdf")))
    assert [p["page"] for p in pages] == [1, 2] and all(p["method"] == "text" for p in pages)
    secs = _sections(_outline(pages))
    assert [s["title"] for s in secs] == ["Chapter 3: How Plants Make Food", "Photosynthesis", "Parts of a Leaf"]
    leaf = secs[2]
    chunks = structuring.semantic_chunks(leaf)
    qa = [c for c in chunks if c["content_type"] == "exercise"]
    assert len(qa) == 2 and all("?" in c["text"] and "Answer:" in c["text"] for c in qa)  # each question with its answer
    assert qa[0]["text"].index("What do plants need") < qa[0]["text"].index("Sunlight, water")
    assert all(c["page"] == 2 and c["text"].startswith("Parts of a Leaf: ") for c in chunks)
    assert {c["content_type"] for c in chunks} >= {"explanation", "activity", "exercise"}
    assert {c["content_type"] for c in structuring.semantic_chunks(secs[1])} == {"explanation", "example"}
    assert structuring.semantic_chunks(secs[0])[-1]["content_type"] == "objective"


def test_a_title_page_is_not_a_lesson():
    """"Mathematics / Grade 2" before the first chapter does not become a lesson named after the file."""
    pages = [{"page": 1, "text": "Mathematics Grade 2\nChapter 1: Addition\nWhen we put two groups together, we add them.\n"
                                 "Chapter 2: Subtraction\nWhen we take some away, we subtract."}]
    doc = structuring.structure(pages, title_hint="book")
    assert [c["title"] for c in doc["chapters"]] == ["Chapter 1: Addition", "Chapter 2: Subtraction"]
    # real text before the first heading is kept
    pages[0]["text"] = "About this book\n" + "Plants grow from seeds and need water and light to grow tall. " * 6 + "\n" + pages[0]["text"]
    assert structuring.structure(pages, title_hint="book")["chapters"][0]["title"] == "book"
    # a document with no headings is still one lesson
    one = structuring.structure([{"page": 1, "text": "Mathematics Grade 2"}], title_hint="book")
    assert [c["title"] for c in one["chapters"]] == ["book"]


def test_worked_examples_stay_whole_and_formulas_are_not_split():
    text = "\n".join(["# Chapter 2: Addition", "## 2.1 Adding Two-Digit Numbers",
                      "We add the ones first and then the tens.",
                      "Example 1: Find 23 + 45.", "Add the ones: 3 + 5 = 8.", "Add the tens: 2 + 4 = 6.", "So 23 + 45 = 68.",
                      "Example 2: Find 31 + 27.", "Add the ones: 1 + 7 = 8.", "Add the tens: 3 + 2 = 5.", "So 31 + 27 = 58."])
    sec = _sections(_outline([{"page": 4, "text": text, "method": "text"}]))[1]
    ex = [c for c in structuring.semantic_chunks(sec) if c["content_type"] == "example"]
    assert len(ex) == 2
    assert "23 + 45" in ex[0]["text"] and "So 23 + 45 = 68." in ex[0]["text"] and "31 + 27" not in ex[0]["text"]
    assert "So 31 + 27 = 58." in ex[1]["text"]
    formula = "Area = length × breadth " + "where each side is measured in the same unit " * 30
    assert structuring._split_long_line(formula, 50) == [formula]
    prose = "Plants need light. " * 120
    parts = structuring._split_long_line(prose.strip(), 50)
    assert len(parts) > 1 and all(p.endswith(".") for p in parts)  # split only between sentences


def test_difficulty_and_language_of_chunks():
    assert structuring.difficulty("exercise", "What is a leaf?") == 1
    assert structuring.difficulty("exercise", "Why do leaves fall?") == 2
    assert structuring.difficulty("exercise", "Compare roots and stems.") == 3
    assert structuring.difficulty("definition", "x") == 1
    assert structuring.script_language("ഇലകൾ സൂര്യപ്രകാശം ഉപയോഗിച്ച് ഭക്ഷണം ഉണ്ടാക്കുന്നു") == "ml"
    assert structuring.script_language("पौधे भोजन बनाते हैं") == "hi"
    assert structuring.script_language("Leaves make food", "en") == "en"
    assert structuring.script_language("Photosynthesis (പ്രകാശസംശ്ലേഷണം) happens in leaves", "ml") == "ml"


def test_docx_pages_and_tables_in_order(tmp_path):
    import docx
    from docx.enum.text import WD_BREAK
    d = docx.Document()
    d.add_heading("Chapter 1: Our Body", level=1)
    d.add_paragraph("The heart pumps blood.")
    t = d.add_table(rows=2, cols=2)
    t.cell(0, 0).text, t.cell(0, 1).text = "Organ", "Job"
    t.cell(1, 0).text, t.cell(1, 1).text = "Lungs", "Breathing"
    p = d.add_paragraph("After the table.")
    p.runs[0].add_break(WD_BREAK.PAGE)
    d.add_heading("1.2 Bones", level=2)
    d.add_paragraph("Bones hold the body up.")
    path = str(tmp_path / "body.docx")
    d.save(path)
    pages = extraction.extract(path)
    assert [p["page"] for p in pages] == [1, 2]
    first = pages[0]["text"]
    assert first.index("The heart pumps") < first.index("Lungs | Breathing") < first.index("After the table")
    assert "## 1.2 Bones" in pages[1]["text"]
    secs = _sections(_outline(pages))
    assert secs[-1]["title"] == "Bones" and secs[-1]["page"] == 2


def test_pptx_slides_are_pages(tmp_path):
    pages = extraction.extract(fixtures.make_pptx(str(tmp_path / "magnets.pptx")))
    assert [p["page"] for p in pages] == [1, 2, 3]
    secs = _sections(_outline(pages))
    assert secs[0]["title"] == "Chapter 5: Magnets" and secs[1]["title"] == "Magnetic Poles"


CURRICULUM_JSON = {
    "title": "Plants", "grade": 5, "subject": "Science",
    "chapters": [{
        "title": "Chapter 1: Leaves", "page": 3,
        "objectives": ["Name the parts of a leaf."],
        "topics": [
            {"title": "Parts of a Leaf", "content": "A leaf has a blade, veins and a stalk.",
             "definitions": [{"term": "Stomata", "meaning": "tiny openings on a leaf"}],
             "examples": [{"problem": "Look at a mango leaf.", "solution": "Its veins branch like a net."}],
             "questions": [{"question": "What are stomata", "answer": "Tiny openings on a leaf."}]},
            {"title": "Why Leaves Are Green", "content": "Leaves are green because of chlorophyll."}]}]}


def test_json_curriculum(tmp_path):
    path = tmp_path / "plants.json"
    path.write_text(json.dumps(CURRICULUM_JSON), encoding="utf-8")
    extraction.validate_magic(str(path), "json")
    pages = extraction.extract(str(path))
    assert pages[0]["page"] == 3
    out = _outline(pages)
    secs = _sections(out)
    assert [s["title"] for s in secs] == ["Chapter 1: Leaves", "Parts of a Leaf", "Why Leaves Are Green"]
    assert secs[0]["objectives"] == ["Name the parts of a leaf."]
    leaf = secs[1]
    assert leaf["questions"][0]["question"] == "What are stomata?" and leaf["questions"][0]["answer"] == "Tiny openings on a leaf."
    assert leaf["definitions"][0]["term"] == "Stomata" and leaf["examples"]
    kinds = [c["content_type"] for c in structuring.semantic_chunks(leaf)]
    assert "exercise" in kinds and "definition" in kinds and "example" in kinds
    assert out["meta"]["grade"] == "5"


def test_json_any_nested_object_and_bad_json(tmp_path):
    path = tmp_path / "notes.json"
    path.write_text(json.dumps({"units": [{"name": "Unit 1 Water", "text": "Water boils at 100 degrees.",
                                           "extra": {"heading": "Steam", "body": "Steam is water vapour."}}]}))
    pages = extraction.extract(str(path))
    assert "Water boils" in pages[0]["text"] and "Steam is water vapour." in pages[0]["text"]
    bad = tmp_path / "bad.json"
    bad.write_text("not json at all")
    with pytest.raises(extraction.ExtractionError):
        extraction.validate_magic(str(bad), "json")
    broken = tmp_path / "broken.json"
    broken.write_text("{\"title\": ")
    with pytest.raises(extraction.ExtractionError):
        extraction.extract(str(broken))


def _vector_only_pdf(path):
    """A page with no text layer and no embedded image: shapes only (as some scanners and printers make)."""
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
    c = canvas.Canvas(path, pagesize=A4)
    c.rect(100, 500, 300, 200, fill=1)
    c.save()
    return path


def test_scanned_pages_are_rendered_for_ocr(tmp_path, monkeypatch):
    seen = []

    def fake_ocr(img):
        seen.append(img.size)
        return "Chapter 9: Shapes\nA square has four equal sides."
    monkeypatch.setattr(extraction, "_ocr_image", fake_ocr)
    pages = extraction.extract(_vector_only_pdf(str(tmp_path / "vector.pdf")))
    assert pages[0]["method"] == "ocr" and "four equal sides" in pages[0]["text"]
    assert seen and seen[0][0] > 1000  # the whole page, rendered at about 200 dpi


@pytest.mark.skipif(not TESSERACT, reason="tesseract-ocr is not installed")
def test_scanned_pdf_real_ocr(tmp_path):
    pages = extraction.extract(fixtures.make_scanned_pdf(str(tmp_path / "scan.pdf"), str(tmp_path)))
    assert pages[0]["method"] == "ocr" and "evaporation" in pages[0]["text"].lower()
    secs = _sections(_outline(pages))
    assert any("evaporation" in q["question"].lower() for s in secs for q in s["questions"])


@pytest.mark.skipif(not TESSERACT, reason="tesseract-ocr is not installed")
def test_ocr_languages_include_installed_malayalam(monkeypatch):
    import pytesseract
    monkeypatch.delenv("MABCAT_OCR_LANGS", raising=False)
    monkeypatch.setattr(extraction, "_ocr_langs", None)
    have = set(pytesseract.get_languages(config=""))
    langs = extraction.ocr_langs().split("+")
    assert "eng" in langs and ("mal" in langs) == ("mal" in have)
    monkeypatch.setenv("MABCAT_OCR_LANGS", "eng")
    assert extraction.ocr_langs() == extraction.settings.OCR_LANGS


MAL_FONTS = [p for p in ("/usr/share/fonts/truetype/noto/NotoSansMalayalam-Regular.ttf",
                         "/usr/share/fonts/truetype/malayalam/Meera.ttf",
                         "/usr/share/fonts/truetype/malayalam/Rachana.ttf") if os.path.exists(p)]


@pytest.mark.skipif(not TESSERACT or not MAL_FONTS, reason="tesseract or a Malayalam font is not installed")
def test_malayalam_scan_is_read(tmp_path, monkeypatch):
    import pytesseract
    if "mal" not in pytesseract.get_languages(config=""):
        pytest.skip("tesseract-ocr-mal is not installed")
    from PIL import Image, ImageDraw, ImageFont
    monkeypatch.delenv("MABCAT_OCR_LANGS", raising=False)
    monkeypatch.setattr(extraction, "_ocr_langs", None)
    img = Image.new("RGB", (1600, 200), "white")
    ImageDraw.Draw(img).text((40, 60), "ഇലകൾ ഭക്ഷണം ഉണ്ടാക്കുന്നു", fill="black", font=ImageFont.truetype(MAL_FONTS[0], 56))
    path = str(tmp_path / "ml.pdf")
    img.save(path, "PDF", resolution=200)
    pages = extraction.extract(path)
    assert structuring.script_language(pages[0]["text"]) == "ml"


# ------------------------------------------------------------------ the server: versions, re-index, delete
@pytest.fixture(scope="module")
def app(tmp_path_factory):
    d = tmp_path_factory.mktemp("ingest")
    from mabixai.backend.main import create_app
    return create_app(mount_studio=False, database_url=f"sqlite:///{d}/ingest.db")


@pytest.fixture(scope="module")
def client(app):
    with TestClient(app) as c:
        yield c


def login(client, email, pw):
    r = client.post("/api/v1/auth/login", json={"email": email, "password": pw})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


@pytest.fixture(scope="module")
def people(client):
    admin = login(client, "admin@mabix.local", "admin")
    centers = [client.post("/api/v1/centers", headers=admin, json={"name": n}).json()["id"] for n in ("North", "South")]
    for email, role, center in (("t1@north.test", "teacher", centers[0]), ("t2@south.test", "teacher", centers[1]),
                                ("mum@home.test", "parent", centers[0])):
        r = client.post("/api/v1/users", headers=admin, json={"email": email, "role": role, "password": "secret-pass",
                                                               "center_id": center})
        assert r.status_code == 200, r.text
    parent = login(client, "mum@home.test", "secret-pass")
    kid = client.post("/api/v1/students", headers=parent, json={"display_name": "Meera", "grade": "5", "age": 10}).json()
    return {"admin": admin, "t1": login(client, "t1@north.test", "secret-pass"),
            "t2": login(client, "t2@south.test", "secret-pass"), "parent": parent, "kid": kid}


def wait(client, cid, headers, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        st = client.get(f"/api/v1/curricula/{cid}/status", headers=headers).json()
        if not st["busy"] and st["status"] != "processing" and \
                all(d["status"] in ("ready", "failed") for d in st["documents"]):
            return st
        time.sleep(0.1)
    raise AssertionError(f"still reading: {st}")


BOOK_V1 = """# Chapter 1: Living Things
Learning Objectives
- Tell living things from non-living things.
## 1.1 Plants
Plants make their own food using sunlight. A plant needs water to grow.
Exercises
- What do plants need to make food?
Answer: Sunlight and water.
## 1.2 Animals
Animals eat plants or other animals. A cow eats grass.
## 1.3 Rocks
Rocks are non-living things. Rocks do not grow.
"""
BOOK_V2 = """# Chapter 1: Living Things
Learning Objectives
- Tell living things from non-living things.
## 1.1 Plants
Plants make their own food in their leaves using sunlight, water and air. This is called photosynthesis.
Exercises
- What do plants need to make food?
Answer: Sunlight, water and air.
## 1.3 Rocks
Rocks are non-living things. Rocks do not grow.
## 1.4 Fungi
Mushrooms are fungi. They grow on dead plants.
"""


def _upload(client, headers, tmp_path, text, name="living.txt", **form):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    r = client.post("/api/v1/curricula", headers=headers, data={"title": "Living things", "language": "en", **form},
                    files=[("files", (name, open(p, "rb")))])
    assert r.status_code == 200, r.text
    return r.json()


def _lessons(client, cid, headers):
    tree = client.get(f"/api/v1/curricula/{cid}", headers=headers).json()["tree"]
    out = {}

    def walk(n):
        if n["level"] in ("topic", "subtopic", "chapter"):
            out[n["title"]] = n["id"]
        for c in n["children"]:
            walk(c)
    for n in tree:
        walk(n)
    return out


def test_upload_reads_as_version_1_with_metadata(client, people, tmp_path):
    cur = _upload(client, people["t1"], tmp_path, BOOK_V1, board="Kerala SCERT", grade="5", subject="Science")
    st = wait(client, cur["id"], people["t1"])
    assert st["status"] == "ready" and st["version"] == 1 and st["chunks"] > 0
    doc = st["documents"][0]
    assert doc["stage"] == "done" and doc["progress"] == 100 and doc["version"] == 1 and len(doc["checksum"]) == 64
    v = st["latest"]
    assert v["reason"] == "upload" and v["status"] == "ready" and v["stats"]["nodes_added"] == 4
    assert v["validation"]["checked"] == 3 and v["validation"]["hit_rate"] == 1.0
    from mabixai.backend.db import session_scope
    from mabixai.backend.models import Chunk, Curriculum
    with session_scope() as db:
        c = db.get(Curriculum, cur["id"])
        rows = db.query(Chunk).filter(Chunk.curriculum_id == cur["id"]).all()
        assert all(r.tenant_id == c.center_id and r.board == "Kerala SCERT" and r.grade == "5" and r.subject == "Science"
                   and r.language == "en" and r.version == 1 and r.chapter_name == "Chapter 1: Living Things"
                   and r.content_type and r.difficulty_level in (1, 2, 3) for r in rows)
        qa = [r for r in rows if r.content_type == "problem"]  # the problem alone; its answer stays in SQL
        assert len(qa) == 1 and "What do plants need to make food?" in qa[0].text and qa[0].topic_name == "Plants"
        assert "Sunlight" not in qa[0].text and qa[0].problem_id == f"{qa[0].node_id}:p1"
        from mabixai.backend.models import CurriculumNode
        node = db.get(CurriculumNode, qa[0].node_id)
        assert any(q["answer"] == "Sunlight and water." for q in node.questions)
        assert all(r.learning_objective == "Tell living things from non-living things." for r in rows)


def _learn(cid, title, student_id):
    """Meera has progress on this lesson (as if she had answered questions on it)."""
    from mabixai.backend.db import session_scope
    from mabixai.backend.models import CurriculumNode, Progress
    with session_scope() as db:
        n = db.query(CurriculumNode).filter(CurriculumNode.curriculum_id == cid, CurriculumNode.title == title).one()
        db.add(Progress(student_id=student_id, node_id=n.id, mastery=0.8, attempts=3, completed=True))
        return n.id


def test_replace_keeps_lesson_ids_and_progress(client, people, tmp_path):
    t1, kid = people["t1"], people["kid"]
    cur = _upload(client, t1, tmp_path, BOOK_V1)
    cid = wait(client, cur["id"], t1)["id"]
    before = _lessons(client, cid, t1)
    plants = _learn(cid, "Plants", kid["id"])
    animals = _learn(cid, "Animals", kid["id"])  # gone from the new edition, but Meera learned it
    doc = cur["documents"][0]["id"]
    # the same file again: nothing to do
    p = tmp_path / "same.txt"
    p.write_text(BOOK_V1, encoding="utf-8")
    r = client.put(f"/api/v1/curricula/{cid}/documents/{doc}", headers=t1, files={"file": ("living.txt", open(p, "rb"))})
    assert r.status_code == 200 and r.json()["unchanged"] is True
    p.write_text(BOOK_V2, encoding="utf-8")
    r = client.put(f"/api/v1/curricula/{cid}/documents/{doc}", headers=t1, files={"file": ("living-v2.txt", open(p, "rb"))})
    assert r.status_code == 200, r.text
    st = wait(client, cid, t1)
    assert st["version"] == 2 and st["latest"]["reason"] == "replace"
    after = _lessons(client, cid, t1)
    assert after["Plants"] == before["Plants"] == plants and after["Rocks"] == before["Rocks"]
    assert after["Chapter 1: Living Things"] == before["Chapter 1: Living Things"]
    assert "Animals" not in after and "Fungi" in after
    assert st["latest"]["stats"]["nodes_kept"] == 3 and st["latest"]["stats"]["nodes_added"] == 1
    assert st["latest"]["stats"]["archived"] == 1 and st["latest"]["stats"]["deleted"] == 0
    from mabixai.backend.db import session_scope
    from mabixai.backend.models import Chunk, CurriculumNode, Progress
    with session_scope() as db:
        assert db.query(Progress).filter(Progress.student_id == kid["id"]).count() == 2  # nothing lost
        assert db.get(CurriculumNode, animals).archived is True
        texts = " ".join(c.text for c in db.query(Chunk).filter(Chunk.node_id == plants))
        assert "photosynthesis" in texts and "Sunlight and water." not in texts
        assert db.query(Chunk).filter(Chunk.node_id == animals).count() == 0
    lib = client.get(f"/api/v1/curricula/{cid}/overview", headers=t1).json()
    titles = [l["title"] for ch in lib["chapters"] for l in ch["lessons"]]
    assert "Animals" not in titles and "Fungi" in titles
    vs = client.get(f"/api/v1/curricula/{cid}/versions", headers=t1).json()
    assert [v["reason"] for v in vs] == ["replace", "upload"]
    # re-index: a new version, the same ids
    assert client.post(f"/api/v1/curricula/{cid}/index", headers=t1).status_code == 200
    st = wait(client, cid, t1)
    assert st["version"] == 3 and st["latest"]["reason"] == "reindex" and _lessons(client, cid, t1) == after


def test_delete_document_archives_learned_lessons_only(client, people, tmp_path):
    t1, kid = people["t1"], people["kid"]
    cur = _upload(client, t1, tmp_path, BOOK_V1)
    cid = wait(client, cur["id"], t1)["id"]
    extra = tmp_path / "extra.txt"
    extra.write_text("# Chapter 2: Water\n## 2.1 Rain\nRain falls from clouds.\n", encoding="utf-8")
    r = client.post(f"/api/v1/curricula/{cid}/documents", headers=t1, files=[("files", ("extra.txt", open(extra, "rb")))])
    assert r.status_code == 200
    st = wait(client, cid, t1)
    assert st["latest"]["reason"] == "add_documents" and "Rain" in _lessons(client, cid, t1)
    rocks = _learn(cid, "Rocks", kid["id"])
    from mabixai.backend.db import session_scope
    from mabixai.backend.models import Chunk, CurriculumNode, Document
    first = cur["documents"][0]["id"]
    with session_scope() as db:
        path = db.get(Document, first).path
    r = client.delete(f"/api/v1/curricula/{cid}/documents/{first}", headers=t1)
    assert r.status_code == 200, r.text
    assert r.json()["removed"] == {"archived": 2, "deleted": 2}  # Rocks and its chapter kept; Plants, Animals gone
    assert not os.path.exists(path)
    assert set(_lessons(client, cid, t1)) == {"Chapter 2: Water", "Rain"}
    with session_scope() as db:
        assert db.get(CurriculumNode, rocks).archived is True
        assert db.query(Chunk).filter(Chunk.document_id == first).count() == 0


def test_failed_file_retry_and_replace(client, people, tmp_path):
    t1 = people["t1"]
    bad = tmp_path / "broken.pdf"
    bad.write_bytes(b"%PDF-1.4\nthis is not really a pdf")
    r = client.post("/api/v1/curricula", headers=t1, data={"title": "Broken", "language": "en"},
                    files=[("files", ("broken.pdf", open(bad, "rb")))])
    cid = r.json()["id"]
    st = wait(client, cid, t1)
    assert st["status"] == "failed" and st["documents"][0]["stage"] == "failed" and st["documents"][0]["error"]
    assert st["latest"]["status"] == "failed"
    err = st["documents"][0]["error"]
    assert "broken.pdf" in err and "cur_" not in err  # the uploaded name, not the stored one
    assert client.post(f"/api/v1/curricula/{cid}/index", headers=t1, params={"failed_only": True}).status_code == 200
    st = wait(client, cid, t1)
    assert st["latest"]["reason"] == "retry" and st["status"] == "failed"
    good = fixtures.make_pdf(str(tmp_path / "good.pdf"))
    doc = st["documents"][0]["id"]
    r = client.put(f"/api/v1/curricula/{cid}/documents/{doc}", headers=t1, files={"file": ("good.pdf", open(good, "rb"))})
    assert r.status_code == 200
    st = wait(client, cid, t1)
    assert st["status"] == "ready" and st["documents"][0]["status"] == "ready" and st["latest"]["validation"]["checked"] >= 2
    assert client.post(f"/api/v1/curricula/{cid}/index", headers=t1, params={"failed_only": True}).status_code == 400


def test_reading_resumes_after_a_restart(client, people, tmp_path):
    t1 = people["t1"]
    cur = _upload(client, t1, tmp_path, BOOK_V1)
    cid = wait(client, cur["id"], t1)["id"]
    from mabixai.backend.curriculum import service
    from mabixai.backend.db import session_scope
    from mabixai.backend.models import Curriculum, Document
    with session_scope() as db:  # as if the server stopped half-way through
        db.get(Document, cur["documents"][0]["id"]).status = "processing"
        db.get(Curriculum, cid).status = "processing"
    todo = service.resume_interrupted()
    assert cid in todo
    st = wait(client, cid, t1)
    assert st["status"] == "ready" and st["latest"]["reason"] == "retry"


def test_busy_curriculum_refuses_changes(client, people, tmp_path):
    t1 = people["t1"]
    cur = _upload(client, t1, tmp_path, BOOK_V1)
    cid = wait(client, cur["id"], t1)["id"]
    from mabixai.backend.curriculum import service
    with service._busy_lock:
        service._busy.add(cid)
    try:
        assert client.post(f"/api/v1/curricula/{cid}/index", headers=t1).status_code == 409
        assert client.delete(f"/api/v1/curricula/{cid}/documents/{cur['documents'][0]['id']}", headers=t1).status_code == 409
        assert client.get(f"/api/v1/curricula/{cid}/status", headers=t1).json()["busy"] is True
    finally:
        with service._busy_lock:
            service._busy.discard(cid)


def test_safe_curriculum_delete(client, people, tmp_path):
    t1, kid = people["t1"], people["kid"]
    cur = _upload(client, t1, tmp_path, BOOK_V1)
    cid = wait(client, cur["id"], t1)["id"]
    _learn(cid, "Plants", kid["id"])
    r = client.delete(f"/api/v1/curricula/{cid}", headers=t1)
    assert r.status_code == 409 and r.json()["detail"]["students_with_progress"] == 1
    from mabixai.backend.db import session_scope
    from mabixai.backend.models import Document
    with session_scope() as db:
        path = db.get(Document, cur["documents"][0]["id"]).path
    assert client.delete(f"/api/v1/curricula/{cid}", headers=t1, params={"force": True}).status_code == 200
    assert not os.path.exists(path)
    assert client.get(f"/api/v1/curricula/{cid}", headers=t1).status_code == 404
    other = _upload(client, t1, tmp_path, BOOK_V1)  # nobody learns it: deleted straight away
    wait(client, other["id"], t1)
    assert client.delete(f"/api/v1/curricula/{other['id']}", headers=t1).status_code == 200


def test_other_school_cannot_touch_it(client, people, tmp_path):
    cur = _upload(client, people["t1"], tmp_path, BOOK_V1)
    cid = wait(client, cur["id"], people["t1"])["id"]
    t2 = people["t2"]
    assert client.get(f"/api/v1/curricula/{cid}/status", headers=t2).status_code == 404
    assert client.get(f"/api/v1/curricula/{cid}/versions", headers=t2).status_code == 404
    assert client.post(f"/api/v1/curricula/{cid}/index", headers=t2).status_code == 404
    assert client.delete(f"/api/v1/curricula/{cid}/documents/{cur['documents'][0]['id']}", headers=t2).status_code == 404
    p = tmp_path / "x.txt"
    p.write_text("x", encoding="utf-8")
    r = client.post("/api/v1/curricula", headers=t2, data={"title": "x", "center_id": "cen_someoneelse"},
                    files=[("files", ("x.txt", open(p, "rb")))])
    assert r.status_code == 403


def test_malayalam_text_chunks_are_tagged(client, people, tmp_path):
    text = "# അധ്യായം 1: സസ്യങ്ങൾ\n## 1.1 ഇലകൾ\nഇലകൾ സൂര്യപ്രകാശം ഉപയോഗിച്ച് ഭക്ഷണം ഉണ്ടാക്കുന്നു.\n"
    cur = _upload(client, people["t1"], tmp_path, text, name="ml.txt", language="ml")
    st = wait(client, cur["id"], people["t1"])
    assert st["status"] == "ready"
    from mabixai.backend.db import session_scope
    from mabixai.backend.models import Chunk
    with session_scope() as db:
        assert {c.language for c in db.query(Chunk).filter(Chunk.curriculum_id == cur["id"])} == {"ml"}
