# MabixAI + MabCat — Platform Baseline (Master Specification, Phase 1)

Read from the code on branch `claude/friendly-bardeen-44kfct` (29 commits ahead of `main`; `main` has nothing this
branch lacks). The route, table and message lists in the appendix are generated from the running application
(`create_app()` → OpenAPI paths, the Flask `url_map`, SQLAlchemy metadata, and the message types in the code),
not copied from older documents. The MabCat module-by-module audit is in `HYBRID_RAG_AUDIT.md`; this document adds
the video studio, the baseline the master specification asks for, and the gaps against it.

## 1. How it runs

One process: `uvicorn mabixai.backend.main:app` (port 8000). FastAPI serves `/api/v1/*`, the two robot sockets
(`/ws/mabcat/{device_id}`, `/ws/mabcat/audio/{device_id}`) and the browser consoles (`/console`); the Flask video
studio and admin panel (`mabix/`) is mounted at `/` through `a2wsgi`. On start: tables are created and missing
nullable columns are added (`db.init_db` → `_add_missing_columns`), the default admin is created, curricula left
half-read are read again, and optional warm-ups (`MABCAT_WARMUP=stt,tts`) load the speech models.
Indian-language voices run as a second process (`mabixai.tts_worker.parler_server`, port 8010, own venv).
`docker-compose.yml`: the app + Ollama (+ PostgreSQL profile). `app.py` still starts the studio alone (legacy).

| Part | Where | What it does today (verified) |
|---|---|---|
| Video studio | `mabix/` (Flask, 74 routes) | story / script / scene / storyboard generation (`pipelines/studio.py`, `llm.py`), images and video (`pipelines/models.py`: Stable Diffusion, Wan; one `generation_lock` for the GPU), narration and captions, rendering (`render.py`, `polish.py`), video library and history, job queue with progress, cancel and retry (`jobs.py`, SQLite), YouTube upload (`publishing/youtube.py`), news videos, legacy routes (`/classic`, `/generate`, `/upload_youtube`, …) |
| Admin panel | `mabix/templates` + `mabix/routes/pages.py` | users, roles, students, centres, classes, devices, curriculum (upload, versions, overview), audit log, school pages (attendance, exams, fees, admissions, circulars, messages), developer keys |
| MabCat API | `mabixai/backend/api` (FastAPI, 103 paths) | auth, users, centres, students, devices, curricula (upload, versions, re-read, overview, search), nodes and lesson plans, assignments, sessions, materials, progress and analytics, STT/TTS test endpoints, school endpoints |
| Curriculum | `backend/curriculum` | extraction (PDF incl. rendered-page OCR, DOCX, PPTX, TXT, JSON, images), structuring (chapter → topic → subtopic with objectives, definitions, examples, activities, questions, pages), semantic chunks with metadata, versions, BM25 (+ optional dense embeddings) search, lesson planner (LLM or offline) |
| Teaching | `backend/teaching`, `backend/conversation` | `TeacherEngine` (lessons, quiz, hints, rough sheet, walk-through, worksheets, fun corner), `ConversationOrchestrator` (intents, greeting, offers, pause/resume, language switching, reconnect resume), `student_engine` (attempts, mastery moving average, next lesson), lesson board steps and pictures |
| Voice | `backend/speech`, `backend/voice` | STT: faster-whisper / IndicConformer; TTS: Kokoro (en) + Parler worker (hi/ml/ta/kn/te); Pipecat pipeline with Silero VAD; barge-in with interrupt acknowledgement and stale-stream dropping; patience while a question waits |
| Consoles | `mabixai/web-console` | teaching console (robot simulator, lesson board, math board, hands-free voice), speech console, teacher & parent portal |
| Robot | `mabcat/firmware` (ESP-IDF 5.5) | Waveshare ESP32-S3 4.3": face, lesson board, math board with handwriting, quiz screens, mic streaming with echo canceller, wake phrase, reconnect |

## 2. Test baseline

| Suite | Result |
|---|---|
| Backend `mabixai/tests` | 226 passed, 1 skipped (Malayalam scan test needs a Malayalam font) |
| Video studio `tests/` | 36 passed |
| Browser console (Playwright) | all passed, no page errors |
| Firmware host tests (`firmware/test/host/run.sh`) | protocol frames match the server (203 frames); echo canceller: all checks passed |
| Firmware build (ESP-IDF 5.5) | builds |

## 3. Features that work (kept as they are)

Video generation, scripts, stories, storyboards, rendering, library, job status/cancel/retry, YouTube publishing and
the legacy routes (studio tests). Curriculum upload with versions, re-reading that keeps lesson ids and progress,
per-file replace/delete/retry, OCR, chunk metadata, retrieval self-check. Lessons from assigned curricula only;
pictures and moving scenes, find-it and draw-it steps; the math board with handwriting, hints, the curriculum rough
sheet and step-by-step walk-through (now also for a lesson's sums); "I don't know" never reveals the answer first;
language switching by voice (en, ml, hi, ta, kn, te); barge-in; reconnect resume; separate progress per student;
assignment end dates; parent/teacher portal progress; audit log; tenant (centre) isolation.

## 4. Gaps and bugs against the master specification

| # | Finding | Kind | Spec | Plan |
|---|---|---|---|---|
| 1 | The lesson board **moves on by itself** after Mab Cat speaks (`teach_show.auto_next` is true for title, explain, words, example, recap): a whole explanation runs without the child saying anything; only find/draw steps and quiz questions wait | bug vs §10-11 | F | **fixed** (Phase 4): every explanation step ends with one check question and waits (`auto_next` false); only the backend moves the lesson on — [CONVERSATION_CONTROLLER.md](CONVERSATION_CONTROLLER.md) |
| 2 | No explicit state machine: the lesson is `mode` + `phase` (teaching / awaiting_answer / done) + flags in `session.state` | gap | §14 | **done** (Phase 4): `teaching/stages.py` — 15 named stages, allowed transitions, persisted in the session, wrong moves logged (raise in tests) |
| 3 | A curriculum is taught as soon as it is read (`status == ready`): no review, approval or publishing | gap | §7 | **done**: `review_status` UPLOADED → … → NEEDS_REVIEW → APPROVED → PUBLISHED; existing curricula grandfathered as published; only published ones are assigned and taught — [CURRICULUM_REVIEW.md](CURRICULUM_REVIEW.md) |
| 4 | Chapter explorer can edit a node (`PATCH /nodes/{id}`) but not add, delete or reorder topics | gap | §6 | **done**: add, move, delete, edit every field; audit trail |
| 5 | Lesson plans lack prerequisites, guided practice, completion criteria, re-teaching strategy | gap | §9 | **done** (Phase 3): every plan has prerequisites, a procedure in small units, guided practice, re-teaching, independent exercises, assessment and completion criteria; edits and approval are audited |
| 6 | Mastery is one number (0-1) and `completed`; no NOT_STARTED … MASTERED status, hints and re-teach counts not kept | gap | §21 | **done** (Phase 5): six statuses from answers and help with rules a centre can change; hints, re-teaching, partly right answers kept — [MASTERY.md](MASTERY.md) |
| 7 | "Partially correct" answers are scored but treated as wrong | gap | §13 | **done** (Phase 5): `verdict: partial`, said as partly right, then help with the rest |
| 8 | Video jobs run on a thread **in the same process and GPU** as speech-to-text and the voices; a long Stable Diffusion/Wan job can slow or (out of memory) break a lesson — the GPU crash seen earlier | risk | §3 | **done** (Phase 6): `mabix/gpu_guard.py` — no new video job while a lesson is active, the idle diffusion model is unloaded, a running job pauses at its next scene; `MABIX_VIDEO_DURING_LESSONS=run` turns it off |
| 9 | Student roadmap ("what will we learn today?") and child-friendly syllabus view are partial (library list in the console) | gap | §18 | **done** (Phase 7): `GET /students/{id}/today` — what we learn today, what to practise first, the road with every lesson's status; shown in the console and the parent/teacher progress view |
| 10 | Generated videos are not linked to curriculum nodes | gap | §23 | **done** (Phase 7): a studio video is linked to its lesson and children see it only after a teacher approves it (`POST /materials/{id}/review`, audited) |
| 11 | Hybrid dense retrieval (Qdrant) not yet built | gap | §8 | Phase 3 of the Hybrid RAG plan (agreed: embedded Qdrant, bge-m3 on CPU) |
| 12 | A title page before chapter 1 became an empty lesson | bug | §5 | **fixed** (3430b52) |
| 13 | A lesson's sums could only be answered by voice | bug | §10 | **fixed** (3430b52) |

## 5. Phase order

1. Audit (this document). 2. Curriculum approval and explorer edits. 3. Lesson plans. 4. **Conversation controller —
wait for the student** (highest priority; done before 2-3 because it changes what the child experiences).
5. Answer evaluation and mastery. 6. Voice and GPU isolation. 7. Dashboards and video materials. 8. Robot on the
same state. 9. Regression. Each phase: tests, report, commit.


## 6. Progress

### Phase 4 — conversation controller (done)

What the child sees: every lesson step now ends with one question and **waits**. "I don't know" or a wrong
answer brings the same idea again with a clue, then a choice of two, then the word said together; a question of
their own is answered and the same question comes back; nothing moves on by a timer; the done screen does not
start the next lesson by itself. Details: [CONVERSATION_CONTROLLER.md](CONVERSATION_CONTROLLER.md).

| | |
|---|---|
| New | `teaching/stages.py` (15 stages, allowed moves, strict mode), `teaching/checks.py` (the step's question, judging, help ladder), `tests/test_controller.py` (spec tests 1-10 + units + the maths board), `docs/mabcat/CONVERSATION_CONTROLLER.md` |
| Changed | `teaching/teacher.py` (steps carry a check; the child's reply; `teach_held` `waiting_for_student`; stage moves; language switch keeps the check), `teaching/lesson_board.py` (`check`, `waiting_for_student`, `auto_next` false), `api/websocket.py` (stage settled after every turn; a step's sum opens the board), `api/teaching.py` (`GET /sessions/{id}/state`), `api/curriculum.py` (preview shows each step's question), `teaching/student_engine.py` (check answers saved without changing mastery), `conversation/phrases.py` (20 phrases × 6 languages), `web-console/lesson.js` ("Your turn"), firmware `main/mc_app.c` ("Your turn" status) |
| Migrations | none: the stage lives in `teaching_sessions.state` (JSON). Sessions started before the update have no stage; the first move sets it |
| Tests | backend 239 passed, 1 skipped (was 226 + 1); every test runs with `MABCAT_STRICT_STAGES=1`; studio 36 passed; console Playwright harness all passed; browser end-to-end: the step waits 15 s with Auto on, "yes" goes on, "I don't know" stays; firmware builds; firmware host tests pass |
| Changed behaviour (old tests updated) | `teach_show.auto_next` is false on steps with a question (was true); the done screen's `auto_next` is always false (was true in "teach all"); a timer `teach_next` on such a step gets `teach_held` `waiting_for_student`; a question asked mid-step comes back to the step's question instead of "Shall we continue?" |
| Not yet | mastery statuses and adaptive difficulty from the help counts (Phase 5); CONFIRMING_UNDERSTANDING is defined but not used yet |

### Phase 2 — curriculum review and the chapter explorer (done)

| | |
|---|---|
| New | `curriculum/review.py`, `POST /curricula/{id}/review`, `GET /curricula/{id}/audit`, `POST /curricula/{id}/nodes`, `POST /nodes/{id}/move`, `DELETE /nodes/{id}`, `tests/test_review.py`, `docs/mabcat/CURRICULUM_REVIEW.md` |
| Changed | `models.py` (Curriculum: review_status, review_note, reviewed_by, reviewed_at, published_at), `curriculum/service.py` (states while reading; `retire` public), `api/curriculum.py` (publish gate on assign and library; `PATCH /nodes` edits every field and is audited), `teaching/student_engine.py` (`curricula_for`: published only), `teaching/teacher.py` and `api/websocket.py` (a session's `curriculum_id` must be one the child is given — closes a gap where a client could name any curriculum), `curriculum/check.py`, the curriculum page |
| Migrations | five nullable columns on `curricula`, added automatically at start (`db._add_missing_columns`); existing rows stay NULL = published |
| Tests | backend 243 passed, 1 skipped; studio 36; browser: upload → needs review → add and move a topic → request changes → approve → publish, history complete, no page errors |
| Changed behaviour | a new upload is not assignable until published (409); old tests now publish their uploads |

### Phase 3 — lesson plans in small units (done)

Every lesson plan, from the language model or written offline from the book, now carries the parts the
specification asks for. Anything the book does not give is listed as a gap; Mab Cat never invents it.

| | |
|---|---|
| New plan parts | `prerequisites` (the topic's own, else "The lesson before: …"), `procedure` (small units `{unit, teach, check, answer}`: one idea and one question each, at most 6, built from the explanation with the same checks the lesson uses), `guided_practice` (worked examples done together), `re_teaching` (the help ladder), `independent_exercises` (the book's questions not used in the check, and its activities), `assessment`, `completion_criteria` (from the mastery rule) |
| Changed | `curriculum/lesson_planner.py` (`enrich`, `DETAIL_KEYS`; the model is asked for the new parts and both paths are filled in), `api/curriculum.py` (`PATCH /plans/{id}` is audited: `curriculum.plan.edit` / `curriculum.plan.approve` in the curriculum's history), the curriculum page (plan editor: objectives, prerequisites, teaching procedure `idea \| question \| answer`, guided practice, re-teaching, independent exercises, completion criteria; friendly gap names) |
| Migrations | none: plan content is JSON (`lesson_plans.content`); old plans get the new parts the next time they are generated |
| Tests | backend 244 passed, 1 skipped (`test_a_lesson_plan_has_every_part_from_the_book`); studio 36; browser: the plan shows the procedure, prerequisites and completion criteria, guided practice is saved, the plan is approved, no page errors |
| Changed behaviour | none for the child: the lesson board is built as before; the plan holds more for the teacher to read and correct |

### Phase 5 — lesson status and adaptive teaching (done)

| | |
|---|---|
| New | `teaching/mastery.py` (six statuses, rules, partial verdict), `GET /mastery/rules`, `PUT /centers/{id}/mastery-rules`, `tests/test_mastery.py`, `docs/mabcat/MASTERY.md` |
| Changed | `models.py` (Progress: status, correct, partial, hints, reteaches, streak, wrong_streak, help_run; Center: settings), `teaching/student_engine.py` (`start`, `note_help`, status on every answer, difficulty from status, needs-help in summary and revision), `teaching/teacher.py` (a lesson starts IN_PROGRESS; every hint and re-teach counted; partly right answers named; a lesson begun stuck goes slowly with an example first, a mastered one is a challenge), `api/curriculum.py` (library and overview carry the status), `conversation/phrases.py` (2 phrases × 6 languages), student progress page, curriculum overview, console library and portal |
| Migrations | eight nullable columns on `progress`, one on `centers`, added automatically at start; old rows count as 0 and get a status at the next answer |
| Tests | backend 250 passed, 1 skipped (6 new); console Playwright harness all passed; curriculum review browser test all passed; browser: progress table shows "Needs help" / "Mastered" with answers, partly right and help counts, overview badges, no page errors |
| Changed behaviour | opening a lesson now creates its progress row (status IN_PROGRESS), so a curriculum someone has opened counts as being learned (archived rather than deleted); a lesson that falls back to NEEDS_HELP is no longer done and comes back as the next lesson; `answer_evaluation` has `verdict` and `mastery_status` |

### Phase 6 — lessons first on the GPU (done)

| | |
|---|---|
| New | `mabix/gpu_guard.py` (lesson activity, the wait), `tests/test_gpu_guard.py` |
| Changed | `mabix/jobs.py` (the worker starts no job during a lesson and unloads the idle diffusion model; every `check_cancel` checkpoint pauses while a lesson is active; cancel still works), `api/websocket.py` (each child turn and each thing Mab Cat says marks the lesson active; the end of a session clears it; a robot in standby does not count), `main.py` (`/api/v1/health` → `video_jobs`: policy, active lessons) |
| Settings | `MABIX_LESSON_QUIET_SECONDS` (90: how long after the last turn a lesson counts as active), `MABIX_VIDEO_DURING_LESSONS` (`wait` / `run`), `MABIX_VIDEO_MAX_WAIT_MINUTES` (0 = no limit) |
| Migrations | none |
| Tests | 4 new (activity window, pause and resume, cancel while waiting, policy off, longest wait, the worker loop, a real lesson marks activity, health) |
| Changed behaviour | a video job queued during a lesson starts when the lessons have been quiet for 90 s; its stage shows "Paused while a lesson is in progress…" |

### Phase 7 — the child's day and approved videos (done)

| | |
|---|---|
| New | `GET /students/{id}/today` (the sentence Mab Cat can say, the next lesson with its summary, key words and approved videos, `practise_first`: lessons the child is stuck on, `road`: every assigned curriculum with each lesson's status and which one is today's), `POST /materials/{id}/review` (`approve` only when the video is ready, else 409; `reject` needs a note), `tests/test_today.py` |
| Changed | `models.py` (Material: approval, approval_note, approved_by, approved_at), `curriculum/materials.py` (a new studio video waits for approval), `api/curriculum.py` (materials carry their approval), curriculum page (video approval buttons and badge), console (📅 Today card above the library, with the road and the approved videos), students page progress (Today line and the road) |
| Migrations | four nullable columns on `materials`, added at start; older materials count as approved |
| Tests | backend 258 passed, 1 skipped; console harness all passed; browser: the parent's progress view shows today's plan and the road, no page errors |
| Changed behaviour | a newly made lesson video is not shown to children until approved |

---

### Accessibility profile and teaching style (done)

Per child, set on Students → ♿ Accessibility: needs (hearing, vision, speech, motor, learning) switch on
captions, answer buttons, choices and board read aloud, no drawing, slower voice, longer listening, smaller steps,
key points repeated, no "say it after me"; each need also adds its teaching style to the model's prompt.
See ACCESSIBILITY.md.

## Appendix A — REST API (generated)
| Method | Path |
|---|---|
| GET | `/api/v1/analytics/overview` |
| DELETE,POST | `/api/v1/assignments` |
| GET,PUT | `/api/v1/attendance` |
| GET | `/api/v1/audit` |
| POST | `/api/v1/auth/login` |
| POST | `/api/v1/auth/logout` |
| GET | `/api/v1/auth/me` |
| GET,POST | `/api/v1/centers` |
| DELETE,PATCH | `/api/v1/centers/{center_id}` |
| GET,POST | `/api/v1/circulars` |
| DELETE | `/api/v1/circulars/{circular_id}` |
| GET,POST | `/api/v1/classes` |
| POST | `/api/v1/classes/join` |
| GET | `/api/v1/classes/{class_id}/analytics` |
| POST | `/api/v1/classes/{class_id}/members` |
| DELETE | `/api/v1/classes/{class_id}/members/{student_id}` |
| GET,POST | `/api/v1/curricula` |
| DELETE,GET | `/api/v1/curricula/{cid}` |
| POST | `/api/v1/curricula/{cid}/documents` |
| DELETE,PUT | `/api/v1/curricula/{cid}/documents/{doc_id}` |
| POST | `/api/v1/curricula/{cid}/index` |
| GET | `/api/v1/curricula/{cid}/overview` |
| GET | `/api/v1/curricula/{cid}/search` |
| GET | `/api/v1/curricula/{cid}/status` |
| GET | `/api/v1/curricula/{cid}/versions` |
| GET,POST | `/api/v1/developer/keys` |
| POST | `/api/v1/developer/keys/{key_id}/revoke` |
| POST | `/api/v1/developer/keys/{key_id}/rotate` |
| GET | `/api/v1/developer/scopes` |
| GET | `/api/v1/developer/usage` |
| GET,POST | `/api/v1/developer/webhooks` |
| DELETE,PATCH | `/api/v1/developer/webhooks/{hook_id}` |
| GET | `/api/v1/developer/webhooks/{hook_id}/deliveries` |
| GET | `/api/v1/developer/webhooks/{hook_id}/secret` |
| POST | `/api/v1/developer/webhooks/{hook_id}/test` |
| GET,POST | `/api/v1/devices` |
| DELETE,PATCH | `/api/v1/devices/{device_id}` |
| POST | `/api/v1/devices/{device_id}/rotate-token` |
| POST | `/api/v1/devices/{device_id}/teach` |
| GET,POST | `/api/v1/enquiries` |
| PATCH | `/api/v1/enquiries/{enquiry_id}` |
| POST | `/api/v1/enquiries/{enquiry_id}/convert` |
| POST | `/api/v1/enquiries/{enquiry_id}/followups` |
| GET,POST | `/api/v1/exams` |
| DELETE,PATCH | `/api/v1/exams/{exam_id}` |
| GET,PUT | `/api/v1/exams/{exam_id}/results` |
| POST | `/api/v1/exams/{exam_id}/submit` |
| GET | `/api/v1/health` |
| GET,POST | `/api/v1/invoices` |
| POST | `/api/v1/invoices/{invoice_id}/cancel` |
| POST | `/api/v1/invoices/{invoice_id}/payments` |
| GET | `/api/v1/materials/{material_id}` |
| GET | `/api/v1/materials/{material_id}/file` |
| POST | `/api/v1/messages` |
| GET | `/api/v1/messages/contacts` |
| GET | `/api/v1/messages/threads` |
| GET | `/api/v1/messages/with/{other_id}` |
| GET,PATCH | `/api/v1/nodes/{node_id}` |
| POST | `/api/v1/nodes/{node_id}/materials` |
| POST | `/api/v1/nodes/{node_id}/plans` |
| GET,POST | `/api/v1/nodes/{node_id}/preview` |
| GET | `/api/v1/notifications` |
| POST | `/api/v1/notifications/read` |
| PATCH | `/api/v1/plans/{plan_id}` |
| POST | `/api/v1/public/enquiries` |
| GET | `/api/v1/reports/overview` |
| GET | `/api/v1/sessions/{session_id}/transcript` |
| POST | `/api/v1/stt/analyse-text` |
| GET | `/api/v1/stt/benchmark` |
| GET | `/api/v1/stt/status` |
| POST | `/api/v1/stt/transcribe` |
| GET,POST | `/api/v1/students` |
| DELETE,PATCH | `/api/v1/students/{student_id}` |
| GET | `/api/v1/students/{student_id}/assignment-history` |
| GET | `/api/v1/students/{student_id}/assignments` |
| GET | `/api/v1/students/{student_id}/attendance` |
| PUT | `/api/v1/students/{student_id}/consent` |
| PUT | `/api/v1/students/{student_id}/curiosity` |
| GET | `/api/v1/students/{student_id}/exams` |
| GET | `/api/v1/students/{student_id}/library` |
| GET | `/api/v1/students/{student_id}/progress` |
| GET | `/api/v1/students/{student_id}/sessions` |
| GET | `/api/v1/tts/languages` |
| GET | `/api/v1/tts/status` |
| POST | `/api/v1/tts/synthesize` |
| GET,POST | `/api/v1/tutorials` |
| DELETE,PATCH | `/api/v1/tutorials/{tutorial_id}` |
| POST | `/api/v1/tutorials/{tutorial_id}/view` |
| GET,POST | `/api/v1/users` |
| PATCH | `/api/v1/users/{user_id}` |
| GET | `/healthz` |
| WS | `/ws/mabcat/audio/{device_id}` |
| WS | `/ws/mabcat/{device_id}` |

## Appendix B — Video studio and admin panel routes (Flask, generated)

| Method | Path |
|---|---|
| GET | `/` |
| GET | `/admissions` |
| GET | `/api/capabilities` |
| GET | `/api/jobs` |
| GET | `/api/jobs/<int:job_id>` |
| POST | `/api/jobs/<int:job_id>/cancel` |
| POST | `/api/jobs/<int:job_id>/retry` |
| GET | `/api/music` |
| POST | `/api/music` |
| DELETE | `/api/music/<name>` |
| GET | `/api/news` |
| POST | `/api/news/generate` |
| GET | `/api/settings` |
| PUT | `/api/settings/<section>` |
| POST | `/api/settings/password` |
| GET | `/api/stats` |
| GET | `/api/studio-options` |
| POST | `/api/studio/<video_type>` |
| POST | `/api/uploads` |
| GET | `/api/videos` |
| DELETE | `/api/videos/<int:video_id>` |
| GET | `/api/videos/<int:video_id>` |
| PATCH | `/api/videos/<int:video_id>` |
| POST | `/api/videos/<int:video_id>/publish` |
| POST | `/api/videos/<int:video_id>/regenerate` |
| POST | `/api/videos/<int:video_id>/render` |
| PUT | `/api/videos/<int:video_id>/script` |
| POST | `/api/videos/<int:video_id>/script/regenerate` |
| POST | `/api/videos/<int:video_id>/storyboard` |
| GET | `/attendance` |
| GET | `/audit` |
| GET | `/centers` |
| GET | `/circulars` |
| GET | `/classes` |
| GET | `/classic` |
| GET | `/curriculum` |
| GET | `/dashboard` |
| GET | `/developer/docs` |
| GET | `/developer/keys` |
| GET | `/devices` |
| GET | `/exams` |
| GET | `/fees` |
| POST | `/generate` |
| POST | `/generate-content` |
| POST | `/generate-story` |
| GET | `/history` |
| GET | `/home` |
| GET | `/library` |
| GET,POST | `/login` |
| POST | `/logout` |
| GET | `/mabcat/console` |
| GET | `/mabcat/speech` |
| GET | `/media/scene/<int:video_id>/<int:idx>/<kind>` |
| GET | `/media/thumb/<int:video_id>` |
| GET | `/media/video/<int:video_id>` |
| GET | `/messages` |
| GET | `/news` |
| GET | `/news-videos` |
| GET | `/notifications` |
| GET | `/open_folder` |
| GET | `/planned/<slug>` |
| GET | `/progress` |
| GET | `/reports` |
| GET | `/roles` |
| GET | `/settings` |
| GET | `/students` |
| GET | `/studio/<module>` |
| GET | `/tutorials` |
| GET | `/upload` |
| POST | `/upload_youtube` |
| GET | `/users` |
| GET | `/video` |
| GET | `/videos/<int:video_id>` |

## Appendix C — Database tables (generated)

| Table | Columns |
|---|---|
| `api_request_logs` | id, key_id, method, path, status, ms, created_at |
| `audit_logs` | id, actor, action, target, detail, created_at |
| `centers` | id, name, location, contact, active, created_at, updated_at |
| `circulars` | id, center_id, class_id, audience, title, body, created_by, created_at, updated_at |
| `enquiries` | id, center_id, name, phone, email, child_name, interest, source, status, assigned_to, followups, student_id, created_at, updated_at |
| `tutorials` | id, title, category, description, url, roles, page, published, created_at, updated_at |
| `usage_costs` | id, provider, kind, units, usd, created_at |
| `users` | id, email, name, role, password_hash, active, center_id, created_at, updated_at |
| `api_keys` | id, owner_id, name, mode, prefix, key_hash, scopes, last_used_at, revoked_at, created_at, updated_at |
| `api_tokens` | id, token_hash, user_id, expires_at, created_at |
| `classes` | id, teacher_id, name, join_code, center_id, created_at, updated_at |
| `curricula` | id, owner_id, title, subject, grade, language, status, error, center_id, board, version, created_at, updated_at |
| `messages` | id, sender_id, recipient_id, body, read_at, created_at |
| `notifications` | id, user_id, kind, title, body, link, read_at, created_at |
| `students` | id, parent_id, display_name, grade, age, preferred_language, subjects, persona, consent_learning, consent_audio, consent_at, daily_limit_minutes, level, center_id, curiosity_mode, created_at, updated_at |
| `tutorial_views` | id, tutorial_id, user_id, completed, created_at |
| `webhooks` | id, owner_id, url, events, secret, active, created_at, updated_at |
| `attendance` | id, class_id, student_id, day, status, note, marked_by, created_at, updated_at |
| `class_members` | id, class_id, student_id |
| `curriculum_nodes` | id, curriculum_id, parent_id, level, title, position, objectives, definitions, examples, activities, questions, prerequisites, sources, archived, created_at, updated_at |
| `curriculum_versions` | id, curriculum_id, version, reason, status, created_by, documents, stats, validation, error, created_at, finished_at |
| `devices` | id, owner_id, name, token_hash, student_id, enabled, last_seen, firmware, created_at, updated_at |
| `documents` | id, curriculum_id, filename, kind, path, pages, status, method, error, checksum, stage, progress, version, created_at, updated_at |
| `exams` | id, class_id, title, kind, description, due_date, max_marks, created_by, created_at, updated_at |
| `invoices` | id, student_id, title, amount, currency, due_date, status, paid_amount, paid_at, method, reference, created_by, created_at, updated_at |
| `teaching_sessions` | id, student_id, device_id, curriculum_id, node_id, status, state, started_at, ended_at, active_seconds, created_at, updated_at |
| `webhook_deliveries` | id, webhook_id, event, status_code, error, ms, created_at |
| `assignments` | id, student_id, curriculum_id, node_id, assigned_by, expires_at, created_at, updated_at |
| `attempts` | id, session_id, student_id, node_id, question, answer, expected, score, correct, evaluator, created_at |
| `chunks` | id, curriculum_id, document_id, node_id, page, text, embedding, tenant_id, grade, board, subject, chapter_id, chapter_name, topic_id, topic_name, learning_objective, language, content_type, difficulty_level, pages, version |
| `exam_results` | id, exam_id, student_id, submission, submitted_at, marks, remarks, graded_by, created_at, updated_at |
| `lesson_plans` | id, node_id, persona, status, generator, content, edited_by, created_at, updated_at |
| `materials` | id, node_id, kind, status, content, path, studio_video_id, error, created_at, updated_at |
| `progress` | id, student_id, node_id, mastery, attempts, completed, created_at, updated_at |
| `turns` | id, session_id, role, text, language, meta, created_at |

## Appendix D — WebSocket message types (generated)

Client → server: `audio_chunk`, `audio_start`, `audio_stop`, `auto`, `board_answer`, `board_close`, `board_confirm`, `board_next`, `board_result`, `board_start`, `ear_move`, `heartbeat`, `interrupt`, `playback_finished`, `playback_started`, `robot_expression`, `session_end`, `session_start`, `session_stop`, `speech_detected`, `speech_ended`, `standby`, `start_lesson`, `student_answer`, `student_message`, `teach_drawing`, `teach_tap`, `teacher_response`, `tts_request`

Server → client: `_do`, `answer_evaluation`, `audio_ready`, `audio_stopped`, `auth`, `board_close`, `board_hint`, `board_result`, `board_rough`, `board_show`, `connected`, `error`, `heartbeat_ack`, `interrupt_ack`, `language_changed`, `lesson_paused`, `lesson_resumed`, `lesson_update`, `processing_status`, `quiz_help`, `quiz_question`, `robot_expression`, `session_ended`, `session_ready`, `session_started`, `session_stopped`, `speech_detected`, `speech_resumed`, `standby`, `standby_ignored`, `stop_speaking`, `student_transcript`, `teach_close`, `teach_held`, `teach_mark`, `teach_show`, `teacher_response`, `transcription_error`, `tts_audio_end`, `tts_audio_start`, `tts_error`, `tts_sentence`, `usage_limit_reached`, `wake`

Full formats: `WEBSOCKET_PROTOCOL.md`.
