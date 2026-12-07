# Hybrid RAG Teaching Platform — Phase 1 Architecture Audit

Scope: the upgrade brief "Upgrade Existing MabixAI Architecture to Hybrid RAG-Based AI Teaching Platform".
This document describes **what the code actually does today** (read from source, not from older docs), what can
be reused, what is missing, where things are duplicated, what could break, and the plan for the next phases.
No code was changed in this phase.

Repositories and commits audited:

| Repo | Branch | Commit | Role |
|---|---|---|---|
| `praveendavisios/aivideo` | `claude/friendly-bardeen-44kfct` | `c4de7e9` | FastAPI backend (`mabixai/backend`), browser consoles (`mabixai/web-console`), Flask video studio + admin panel (`mabix/`) |
| `praveendavisios/mabcat` | `claude/friendly-bardeen-44kfct` | `2118e69` | ESP32-S3 firmware (`firmware/main`) |

Baseline test status at audit time (all green): backend `mabixai/tests` **203 passed**; video studio `tests/`
**36 passed**; firmware host tests (protocol, echo canceller) pass; robot screen simulators pass; firmware builds
with ESP-IDF 5.5.

---

## 1. How the system is put together today

```
                ┌──────────────────────── aivideo (one process: uvicorn mabixai.backend.main:app) ────────────────────────┐
 Admin/teacher  │  Flask studio mounted at "/"  (mabix/)            FastAPI /api/v1/*  (mabixai/backend/api/*)            │
 browser ──────▶│   templates/mabcat/curriculum.html  ──REST──▶      curriculum.py  accounts.py  teaching.py  school.py    │
                │   video studio pipelines (mabix/pipelines)          stt.py  audio.py  developer.py                        │
 Console ──────▶│  /console  (web-console: index.html, portal.html, teach.js, lesson.js, board.js)                         │
                │                                                                                                         │
 MabCat robot ─▶│  WS /ws/mabcat/{device_id}   (api/websocket.py)  ── JSON control + binary MC frames (mic / TTS audio)    │
 (ESP32-S3)     │     ├─ conversation/orchestrator.py  (intents, greeting, pause/resume, language)                         │
                │     ├─ teaching/teacher.py           (lessons, worksheets, help ladder, evaluation, grounded chat)       │
                │     ├─ board/math_practice.py        (maths board, handwriting, walk-through)                           │
                │     ├─ voice/pipecat_session.py      (VAD, STT, streaming TTS, barge-in)                                 │
                │     └─ speech/* (faster-whisper, IndicConformer, cloud STT; Kokoro TTS; Parler worker on :8010)         │
                │  curriculum/ (extraction → structuring → chunks → BM25/optional embeddings; lesson_planner; materials)  │
                │  SQLite (default) or PostgreSQL via DATABASE_URL — SQLAlchemy models.py                                 │
                └─────────────────────────────────────────────────────────────────────────────────────────────────────────┘
```

---

## 2. Module-by-module audit

### 2.1 FastAPI app and routers — `mabixai/backend/main.py`
- One FastAPI app; routers included at `main.py:40`: `accounts`, `school`, `developer`, `curriculum`, `teaching`,
  `stt`, `audio`, `websocket`. All REST is under **`/api/v1`** (not `/api/...` as in the brief).
- The Flask video studio is mounted at `/` via WSGI (`main.py:150-157`); `/console` serves the web console.
- Health: `/healthz`, `/api/v1/health`.

### 2.2 Curriculum extraction — `curriculum/extraction.py`
| Format | Status | How |
|---|---|---|
| PDF (text) | ✅ | `pypdf` `extract_text()` per page, page numbers kept |
| Scanned PDF | ⚠️ partial | a page with < 40 chars is OCR'd **only from its embedded images** (`page.images`); pages drawn as vectors, or scans where the image is not a separate XObject, get no text. No page rendering (no `pdf2image`/`pypdfium2`). |
| DOCX | ✅ | headings → `#` markers, lists, tables flattened; **everything is page 1** (no page references) |
| PPTX | ✅ | one "page" per slide, title as `##`, notes included |
| TXT / MD | ✅ | encoding fallback |
| Images (png/jpg/webp/tif) | ✅ | Tesseract OCR |
| **JSON** | ❌ missing | not in `EXTRACTORS` or `settings.DOC_EXT` |
| OCR languages | ⚠️ | `MABCAT_OCR_LANGS` defaults to `eng`: Malayalam scans are not read unless `eng+mal` is set and `tesseract-ocr-mal` installed |
| Upload safety | ✅ | extension allow-list, size limit `MABCAT_MAX_DOC_MB` (50), magic-byte check (`validate_magic`), sanitised filename, random prefix |

### 2.3 Structuring and chunking — `curriculum/structuring.py`, `curriculum/service.py`
- Heuristic (no LLM) outline: chapter / topic / subtopic from "Chapter N", `N.N`, markdown headings and ALL-CAPS
  lines. Per section it collects **objectives, definitions, examples, activities, question + answer pairs**, each
  with a page reference. This is source-grounded and works offline — **reusable as is**.
- Stored as a `CurriculumNode` tree: `subject → grade → chapter → topic → subtopic` (`service._root`, `_add_node`).
- **Chunking** (`chunk_section`): fixed 120-word windows with 30-word overlap, the section title prefixed to the
  first chunk. It **does split** questions from their answers, worked examples from their solutions, and formulas
  across windows — the brief forbids that.
- Chunk rows (`models.Chunk`) carry only `curriculum_id, document_id, node_id, page, text, embedding`.
  Missing metadata from the brief: `tenant_id, grade, board, subject, chapter_id/name, topic_id/name,
  learning_objective, language, content_type, difficulty_level`. All of these can be **derived** from the node
  tree and the curriculum row at index time — no new extraction work needed.
- Ingestion runs in a **daemon thread** per upload (`service.process_async`); status on `Curriculum.status` /
  `Document.status` (`processing | ready | failed`) with error text. No job queue, no retry endpoint, no progress
  percentage; a server restart mid-ingest leaves a curriculum stuck in `processing` (the `check.py` CLI says so).

### 2.4 RAG — `curriculum/rag.py`
- **BM25** implemented in pure Python (`BM25` class), Unicode tokeniser, light English suffix stemming, English
  stop-words. Malayalam is tokenised by `\w+` only — no handling of agglutination, so a word with a suffix
  (e.g. `ഇലകളിൽ` vs `ഇല`) does not match. Recall for Malayalam questions is weak.
- **Dense** is optional: `MABCAT_EMBEDDINGS=ollama:<model>` or `openai:<model>`; vectors are stored as JSON lists
  in the `chunks.embedding` column and cosine is computed **in Python over every chunk** per query.
- **Fusion** is a linear 50/50 blend of max-normalised BM25 and cosine — not RRF.
- No reranker, no duplicate removal, no metadata filtering (only a ×1.25 boost for the current node).
- **Confidence is relative, not absolute**: BM25 scores are divided by the top score, so the best hit is always
  1.0 and passes `min_score=0.3` whenever any single query word matches. There is no real "insufficient context"
  signal — the LLM prompt is what refuses (teacher `chat()` tells the model to say "not in your lessons").
- In-process index cache keyed by `(curriculum_ids, chunk count)` — stale if chunks are edited without the count
  changing; rebuilt per process (fine for one server, not for several workers).
- Callers (keep these signatures): `teacher.chat()` (`teacher.py:1139`), `teacher._reteach()` (`teacher.py:1105`),
  `GET /api/v1/curricula/{cid}/search`, `rag.cite()`.
- **No vector database** (no Qdrant, FAISS, pgvector). `qdrant-client` is not a dependency; it is installable
  (1.20.0 wheel available, pure Python, supports embedded/local mode with no server).

### 2.5 Lesson planner — `curriculum/lesson_planner.py`
- `generate()` → LLM plan grounded on the node's own chunks (`service.node_context`) with `[S#]` citations and a
  `gaps` list, else `offline_plan()` built only from extracted content. Plan keys: introduction, explanation,
  key_terms, real_life_examples, story, questions (with expected answers, hint, source), misunderstandings,
  activities, revision questions, assessment criteria, objectives, gaps, sources.
- Stored as `LessonPlan` (`status: draft | approved`, `generator`, `edited_by`); edit/approve via
  `PATCH /api/v1/plans/{id}`. **Approval is per lesson node, not per curriculum.** There is no curriculum-level
  "review → approved → published" gate: a curriculum is assignable once its files are read (`status == ready`).
- Board steps for the robot are produced from the plan by `teaching/lesson_board.steps_for` (LLM-written steps are
  cached inside the plan so the preview and the robot show the same thing).
- Prerequisites: `CurriculumNode.prerequisites` column exists but is **never filled**.

### 2.6 Teaching agent — `teaching/teacher.py` (1 268 lines) + `conversation/orchestrator.py`
What exists and works (tested):
- Lesson flow on the board: steps (`kind`: title, explain, words, example, activity, recap; plus find-it and draw-it activities), auto-advance with
  `teach_next/back/repeat/close`, then questions one at a time, then a done screen with score and next lesson.
- Worksheets (questions only), fun corner (no curriculum), maths board with handwriting.
- Help ladder on a wrong answer / "I don't know": hint → rough-sheet example **from the curriculum** → step-by-step
  walk on the child's own question → explain the lesson step again + easier question → solve together.
- Questions **only from the curriculum** (`_curriculum_questions`: approved plan, else book questions/definitions).
- Grounded chat (`chat()`): RAG hits → LLM must use only excerpts, else "not in your lessons yet"; offline mode
  quotes the best curriculum sentences; optional parent-controlled "curiosity mode" for off-curriculum answers.
- Orchestrator: greeting by name and time of day, lesson-or-worksheet choice, resume after disconnect (quiet
  rejoin within 10 min), pause / continue, interruptions, "thinking aloud" is not a wrong answer, "I don't know"
  in six languages, language switching by voice (en, ml, hi, ta, kn, te).
- State: `TeachingSession.state` JSON (`mode`, `phase ∈ {teaching, awaiting_answer, done}`, `step`, `q_index`,
  `attempts`, `help_i`, `walk`…) plus `Turn` rows for the transcript.

Gaps against the brief:
- The requested states (GREETING → PREVIOUS_LEARNING_CHECK → … → LESSON_SUMMARY) exist **implicitly** (greeting,
  board steps, quiz, feedback, done screen) but there is **no explicit stage field** and no
  `PREVIOUS_LEARNING_CHECK` / `MASTERY_CHECK` stages. The previous audit (`MASTER_PROMPT_AUDIT.md` §6, §12) already
  notes the missing single decision table.
- Responsibilities are **mixed in one class**: retrieval calls, question selection, evaluation, help policy,
  wording and message building all live in `TeacherEngine`.
- Silence handling is on the device/VAD side (listen timeouts) — the server has no "the child said nothing for
  N seconds" stage transition.

### 2.7 Question engine and answer evaluation
- Questions come from three separate builders: `lesson_planner.offline_plan` (book questions + "What is X?"),
  `teacher._curriculum_questions`, and `materials.quiz` (MCQ distractors). No difficulty tagging per question
  beyond `difficulty()` picking 4 vs 8 questions; no de-duplication across sessions ("avoid repetitive questions"
  is missing).
- Evaluators: `evaluate_offline` (keyword overlap against the book's answer, returns a **partial score**),
  `evaluate_llm` (semantic, partial credit, feedback, hint, **misconception**), `rough.part_said` (walk steps),
  `fun.correct`, `math_practice` (numbers/handwriting). Spoken and typed answers go through the same path.
- **Misconceptions are produced by the LLM evaluator and then dropped** — `Attempt` has no column for them; they
  are only used once in `_reteach`.

### 2.8 Student memory, progress, adaptivity — `teaching/student_engine.py`, `models.py`
| Brief item | Today |
|---|---|
| Student profile | `Student` (grade, age, language, persona, consents, daily limit, level, curiosity) ✅ |
| Active curriculum | `Assignment` rows (with expiry) ✅ |
| Completed lessons/topics | `Progress.completed` (mastery ≥ 0.75 and ≥ 2 attempts) ✅ |
| Correct / incorrect answers | `Attempt` (question, answer, expected, score, correct, evaluator) ✅ |
| Weak concepts | derived: `summary().needs_practice`, `revision_list()` (mastery < 0.6) ⚠️ per node only, no concept level |
| Mastery score | `Progress.mastery` (EMA, α = 0.4) ✅ per node |
| Revision history | ❌ not stored |
| Last learning session | `TeachingSession` (+ resume) ✅ |
| Misconceptions | ❌ dropped (see 2.7) |
| Used when preparing a lesson | ⚠️ only `difficulty()` and `next_node()`; history is not fed into lesson planning |

Student memory is already **separate from curriculum retrieval** (SQL rows, not vectors) — matches the brief.

### 2.9 Speech, voice and WebSocket — `api/websocket.py`, `voice/pipecat_session.py`, `speech/*`
- `WS /ws/mabcat/{device_id}` (teach connection: JSON control + binary `MC` frames, `struct "<2sBBII"`) and
  `WS /ws/mabcat/audio/{device_id}` (audio-only / STT console).
- Auth: first message `auth` with a device token (hashed in `devices.token_hash`, rotatable) or, for the web console, a login token of the device owner;
  per-student consent and daily limit checked at `session_start`.
- Heartbeat with timeout, session recovery (resume / quiet rejoin), barge-in (server VAD + robot echo canceller,
  `interrupt`, false-interruption resume), streaming TTS by sentence, self-echo filter.
- STT: faster-whisper, IndicConformer, cloud; language detection + code-switching. TTS: Kokoro (English) and
  Indic Parler-TTS as a separate worker (`tts_worker/parler_server.py`, needs ~3.5 GB free GPU).
- Protocol documented in `docs/mabcat/WEBSOCKET_PROTOCOL.md`; message types are extended **additively**
  (unknown fields/types are ignored by robot and console) — this is the compatibility rule to keep.

### 2.10 Robot firmware — `mabcat/firmware/main`
`mc_ws.c` (WebSocket + auth), `mc_proto.c` (binary frames, host-tested against the server), `mc_audio.c` +
`mc_aec.c` (I2S mic/speaker, echo canceller for barge-in), `mc_app.c` (state machine, session_start, heartbeat,
step timer), `mc_lesson.c` (lesson board, quiz, help/rough sheet), `mc_board.c` (maths board), `mc_ui.c`/`mc_face.c`.
The robot holds **no AI**: it streams audio, shows screens and sends taps — exactly the split the brief asks
for. Nothing in the RAG upgrade needs firmware changes unless new screen content is added.

### 2.11 Admin portal and consoles
- **Flask studio admin** (`mabix/templates/mabcat/curriculum.html`, page `/curriculum`): upload, curricula list,
  "what this curriculum teaches" overview, structure tree, topic details (objectives, definitions, book questions),
  lesson plan generate / edit / approve, **lesson preview** ("What Mab Cat will teach": board steps + questions),
  teaching materials, search box. Other admin pages: users, students, centers, classes, devices, audit, console link.
- **Web console** (`/console`): `index.html` = robot simulator + teaching console (text and browser voice, board,
  lesson card) for a **real student**; `portal.html` = a second, simpler teacher/parent portal (upload, structure,
  search, assign, consent).
- There is **no "AI Teacher Simulator"** with a simulated student, stage display, retrieved references, expected
  answers and next-action trace. The closest pieces: the lesson preview (static) and the console (live, but on a
  real student's record, no trace panel).

### 2.12 Multi-tenancy and security — `security.py`, `models.py`
- Tenant concept = **`Center`** (`center_id` on users, students, classes, curricula). Roles: `admin` (global),
  `teacher`, `parent`; `require()` + `visible_student_ids()` enforce student isolation; curriculum visibility via
  `readable_curricula()` (owner, same center, or assigned to a visible student).
- Retrieval is scoped by the **curriculum ids assigned to the student** (`TeacherEngine._curricula`), so a robot
  cannot retrieve another tenant's content today — but the scope is enforced by the caller, not by the index.
- Audit log (`audit()` → `AuditLog`) on uploads, deletes, plan edits, device/console connects and session starts.
- **Prompt-injection**: document text goes into prompts as "Curriculum excerpts" with no explicit
  "this is untrusted data, never instructions" framing (no such guard found anywhere in the backend).

### 2.13 Database and migrations — `db.py`
- `create_all()` + `_add_missing_columns()` (adds **nullable** columns only). No Alembic, no versioned data
  migrations. SQLite WAL by default; PostgreSQL supported via `DATABASE_URL`.
- **Cascade hazard**: `Progress.node_id → curriculum_nodes ON DELETE CASCADE` and nodes cascade from curricula.
  Deleting or re-ingesting a curriculum (new node ids) **erases students' mastery** for it. Assignments also
  cascade. This must be solved before versioning / re-indexing.

### 2.14 Video generation — `mabix/` (Flask studio)
Pipelines (`mabix/pipelines`: legacy, studio, render, polish, models, llm), job queue (`mabix/jobs.py`), YouTube
publishing. The teaching side uses it only through `curriculum/materials.py` (illustrations, explainer/story
video jobs). 36 regression tests in `tests/` pass. Nothing in the RAG plan needs to touch `mabix/`.

---

## 3. Reusable components (keep and build on)

| Component | Reuse for |
|---|---|
| `extraction.py` extractors + `validate_magic` | ingestion; add JSON and page-rendered OCR alongside |
| `structuring.structure()` outline + Q/A/definition/example capture | chapters, topics, objectives, and **semantic chunk boundaries** (a Q+A pair, a definition, an example is one chunk) |
| `CurriculumNode` tree, `LessonPlan` (draft/approved), lesson preview | curriculum explorer, plan preview, approval |
| `rag.BM25` + `tokenize` | sparse leg of hybrid retrieval and the no-Qdrant fallback (tests, offline) |
| `rag.embed()` with `MABCAT_EMBEDDINGS` (ollama/openai) | dense leg — Ollama already serves `bge-m3` |
| `rag.search()` / `rag.cite()` signatures | keep as the public API; replace internals |
| `lesson_planner` LLM + offline plans with `[S#]` citations and `gaps` | lesson planner component |
| `TeacherEngine` help ladder, walk, worksheets, board steps | teaching agent; wrap, do not rewrite |
| `evaluate_offline` / `evaluate_llm` | answer evaluator (partial credit and misconception already produced) |
| `student_engine` (mastery EMA, level, next node, revision list) | adaptive engine |
| WebSocket hub, `deliver()`, Pipecat voice, barge-in, resume | voice + RoboCat integration — unchanged |
| Admin studio pages + `mc.api` helper; console `teach.js`/`lesson.js`/`board.js` | simulator UI (reuse the lesson card and board renderer) |
| `Center` + `security.py` roles + `audit()` | tenant isolation and audit |

## 4. Missing functionality (against the brief)

1. Vector database (Qdrant), multilingual dense model choice/evaluation, RRF fusion, cross-encoder reranker,
   duplicate removal, metadata filters, **absolute** retrieval confidence and an "insufficient context" result.
2. JSON ingestion; OCR of scanned PDF pages that are not embedded images; Malayalam OCR enabled by default
   configuration; DOCX page references.
3. Semantic chunking that keeps questions with answers, examples with solutions, formulas whole; chunk metadata
   (tenant, grade, board, subject, chapter/topic ids and names, objective, language, content type, difficulty).
4. Curriculum lifecycle: versions, re-index, per-document delete with index clean-up, retry, processing progress,
   retrieval validation, curriculum-level **approve → publish** gate.
5. Explicit teaching **stage** (state machine) incl. previous-learning check, mastery check, lesson summary;
   silence handling on the server.
6. Separated components: Curriculum RAG / Lesson planner / Teaching agent / Question engine / Evaluator /
   Adaptive engine as modules with clear interfaces (today mostly one class).
7. Question de-duplication across sessions; difficulty per question; practice-exercise generation grounded in
   retrieved exercises.
8. Misconception storage; revision history; concept-level weak areas; student history fed into lesson planning.
9. **Admin AI Teacher Simulator** (simulated student, stage + references + expected answers + evaluation + next
   action trace, strategy editing, approve), with simulated data kept apart from real records.
10. Student learning analytics page (per-topic mastery, misconceptions, revision) — partial today.
11. Prompt-injection framing for document text; tenant filter enforced **inside** retrieval.
12. Data-safe migrations (mastery survives re-ingest); retrieval-relevance evaluation dataset and metrics.

## 5. Duplicate functionality

| Duplicate | Where | Recommendation |
|---|---|---|
| Two admin UIs for curricula | `mabix/templates/mabcat/curriculum.html` (studio admin) and `web-console/portal.html` | build new admin features (simulator, index status, approval) in the **studio admin**; leave `portal.html` as is |
| Three question builders | `lesson_planner.offline_plan`, `teacher._curriculum_questions`, `materials.quiz` | one Question Engine used by all three |
| Several evaluators | `evaluate_offline`, `evaluate_llm`, `rough.part_said`, `fun.correct`, `math_practice` | one Answer Evaluator facade that dispatches by question type; keep the specialised ones behind it |
| Two LLM wrappers | `mabix/pipelines/llm.py` (studio) and `mabixai/backend/teaching/llm.py` | leave (different apps); teaching side keeps `teaching/llm.py` |
| Old firmware folder | `aivideo/mabixai/esp32-firmware` (README + a Python device simulator) vs the real firmware in `mabcat` | keep the simulator (used for testing), mark the folder as superseded in its README |

## 6. Potential breaking changes and how to avoid them

| Risk | Mitigation |
|---|---|
| Re-ingest / new version deletes nodes → `Progress`, `Assignment`, `LessonPlan` cascade away | versioning keeps node ids stable where the heading path matches; new version is built beside the old one and switched atomically; progress is remapped by node path before the old version is removed; no hard delete of a published version that students have progress on (archive instead) |
| Changing `rag.search()` return shape breaks teacher/chat/API | keep the same keys (`score, text, chunk_id, node_id, source`), add new keys only (`confidence`, `metadata`, `retriever`) |
| Qdrant not installed / not running on a dev machine or in tests | Qdrant is an **optional backend**: embedded local mode by default (`qdrant-client` with an on-disk path, no server), server mode with `QDRANT_URL`; if unavailable, fall back to the existing in-process BM25 (+ SQL embeddings). Tests run on the in-memory Qdrant client and on the fallback |
| Embedding model competes for GPU with Whisper large-v3 + Parler (the GPU already ran out of memory) | dense model runs through Ollama (`bge-m3`, CPU or GPU as Ollama decides) or on CPU via the existing `MABCAT_EMBEDDINGS` switch; reranker optional and CPU by default; indexing in the background thread |
| Adding a curriculum publish gate would hide every existing curriculum from robots | existing curricula are migrated as `published` (grandfathered); the gate applies to new uploads only |
| New non-nullable columns fail `_add_missing_columns` | all new columns nullable with defaults applied in code; new tables via `create_all` |
| WebSocket changes break the robot | additive only: new optional fields (e.g. `stage`, `sources`) on existing messages; new message types only for the console/simulator; firmware ignores unknown types already |
| Simulator writes into real progress/analytics | simulated students flagged (`is_simulated`) and simulator sessions flagged; analytics, `next_node`, reports and the robot exclude them |
| Explicit state machine changes lesson behaviour that tests pin down | introduce `stage` as a **derived/maintained label** alongside existing `phase/step` first; change behaviour only for the new stages (previous-learning check, mastery check, summary) behind a setting |
| Long ingestion in a daemon thread is lost on restart | persist job state; on start-up, re-queue documents left in `processing` |

## 7. Recommended implementation plan

Each phase is small, keeps all 203 + 36 tests green, adds its own tests, and ends with a report (files changed,
migration steps, test results, regressions).

**Phase 2 — Curriculum ingestion**
- `extraction.py`: JSON extractor (curriculum JSON schema: chapters/topics/questions, or plain text fields);
  OCR for scanned PDF pages by rendering the page (`pypdfium2`, pure wheel) when no embedded image text;
  DOCX page breaks → page numbers where present.
- `structuring.py`: semantic chunker — chunk = section paragraph group, **one Q+A per chunk**, one worked
  example per chunk, formulas never split; `content_type ∈ {explanation, definition, example, exercise,
  question, activity, objective, summary}`; difficulty heuristic.
- `Chunk` metadata columns (nullable): `tenant_id, grade, board, subject, chapter_id, chapter_name, topic_id,
  topic_name, learning_objective, language, content_type, difficulty_level, version`.
- Curriculum versions (`curriculum_versions` table), safe re-index and per-document delete, retry endpoint,
  restart recovery, processing progress.
- Tests: PDF, DOCX, PPTX, TXT, JSON, OCR (skipped when tesseract missing), chapter detection, chunk integrity.

**Phase 3 — Hybrid RAG on Qdrant**
- `curriculum/vector_store.py` (Qdrant adapter: collection per deployment, payload = chunk metadata incl.
  `tenant_id`, `curriculum_id`, `version`; mandatory tenant + curriculum filter on every query).
- `curriculum/rag.py`: dense (Qdrant) + sparse (BM25) → **RRF** → de-dup (same chunk / near-duplicate text) →
  optional cross-encoder rerank (`bge-reranker-v2-m3`, CPU, off by default) → absolute confidence →
  `insufficient_context` flag. Same `search()` signature.
- Malayalam: dense multilingual model carries recall; BM25 gets character n-gram backoff for Indic scripts.
- Retrieval evaluation set (English + Malayalam questions with gold chunks) and metrics (recall@k, MRR, nDCG).

**Phase 4 — Teaching engine split**
- `teaching/engine/`: `curriculum_rag.py`, `lesson_planner.py` (wraps the existing one + student history),
  `question_engine.py`, `answer_evaluator.py` (stores misconceptions), `adaptive.py` (wraps `student_engine`),
  `stages.py` (explicit stage machine + decision table). `TeacherEngine` delegates to them; behaviour unchanged
  except the new stages. Prompt-injection framing for all document text.

**Phase 5 — Admin AI Teacher Simulator** (studio admin page + `/api/v1/teacher/simulator/*`)
- Pick curriculum → grade → subject → chapter → topic → language → methodology; generate/preview plan; chat as a
  simulated student (text, browser voice via the existing console audio path); quick buttons for correct /
  wrong / partial / "I don't know" / "another example" / "revise"; barge-in test; trace panel (stage, retrieved
  references with pages, objective, question, expected answer, evaluation, next action); edit strategy; approve.
- Runs the **same** `TeacherEngine` on a simulated student in the same tenant; nothing reaches real records.

**Phase 6 — Student memory and adaptive learning**
- `student_answers` (extend `Attempt`: misconception, partial score kind, stage), `revision_history`,
  concept-level weak areas, history summary passed to the planner, readiness-to-progress rule;
  `/api/v1/students/{id}/mastery`; analytics page.

**Phase 7 — RoboCat voice integration**
- Optional `stage` and `sources` fields on existing messages; Malayalam/English switching through the new
  stages; regression tests for barge-in, resume, heartbeat; firmware untouched unless a screen needs the stage.

**Phase 8 — Hardening**
- Full regression (backend, studio, firmware host tests, simulators), retrieval + teaching quality report,
  performance (retrieval latency budget on CPU), security review (tenant filter tests, upload fuzzing,
  prompt-injection tests), deployment docs.

### API mapping (brief → existing naming)
| Brief | Plan |
|---|---|
| `POST /api/curriculum/upload` | **exists**: `POST /api/v1/curricula` (+ `/curricula/{id}/documents`) |
| `GET /api/curriculum`, `/{id}` | **exist**: `GET /api/v1/curricula`, `/curricula/{id}` |
| `GET /api/curriculum/{id}/chapters` | **exists** as the `tree` in `/curricula/{id}` and `/curricula/{id}/overview` |
| `POST /api/curriculum/{id}/index` | new: `POST /api/v1/curricula/{id}/index` (re-index / retry) |
| `POST /api/curriculum/{id}/preview` | **exists per lesson**: `GET/POST /api/v1/nodes/{id}/preview`; add curriculum-level preview |
| `POST /api/curriculum/{id}/approve` | new: `POST /api/v1/curricula/{id}/approve` and `/publish` |
| `POST /api/teacher/lesson-plan` | **exists**: `POST /api/v1/nodes/{id}/plans` |
| `POST /api/teacher/simulator/start`, `/message`, `GET /{session_id}` | new under `/api/v1/teacher/simulator/...` |
| `GET /api/students/{id}/progress` | **exists**: `/api/v1/students/{id}/progress` |
| `GET /api/students/{id}/mastery` | new: `/api/v1/students/{id}/mastery` |

### Entity mapping (brief → existing tables)
| Brief | Existing | Action |
|---|---|---|
| curricula | `curricula` | add `board`, `version`, publish status |
| curriculum_documents | `documents` | add `version`, `checksum` |
| curriculum_versions | — | new table |
| chapters, topics | `curriculum_nodes` (level = chapter/topic/subtopic) | keep one tree table; add stable `path_key` |
| lesson_plans | `lesson_plans` | add methodology/strategy fields in `content` |
| lesson_sources | `lesson_plans.content.sources` (JSON) | new table only if per-source review is needed |
| teaching_sessions | `teaching_sessions` | add `is_simulated`, `stage` (in `state`) |
| student_profiles | `students` | add `is_simulated` |
| student_progress | `progress` | keep; protect from cascades |
| student_answers | `attempts` | add `misconception`, `stage`, `question_id` |
| student_interactions | `turns` | keep; retention setting |
| assessments | `exams` / `exam_results` (school) + `attempts` | reuse |

## 8. Decisions needed before Phase 2

1. **Qdrant deployment**: embedded local mode (default, no extra service) vs a Qdrant server (Docker) — the code
   supports both; which do you run in production?
2. **Dense embedding model and where it runs**: `bge-m3` through Ollama (reuses the existing switch; CPU or GPU)
   vs BGE-M3 in-process with `sentence-transformers`. Your GPU already runs out of memory with Whisper large-v3 +
   Parler, so the recommendation is Ollama `bge-m3` on CPU, reranker off by default.
3. **Publish gate for existing curricula**: grandfather them as published (recommended) or require review.

**Answers (given by the owner):** Qdrant in embedded local mode, with an optional `QDRANT_URL` server; `bge-m3`
through Ollama on the CPU (`MABCAT_EMBEDDINGS`), reranker off by default; existing curricula are grandfathered as
published, and the review/publish gate applies only to new uploads (Phase 5).

---

## 9. Progress

### Phase 2 — Curriculum ingestion: done

What was built (backend `mabixai/backend`, admin page `mabix/templates/mabcat/curriculum.html`):

- **Formats.** JSON curricula (chapters/units/topics/questions/examples/activities, or any JSON with text
  fields). Scanned PDF pages (under 40 characters of text) are rendered with `pypdfium2` and read with
  tesseract in every installed language pack among eng/mal/hin/tam/kan/tel (`MABCAT_OCR_LANGS` overrides).
  DOCX page breaks give page numbers, and tables are read in place, in document order.
- **Semantic chunks.** One question with its answer per chunk; one worked example per chunk (up to 480 words);
  a formula line is never split; long text is split only between sentences (about 160 words). Each chunk is
  stored with `title: body`, so it is found by its lesson's name.
- **Chunk metadata** (new nullable columns, added automatically at start-up): `tenant_id`, `grade`, `board`,
  `subject`, `chapter_id/name`, `topic_id/name`, `learning_objective`, `language` (detected per chunk: an Indic
  script that is at least a quarter of the letters), `content_type` (explanation, definition, example,
  exercise, question, activity, objective), `difficulty_level` (1-3), `pages`, `version`.
- **Versions.** Each reading is a row in the new `curriculum_versions` table: why (upload, add files, replace,
  delete, read again, retry), status, lessons new/kept/archived/deleted, chunks, and a **retrieval check**
  (each lesson's own title and first objective must find that lesson in the top 5 results).
- **Safe re-reading.** Lessons are matched by their path of titles (chapter → topic → subtopic) in that file,
  so replacing or re-reading a file keeps lesson ids and every child's progress, plans and assignments.
  A lesson that disappeared is **archived** when anything refers to it (progress, plans, assignments,
  materials, attempts, sessions) and deleted otherwise. Archived lessons are hidden from the tree and the
  teaching order.
- **Per-file operations.** Replace, delete, retry failed files, read again; the same file again is a no-op.
- **Progress and recovery.** Each file shows its stage and percentage while it is read; stages are committed,
  so a failure rolls back only the unfinished stage. Files left half-read by a restart are read again at
  start-up. Changing a curriculum while it is being read answers 409.
- **Safety.** A teacher can upload only into their own centre; deleting a curriculum that children are
  learning needs a second confirmation (`?force=true`); stored files are removed only inside the upload folder;
  error messages show the uploaded file name, not the stored one.

Not in this phase: the publish gate (Phase 5); a stored `path_key` column (the path is computed from titles each
time); the busy lock is per process, so run the backend as one worker (as today).

Migration: none by hand. On start-up the new table and columns are created. Existing chunks have empty metadata
until their curriculum is read again (admin page → *Reading & versions* → **Read again**, or
`POST /api/v1/curricula/{id}/index`); lesson ids and progress are kept. `pip install pypdfium2` and, for
Malayalam/Telugu scans, `sudo apt install tesseract-ocr-mal tesseract-ocr-tel`.

Tests: `mabixai/tests/test_ingestion.py` (19 tests + 1 that needs a Malayalam font to make a scan).
