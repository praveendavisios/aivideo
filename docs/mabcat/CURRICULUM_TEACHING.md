# Curriculum-driven teaching: structured topics, hybrid retrieval, maths marking

> The curriculum decides **what** Mab Cat teaches. The AI decides **how** to explain it. The student decides the pace.

This document covers the work done for three requests together: the curriculum dashboard redesign, the
"curriculum-driven AI teacher" requirement and the "structured-first hybrid RAG" specification. The existing
application was changed in place: no new app, no second database, and no change to the STT, TTS or WebSocket
architecture. The existing APIs, IDs and children's progress are kept.

Code: `mabixai/backend/curriculum/topic_parts.py`, `mabixai/backend/api/topics.py`,
`mabixai/backend/teaching/math_eval.py`, and changes in `structuring.py`, `service.py`, `rag.py`, `teacher.py`,
`api/curriculum.py`, `mabix/templates/mabcat/curriculum.html`, `mabixai/web-console/teach.js`.
Tests: `mabixai/tests/test_topics.py` (40 tests).

## 1. How it fits together

```
 upload (PDF/DOCX/PPTX/TXT/images)
   │  service.index_document: checksum, version, stages queued → extracting → structuring → chunking → embedding → done
   ▼
 structuring.structure ── topic_parts.heading() ──► each TOPIC keeps its parts on CurriculumNode.parts:
   │                                                objective, explanation, procedure, examples, practice,
   │                                                answers (answer key), assessment, standards
   ▼
 SQL (authority)                                  Chunks (retrieval)
   curricula, curriculum_nodes (+parts)             text + tenant, grade, subject, chapter, topic,
   problems derived with stable IDs:                content_type (answer_key kept apart), version,
     {topic_id}:p{n} practice                       embedding + embedding_model
     {topic_id}:a{n} assessment
     {topic_id}:q{n} the book's own questions
   │                                                │
   ├──► api/topics.py: dashboard, topic view, practice attempts, extraction report (found vs expected)
   │      answers only for admin / teacher / the curriculum's owner (can_see_answers, on the server)
   │
   └──► teacher.py (orchestrator): Chapter → Topic → objective → procedure → examples → practice
          → topic assessment → chapter assessment; problems from the topic first; re-teaching searches
          only this topic (rag.search only_nodes, student=True: never answer-key chunks)
          answers marked by math_eval (deterministic) before any language model
```

## 2. Phase by phase

Each phase: what existed, what changed, why, files, tests, what remains.

### Phase 1 — Inspection

**Existed.** FastAPI backend (`mabixai/backend`), SQLite/Postgres through SQLAlchemy, curriculum upload with a
reading pipeline (`curriculum/service.py`: file checksum, versions, per-file stages, failed-only retry, rollback of a
half-read file), structuring into chapter → topic → subtopic nodes (`structuring.py`), chunks with retrieval metadata
(tenant, grade, subject, chapter, topic, content type, version), BM25 search plus optional embeddings
(`MABCAT_EMBEDDINGS`), lesson plans, a review workflow (UPLOADED → … → PUBLISHED), mastery with six statuses, the
teaching orchestrator with explicit stages (`teaching/stages.py`), and the admin page listing every heading as a lesson.

**Found.** Headings such as "Learning Objective", "Practice Problems", "Answer Key" became lessons of their own, so a
maths book showed four to eight "lessons" per real topic; the robot then taught "Answer Key" as a lesson. Practice
problems were not tied to their answers. Answers were visible to anyone who could open a curriculum, and the child's
retrieval could return answer-key text.

### Phase 2 — Structured extraction

**Changed.** `topic_parts.heading()` recognises part headings (objective, teaching explanation, procedure, worked
examples, practice/exercises/homework, answer key/solutions, topic/chapter assessment/test/quiz/review, standards),
with or without numbering, Markdown hashes, "for Topic 2.1" tails, in DOCX headings or as plain bold PDF lines.
`structuring.structure()` keeps their lines on the topic (`CurriculumNode.parts`) instead of creating nodes.
"Topic 1.2: …" is read as a topic. `items()` reads numbered problems (with "Answer: x" lines and bullets attached),
`answer_key()` matches answers to problem numbers ("1. 247", "1. 246 2. 300", "Practice"/"Assessment" sections),
`split_answer()` separates the answer from its explanation, `standards()` reads codes such as 2.NBT.A.2.

**Old readings.** Curricula read before this change still have part nodes. `topic_parts.part_nodes()` folds them into
their topic (or chapter, for a chapter assessment) when read, so existing data, IDs and progress stay and no
re-reading is needed. Plain-text PDF headings that the old reader missed are only found by reading the file again.

**Files.** `curriculum/topic_parts.py` (new), `curriculum/structuring.py`, `curriculum/service.py`, `models.py`.
**Tests.** Hierarchy from DOCX, PDF and TXT; old part nodes folded; problem and answer parsing.

### Phase 3 — SQL as the authority for problems and answers

**Changed.** Problems and answers come from SQL only (the topic's `parts`), never from the vector index.
`topic_parts.problems()` gives each problem `problem_id`, `curriculum_id`, `chapter_id`, `topic_id`, `kind`, `n`, the
original `text`, `expected_answer`, `explanation` (teacher-only), `difficulty`, and `source` (file, page). IDs are stable:
they are built from the topic's ID (kept across re-readings when titles stay the same) and the problem's number in the
book.

**Not done.** There is no separate `problems` table; problems are derived from the topic's stored parts with the
stable IDs above. A separate table would add a second copy to keep in step; it can be added later without changing
any API.

### Phase 4 — Vector metadata and hybrid retrieval

**Existed.** Chunk metadata and BM25 + embedding scoring.

**Changed.** `rag.search(…, only_nodes=, student=)`: `only_nodes` limits results to the topic being taught;
`student=True` (everything a child hears or the language model sees while talking to a child) drops answer-key chunks
(`content_type = "answer_key"`) and old "Answer Key" part nodes. Filtered chunks score −1 and never reach the top.
Retrieval only ever runs over curricula the child is assigned (only published ones can be assigned), so the
curriculum ID also fixes grade, subject and tenant; only the live version's chunks exist.

**Embedding model tracking.** `Chunk.embedding_model` records what made each vector. A vector made by another model
than the current `MABCAT_EMBEDDINGS` is not compared with the query (the chunk is still found by its words), and the
extraction report shows the models in use and warns about vectors to remake. Vectors from before this change count as
the current model's.

**Files.** `curriculum/rag.py`, `curriculum/service.py`, `models.py`, `api/topics.py`.
**Tests.** Child retrieval excludes the answer key; `only_nodes`; vectors from another model are not compared (the
test fails when the guard is removed).

### Phase 5 — Teaching orchestrator

**Existed.** Stages GREETING, LESSON_SELECTION, LOADING_CURRICULUM, EXPLAINING_CONCEPT, ASKING_QUESTION,
WAITING_FOR_STUDENT, PROCESSING_STUDENT_INPUT, EVALUATING_ANSWER, RE_EXPLAINING, GUIDED_PRACTICE,
CONFIRMING_UNDERSTANDING, ADVANCING_STEP, LESSON_COMPLETED, INTERRUPTED, PAUSED, with allowed transitions
(`teaching/stages.py`). These names were kept; they differ from the names in the specification but cover the same
states.

**Changed.**
- Order: the approved order of chapters and topics (`service.leaf_nodes_in_order`), part nodes left out, and each
  chapter's own assessment taught after its topics.
- Problems: the topic's own practice problems first, then (approved plan only) the teacher's extra questions, then the
  topic assessment. Generated questions are used only when the topic has none of its own (and then only the plan's,
  made from that topic's text). At difficulty 1, the first four practice problems and all assessment questions.
- A chapter with topics starts as a worksheet of its own assessment.
- Re-teaching after a wrong answer searches only this topic's chunks, never other topics or answer keys.
- Every `quiz_question` carries `problem_id`, `part`, `topic_id`, `chapter_id`, `curriculum_id`; never the answer.

**Files.** `teaching/teacher.py`, `curriculum/service.py`. **Tests.** WebSocket lesson asks the book's own problems in
order with their IDs, the answer is never sent before the child tries, and "two hundred forty-seven" is marked right by
the maths checker.

### Phase 6 — Deterministic maths evaluator

`teaching/math_eval.check(answer, expected, question)` marks numbers (digits, words up to thousands, Indian-script
digits, "7 tens 7 ones", "35 + 42 = 77"), lists in order, money ("125 cents" = "$1.25"), time ("half past three" =
"3:30"), comparisons ("greater than" = ">"), and fractions ("2/4" = "1/2"). With no expected answer it solves a single
sum in the question. It returns `None` for anything it cannot judge (words such as "a triangle"), and only then is the
usual marking (offline rules, then the language model) used. `consistent()` checks an answer key against its own sum.

**Tests.** 23 parametrised cases plus the "leave words to the usual marking" case.

### Phase 7 — Answer key security

Decided on the server by `api/topics.can_see_answers()`: admins, teachers, and the curriculum's own owner. Everyone
else (other parents, the child's screen, the robot) gets no `expected_answer`, `explanation`, `answer`, `answers` or
`solution` from: the topic view, node detail, lesson preview, search, materials, plans and the extraction report
(issues that quote an answer are removed). Practice attempts return only right/wrong, the score and the new status.
Retrieval for a child never returns answer-key chunks. Answers are never put in a `quiz_question`.

**Tests.** A parent sees no answers in the topic view or preview; the admin does; child retrieval has no answer key.

### Phase 8 — Ingestion, validation and the publish gate

**Existed.** Jobs per file with stages and progress, SHA-256 checksums (the same file again answers
`{"unchanged": true}`), versions with lessons new/kept/archived/deleted, rollback of a failed reading, and the
retrieval check after each reading.

**Changed.** `GET /curricula/{id}/report`: counts found (chapters, topics, practice problems and how many have an
answer, assessment questions, topics with an objective, procedure and standards, chapter assessments), against
`expected_counts` set by the teacher; chunks, vectors and embedding models; the retrieval check; the pipeline stages
(the indexing stage says "Keyword index complete (no embedding model)" when there are no vectors, never a false
"vector indexing complete"); and every issue. **Errors** (count mismatches, a problem number twice, an answer key that
disagrees with its own sum) block approving and publishing (409 with the reasons; "Approve all" skips such curricula
and says why). **Warnings** (no objective, no procedure, missing answers, stale vectors) do not. Nothing is corrected
automatically.

### Phase 9 — Dashboard

`Courses & curricula` (admin panel, `mabix/templates/mabcat/curriculum.html`):
- A short list of curricula: title, grade · subject · language, review state.
- The open curriculum: title, chapter and topic counts, overall progress (all assigned children or one child).
- Chapters as an accordion; each topic with its state chip: **Not started**, **In progress**, **Completed**,
  **Mastered**. Opening or playing a lesson is never mastery: the state comes from the mastery rules (answers).
- A topic: Learning objective, Explanation, Procedure, Worked examples, Practice problems (count, numbered, original
  wording, a child's tries), Answer key (teachers only), Assessment, Standards. With a child selected, an answer box
  under each practice problem marks it without showing the answer.
- `Manage` holds the extraction report (stages, counts, issues, the expected-counts form), review, files and versions,
  search and lesson previews. `Edit` opens the existing chapter explorer.
- Works on phones (checked at 390 px wide: no sideways scrolling).

### Phase 10 — The child's screen

`lesson_update` carries `where`: `{curriculum, chapter, topic, objective}`. The teaching console shows
"Curriculum › Chapter › Topic", the objective, and "Practice problem 3 of 20" / "Assessment 1 of 3" with each
question. The robot firmware is unchanged (it ignores the new fields).

## 3. Schema changes

Two nullable columns, added automatically at start-up by `db._add_missing_columns` (no migration step):

| Table | Column | Type | Meaning |
|---|---|---|---|
| `curriculum_nodes` | `parts` | JSON | a topic's parts: `{"objective": [{page, text}], "practice": [...], "answers": [...], ...}` |
| `curricula` | `expected_counts` | JSON | `{chapters, topics, practice_per_topic}` set by the teacher |
| `chunks` | `embedding_model` | VARCHAR(100) | the `MABCAT_EMBEDDINGS` value that made the vector |

## 4. API

See [API.md](API.md) (Topics row) and [WEBSOCKET_PROTOCOL.md](WEBSOCKET_PROTOCOL.md) (`quiz_question`,
`lesson_update`). New: `GET /curricula/{id}/dashboard`, `GET /nodes/{id}/topic`, `POST /nodes/{id}/practice/attempt`,
`GET /curricula/{id}/report`; `PUT /curricula/{id}/settings` takes `expected_counts`. Nothing was removed.

## 5. Acceptance test: a US Grade 2 maths book (12 × 2 × 20)

`test_acceptance_grade2_book_480_problems[docx|pdf]` builds a book with 12 chapters, 2 topics each (24), 20 practice
problems per topic (480, a quarter of them word problems) with an answer key, a 3-question assessment per topic, an
assessment per chapter and standards; uploads it; sets the expected counts 12 / 24 / 20; and checks the report:
12 chapters, 24 topics, 480 practice problems, all 480 with answers, 84 assessment questions, 24 objectives,
procedures and standards, 0 errors, ready to publish; then publishes it. `test_acceptance_missing_problem_blocks_publishing`
leaves out problem 17 of topic 5.2: the report says "19 practice problems found, 20 expected" for that topic and
"479 … 480 expected" overall, and approving answers 409.

These run on a generated book. Your real book must be checked by uploading it: set the expected counts under
**Manage → Extraction report**, then read the report.

## 6. Test results (run on 2026-12-09)

```
pytest mabixai/tests            322 passed, 1 skipped
pytest mabixai/tests/test_topics.py   40 passed
console lesson-board harness     ALL PASSED
dashboard browser check          desktop, one child, report, phone (0 px overflow)
```

## 7. Configuration and deployment

- No new settings. `MABCAT_EMBEDDINGS` (`""`, `ollama:<model>`, `openai:<model>`) as before; when empty, retrieval is
  keyword-only and the report says so.
- Pull and restart the server: the new columns are added on start. Curricula read before this change keep working
  (part nodes are folded when read); read a PDF again (**Manage → Files & versions → Read again**) if its practice
  problems or answer key do not appear, so the new reader can find plain-text headings.
- After changing `MABCAT_EMBEDDINGS`, read each curriculum again to remake its vectors (the report warns until then).

## 8. Remaining issues

- No separate `problems` table (see Phase 3).
- The stage names are the existing ones, not the specification's list.
- The fun corner (simple sums, picture games) still runs when no curriculum is assigned to a child.
- Answer checking for open-ended answers (explain why, draw, describe) still uses the offline rules and the language
  model; only maths answers are deterministic.
- The real US Grade 2 book has not been read here; only the generated 12 × 2 × 20 book.
