# Mab Cat master prompt — audit and gap analysis

Audit of the "MAB CAT – COMPLETE MASTER DEVELOPMENT PROMPT" (20 phases) against the code on branch
`claude/friendly-bardeen-44kfct` of `aivideo` (server, consoles, studio) and `mabcat` (ESP32 firmware), dated
2026-12-06. **Done** means built and covered by tests. **Partial** means part of it works and the rest is
listed. **Missing** means it does not exist yet. Nothing below counts as done unless a test or a simulator run
exercises it.

Test status at the time of writing: 105 server tests pass (`mabixai/tests`), the robot's math board and
lesson board simulators pass (`firmware/test/host/board_sim`), the firmware builds with ESP-IDF 5.5 (1.6 MB,
74 % of the app partition free), and the teaching console was driven through a lesson in Chromium.

## Summary

| # | Phase | Status |
|---|---|---|
| 1 | Audit of the existing system | Done (this document) |
| 2 | Central curriculum management (statuses, versions) | Partial |
| 3 | Assignment system (only assigned curricula, server-side) | Mostly done |
| 4 | Dynamic dashboard with live updates | Done |
| 5 | Curriculum intelligence (structured teaching steps) | Partial |
| 6 | Pedagogical state machine | Partial (one policy conflict) |
| 7 | Adaptive student intelligence | Partial |
| 8 | Whiteboard drawing commands (browser + ESP32) | Partial |
| 9 | Optional camera | Missing (no camera on this board) |
| 10 | Speech | Done |
| 11 | Engagement engine | Missing |
| 12 | Deterministic decision system | Partial |
| 13 | Model architecture and routing | Partial |
| 14 | Curriculum mode vs curiosity mode | Partial (curriculum mode only) |
| 15 | Common shared session (browser + robot) | Partial |
| 16 | Child privacy | Mostly done |
| 17 | Performance | Not measured |
| 18 | Testing, 50 benchmark scenarios | Partial (no benchmark set) |
| 19 | Admin analytics | Partial |
| 20 | Final report | This document and the session hand-off |

## Phase by phase

### 2. Central curriculum management — Partial
Exists:
- Upload of PDF, DOCX, PPTX and images, with text or OCR extraction (`backend/curriculum/extraction.py`).
- Structuring into chapters and lessons (`structuring.py`) and lesson plans with questions (`lesson_planner.py`).
- Search over the curriculum text (`rag.py`), materials and illustrations (`materials.py`).
- The command-line check of what each robot will teach (`curriculum/check.py`).

Statuses are `processing`, `ready` and `failed` (`models.Curriculum.status`).

Missing:
- The workflow statuses `uploaded`, `validation_required`, `ready_to_publish`, `published` and `archived`.
- A review/approve step before children see a curriculum.
- Versions: re-uploading makes a new curriculum, with no history and no "replace the published version".

Assigning already requires `ready`, which is the hook for the stricter `published` status.

### 3. Assignment system — Mostly done
Exists:
- **Only assigned curricula are taught, enforced on the server.** `TeacherEngine._curricula` limits every
  lesson start (`node_not_found` otherwise), the lesson named by voice, and chat answers (lesson excerpts
  only; anything else is answered "not in your lessons").
- The lesson library (`GET /students/{id}/library`) lists only assigned curricula.
- Only `ready` curricula can be assigned (409 otherwise).
- Revoking an assignment (`DELETE /assignments`) keeps the student's progress.
- **Added in this round:** an end date (`expires_at`, e.g. the end of the term; expired assignments stop
  counting everywhere) and the history (`GET /students/{id}/assignment-history`, from the audit log).
- Open screens get `curriculum_changed` when an assignment is added or revoked.
- Tests: `test_lessons.py::test_library_shows_only_assigned_curricula_with_all_lessons`,
  `test_lessons_by_voice_and_only_from_assigned_curricula`, `test_assignment_end_date_and_history`.

Missing:
- Assignment levels other than the student: global, school/centre, class and robot. Today the studio's
  Classes page assigns to one student at a time.
- Proposed: an `Assignment.scope` (`student`/`class`/`center`/`global`/`device`) expanded when it is read
  in `student_engine.curricula_for`, so class assignments also reach students who join later.

### 4. Dynamic dashboard — Done
- The teaching console sits inside the studio menu (MabCat Robotic AI → Teaching console) and signs in with
  the studio login. Its token is issued again when it expires (`mabix/auth.py::fresh_mc_token`).
- The lesson library shows every assigned curriculum with chapters and lessons (done / started / mastery),
  the recommended next lesson, **Teach**, **Teach all** (every lesson in order), **＋ Assign** (with an
  optional end date) and **✕** (revoke).
- It reloads when `curriculum_changed` arrives.
- "Teach on" picks this console or the robot's own screen (`POST /devices/{id}/teach`).

### 5. Curriculum intelligence engine — Partial
Exists:
- Each lesson becomes structured steps (`backend/teaching/lesson_board.py`): title, up to five explain
  steps, key words, example, try-it, recap, then the questions and a done step.
- Each step has a title, short lines, what Mab Cat says, key words to highlight and a picture.
- Without a language model the steps come from the plan and the curriculum's own text. With one, they are
  rewritten for the grade and cached in the lesson plan.
- The model's JSON is checked: kinds, lengths, and pictures from the known list.

Missing:
- A formal schema (JSON Schema / pydantic) with versioning.
- Step types for worked examples with equations and for counting objects (see phase 8).
- A teacher-facing preview/edit of the steps before publishing.

### 6. Pedagogical state machine — Partial, one policy conflict
Exists:
- The lesson phases `teaching` → `awaiting_answer` → `done`, with "after" states for the next lesson.
- Next / back / repeat / stop by button or voice in six languages. A late "next" for a step already left
  is ignored. A question in the middle of a lesson is answered, then the lesson goes on.
- Course mode goes through every lesson in order.

**Conflict:** the master prompt says "never automatically reveal the correct answer". Today a wrong first
answer gets a hint, and a wrong second answer (or a second "I don't know") reveals the answer and moves on
(`TeacherEngine.answer` and `_reveal`, the same on the math board). Changing this is a teaching decision
(see "Decisions needed").

### 7. Adaptive student intelligence — Partial
Exists:
- Mastery per lesson as a moving average of answer scores (`student_engine.record_attempt`).
- The student's level updates from it; the next lesson is the first unfinished one.
- The revision list, strengths and needs-practice; math difficulty from grade and level.
- "I don't know" now counts as a try (score 0), so the lesson shows as started.

Missing:
- Spaced repetition: when to review, rather than just a list.
- Adapting the lesson steps themselves (shorter or easier explanations after misses).
- Per-skill mastery below the lesson.

### 8. Whiteboard drawing commands — Partial
Exists:
- **Math board:** stroke-by-stroke writing, an answer box, counting dots, ✓/✗ and the answer in green
  (`board_show` / `board_result` / `board_hint`, §7 of the protocol). It runs in the browser and on the
  ESP32, and reads the child's handwritten digits.
- **Lesson board (added in this round):**
  - A picture drawn shape by shape: circle, ellipse, rect, poly, line and arc in a 100 × 100 box; 38
    pictures chosen from the words, in all six languages.
  - Words written in one by one, with key words highlighted.
  - Progress dots; questions with answers to tap; a stamp; stars and confetti.
  - In the browser (`web-console/lesson.js`, `pictures.js`) and on the ESP32 (`firmware/main/mc_lesson.c`).

Missing:
- One general command protocol with `draw` / `erase` / `clear` / `highlight` / `animate` / `pause` /
  `resume` / `replay` across both boards.
- Equations laid out step by step inside a lesson.
- Counting objects inside lessons (they exist on the math board only).
- Replay of a step's drawing on request.

### 9. Optional camera — Missing (hardware)
- The Waveshare ESP32-S3-Touch-LCD-4.3C has no camera connector free: the 16-bit RGB screen uses those pins,
  and Waveshare's components for this board include no camera driver.
- Options:
  1. A separate camera board (for example an ESP32-S3 camera module) that sends events only.
  2. The console's webcam, with presence detection in the browser that sends only "someone is here / not here".
- In every case: no emotion inference, no face recognition, no biometrics, no stored images (as the prompt
  requires). Nothing has been built.

### 10. Speech — Done
- Speech-to-text and voices in en, ml, hi, ta, kn and te: Kokoro and Indic Parler-TTS, with eSpeak and
  gTTS as fallbacks.
- Code-switching labels (ml-en). Hands-free listening on the console and the robot. Barge-in.
- Captions on the robot are Latin-only (the same limit as the lesson board's text).

### 11. Engagement engine — Missing
- Expressions and praise exist; there is no engine.
- Proposed: a deterministic rules table from observable signals (time since the last answer, misses in a
  row, answer speed, how often the child taps "again") to actions (a short break, an easier question,
  praise, a picture). No claims about feelings.

### 12. Deterministic decision system — Partial
- Math is solved in code, never by the model. Answers are checked by a keyword evaluator without a model.
  Lesson steps work fully offline. Lesson order, mastery and next-lesson choice are rules.
- Missing: one documented decision table for what Mab Cat does next in every state (it is spread over
  `teacher.py`).

### 13. Model architecture and routing — Partial
- One provider at a time (`MABCAT_LLM_PROVIDER`: ollama / openai / gemini), with offline fallbacks
  everywhere.
- Missing:
  - Routing by task: a small local model for chat; a larger one for lesson steps and plans.
  - A fallback chain across providers.
  - Per-task budgets.

### 14. Curriculum mode vs curiosity mode — Partial
- Curriculum mode is in place and strict: answers come only from the assigned lessons.
- Curiosity mode (safe general answers for questions outside the lessons, switched on per child by a
  parent) is missing.

### 15. Common shared session — Partial
- The robot and the console are separate connections with separate sessions.
- Expressions are relayed to every screen of the device.
- The dashboard can start a lesson on the robot's own session.
- Missing: one session that both screens show and control together (the console mirroring the robot's
  board step by step).

### 16. Child privacy — Mostly done
- Parent consent for learning and for voice.
- Temporary audio deleted after `MABCAT_AUDIO_RETENTION_HOURS` (24 h); transcripts kept for
  `MABCAT_TRANSCRIPT_RETENTION_DAYS` (180).
- Hashed tokens, short-lived device tokens, an audit log, no admin secrets in the firmware, and personas
  that never ask for personal data.
- Missing: a parent's "download / delete my child's data" button, and a written retention policy page.

### 17. Performance — Not measured
- Not measured: the time to Mab Cat's first word, the time per step, or memory and CPU on the robot during
  the lesson board's animations.
- The simulator shows the animations redraw only the parts that change.
- Next: measure on the real board (`idf.py monitor` with timestamps) and in the server logs.

### 18. Testing — Partial
- There are 105 server tests, the two board simulators (which check every redraw), and the browser runs.
- The 50 benchmark scenarios (typical child conversations with expected behaviour) do not exist yet.

### 19. Admin analytics — Partial
- There is an overview (counts, accuracy, cloud cost), class analytics (accuracy, weak topics), the audit
  log and per-student progress.
- Missing:
  - Per-lesson analytics: how many finish, where children stop, and the steps repeated most.
  - Trends over time, and an export.

## What this round added (both repos)
- Lessons taught step by step on a whiteboard with pictures and animation, in the console and on the robot.
- Only assigned curricula: the lesson library, Teach / Teach all, Assign with an end date, Revoke, the
  history, and live updates.
- The teaching console inside the studio menu, signed in automatically.
- The robot: the lesson board (`mc_lesson.c`), lessons started by voice (the Learn button was removed), and the next step after Mab Cat has
  finished speaking.
- Tests: `test_lessons.py` (11 tests) and `run_lesson_sim.py`.

## Decisions needed
1. **Revealing answers.** Should Mab Cat stop revealing the answer after two misses? The option is to keep
   giving smaller hints until the child asks ("tell me the answer"), with a limit after which the lesson
   moves on and the question comes back later.
2. **Camera.** No camera, a separate camera module, or the console webcam (presence events only)?
3. **Publishing.** Who approves a curriculum before children see it (the uploader, an admin, a centre
   head)? Should re-uploads become versions of the same curriculum?
4. **Curiosity mode.** Should a parent be able to allow general questions, and which model may answer them?

## Proposed next phases
1. Publish workflow and versions (phase 2); class, centre, global and robot assignment scopes (phase 3);
   the answer-reveal policy (phase 6, after decision 1).
2. One whiteboard command protocol for both boards: equations and counting objects inside lessons, and
   replay (phase 8).
3. A deterministic engagement and decision table (phases 11 and 12); curiosity mode (phase 14).
4. Model routing with a fallback chain (phase 13); performance measurements (phase 17); the 50 benchmark
   scenarios (phase 18); per-lesson analytics (phase 19).
5. A shared robot + console session (phase 15); the camera, if chosen (phase 9).
