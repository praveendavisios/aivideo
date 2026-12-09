"""Retrieval evaluation of one curriculum, from its own structured records (so it works on any uploaded book):

  topic_exact     the topic's title, structured (SQL) lookup alone      → that topic
  topic_hybrid    the topic's title, full hybrid search                 → that topic
  keyword_bm25    the topic's first objective, BM25 alone              → that topic
  semantic        the objective, vector search alone (needs an embedding model; else skipped)
  standard        a standard code ("2.NBT.B.5"), hybrid                 → the topics that list it
  problem         a practice problem's exact text, hybrid               → that problem (by problem_id)
  procedure       "how to teach <topic>", procedure and step chunks     → that topic's procedure

For each: Recall@K (a relevant result in the top K), Precision@K (share of the top K that is relevant), MRR
(1 / rank of the first relevant result). Plus checks that must be exact: every hit belongs to this curriculum
and to its documents' active version, and a child's search over every problem never returns an answer key or
a chunk with an answer in it. Counts: chapters, topics and practice problems extracted, indexed, retrievable.
"""
import time

from sqlalchemy import select

from ..models import Chunk, CurriculumNode, Document
from . import rag, service, topic_parts


def _metrics(rows, k):
    n = len(rows)
    if not n:
        return {"queries": 0, "recall_at_k": None, "precision_at_k": None, "mrr": None, "misses": []}
    rec = sum(1 for r in rows if r["rank"]) / n
    prec = sum(r["relevant_in_k"] / k for r in rows) / n
    mrr = sum(1 / r["rank"] for r in rows if r["rank"]) / n
    return {"queries": n, "recall_at_k": round(rec, 3), "precision_at_k": round(prec, 3), "mrr": round(mrr, 3),
            "misses": [r["query"] for r in rows if not r["rank"]][:8]}


def evaluate(db, cur, k=5, max_problems=None):
    t0 = time.monotonic()
    nodes = db.scalars(select(CurriculumNode).where(CurriculumNode.curriculum_id == cur.id)).all()
    mine = {n.id for n in nodes}
    owned, part_ids = topic_parts.part_nodes(nodes)
    lessons = service.leaf_nodes_in_order(db, cur.id)
    topics = [n for n in lessons if not (n.level == "chapter" and service.has_topics(db, n))]
    chapters = {n.id for n in nodes if n.level == "chapter" and not n.archived and n.id not in part_ids}
    family = {n.id: {n.id} | {p.id for _, p in owned.get(n.id, [])} for n in lessons}
    idx = rag.index_for(db, [cur.id])
    has_vectors = any(rag.usable(it) for it in idx["items"])
    runs = {key: [] for key in ("topic_exact", "topic_hybrid", "keyword_bm25", "semantic", "standard", "problem",
                                "procedure")}
    leaks, outside, hits_seen = 0, 0, set()

    def run(kind, query, relevant, match=None, **kw):
        nonlocal outside
        hits = rag.search(db, [cur.id], query, k=k, min_score=0.0, **kw)
        hits_seen.update(h["chunk_id"] for h in hits)
        outside += sum(1 for h in hits if h["node_id"] not in mine)
        good = [(match(h) if match else h["node_id"] in relevant) for h in hits]
        rank = next((i + 1 for i, g in enumerate(good) if g), None)
        same_topic = sum(1 for h in hits if h["node_id"] in relevant)
        runs[kind].append({"query": query[:120], "rank": rank, "relevant_in_k": same_topic})

    for t in topics:
        rel = family[t.id]
        core = rag._core(t.title) or t.title
        run("topic_exact", t.title, rel, channels=("sql",))
        run("topic_hybrid", core, rel)
        v = topic_parts.view(db, t, None, owned)
        obj = next(iter(v["objectives"]), None)
        if obj:
            run("keyword_bm25", obj, rel, channels=("bm25",))
            if has_vectors:
                run("semantic", obj, rel, channels=("vector",))
        for code in v["standards"]:
            holders = {n.id for n in topics if code in topic_parts.view(db, n, None, owned)["standards"]}
            run("standard", code, set().union(*(family[h] for h in holders)))
        if v["procedure"]["from"] == "document":
            run("procedure", f"how to teach {core} step by step", rel,
                filters={"content_types": ["procedure", "step"]})
    problems = [it for it in idx["items"] if it["problem_id"] and it["content_type"] == "problem"]
    for it in problems[:max_problems] if max_problems else problems:
        text = it["text"].split(": ", 2)[-1]
        rel = {it["node_id"]} | next((f for f in family.values() if it["node_id"] in f), set())
        pid = it["problem_id"]
        run("problem", text, rel, match=lambda h, pid=pid: h["problem_id"] == pid)
        child = rag.search(db, [cur.id], text, k=k, min_score=0.0, student=True, approval_check=False)
        leaks += sum(1 for h in child if h["content_type"] == "answer_key" or rag._leaks_answer(h))
    # every hit from the active version of its document
    inactive = 0
    if hits_seen:
        rows = db.execute(select(Chunk.version, Document.version).join(Document, Document.id == Chunk.document_id)
                          .where(Chunk.id.in_(hits_seen))).all()
        inactive = sum(1 for cv, dv in rows if cv is not None and dv is not None and cv != dv)
    extracted = sum(len([p for p in topic_parts.problems(db, n, owned) if p["kind"] == "practice"]) for n in lessons)
    retrievable = sum(1 for r in runs["problem"] if r["rank"])
    kinds = {key: _metrics(rows, k) for key, rows in runs.items()}
    if not has_vectors:
        kinds["semantic"] = {"skipped": "no vectors: set MABCAT_EMBEDDINGS and read the curriculum again"}
    return {"k": k, "kinds": kinds,
            "counts": {"chapters": len(chapters), "topics": len(topics), "practice_extracted": extracted,
                       "practice_indexed": len(problems), "practice_retrievable": retrievable},
            "filters": {"hits_outside_curriculum": outside, "hits_from_inactive_version": inactive,
                        "stale_chunks_excluded": idx["stale"]},
            "answer_protection": {"child_queries": len(problems[:max_problems] if max_problems else problems),
                                  "answer_leaks": leaks},
            "seconds": round(time.monotonic() - t0, 2)}


def summary(r):
    """One line for the log."""
    parts = []
    for key in ("topic_exact", "topic_hybrid", "keyword_bm25", "semantic", "standard", "problem", "procedure"):
        m = r["kinds"].get(key) or {}
        if m.get("queries"):
            parts.append(f"{key} R@{r['k']} {m['recall_at_k']:.2f} MRR {m['mrr']:.2f}")
    c = r["counts"]
    return (f"{'; '.join(parts)}; practice problems {c['practice_retrievable']}/{c['practice_indexed']} retrievable "
            f"({c['practice_extracted']} extracted); answer leaks to a child: {r['answer_protection']['answer_leaks']}")
