"""Hybrid retrieval (curriculum/rag.py), the processing log (curriculum/pipeline_log.py) and the retrieval
evaluation (curriculum/retrieval_eval.py) on the Grade 2 maths books of test_topics.py."""
import pytest

from mabixai.backend.curriculum import rag, retrieval_eval
from mabixai.tests.test_conversation import app, client  # noqa: F401
from mabixai.tests.test_topics import (EXPECTED, _make_docx_book, _upload, grade2_book, maths)  # noqa: F401
from mabixai.tests.test_mabcat import publish


@pytest.fixture(scope="module")
def big(client, maths):  # noqa: F811
    cid = _upload(client, maths["admin"], _make_docx_book(str(maths["dir"] / "rag_g2.docx"), grade2_book()), "RAG Grade 2")
    client.put(f"/api/v1/curricula/{cid}/settings", headers=maths["admin"], json={"expected_counts": EXPECTED})
    return cid


def _db():
    from mabixai.backend.db import SessionLocal
    return SessionLocal()


def test_processing_log_has_every_stage_with_counts(client, maths, big):
    r = client.get(f"/api/v1/curricula/{big}/report", headers=maths["admin"]).json()
    st = {s["key"]: s for s in r["pipeline"]}
    assert [s["n"] for s in r["pipeline"]] == list(range(1, 11))
    for key in ("uploaded", "extracted", "structured", "chunks", "bm25", "retrieval_test"):
        assert st[key]["status"] == "done", st[key]
    assert st["structured"]["counts"]["practice"] == 480 and st["structured"]["counts"]["topics"] == 24
    assert st["embeddings"]["status"] == "skipped" and "MABCAT_EMBEDDINGS" in st["embeddings"]["message"]
    assert st["vectors"]["status"] == "skipped"  # never "done" without vectors
    assert st["awaiting_approval"]["status"] == "running" and st["published"]["status"] == "pending"
    assert st["chunks"]["counts"]["problem"] == 480 and st["chunks"]["counts"]["step"] > 0
    assert any(e["stage"] == "uploaded" and e["document"] == "rag_g2.docx" for e in r["log"])
    ev = r["evaluation"]
    assert ev["counts"]["practice_retrievable"] == 480 and ev["answer_protection"]["answer_leaks"] == 0
    publish(client, maths["admin"], big)
    r = client.get(f"/api/v1/curricula/{big}/report", headers=maths["admin"]).json()
    st = {s["key"]: s for s in r["pipeline"]}
    assert st["published"]["status"] == "done" and any(e["stage"] == "published" and "admin@" in e["message"] for e in r["log"])


def test_failed_file_is_logged_as_failed(client, maths, tmp_path):
    bad = tmp_path / "broken.pdf"
    bad.write_bytes(b"%PDF-1.4\nnot really a pdf")
    cid = _upload(client, maths["admin"], str(bad), "Broken")
    r = client.get(f"/api/v1/curricula/{cid}/report", headers=maths["admin"]).json()
    assert r["failed_documents"] and r["failed_documents"][0]["filename"] == "broken.pdf"
    assert any(e["status"] == "failed" and e["document"] == "broken.pdf" for e in r["log"])


def test_retrieval_evaluation_api_reports_metrics(client, maths, big):
    r = client.get(f"/api/v1/curricula/{big}/retrieval-eval", headers=maths["admin"], params={"k": 5}).json()
    assert r["counts"] == {"chapters": 12, "topics": 24, "practice_extracted": 480, "practice_indexed": 480,
                           "practice_retrievable": 480}
    for kind in ("topic_exact", "topic_hybrid", "standard", "problem", "procedure"):
        m = r["kinds"][kind]
        assert m["queries"] > 0 and m["recall_at_k"] == 1.0 and 0 < m["precision_at_k"] <= 1 and m["mrr"] > 0.9, (kind, m)
    assert r["kinds"]["semantic"]["skipped"]
    assert r["filters"] == {"hits_outside_curriculum": 0, "hits_from_inactive_version": 0, "stale_chunks_excluded": 0}
    assert r["answer_protection"]["answer_leaks"] == 0
    assert client.get(f"/api/v1/curricula/{big}/retrieval-eval", headers=maths["parent"]).status_code in (403, 404)


def test_structured_lookup_finds_standards_titles_and_problems(maths, big):
    with _db() as db:
        std = rag.search(db, [big], "2.NBT.B.5", k=5, min_score=0.0, channels=("sql",))
        assert std and all("standard" in t for h in std for t in h["via"]) or all(h["via"] == ["sql"] for h in std)
        title = rag.search(db, [big], "Topic 7.2", k=3, min_score=0.0)
        assert "Topic 7.2" in title[0]["text"] and "sql" in title[0]["via"]
        prob = rag.search(db, [big], "Sam has 22 marbles and finds 8 more. How many marbles does Sam have now?", k=3)
        assert prob[0]["problem_id"] and prob[0]["problem_id"].endswith(":p4") and "Topic 6.2" in prob[0]["text"]


def test_bm25_and_rrf_fuse_and_dedupe(maths, big):
    trace = {}
    with _db() as db:
        hits = rag.search(db, [big], "line up the ones and the tens", k=8, min_score=0.0, trace=trace)
    assert trace["bm25"] and trace["fused"] and trace["selected"] == [h["chunk_id"] for h in hits]
    assert trace["latency_ms"] >= 0 and trace["status"] == "ok" and trace["semantic"] == []
    texts = [h["text"].split(": ", 1)[-1] for h in hits]
    assert len(texts) == len(set(texts))  # the same procedure text in 24 topics comes back once
    assert all(h["rrf"] > 0 for h in hits)


def test_metadata_filters_are_applied_before_ranking(maths, big):
    with _db() as db:
        idx = rag.index_for(db, [big])
        ch = next(it["chapter_id"] for it in idx["items"] if "Topic 3.1" in it["text"])
        hits = rag.search(db, [big], "add and subtract", k=20, min_score=0.0, filters={"chapter_id": ch})
        assert hits and all(it["chapter_id"] == ch for it in idx["items"] for h in hits if it["id"] == h["chunk_id"])
        only = rag.search(db, [big], "add", k=20, min_score=0.0, filters={"content_types": ["objective"]})
        assert only and all(h["content_type"] == "objective" for h in only)
        assert rag.search(db, [big], "add", k=5, filters={"grade": "9"}) == []


def test_chunks_of_an_older_version_are_never_searched(maths, big):
    from mabixai.backend.models import Chunk
    with _db() as db:
        c = db.query(Chunk).filter(Chunk.curriculum_id == big).first()
        stale = Chunk(curriculum_id=big, document_id=c.document_id, node_id=c.node_id, page=1, version=(c.version or 1) - 1,
                      text="Old: zebra crossing quokka", content_type="explanation")
        db.add(stale)
        db.commit()
        rag.invalidate(big)
        assert all("quokka" not in h["text"] for h in rag.search(db, [big], "zebra quokka", k=50, min_score=0.0))
        assert rag.index_for(db, [big])["stale"] == 1
        db.delete(stale)
        db.commit()
        rag.invalidate(big)


def test_children_search_only_published_curricula(maths):
    with _db() as db:  # the txt book is not published (only the docx one is)
        assert rag.search(db, [maths["ids"]["txt"]], "35 + 42", min_score=0.0, student=True) == []
        assert rag.search(db, [maths["ids"]["txt"]], "35 + 42", min_score=0.0)
        from mabixai.backend.models import Chunk
        st = {c.approval_status for c in db.query(Chunk).filter(Chunk.curriculum_id == maths["ids"]["docx"])}
        assert st == {"PUBLISHED"}


def test_reranker_reorders_when_set(maths, big, monkeypatch):
    monkeypatch.setattr(rag, "RERANKER", "fake")
    monkeypatch.setattr(rag, "rerank", lambda q, texts: [10.0 if "Topic 9.1" in t else 0.0 for t in texts])
    trace = {}
    with _db() as db:
        hits = rag.search(db, [big], "add the ones then the tens", k=3, min_score=0.0, trace=trace)
    assert "Topic 9.1" in hits[0]["text"] and "reranker" in hits[0]["via"] and trace["reranked"]


CONCEPTS = {"carry": 0, "regroup": 0, "tens": 1, "ones": 1, "marbles": 2, "toys": 2, "add": 3, "sum": 3, "plus": 3}


def fake_embed(texts):
    """A stand-in embedding (concept counts) so the vector path runs here; real quality needs a real model."""
    out = []
    for t in texts:
        v = [0.0] * 4
        for w in t.lower().replace("?", " ").split():
            if w in CONCEPTS:
                v[CONCEPTS[w]] += 1
        out.append(v)
    return out


def test_vector_channel_with_a_stand_in_embedding(maths, big, monkeypatch):
    from mabixai.backend.models import Chunk
    monkeypatch.setattr(rag, "EMBEDDINGS", "test:concepts")
    monkeypatch.setattr(rag, "embed", lambda texts, batch=64: fake_embed(texts))
    with _db() as db:
        rows = db.query(Chunk).filter(Chunk.curriculum_id == big).all()
        for r, v in zip(rows, fake_embed([r.text for r in rows])):
            r.embedding, r.embedding_model = v, "test:concepts"
        db.commit()
        rag.invalidate(big)
        sem = rag.search(db, [big], "how many toys altogether", k=5, min_score=0.0, channels=("vector",))
        assert sem and all("marbles" in h["text"] for h in sem) and all(h["via"] == ["vector"] for h in sem)
        trace = {}
        rag.search(db, [big], "how many toys altogether", k=5, min_score=0.0, trace=trace)
        assert trace["semantic"]
        ev = retrieval_eval.evaluate(db, db.get(__import__("mabixai.backend.models", fromlist=["Curriculum"]).Curriculum, big),
                                     max_problems=20)
        assert ev["kinds"]["semantic"]["queries"] == 24 and "recall_at_k" in ev["kinds"]["semantic"]
        for r in rows:
            r.embedding = r.embedding_model = None
        db.commit()
        rag.invalidate(big)
