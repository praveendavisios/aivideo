"""The processing log of one curriculum version: every stage of reading the files, with counts, timings and
problems, written to the server's terminal (logger "mabcat.ingest") and kept on the version
(CurriculumVersion.log) for the admin page.

The ten stages, in order:
  1 uploaded · 2 extracted · 3 structured · 4 chunks · 5 embeddings · 6 bm25 · 7 vectors · 8 retrieval_test
  9 awaiting_approval · 10 published
A stage is "done", "skipped" (with the reason, e.g. no embedding model), "warning" (done, with problems) or
"failed". Nothing is reported done that did not happen.
"""
import logging
import time

from ..db import utcnow

log = logging.getLogger("mabcat.ingest")
STAGES = ("uploaded", "extracted", "structured", "chunks", "embeddings", "bm25", "vectors", "retrieval_test",
          "awaiting_approval", "published")
LABELS = {"uploaded": "Uploaded", "extracted": "Document extracted", "structured": "Curriculum structured",
          "chunks": "Chunks created", "embeddings": "Embeddings generated", "bm25": "BM25 indexed",
          "vectors": "Vector indexed", "retrieval_test": "Retrieval tested", "awaiting_approval": "Awaiting approval",
          "published": "Published"}
LEVEL = {"done": logging.INFO, "skipped": logging.INFO, "running": logging.INFO, "warning": logging.WARNING,
         "failed": logging.ERROR}


class PipelineLog:
    def __init__(self, version, title):
        self.v, self.title = version, title
        self.entries = list(version.log or []) if version is not None else []
        self.t0 = time.monotonic()

    def add(self, stage, status, message, document=None, **counts):
        n = STAGES.index(stage) + 1
        where = f"{self.title} v{self.v.version if self.v is not None else '?'}" + (f" · {document}" if document else "")
        log.log(LEVEL.get(status, logging.INFO), "[%s] %d/10 %s — %s: %s%s", where, n, LABELS[stage], status.upper(),
                message, (" " + " ".join(f"{k}={v}" for k, v in counts.items())) if counts else "")
        e = {"at": utcnow().isoformat(timespec="seconds"), "n": n, "stage": stage, "status": status,
             "message": message, "document": document, "counts": counts or {}}
        self.entries.append(e)
        if self.v is not None:
            self.v.log = list(self.entries)  # a new list: the JSON column is saved
        return e


def append(db, cur, stage, status, message, **counts):
    """One entry on the curriculum's latest version (approval and publishing happen after reading)."""
    from sqlalchemy import select
    from ..models import CurriculumVersion
    v = db.scalar(select(CurriculumVersion).where(CurriculumVersion.curriculum_id == cur.id)
                  .order_by(CurriculumVersion.version.desc()))
    PipelineLog(v, cur.title).add(stage, status, message, **counts)


def stages(entries, live=None):
    """Each stage's latest state from a version's log: [{key, n, label, status, message, counts, documents}].
    live: {stage: (status, message)} that overrides (approval and publishing are read from the curriculum)."""
    out = []
    for i, key in enumerate(STAGES):
        mine = [e for e in entries or [] if e["stage"] == key]
        st = {"key": key, "n": i + 1, "label": LABELS[key], "status": "pending", "message": "", "counts": {},
              "documents": [{"document": e.get("document"), "status": e["status"], "message": e["message"]}
                            for e in mine if e.get("document")]}
        if mine:
            worst = next((s for s in ("failed", "warning", "running", "done", "skipped")
                          if any(e["status"] == s for e in mine)), mine[-1]["status"])
            last = mine[-1]
            st.update(status=worst if worst in ("failed", "warning") else last["status"], message=last["message"],
                      counts=last.get("counts") or {})
        if live and key in live:
            st["status"], st["message"] = live[key]
        out.append(st)
    return out
