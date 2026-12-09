"""Hybrid retrieval over curriculum chunks.

One search runs, over the chunks that pass the metadata filters (curriculum, its active version, grade,
subject, chapter, topic, content type, approval, and for a child never answer keys):
  1. a structured SQL lookup: topic titles and numbers, standard codes, the exact text of a problem;
  2. BM25 keyword search (Unicode-aware, standard codes kept whole);
  3. vector similarity, when MABCAT_EMBEDDINGS is set (e.g. "ollama:nomic-embed-text"), only against
     vectors made by that same model;
then the three rankings are fused by Reciprocal Rank Fusion, duplicates removed, optionally reranked by a
cross-encoder (MABCAT_RERANKER), and filtered by relevance. Every hit carries its source document and page,
how it was found ("via") and its relevance. A retrieval score says how well a chunk matches the question,
never whether an answer is right: answers are marked by teaching/math_eval.py from SQL.
"""
import logging
import math
import os
import re
import threading
import time
from collections import Counter

from sqlalchemy import select

from ..models import Chunk, Curriculum, CurriculumNode, Document

log = logging.getLogger("mabcat.rag")
TOKEN_RE = re.compile(r"\w+", re.UNICODE)
STOP = set("a an the is are was were be to of and or in on at for with by from as it this that these those what "
           "how why when which who whom can could will would should do does did i you we they he she me my your our "
           "their its about into than then there here please tell explain mab cat".split())
EMBEDDINGS = os.environ.get("MABCAT_EMBEDDINGS", "")  # "", "ollama:<model>", "openai:<model>"
RERANKER = os.environ.get("MABCAT_RERANKER", "")      # "", a sentence-transformers cross-encoder name
RRF_K = 60
STANDARD_RE = re.compile(r"\b(?:CCSS\.MATH\.CONTENT\.)?(?:K|[1-9]|1[0-2]|HS[A-Z])[.\-][A-Z]{1,4}\.(?:[A-Z]\.)?\d{1,2}[a-z]?\b")


def tokenize(text):
    toks = [t.casefold() for t in TOKEN_RE.findall(text or "")]
    out = [c.casefold() for c in STANDARD_RE.findall(text or "")]  # "2.NBT.A.2" also as one token
    for t in toks:
        if t in STOP or len(t) < 2 and t.isascii():
            continue
        if t.isascii() and len(t) > 4:  # light English stemming
            for suf in ("ing", "ies", "es", "ed", "s"):
                if t.endswith(suf) and len(t) - len(suf) >= 3:
                    t = t[: -len(suf)] + ("y" if suf == "ies" else "")
                    break
        out.append(t)
    return out


class BM25:
    def __init__(self, docs, k1=1.4, b=0.75):
        self.docs = [tokenize(d) for d in docs]
        self.k1, self.b = k1, b
        self.avg = sum(len(d) for d in self.docs) / max(len(self.docs), 1)
        df = Counter()
        for d in self.docs:
            df.update(set(d))
        n = len(self.docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}
        self.tf = [Counter(d) for d in self.docs]

    def scores(self, query):
        q = tokenize(query)
        out = []
        for tf, d in zip(self.tf, self.docs):
            s = 0.0
            for t in q:
                if t in tf:
                    f = tf[t]
                    s += self.idf[t] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * len(d) / (self.avg or 1)))
            out.append(s)
        return out


_cache = {}
_lock = threading.Lock()
PRIORITY = ("description", "objective", "procedure", "explanation", "example", "step", "hint", "misconception",
            "standard", "problem", "assessment", "definition", "exercise", "question", "activity", "instructions")


def _core(title):
    """'Topic 2.1: Add two-digit numbers' → 'add two-digit numbers'."""
    t = re.sub(r"^\s*(?:chapter|unit|topic|lesson|section)?\s*\d+(?:\.\d+)*\s*[:.\-–]?\s*", "", title or "", flags=re.I)
    return " ".join(TOKEN_RE.findall(t.casefold()))


def _number(title):
    m = re.match(r"^\s*(?:chapter|unit|topic|lesson|section)?\s*(\d+(?:\.\d+)*)", title or "", re.I)
    return m.group(1) if m else None


def _maths(text):
    return re.sub(r"[\s_?]+", "", (text or "").casefold().replace("×", "x").replace("÷", "/"))


def index_for(db, curriculum_ids):
    """The search index of these curricula (cached until their chunks change): the chunks of each document's
    active version only, their metadata, the BM25 index and the structured lookup tables."""
    key = tuple(sorted(curriculum_ids))
    count = db.query(Chunk).filter(Chunk.curriculum_id.in_(key)).count()
    with _lock:
        hit = _cache.get(key)
        if hit and hit["count"] == count:
            return hit
    from . import review
    curs = {c.id: c for c in db.scalars(select(Curriculum).where(Curriculum.id.in_(key)))}
    rows = db.execute(select(Chunk, Document.filename, Document.version).join(Document, Document.id == Chunk.document_id)
                      .where(Chunk.curriculum_id.in_(key))).all()
    items, stale = [], 0
    for c, fn, dver in rows:
        if c.version is not None and dver is not None and c.version != dver:
            stale += 1  # left over from an older reading of its document: never searched
            continue
        cur = curs.get(c.curriculum_id)
        items.append({"id": c.id, "text": c.text, "page": c.page, "pages": c.pages, "document_id": c.document_id,
                      "filename": fn, "node_id": c.node_id, "curriculum_id": c.curriculum_id, "embedding": c.embedding,
                      "content_type": c.content_type, "embedding_model": c.embedding_model, "problem_id": c.problem_id,
                      "version": c.version, "grade": c.grade, "subject": c.subject, "chapter_id": c.chapter_id,
                      "topic_id": c.topic_id, "approval": review.state(cur) if cur else c.approval_status})
    nodes = db.execute(select(CurriculumNode.id, CurriculumNode.title, CurriculumNode.level)
                       .where(CurriculumNode.curriculum_id.in_(key), CurriculumNode.archived.is_not(True),
                              CurriculumNode.level.in_(("chapter", "topic", "subtopic")))).all()
    by_node = {}
    for i, it in enumerate(items):
        by_node.setdefault(it["node_id"], []).append(i)
    for v in by_node.values():
        v.sort(key=lambda i: PRIORITY.index(items[i]["content_type"]) if items[i]["content_type"] in PRIORITY else 99)
    standards = {}
    for i, it in enumerate(items):
        for code in STANDARD_RE.findall(it["text"]):
            standards.setdefault(code.casefold(), set()).add(it["node_id"])
    entry = {"count": count, "items": items, "bm25": BM25([i["text"] for i in items]), "stale": stale,
             "titles": [(nid, _core(t), _number(t)) for nid, t, _ in nodes], "by_node": by_node,
             "standards": standards,
             "problems": [(i, _maths(it["text"].split(": ", 2)[-1])) for i, it in enumerate(items) if it["problem_id"]]}
    with _lock:
        _cache[key] = entry
    return entry


_index = index_for  # the older name


def invalidate(curriculum_id=None):
    """Forget cached indexes holding this curriculum (all with None): its chunks changed."""
    with _lock:
        for key in [k for k in _cache if curriculum_id is None or curriculum_id in k]:
            _cache.pop(key, None)


def set_approval(db, cur):
    """Copy the curriculum's review state onto its chunks (their approval_status) and refresh the index."""
    from . import review
    db.query(Chunk).filter(Chunk.curriculum_id == cur.id).update({Chunk.approval_status: review.state(cur)},
                                                                synchronize_session=False)
    invalidate(cur.id)


def context_text(chunk):
    """What is embedded: the chunk with where it sits, so a short chunk ("Step 2: Add the tens.") still carries
    its chapter, topic and kind."""
    where = " › ".join(x for x in (chunk.chapter_name, chunk.topic_name) if x)
    return f"{where} [{chunk.content_type or 'text'}]\n{chunk.text}" if where else chunk.text


def embed(texts, batch=64):
    """Return embeddings or None when no embedding backend is configured/reachable."""
    if not EMBEDDINGS:
        return None
    kind, _, model = EMBEDDINGS.partition(":")
    import requests
    from ..config import settings
    try:
        if kind == "ollama":
            out = []
            for i in range(0, len(texts), batch):
                part = texts[i:i + batch]
                r = requests.post(f"{settings.OLLAMA_HOST}/api/embed", json={"model": model, "input": part}, timeout=300)
                if r.status_code == 404:  # an Ollama from before /api/embed: one text at a time
                    for t in part:
                        r1 = requests.post(f"{settings.OLLAMA_HOST}/api/embeddings", json={"model": model, "prompt": t},
                                           timeout=60)
                        r1.raise_for_status()
                        out.append(r1.json()["embedding"])
                    continue
                r.raise_for_status()
                out += r.json()["embeddings"]
                if len(texts) > batch:
                    log.info("embedded %d/%d chunks with %s", min(i + batch, len(texts)), len(texts), EMBEDDINGS)
            return out
        if kind == "openai" and settings.OPENAI_API_KEY:
            out = []
            for i in range(0, len(texts), batch):
                r = requests.post("https://api.openai.com/v1/embeddings", timeout=120,
                                  headers={"Authorization": f"Bearer {settings.OPENAI_API_KEY}"},
                                  json={"model": model, "input": texts[i:i + batch]})
                r.raise_for_status()
                out += [d["embedding"] for d in r.json()["data"]]
            return out
    except Exception as exc:
        log.warning("Embedding backend unavailable: %s", exc)
    return None


def usable(item):
    """A chunk's vector can be compared with the query's only when the same model made both. Vectors from
    another model (MABCAT_EMBEDDINGS changed) are left out, and the chunk is found by its words alone, until
    the curriculum is read again. Vectors from before the model was recorded count as the current model's."""
    return bool(item["embedding"]) and item.get("embedding_model") in (None, EMBEDDINGS)


def _cos(a, b):
    num = sum(x * y for x, y in zip(a, b))
    den = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return num / den if den else 0.0


_reranker = None


def rerank(query, texts):
    """Cross-encoder scores for (query, text) pairs, or None when no reranker is set or it cannot load. Only
    with MABCAT_RERANKER (e.g. "cross-encoder/ms-marco-MiniLM-L-6-v2") and sentence-transformers installed."""
    global _reranker
    if not RERANKER or not texts:
        return None
    try:
        if _reranker is None:
            from sentence_transformers import CrossEncoder
            _reranker = CrossEncoder(RERANKER)
        return [float(x) for x in _reranker.predict([(query, t) for t in texts])]
    except Exception as exc:  # noqa: BLE001 — optional: retrieval works without it
        log.warning("Reranker %s unavailable: %s", RERANKER, exc)
        return None


def structured_lookup(idx, query):
    """Step 1, from the structured records: chunk indexes in rank order with why each was found: a standard
    code in the question, a topic's number ("topic 2.1") or title, or the exact text of a problem."""
    out, seen = [], set()

    def take(nid, why, n=4):
        for i in idx["by_node"].get(nid, [])[:n]:
            if i not in seen:
                seen.add(i)
                out.append((i, why))
    q = query or ""
    for code in STANDARD_RE.findall(q):
        for nid in sorted(idx["standards"].get(code.casefold(), ()), key=str):
            take(nid, f"standard {code}")
    nums = re.findall(r"\b(?:topic|lesson|chapter|unit)\s*(\d+(?:\.\d+)*)", q, re.I)
    for nid, _core_t, num in idx["titles"]:
        if num and num in nums:
            take(nid, f"number {num}")
    nq = " ".join(TOKEN_RE.findall(q.casefold()))
    for nid, core, _ in sorted(idx["titles"], key=lambda t: -len(t[1])):
        if len(core) >= 5 and (f" {core} " in f" {nq} " or (len(nq) >= 8 and f" {nq} " in f" {core} ")):
            take(nid, "title")
    mq = _maths(q)
    if len(mq) >= 4:
        for i, ptext in idx["problems"]:
            if ptext and (mq == ptext or (len(mq) >= 6 and (mq in ptext or ptext in mq))) and i not in seen:
                seen.add(i)
                out.append((i, "problem text"))
    return out


def _leaks_answer(it):
    """Old readings kept a problem and its "Answer:" line in one chunk: not for a child."""
    return it.get("content_type") in ("exercise", "question", "problem", "assessment") and \
        re.search(r"(?:^|\n)\s*(?:answer|ans)\s*[:.)\-]", it["text"].split(": ", 1)[-1], re.I) is not None


def search(db, curriculum_ids, query, k=5, node_id=None, min_score=0.3, only_nodes=None, student=False,
           filters=None, trace=None, channels=("sql", "bm25", "vector"), approval_check=True):
    """Top-k chunks for query. Each hit: {score (relevance 0..1), rrf, via [sql|bm25|vector|reranker], text,
    chunk_id, node_id, content_type, problem_id, source{document_id, filename, page}}.
    only_nodes: only these lessons' chunks (the topic being taught). student=True: what a child may hear, or
    what the language model may see while it talks to a child: only published curricula, never answer keys
    or a chunk holding an answer. filters: {grade, subject, chapter_id, topic_id, content_types, version}.
    trace: a dict filled with every ranking, for the retrieval log (history.log_retrieval).
    channels: which searches run (all three by default; one alone to measure it, curriculum/retrieval_eval.py)."""
    t0 = time.monotonic()
    if trace is not None:
        trace.update(query=query, curriculum_ids=list(curriculum_ids or []), filters=dict(filters or {}, student=student,
                     only_nodes=sorted(only_nodes) if only_nodes is not None else None, node_id=node_id), k=k,
                     bm25=[], semantic=[], sql=[], fused=[], reranked=None, selected=[], status="empty", error=None)
    if not curriculum_ids:
        return []
    idx = index_for(db, curriculum_ids)
    items = idx["items"]
    if not items:
        return []
    f = filters or {}
    hidden = answer_nodes(db, curriculum_ids) if student else set()
    allowed_nodes = set(only_nodes) if only_nodes is not None else None
    types = set(f.get("content_types") or [])

    def ok(it):
        if allowed_nodes is not None and it["node_id"] not in allowed_nodes:
            return False
        if student and (it["node_id"] in hidden or it.get("content_type") == "answer_key" or _leaks_answer(it)
                        or (approval_check and it.get("approval") not in (None, "PUBLISHED"))):
            return False
        for key in ("grade", "subject", "chapter_id", "topic_id", "version"):
            if f.get(key) is not None and it.get(key) is not None and str(it[key]) != str(f[key]):
                return False
        return not types or it.get("content_type") in types
    mask = [ok(it) for it in items]
    if trace is not None:
        trace["versions"] = sorted({it["version"] for it, m in zip(items, mask) if m and it["version"]})
        trace["stale_chunks_excluded"] = idx["stale"]
    # 2. BM25
    use_bm = "bm25" in channels
    bm = idx["bm25"].scores(query) if use_bm else [0.0] * len(items)
    top = max((s for s, m in zip(bm, mask) if m), default=0.0) or 1.0
    rel = [s / top if m else -1.0 for s, m in zip(bm, mask)]
    bm_rank = sorted((i for i, m in enumerate(mask) if m and bm[i] > 0), key=lambda i: -bm[i])
    # 3. vectors
    vec_rank, cos = [], {}
    if "vector" in channels and any(usable(it) for it, m in zip(items, mask) if m):
        qv = embed([query])
        if qv:
            for i, it in enumerate(items):
                if mask[i] and usable(it) and len(it["embedding"]) == len(qv[0]):
                    cos[i] = max(0.0, _cos(qv[0], it["embedding"]))
                    rel[i] = 0.5 * rel[i] + 0.5 * cos[i] if use_bm else cos[i]
            vec_rank = sorted((i for i in cos if cos[i] > 0), key=lambda i: -cos[i])[:100]
    # 1. structured SQL lookup
    sql = [(i, why) for i, why in structured_lookup(idx, query) if mask[i]] if "sql" in channels else []
    for i, _ in sql:
        rel[i] = max(rel[i], 0.9)
    # 4–5. fuse by Reciprocal Rank Fusion
    fused, via = {}, {}
    for name, ranking in (("sql", [i for i, _ in sql]), ("bm25", bm_rank), ("vector", vec_rank)):
        for r, i in enumerate(ranking):
            fused[i] = fused.get(i, 0.0) + 1.0 / (RRF_K + r + 1)
            via.setdefault(i, []).append(name)
    if node_id:
        for i in fused:
            if items[i]["node_id"] == node_id:
                fused[i] *= 1.25
    cands = sorted((i for i in range(len(items)) if mask[i] and rel[i] >= min_score
                    and (i in fused or len(channels) == 3)),
                   key=lambda i: (-fused.get(i, 0.0), -rel[i]))
    # dedupe: the same words twice (a repeated heading, the same example in two places)
    seen, unique = set(), []
    for i in cands:
        key_t = " ".join(TOKEN_RE.findall(items[i]["text"].split(": ", 1)[-1].casefold()))
        if key_t in seen:
            continue
        seen.add(key_t)
        unique.append(i)
    # 6. optional cross-encoder rerank of the best candidates
    reranked = None
    if RERANKER and unique:
        pool = unique[:max(20, k * 4)]
        sc = rerank(query, [items[i]["text"] for i in pool])
        if sc:
            order = sorted(range(len(pool)), key=lambda j: -sc[j])
            reranked = [(pool[j], sc[j]) for j in order]
            unique = [pool[j] for j in order] + unique[len(pool):]
            for i in pool:
                via.setdefault(i, []).append("reranker")
    hits = []
    for i in unique[:k]:  # 7. relevance already filtered (min_score)
        it = items[i]
        hits.append({"score": round(rel[i], 3), "rrf": round(fused.get(i, 0.0), 5), "via": via.get(i, []),
                     "text": it["text"], "chunk_id": it["id"], "node_id": it["node_id"],
                     "content_type": it["content_type"], "problem_id": it["problem_id"],
                     "source": {"document_id": it["document_id"], "filename": it["filename"], "page": it["page"]}})
    if trace is not None:
        def brief(i, score):
            it = items[i]
            return {"chunk_id": it["id"], "node_id": it["node_id"], "type": it["content_type"],
                    "score": round(score, 4), "page": it["page"], "file": it["filename"]}
        trace.update(bm25=[brief(i, bm[i]) for i in bm_rank[:10]], semantic=[brief(i, cos[i]) for i in vec_rank[:10]],
                     sql=[brief(i, 1.0) | {"why": why} for i, why in sql[:10]],
                     fused=[brief(i, fused.get(i, 0.0)) for i in unique[:10]],
                     reranked=[brief(i, s) for i, s in reranked[:10]] if reranked else None,
                     selected=[h["chunk_id"] for h in hits], status="ok" if hits else "empty",
                     latency_ms=int((time.monotonic() - t0) * 1000))
    return hits


def answer_nodes(db, curriculum_ids):
    """Ids of the "Answer Key" parts stored as nodes by older readings (curriculum/topic_parts.py)."""
    from .topic_parts import curriculum_parts
    out = set()
    for cid in curriculum_ids:
        owned, _ = curriculum_parts(db, cid)
        out |= {n.id for v in owned.values() for part, n in v if part == "answers"}
    return out


def cite(hits):
    return [h["source"] | {"chunk_id": h["chunk_id"]} for h in hits]
