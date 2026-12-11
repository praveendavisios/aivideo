# REST API — quick reference with examples

Interactive OpenAPI docs: `http://<host>:8000/api/docs`. All endpoints except login take
`Authorization: Bearer <token>`.

```bash
H=http://localhost:8000/api/v1
TOKEN=$(curl -s $H/auth/login -H 'Content-Type: application/json' \
        -d '{"email":"admin@mabix.local","password":"admin"}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["token"])')
AUTH="Authorization: Bearer $TOKEN"

# accounts (admin)
curl -s $H/users -H "$AUTH" -H 'Content-Type: application/json' -d '{"email":"teacher@school.in","role":"teacher","password":"change-me-please"}'
curl -s $H/users -H "$AUTH" -H 'Content-Type: application/json' -d '{"email":"parent@home.in","role":"parent","password":"change-me-please"}'

# parent: child, consent, robot
curl -s $H/students -H "$PARENT" -H 'Content-Type: application/json' -d '{"display_name":"Anu","grade":"5","age":10,"preferred_language":"ml"}'
curl -s -X PUT $H/students/$SID/consent -H "$PARENT" -H 'Content-Type: application/json' -d '{"learning":true,"audio":true}'
curl -s $H/devices -H "$PARENT" -H 'Content-Type: application/json' -d '{"device_id":"mabcat-001","student_id":"'$SID'"}'   # → device_token (once)

# accessibility profile (parent of the child, teacher, admin) — see ACCESSIBILITY.md
curl -s $H/students/$SID/accessibility -H "$PARENT"
curl -s -X PUT $H/students/$SID/accessibility -H "$PARENT" -H 'Content-Type: application/json' -d '{"needs":["hearing","learning"],"settings":{},"notes":""}'

# teacher: upload curriculum (PDF/DOCX/PPTX/TXT/images), inspect, search
curl -s $H/curricula -H "$TEACHER" -F title="Grade 5 Science" -F files=@chapter3.pdf -F files=@worksheet.jpg
curl -s $H/curricula/$CID -H "$TEACHER"                                   # status + tree
curl -s "$H/curricula/$CID/search?q=what%20is%20chlorophyll" -H "$TEACHER" # RAG hits with filename/page
curl -s $H/curricula/$CID/dashboard -H "$TEACHER"                         # chapters → topics, progress in 4 states
curl -s $H/nodes/$TOPIC/topic -H "$TEACHER"                               # objective, procedure, examples, practice, answer key, assessment
curl -s $H/nodes/$TOPIC/practice/attempt -H "$PARENT" -H 'Content-Type: application/json' -d '{"student_id":"'$SID'","problem_id":"'$TOPIC':p1","answer":"246"}'
curl -s $H/curricula/$CID/report -H "$TEACHER"                            # found vs expected, errors that block publishing

# lesson plans: generate → edit → approve
curl -s -X POST $H/nodes/$NODE/plans -H "$TEACHER"
curl -s -X PATCH $H/plans/$PLAN -H "$TEACHER" -H 'Content-Type: application/json' -d '{"status":"approved"}'

# materials: flashcards | worksheet | quiz | illustration | video | story_video
curl -s -X POST "$H/nodes/$NODE/materials?kind=quiz" -H "$TEACHER"

# classes & assignment
curl -s -X POST "$H/classes?name=5A" -H "$TEACHER"                                     # → join_code
curl -s -X POST "$H/classes/join?join_code=AB12CD34&student_id=$SID" -H "$PARENT"
curl -s -X POST "$H/assignments?student_id=$SID&curriculum_id=$CID" -H "$TEACHER"

# progress, sessions, transcripts, analytics
curl -s $H/students/$SID/progress -H "$PARENT"
curl -s $H/students/$SID/sessions -H "$PARENT"
curl -s $H/sessions/$SESSION/transcript -H "$PARENT"
curl -s $H/sessions/$SESSION/state -H "$PARENT"   # stage, step, the question waiting (never its answer), help level
curl -s $H/classes/$CLASS/analytics -H "$TEACHER"

# speech
curl -s $H/stt/status -H "$AUTH"
curl -s $H/stt/transcribe -H "$AUTH" -F file=@question.wav -F language=ml-en      # original language preserved
curl -s $H/stt/analyse-text -H "$AUTH" -F text='Photosynthesis എന്താണ്?'
curl -s $H/tts/synthesize -H "$AUTH" -F text='Hello Anu!' -F language=en -o hello.wav

# health
curl -s http://localhost:8000/api/v1/health
```

| Area | Endpoints |
|---|---|
| Auth | `POST /auth/login`, `POST /auth/logout`, `GET /auth/me`, `POST/GET /users` (admin) |
| Students | `GET/POST /students`, `PATCH/DELETE /students/{id}`, `PUT /students/{id}/consent` `{learning, audio, training?}`, `GET /students/{id}/progress` (each topic's `status` NOT_STARTED … MASTERED, `answers`, `correct`, `partial`, `hints`, `reteaches`; `by_status`, `needs_help`), `/sessions`, `/assignments` |
| Classes | `POST/GET /classes`, `POST /classes/join`, `GET /classes/{id}/analytics` |
| Devices | `POST/GET /devices` (`kind` robot \| camera, `paired_device_id`), `PATCH/DELETE /devices/{id}`, `POST /devices/{id}/rotate-token`, `POST /devices/{id}/teach` `{node_id?, course?}` (start a lesson on the robot's own screen; 409 when it is not connected) |
| Curriculum | `POST/GET /curricula` (upload: `title`, `language`, optional `board`, `grade`, `subject`, `center_id`; files PDF/DOCX/PPTX/TXT/JSON/images; a teacher can only upload into their own centre, else 403), `GET /curricula/{id}`, `DELETE /curricula/{id}[?force=true]` (409 with `{message, students_with_progress, assignments}` while children are learning it), `POST /curricula/{id}/documents` (add files: a new version), `PUT /curricula/{id}/documents/{doc_id}` (replace one file; lessons whose titles stay the same keep their ids and every child's progress; the same file again answers `{"unchanged": true}`), `DELETE /curricula/{id}/documents/{doc_id}` (lessons that children learned or that plans use are archived, the rest deleted), `POST /curricula/{id}/index[?document_id&failed_only=true]` (read again; `failed_only` retries only failed files, 400 when none), `GET /curricula/{id}/status` (each file's `stage` queued/extracting/structuring/chunking/embedding/done/failed and `progress` 0-100, the latest version), `GET /curricula/{id}/versions` (every reading: why, status, lessons new/kept/archived/deleted, chunks, retrieval check). Any change while it is being read answers 409. `GET /curricula/{id}/search`, `GET /nodes/{id}`. **Review** ([CURRICULUM_REVIEW.md](CURRICULUM_REVIEW.md)): a new upload goes `UPLOADED → EXTRACTING → STRUCTURED → NEEDS_REVIEW`; `POST /curricula/{id}/review` `{"action": "approve" | "publish" | "request_changes" | "unpublish" | "republish", "note"}` (`republish`: after editing a published curriculum — checked again, search refreshed, robots told; `edits_since_publish` counts the changes since) (409 when the action does not fit its state; `request_changes` needs a note); every curriculum answer carries `review_status`, `review_note`, `reviewed_by/at`, `published_at`, `teachable` and the `review_actions` possible now; only `PUBLISHED` curricula are assigned and taught (curricula from before reviews count as published). `GET /curricula/{id}/audit[?limit]` (its history: uploads, files, topic edits, reviews, assignments; who and when). **Chapter explorer**: `PATCH /nodes/{id}` (title, objectives, prerequisites, definitions `[{term, meaning}]`, examples, activities, questions `[{question, answer}]`), `POST /curricula/{id}/nodes` (`title`, `level` chapter/topic/subtopic, `parent_id?`, `position?`, and the same fields), `POST /nodes/{id}/move` (`position`, `parent_id?`; lessons are taught in this order), `DELETE /nodes/{id}` (with everything under it: learned topics are archived, the rest deleted; their text leaves the search), `GET /curricula/{id}/overview[?student_id]` (what it teaches: chapters and lessons in teaching order, each with a one-line summary, objectives, key words, counts from the document, lesson-plan state and, with `student_id`, that child's progress) |
| Topics ([CURRICULUM_TEACHING.md](CURRICULUM_TEACHING.md)) | `GET /curricula/{id}/dashboard[?student_id]` (name, grade, subject, language, chapter and topic counts, overall progress; chapters with their topics, each with `status` `not_started`/`in_progress`/`completed`/`mastered`; a chapter's own assessment as a `chapter_assessment` row), `GET /nodes/{id}/topic[?student_id]` (one topic: `objectives`, `explanation`, `procedure`, `examples`, `practice` {instructions, problems with `problem_id`, `n`, original text, source page, the child's tries}, `answer_key`, `assessment`, `standards`; `answers_visible` says whether answers were included — only for admins, teachers and the curriculum's owner, decided on the server), `POST /nodes/{id}/practice/attempt` `{student_id, problem_id, answer}` → `{problem_id, correct, score, evaluator, status, status_label}` (never the answer; 409 when the curriculum is not assigned to the child or the problem has no answer in the key, 404 for an unknown problem), `GET /curricula/{id}/report` (extraction report: counts found vs `expected_counts`, chunks, vectors, retrieval check, pipeline `stages`, `errors` (block publishing), `warnings`, `ready_to_publish`). `PUT /curricula/{id}/settings` takes `expected_counts` `{chapters, topics, practice_per_topic}` (each 1–5000). Approve/publish answer 409 with the report's errors while any remain |
| Plans | `POST /nodes/{id}/plans` (a plan's `content`: introduction, objectives, `prerequisites`, explanation, story, key words, examples, `procedure` `[{unit, teach, check, answer}]` — small units, one idea and one question each — `guided_practice`, `re_teaching`, `independent_exercises`, `assessment`, `completion_criteria`, questions, misunderstandings, activities, `gaps`: what the document did not give), `PATCH /plans/{id}` (`content` and/or `status`; recorded in the curriculum's history), `GET /nodes/{id}/preview[?lang]` (what Mab Cat will teach and how: teaching style, introduction, story, explanation, key words, examples, and every board step with its picture, words and what she says, the find-it answer and the draw-it picture, then the questions; never calls the language model), `POST /nodes/{id}/preview[?lang]` (has the model write the board steps now and keeps them with the plan; needs a plan) |
| Materials | `POST /nodes/{id}/materials?kind=`, `GET /materials/{id}`, `POST /materials/{id}/review` `{action: approve|reject, note}` (videos reach children only when approved), `GET /materials/{id}/file` |
| Assignments | `POST /assignments?student_id&curriculum_id[&expires_at]` (only `ready` and published curricula, else 409; `expires_at` ISO date-time: the assignment stops counting after it), `GET /students/{id}/assignment-history`, `DELETE /assignments?student_id&curriculum_id` (progress is kept), `GET /students/{id}/library` (the assigned curricula with their chapters and every lesson: done / started / mastery / `status`, and the next lesson). Open teaching screens get `curriculum_changed` |
| Speech | `GET /stt/status`, `POST /stt/transcribe`, `POST /stt/analyse-text`, `GET /stt/benchmark`, `GET /tts/status`, `POST /tts/synthesize` |
| Today | `GET /students/{id}/today` (what we learn today: `say`, `lesson` {title, summary, objectives, key_terms, status, approved `videos`}, `practise_first`, `road` per curriculum with each lesson's status and `today`) |
| Mastery | `GET /mastery/rules[?center_id]` (the six statuses and the numbers in force), `PUT /centers/{id}/mastery-rules` `{"rules": {...}}` (admin or a teacher of that centre; 422 for an unknown key or a number out of range) — [MASTERY.md](MASTERY.md) |
| History ([LEARNING_HISTORY.md](LEARNING_HISTORY.md)) | prefix `/history`. Parent (own child), teacher (children they teach, read only), admin: `GET /students/{id}/summary[?days]` (sessions, topics studied/completed/mastered/to revise, questions, right/wrong, hints, assessments, progress over time, misconceptions with confidence, `recommended_next`), `GET /students/{id}/sessions`, `GET /students/{id}/misconceptions`, `GET /sessions/{id}` (timeline of turns, events, answers and decisions; RAG logs only for admin/teacher). Parent or admin: `GET /students/{id}/export`, `DELETE /students/{id}` (erase the learning history; progress stays). Admin: `POST /purge[?days]` (retention, default `MABCAT_HISTORY_RETENTION_DAYS`=365). Developer and admin (no child names): `GET /retrieval-logs[?session_id&status&purpose]`, `GET /retrieval-logs/{id}` (SQL, BM25, semantic, fused, reranked rankings), `GET /decisions[?session_id&action]`, `GET /quality`, prompt versions `GET/POST /prompts`, `POST /prompts/{id}/activate` (admin; 409 without an evaluation), models `GET/POST /models`, `POST /models/{id}/approve?dataset_version` (admin; 409 without a test-split evaluation). Feedback: `POST/GET /feedback` (teacher, developer), `PATCH /feedback/{id}` (admin). Datasets: `POST /datasets/collect` (admin; only children with `consent_training`), `GET /datasets/records`, `POST /datasets/records/{id}/review` `{decision, approved_output?, quality_score?}` (teacher/admin; 409 when the privacy review failed), `POST /datasets/versions` `{purpose, notes}` (admin; 409 with nothing approved), `GET /datasets/versions`, `GET /datasets/versions/{v}/records[?split]`, `POST /datasets/versions/{v}/evaluations` `{model, prompt_version?, split, scores}` |
| Approvals (admin) | `GET /approvals`, `POST /approvals/approve-all`, `POST /approvals/prepare-all` `{curriculum_id?, use_llm: false, publish: true}` (testing: writes a lesson plan for every lesson without one, then approves and publishes everything; a curriculum with extraction errors is listed under `skipped`) |
| Diagnostics ([REALTIME_AUDIT.md](REALTIME_AUDIT.md)) | `GET /diagnostics/realtime[?limit]` (developer, admin): per-turn `stt_ms`, `first_text_ms`, `first_audio_ms`, `total_ms` (p50/p95/max), barge-in ms, curriculum search ms, live robots/sessions, counters |
| Camera ([VISION.md](VISION.md)) | `PUT /students/{id}/camera-consent` `{camera, affect, sign}` (parent/admin; off by default; affect and sign need camera, camera needs learning consent), `POST /devices` with `kind: "camera"` and `paired_device_id` (one of your own robots), `GET /devices/{id}/camera` (health card: faults with fix hints, last self-test), `POST /devices/{id}/camera/test` (self-test, 3 pictures), `GET /diagnostics/vision` (developer, admin: worker, cameras, faults; no pictures, no names) |
| Admin | `GET /analytics/overview`, `GET /audit`, `GET /health` |
| WebSocket | `/ws/mabcat/{device_id}`, `/ws/mabcat/audio/{device_id}`, `/ws/mabcat/camera/{device_id}` — see WEBSOCKET_PROTOCOL.md |
