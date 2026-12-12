# Mab Cat WebSocket protocol (v1.0)

Two endpoints, same framing and authentication:

| Endpoint | Purpose |
|---|---|
| `/ws/mabcat/{device_id}` | Teaching session: chat, lessons, quizzes, TTS audio, robot commands, optional mic audio |
| `/ws/mabcat/audio/{device_id}` | Dedicated real-time speech-to-text stream |

Use `wss://` in production (TLS terminated by the reverse proxy, see DEPLOYMENT.md).

## 1. Framing

* **Text frames** — one JSON object, `{"type": "...", ...}`, UTF-8.
* **Binary frames** — audio only, with a 12-byte header (all little-endian):

| Offset | Size | Field | Value |
|---|---|---|---|
| 0 | 2 | magic | `"MC"` (0x4D 0x43) |
| 2 | 1 | version | `1` |
| 3 | 1 | kind | `1` = microphone (device → server), `2` = TTS (server → device) |
| 4 | 4 | stream_id | uint32 — your mic stream id, or the server's TTS `stream_id` |
| 8 | 4 | sequence | uint32, starts at 0, +1 per frame |
| 12 | … | payload | raw PCM in the declared format |

Mic payload: whatever `audio_start`/`session_start` declared (`pcm_s16le` | `pcm_s32le` | `pcm_f32le`, 8–48 kHz, 1–8 channels interleaved). Recommended for the ESP32-S3: **16 kHz, mono, pcm_s16le, 100 ms per frame (3 200 bytes)**. The server always converts explicitly (downmix → resample → 16 kHz mono float).
TTS payload: `pcm_s16le`, mono, at the rate announced in `tts_audio_start` (default 16 kHz; set `tts_sample_rate` in `session_start`). Frames are ≤ 4 096 bytes (128 ms at 16 kHz).

Clients that cannot send binary frames may send `{"type":"audio_chunk","sequence":n,"data":"<base64 PCM>"}`.

Sequence handling: a frame whose sequence ≤ the last one received is a duplicate/late frame and is dropped (counted in `dropped_chunks`); gaps are logged and tolerated.

Envelope (every JSON message from the server, added to its own fields): `seq` (per connection, +1 per JSON
message), `message_id` (`<connection>-<seq>`), `ts` (server epoch seconds) and, for replies to a child's message or
speech, `turn_id`. Clients may send `message_id` with their own messages: a repeated id (a resend after a
reconnect) is ignored. Old clients ignore these keys. See REALTIME_AUDIT.md.

## 2. Authentication (first message, within 10 s)

```json
{"type": "auth", "token": "mcd_…", "firmware": "1.0.3"}        // robot (device token from registration)
{"type": "auth", "user_token": "<login token>"}                  // web console; user must own the device
```
Tokens are never put in the URL (they would end up in proxy logs). Failure → `{"type":"error","code":"auth_failed"}` and close code 4401.
Success → `{"type":"connected","device_id":"mabcat-001","protocol":"1.0","heartbeat_s":30,"student_id":"stu_…"}`.

## 3. Teaching socket — client → server

| type | fields | notes |
|---|---|---|
| `heartbeat` | — | every ≤ 30 s; server closes after 3 × `heartbeat_s` silence |
| `session_start` | `student_id`, `session_id?`, `curriculum_id?`, `node_id?`, `language?` (`auto` = the student's profile), `persona?`, `tts` (bool, default true), `tts_sample_rate` (16000), `features?` (list, e.g. `["board", "teach"]`) | needs parent learning consent and remaining daily time. `"board"`: the client can show Mab Cat's math board (§7); `"teach"`: it can show lessons on the lesson board (§8). A lesson dropped by a disconnect in the last 12 h is offered again in the greeting (§9) |
| `start_lesson` | `node_id?`, `course?` (bool) | the lesson must be in a curriculum assigned to the student (`node_not_found` otherwise). No `node_id`: the next lesson the student has not finished. `course: true`: when it ends, go on to the following lesson by itself |
| `teach_next`, `teach_back`, `teach_repeat`, `teach_close` | `step?`, `auto?` | lesson board buttons (§8). `step` is the step on screen: a late `teach_next` for a step already left is ignored. `auto: true`: sent by the step timer, not a tap; held (answer `teach_held`) while the lesson waits (§9) |
| `student_message` | `text`, `language?` | free question or answer; language auto-labelled (e.g. `ml-en`) |
| `student_answer` | `text` or (`option_index` + `options`) | touch or voice answer to the pending `quiz_question` |
| `audio_start` | `sample_rate`, `channels`, `audio_format`, `language` (`auto`/`en`/`ml`/`ml-en`…), `stream_id` | starts mic streaming on this socket; needs voice consent |
| *(binary kind 1)* | PCM | mic audio |
| `speech_ended` | — | client-side end of utterance (push-to-talk released) |
| `audio_stop` | — | ends mic streaming |
| `playback_started` / `playback_finished` | — | robot speaker state, enables barge-in detection |
| `interrupt` | `reason?` (`voice`/`touch`), `played_ms?` | stop current TTS. `played_ms`: how much of the reply reached the speaker, so the server knows which sentences were not heard (§9) |
| `standby` | `on` (bool) | the robot rests: only speech with the wake phrase is answered (§9) |
| `robot_expression` | `expression`, `ear_left` 0–90, `ear_right` 0–90, `duration_ms?` | test/remote command; validated and relayed to all screens of the device |
| `tts_request` | `text`, `language?` | speak arbitrary text (testing) |
| `session_end` | — | returns a learning summary |
| `board_start`, `board_answer`, `board_confirm`, `board_next`, `board_close` | see §7 | math practice on the board |

## 4. Teaching socket — server → client

| type | fields |
|---|---|
| `session_started` | `session_id`, `student`, `next_lesson`, `voice_pipeline`, `language` (the conversation language), `language_switch` (`auto`/`explicit`), `accessibility` (the child's effective settings, see ACCESSIBILITY.md) |
| `accessibility_changed` | `student_id`, `accessibility`: the profile was saved; apply captions, text size, contrast from now on |
| `teacher_response` | `session_id`, `text`, `emotion`, `engine` (`offline` / `llm:<provider>:<model>` / `conversation` / `system`), `sources` [{`filename`,`page`,`document_id`}], `in_curriculum?`, `mode?` (`curriculum` / `curiosity`), `audio_status` (`generating`/`disabled`), `lesson_complete?` |
| `quiz_question` | `question_index`, `total`, `text`, `input` (`voice_or_touch`), `options` (null or list); for a problem from the curriculum also `problem_id` (`{topic_id}:p{n}` practice, `:a{n}` assessment, `:q{n}` the book's own questions), `part` (`practice`/`assessment`/`teacher`/`book`), `topic_id`, `chapter_id`, `curriculum_id`. Never the expected answer |
| `answer_evaluation` | `question_index`, `score` 0–1, `correct`, `evaluator` (`keyword-overlap`/`llm:<model>`/`ungraded`), `attempt`, `support` (wrong answers: `hint` → `explain` → `together`; the answer is never given at once), `verdict` (`correct` / `partial` / `wrong`: a partly right answer is named so and helped, never called wrong), `mastery_status` (the lesson's status after this answer, [MASTERY.md](MASTERY.md)) |
| `lesson_update` | `step` (`introduction`/`completed`), `node_id`, `title`, `plan_id`, `plan_generator`, `questions`, `objectives`, `score`, `next`, `revision`, `where` (`{curriculum:{id,title}, chapter:{id,title}, topic:{id,title}, objective}` — shown on the child's screen as Curriculum › Chapter › Topic and the objective); on the lesson board also `board_steps`, `steps_by` (`offline`/`llm:…`), `course` |
| `robot_expression` | `expression` ∈ neutral, happy, excited, thinking, listening, speaking, sleeping, concerned, surprised; `ear_left`, `ear_right` (degrees, 0 = flat, 90 = upright) |
| `tts_audio_start` | `stream_id`, `format` `pcm_s16le`, `sample_rate`, `channels` 1, `engine` |
| `tts_sentence` | `stream_id`, `text`, `language` (for captions on the screen), `engine`, `voice`; the first sentence of a reply also has `latency` {`first_audio_ms`, `since_speech_end_ms`} |
| *(binary kind 2)* | TTS PCM frames for `stream_id` |
| `tts_audio_end` | `stream_id`, `frames`, `interrupted?` — **match `stream_id`**: an interrupted older stream also ends with this message |
| `tts_error` | `stream_id`, `message` |
| `stop_speaking` | `reason: student_interrupted` — stop playback now (barge-in) |
| `student_transcript` | final voice transcript forwarded to the teacher: `text`, `language`, `provider` |
| `media_ready` | `kind` (`illustration`), `material_id`, `url` (GET with the user token; robots fetch via their owner's API) |
| `usage_limit_reached` | daily limit hit |
| `session_ended` | `summary` (answers, correct, accuracy, level, strengths, needs_practice, next) |
| `board_show`, `board_result`, `board_hint`, `board_rough`, `board_close` | see §7 |
| `teach_show`, `teach_close` | see §8 |
| `language_changed`, `teach_held`, `lesson_paused`, `lesson_resumed`, `interrupt_ack`, `speech_resumed`, `standby`, `standby_ignored`, `wake` | see §9 |
| `curriculum_changed` | `student_id`, `curriculum_id`, `action` (`assigned`/`revoked`): a curriculum was given to or taken from the student — reload the lesson library |
| `heartbeat_ack` | `server_time` |
| `error` | `code`, `message` — codes: `auth_failed`, `auth_timeout`, `consent_required`, `audio_consent_required`, `student_not_found`, `usage_limit_reached`, `no_session`, `node_not_found`, `bad_json`, `bad_message`, `bad_frame`, `bad_audio`, `audio_not_started`, `unknown_type`, `heartbeat_timeout`, `server_error`, `board_not_open`, `bad_strokes` |

Mic events on the teaching socket use the same messages as the audio socket (`audio_ready` instead of `session_ready`).

## 5. Audio (STT) socket

Client → server: `auth`, `session_start` {`device_id`, `student_id`, `sample_rate`, `channels`, `audio_format`, `language`, `provider?`, `forward_to_teacher` (default true)}, binary kind-1 frames or `audio_chunk`, `speech_detected` (hint, ignored — server runs its own VAD), `speech_ended`, `playback_started`/`playback_finished`, `session_stop`, `heartbeat`.

Server → client:

```json
{"type":"session_ready","session_id":"aud_…","sample_rate_in":48000,"internal_format":"pcm_s16le 16 kHz mono","vad":"webrtc","end_of_utterance_ms":800}
{"type":"speech_detected","session_id":"aud_…","utterance_id":"aud_…-u1","t":0.18}
{"type":"partial_transcript","session_id":"aud_…","utterance_id":"aud_…-u1","text":"Can you explain photo","language":"en","is_final":false,"provider":"faster-whisper"}
{"type":"processing_status","session_id":"aud_…","utterance_id":"aud_…-u1","status":"transcribing","duration":2.64}
{"type":"language_detected","session_id":"aud_…","utterance_id":"aud_…-u1","language":"ml","source":"session|audio-lid|profile"}
{"type":"final_transcript","session_id":"aud_…","utterance_id":"aud_…-u1","text":"Photosynthesis എന്താണ്?","language":"ml-en",
 "provider_language":"ml","is_final":true,"provider":"indicconformer","model":"ai4bharat/indic-conformer-600m-multilingual",
 "confidence":null,"duration":2.1,"processing_ms":340,"rtf":0.16,
 "routing":{"reason":"route[ml]","language_source":"session","fallback_from":null},
 "code_switching":{"primary":"ml","languages":{"en":0.5,"ml":0.5},"mixed":true,"segments":[{"lang":"en","text":"Photosynthesis"},{"lang":"ml","text":"എന്താണ്"}]}}
{"type":"transcription_error","code":"no_provider|timeout|bad_input|stream_too_large|…","message":"…"}
{"type":"stop_speaking","reason":"student_interrupted"}
{"type":"session_stopped","utterances":2,"dropped_chunks":0,"seconds":12.4,"bytes":396800,"vad":"webrtc"}
```

Rules: one `final_transcript` per utterance id; `confidence` is `null` unless a provider reports a calibrated value (none of the current ones do); `language` is the label of the transcript itself (per-word script analysis), `provider_language` what the model used; transcripts are never translated.

When `forward_to_teacher` is true, each final transcript is sent to the AI teacher of the device's active teaching session, and the teacher's reply (and TTS) is delivered on the **teaching** socket.

## 6. Typical robot flow

```
open /ws/mabcat/mabcat-001 → auth → connected
session_start {student_id, tts_sample_rate:16000}        → session_started, robot_expression, teacher_response, tts_audio_start, [binary…], tts_audio_end
audio_start {16000, 1, pcm_s16le, language:"auto"}       → audio_ready
[binary kind 1, 100 ms each]                             → speech_detected → robot_expression(listening)
(child stops talking: 800 ms silence)                    → processing_status → final_transcript → student_transcript
                                                          → robot_expression(thinking) → teacher_response → tts_audio_start → [binary kind 2] → tts_audio_end
playback_started / playback_finished                      (so the server can detect barge-in)
child talks during playback                               → stop_speaking  (stop the speaker immediately)
```

## 7. Board (math practice)

Mab Cat's eyes change into a whiteboard with a small face in the corner. Mab Cat writes a problem
("4 + 3 =") stroke by stroke; the child writes the answer in a box with a finger. The server reads the
handwriting (`backend/board/handwriting.py`, a small digit network trained on MNIST and finger-style digits),
works out the right answer in code (never by the language model), and speaks the result.

Starting (the board opens whenever a problem is being solved):
- the child says or types a problem: "what is 7 + 5?", "3 x 4", "twelve minus four", "subtract 3 from 9",
  "८ + २ कितना?" (+ − × ÷, one operation, whole-number answers up to 999). Mab Cat puts that one problem on
  the board (`total: 1`) and answers in the language the child used (bare digits: the session's language);
- the AI teacher asks a sum while chatting ("Great! Now, what is 5 + 2?"): the board opens with it and Mab
  Cat adds "Write your answer on my board!" (not for lesson quiz questions, which keep their own flow);
- "can we practise sums?" (or the words in any launch language), or the client's `board_start`: a practice
  round. Its sums come **from the student's assigned curricula**: the lesson questions and worked examples
  ("What is 7 + 5?", "Find 9 - 3.", "2 + 3 = 5"), the current session's curriculum first, in order. If the
  curricula hold no sums, Mab Cat says so and goes on with the lesson; made-up sums by grade only when a
  parent or teacher has turned on curiosity mode, or in the fun corner (no curriculum assigned yet, §9). With a maths curriculum, "let's do maths" offers its next
  lesson rather than practice.

While a problem is open, a spoken or typed number is judged as the answer ("seven", "7", "൭", "4 plus 3 is 7";
the last number counts, so "five, six, seven" answers 7). Reading the problem aloud ("4 plus 3...") is thinking,
not an answer: Mab Cat waits. "yes"/"no" (in every launch language) answers a confirmation, and "stop" /
"I'm done" closes the board. Board talk is saved in the chat history, so the AI teacher knows what was solved.
Board phrases exist in English, Hindi, Malayalam, Tamil, Kannada and Telugu.

**Coordinates.** The board is a logical **800 × 380** area (the robot's 800 × 480 screen below a 100 px top bar).
Clients scale it to their size. `y` points down. All points, boxes and sizes below use these units.

### Client → server

| type | fields | notes |
|---|---|---|
| `board_start` | `activity: "math"`, `level?` 1–4, `count?` 1–10 (default 5) | level defaults to the student's grade (or age) |
| `board_answer` | `board_id`, `strokes`: `[[[x, y, t_ms], …], …]` | the child's ink in board units; `t` is ms since the first point. At most 40 strokes and 6 000 points. Send when the child presses **Done** or stops writing for ~2.5 s |
| `board_confirm` | `board_id`, `yes` (bool) | answer to a `board_result` with `status: "confirm"` |
| `board_next` | `board_id` | after a result with `next: true`, once the client has shown it **and Mab Cat has finished speaking** |
| `board_close` | — | the child pressed ✕ |

### Server → client

`board_show` — a new problem:
```json
{"type":"board_show","board_id":"brd_1a2b3c4d","activity":"math","item":1,"total":5,"level":2,
 "op":"add","expression":"4 + 3 = ?","size":[800,380],"answer_box":[548,24,232,232],"max_digits":2,
 "steps":[{"op":"stroke","points":[[24,57],[24,140],[80,140]],"width":9,"color":"#1d2b53"},
          {"op":"dot","x":24,"y":216,"r":11,"color":"#3b82f6"}, …]}
```
Draw `steps` in order, **animated**: a `stroke` point by point (round caps and joins, `width` in board units),
a `dot` as a filled circle. That way the child sees Mab Cat writing. `answer_box` is `[x, y, w, h]`:
draw it (dashed outline) and accept ink only inside it (a 10-unit margin is fine).

`board_result` — what the server read:
```json
{"type":"board_result","board_id":"brd_1a2b3c4d","status":"correct","read":"7","confidence":0.996,"attempt":1,
 "correct":true,"next":true,"steps":[]}
```

| status | meaning | client does |
|---|---|---|
| `correct` | right answer | show ✓, keep the ink; `next: true` |
| `wrong` | a miss (or "I don't know") | show ✗; `clear: true` → wipe the ink after ~1 s; `support` says which help follows (below) |
| `wrong` (every help tried) | solved together | `next: true`, `support: "together"`, `steps` write the answer in green in the box, `expected` is the answer |
| `mirrored` | a digit written back to front (Ɛ for 3) | `clear: true`, `mirrored: 3`, `steps` write a model digit to copy |
| `confirm` | unsure reading | show "Did you write `read`?" with Yes / No → `board_confirm` (the child may also say yes/no) |
| `unreadable` | could not read it | `clear: true`; ask the child to write again |
| `unavailable` | the reader is not installed on the server | ask the child to say the answer |

`board_hint` — `{"type":"board_hint","board_id":"…","steps":[…]}`: counting dots (crossed out for take-away)
to draw under the problem. Steps may be empty when the numbers are too big for dots (then the hint is spoken).

**Help when the child is stuck** — one per miss, never the answer first (`support` in `board_result`):

1. `hint` — counting dots (`board_hint`) and "Take your time". **"I don't know" skips it**: straight to the paper;
2. `rough` — Mab Cat's **rough sheet**: a smaller sum *from the child's curriculum* of the same kind, worked out
   step by step, then "Your turn". Sent only when the curriculum has such a sum (made-up sums — the fun corner —
   never become examples; this step is skipped);
3. `walk` — **working it out together**: the child's own sum on Mab Cat's paper, one small question at a time
   ("We start at 7 and count 5 more. What comes after 7?" → "8" → "What comes after 8?" … → "Now the whole sum.
   What is 7 plus 5?"). Count on / back for small sums, tens then ones, adding the same number again for × and ÷.
   The child says or writes each step (the answer box is read against the step). A wrong step: "Think again";
   wrong twice: Mab Cat writes that step and asks the next. The whole sum is always the child's to say; done
   that way it is saved as practised with help (`board-walk`), not as answered alone;
4. `explain` — only when the walk would take too many steps: the sum split into a step they can do, no answer;
5. `together` — the answer in green, said together, then the next sum.

`board_rough` — over the left of the board; hide it on the next `board_result`, `board_hint`, `board_show` or close:
```json
{"type":"board_rough","board_id":"brd_…","title":"Rough sheet","lines":["2 + 3 = ?","3: 4, 5","2 + 3 = 5"],
 "your_turn":"7 + 5 = ?","note":"Now you try yours. Take your time!","example":["add",2,3]}
```
With `"walk": true` the same message updates the paper after every step: lines before `new_from` are already
written (keep them still), the rest are new; `your_turn` is the small step ("8 + 1 = ?"), absent at the end.
No My turn button then, and a `board_result` with `support: "walk"` (✓ or ✗ for a step, ink cleared) keeps the
paper up. `lines` (at most 4) appear one by one as Mab Cat says them; sums use digits and `+ - × ÷` (the robot writes × as x
and ÷ as /). `title` and `note` are in the child's language. The robot shows a **My turn** button that puts the
sheet away (nothing is sent). "Let me think" / "umm" on the board is not an answer: Mab Cat says "Take your time,
I'm listening" and waits; "I don't know" counts as a miss and brings the next help.

`board_close` — `{"type":"board_close","reason":"finished|stopped|closed|lesson","summary":{"correct":4,"total":5,"level":3}}`:
show the stars briefly, then go back to the face.

Every result is also spoken: a normal `teacher_response` (`engine: "board"`) with TTS audio and
`robot_expression`. Board answers are saved as learning attempts and appear in the session summary.

**Older clients.** If `session_start` did not include `"board"` in `features`, the round still works by voice:
the server sends the board messages (which old clients ignore as unknown types) and speaks the next question
straight after each result, so `board_next` is not needed.

Flow:
```
"let's do maths" / board_start           → board_show (steps animate) + teacher_response "4 and 3 makes?" + TTS
child writes 7, pauses                   → board_answer {strokes}
                                          → robot_expression(thinking) → board_result {status:correct, next:true} + "Yes! 7!" + TTS
(TTS finished)                           → board_next → board_show (item 2) …
after the last problem                   → board_close {reason:"finished", summary} + "You got 4 out of 5!"
```

**A lesson's or worksheet's sums on the board.** When a lesson or worksheet question is a sum ("What is 12 + 7?")
and the client sent `"board"` in `features`, the `quiz_question` is followed by a `board_show` with
`"lesson": true`: the child writes the answer with a finger (or says it), and the board's help applies (hint,
rough sheet from the curriculum, working it out together). Solved, the client sends `board_next` as usual; the
server answers `board_close {reason:"lesson"}` (no summary, nothing spoken), then the lesson's
`answer_evaluation` (`evaluator:"board"`) and its next `quiz_question` (and `board_show` again when that is a
sum). If the child closes the board, the question stays and can be answered by voice. Questions with options or
without a sum keep the lesson's own answer flow.
```
quiz_question "What is 12 + 7?"           → board_show {lesson:true, expression:"12 + 7 = ?"}
child writes 19                           → board_result {status:correct, next:true} + "Yes! 19!"
(TTS finished) board_next                 → board_close {reason:"lesson"} + answer_evaluation + quiz_question 2 (+ board_show)
```

## 8. Lesson board (lessons step by step)

A lesson from the child's **assigned** curriculum, one step at a time, on a whiteboard. The face moves to a
small face in the top bar. Each step has a picture that Mab Cat draws shape by shape, a title, and one to three
short lines written in word by word, with the key words marked; Mab Cat says the step, then the board goes on
by itself (or the child taps **Next**). After the steps come the lesson's questions, then a done screen with
stars and the next lesson. Clients that sent `"teach"` in `session_start.features` get this; others get the
spoken lesson as before.

Steps (`kind`): `title` (lesson name and what we will learn) → `explain` (up to five, two sentences each) →
`words` (key words and what they mean) → `example` → `activity` ("try it") → `recap` → the questions → `done`.
They come from the lesson plan and the curriculum's own text (`backend/teaching/lesson_board.py`); with a
language model configured they are rewritten for the child's grade and cached in the lesson plan. The board's
own words ("New words", "Well done!") are in the curriculum's language (en, hi, ml, ta, kn, te).

Starting a lesson: `start_lesson` (a button), the child asking ("teach me about leaves", "next lesson", and the
same in every launch language — only lessons in assigned curricula; anything else is answered "that is not in
your lessons"), or the dashboard (`POST /api/v1/devices/{device_id}/teach`, which starts it on the robot's own
connection). While a step is on the board the child can say "okay / next", "say it again", "go back" or "stop
the lesson", or ask a question: it is answered from the lesson's text only, then the lesson goes on.

`teach_show` — one step:
```json
{"type":"teach_show","session_id":"ses_…","node_id":"nod_…","lesson_title":"Photosynthesis","step":2,"total":7,
 "kind":"explain","title":"What is Photosynthesis?","lines":["Photosynthesis is the way green plants make their own food.",
 "They use sunlight, water and carbon dioxide."],"highlight":["Photosynthesis","Chlorophyll"],
 "picture":{"name":"sun","emoji":"☀️","shapes":[{"t":"circle","x":50,"y":50,"r":22,"fill":"#ffd34d","line":"#e0a106","lw":3}, …]},
 "image":null,"auto_next":false,"waiting_for_student":true,
 "check":{"kind":"cloze","question":"Let's check! Fill in the missing word: ... is the way green plants make their own food.",
          "board":"____ is the way green plants make their own food."},"language":"en"}
```
- `picture.shapes` are in a **100 × 100** box (scale them to the picture card). Draw them in order, one after
  another, so the child sees the picture being drawn:

  | `t` | fields | notes |
  |---|---|---|
  | `circle` | `x`, `y`, `r` | |
  | `ellipse` | `x`, `y`, `rx`, `ry` | |
  | `rect` | `x`, `y`, `w`, `h`, `r?` (corner radius) | |
  | `poly` | `pts` `[x0, y0, x1, y1, …]` | closed; a fan from its centre fills it |
  | `line` | `pts` | open, round ends |
  | `arc` | `x`, `y`, `r`, `a0`, `a1` | degrees, 0 = right, clockwise |

  Every shape may have `fill` and `line` (`#rrggbb`, or `"bg"` for the card's own colour) and `lw` (line width
  in box units). 38 pictures (sun, plant, leaf, water, earth, abacus, magnet, …) are picked from the step's words
  (English and the Indian languages); `emoji` is a fallback for screens that cannot draw.
- `highlight`: key words to mark (any word of a phrase).
- `image` (title step only): a ready illustration of the lesson (`/api/v1/materials/{id}/file`, with the user token).
- `check.options` (only for a child with *tap answers* or *read the choices aloud*): answer buttons; a tap is sent as `student_message` with `input:"touch"`.
- `check` (every step except find, draw and done): the step's **one question**, which Mab Cat asks at the end
  of the step (also the last line of `lines`). `kind`: `ready` ("Are you ready?", on title, recap, activity and
  worksheet steps), `cloze` (a key word of the step left out; `board` shows it with `____`), `term` ("What does
  X mean?"), `sum` (a sum from the step; it opens the maths board, §7: `board_show` with `lesson: true`, and the written answer counts as the step's answer), or
  `recall` ("tell me one thing you learned"). The answer is never sent to the screen.
- `waiting_for_student: true` and `auto_next: false` whenever there is a `check`: the step **waits for the
  child**. Only the child's words (`student_message`), a tap (`teach_next` without `auto`) or the maths board
  move the lesson on; the step timer's `teach_next` with `auto: true` is answered with
  `teach_held` `reason: "waiting_for_student"` (§9). See [CONVERSATION_CONTROLLER.md](CONVERSATION_CONTROLLER.md).
- `auto_next` (only on steps with no question, and on `teach_mark` after a right find/draw): ask for the next step
  (`teach_next` with `step`, `auto: true`) about 1.2 s after Mab Cat has finished saying it (`teacher_response`
  follows each `teach_show`), or after reading time when there is no voice. Wait while the child is talking.

The done screen is a `teach_show` with `kind: "done"`, `stars` (right answers), `out_of`, and `next_lesson`
(`{node_id, title}` or null); `auto_next` is always false — the next lesson starts only when the child says
"next" or taps Next (`teach_next`), also when teaching every lesson in order (`course`).

Questions: after the last step the server sends the usual `quiz_question` (show it on the board with the answers
to tap) and `answer_evaluation` (tick / cross). With `"teach"` the question also has a `picture` (same form as a
step's): a drawing the question names, else the lesson's own picture — never the answer's words. Show it moving;
a tap only pokes the part (no label — it could give the answer away; nothing is sent).

When the child gets it wrong (or says "I don't know"), Mab Cat does not tell the answer. She helps step by step,
one level per try:

1. **hint** — a hint for this question, and "Take your time — tell me what you think". **"I don't know" skips
   it** (any wording: "I don't know", "dunno", "no idea", "I forgot", അറിയില്ല, पता नहीं, தெரியாது, ಗೊತ್ತಿಲ್ಲ,
   తెలియదు …): she teaches right away;
2. **example** — a small worked example on her **rough sheet**, *from the curriculum only*: another sum from the
   child's curricula worked out step by step (for a sum), else the lesson's own worked example from the uploaded
   book, else another book question with the book's answer. Never one that holds this question's answer; no
   such example → this level is skipped. It ends with "Your turn" and the child's own question;
3. **guided** — the child's **own question, worked out together one small step at a time** (`quiz_help`
   `kind: "walk"`). For a sum: the steps of the sum ("8 + 3: start at 8, count on 3", "8 → 9", "9 → 10", …; tens
   then ones for bigger numbers); for words: the book's answer split into its parts, each with a gap to fill
   ("Sunlight, ___", "s___"). Mab Cat asks each step, the child says it; a wrong step gets "Think again", a second
   miss she writes it in herself; then the child says the whole answer. Worked out with help is recorded as
   practised (score 0.5), not as correct;
4. **explain** — the lesson step that teaches it again (with that step's picture), then an easier question;
5. **together** — only now she works the answer out with the child and asks them to say it back.

Questions come **only from the curriculum**: an approved lesson plan's questions, else the uploaded book's own
questions (with the book's answers) and its definitions. Questions a model drafted for an unapproved plan are
never asked.

Thinking aloud is not a try: "let me think", "hmm", "wait, I know" (six languages, at most six words, no
numbers) gets "Take your time, I'm listening" (`teacher_response` `support: "wait"`), and the try count stays.

With `"teach"` each level also comes as `quiz_help`; the question and its answers stay on the board:
```json
{"type":"quiz_help","session_id":"ses_…","question_index":2,"kind":"explain","title":"Let's learn it again",
 "lines":["Roots take in water from the soil."],"highlight":["water","soil"],"text":"…","picture":{…}}
```
`kind` is `hint`, `example`, `walk`, `explain`, `guided` (fun corner) or `together`; `title` is in the lesson's language; `picture`
comes only with `explain` (keep the current picture otherwise). Ignore it when `question_index` is not the
question shown.

`example` — the rough sheet; show `lines` one by one over the picture card, then "Your turn: `your_turn`":
```json
{"type":"quiz_help","kind":"example","title":"My rough sheet","lines":["2 + 3 = ?","3: 4, 5","2 + 3 = 5"],
 "your_turn":"7 + 5 = ?","note":"Now you try yours. Take your time!","highlight":[],"text":"…","question_index":1}
```
Keep the sheet up for `guided` and `together` (the child can look back at it); hide it on the next question, step,
close or a help with a `picture`. Lines in a script the robot's font cannot draw are read out (the robot shows
"(Mab Cat is reading it)"). `guided` — `lines` with `___` or `?` where the child finishes it.

`walk` — the child's own question step by step on the rough sheet. It comes again after every step with one more
line; `new_from` is the index of the first new line (keep the lines before it still, write the new ones), `ask` is
the step Mab Cat is asking now, `your_turn` (on the last step only) the whole question to answer:
```json
{"type":"quiz_help","kind":"walk","title":"Step by step","lines":["8 + 3: start at 8, count on 3","8 → 9"],
 "ask":"9 and one more?","your_turn":null,"walk":true,"new_from":1,"question_index":1,"text":"…"}
```
The paper comes before her voice. The child answers each step by voice (or typing); a `?` in an answer
("is it 10?") is an answer, not a question to the teacher.

### Worksheet

Practice questions from the curriculum, without the lesson steps. The greeting asks "Shall we start a lesson, or
do a worksheet?" (§9); "worksheet", "practice", "test me", "revise" (and the same words in every launch
language) start one on the last lesson the child learned in an allowed curriculum. Nothing learned yet: Mab Cat
says so and starts the next lesson instead; a maths curriculum with no written questions goes to the maths board.

With `"teach"` the board first shows one `teach_show` step with `kind: "worksheet"` (`total` 1, a `ready` check,
title "Worksheet: …"), then up to 8 `quiz_question`s with pictures and the step-by-step help above, then the done
screen ("We finished the worksheet on …!", `next_lesson`: the next lesson in the curriculum).

`teach_close` — `{"type":"teach_close","session_id":"…","reason":"closed"}`: back to the face (also sent when the
child says "stop the lesson" or presses ✕, which sends `teach_close`).

### Moving pictures, tap, find and draw

Every step gets a picture, even when the curriculum has none (`backend/teaching/scenes.py`): the step's own
drawing and up to two more that its words name (leaf → plant, sun), laid out in the 100 × 100 box, with arrows
between them when the words describe a change ("makes", "gives", "turns into", "becomes"). The drawings are picked from the
words in every launch language.

- `picture.parts` — the drawings in the picture: `[{"name":"leaf","label":"leaf","box":[0,24,48,48],"anim":"sway"}, …]`.
  `label` is in the lesson's language; `box` is `[x, y, w, h]` in the 100 × 100 box; `anim` is `bob`, `sway`,
  `pulse` or `""`.
- A shape with `"g": i` belongs to `parts[i]`. When the picture is drawn, each part moves on its own (bob: up and
  down; sway: a small rocking; pulse: a small grow and shrink). Shapes without `g` (arrows) stay still. Stop the
  motion while there is ink on the picture.
- A shape with `"at": ms` starts drawing that long after the picture starts (instead of evenly, one after
  another). Maths scenes (`picture.name` `math-add`, `math-sub`, `math-mul`, `math-div`, `math-frac`) use it to
  pause between the stages of working the problem out: the first group, then the second, then the ring and the
  answer. `picture.math` is `{"op","a","b","reveal"}`; on a question `reveal` is false and the answer is not in
  the picture. Clients that ignore `at` still draw the stages in the right order.
- A **tap** on a part (the smallest box that holds the point) pokes it (a small jump) and shows its label, and
  the client sends `teach_tap`. A finger that moves more than about 3 box units is drawing: it leaves ink and
  sends nothing.

Two steps are added before the last step of a lesson with three steps or more:

- `kind: "find"` — a picture of three drawings and `"find":{"label":"plant"}`; `auto_next` is false. Which part is
  right stays on the server. Don't show the labels on this step (they would give it away). The client sends
  `teach_tap` with the part; the server answers `teach_mark` and says "Yes! That's the plant!" or "That's the fire. Try again!". After the second
  miss Mab Cat shows the right one and the lesson goes on.
- `kind: "draw"` — an empty picture and `"draw":{"label":"plant","picture":{…}}`: show that picture pale for the
  child to copy, with pens (5 colours), **Clear** and **Done**; `auto_next` is false. A finger inks at once.
  **Done** sends `teach_drawing`. An empty drawing gets "Draw with your finger on the card, then tap Done"; a drawing is kept with the
  session's turns, for parents and teachers, and the lesson goes on.

Client → server:
```json
{"type":"teach_tap","step":7,"part":"plant"}
{"type":"teach_drawing","step":8,"strokes":[{"color":"#16a34a","pts":[50.0,20.5,51.2,22.0, …]}, …]}
```
`pts` are `x, y` pairs in the 100 × 100 box. The server keeps at most 60 strokes and 4000 points (the robot
sends at most 1500), clamps points to the box and accepts only `#rrggbb` colours. Both stop Mab Cat's speech
first. A tap on a step that is not a find step gets a short reply: the part's name and the step's sentence
that uses it.

Server → client:
```json
{"type":"teach_mark","session_id":"ses_…","step":7,"correct":true,"auto_next":true,"part":"plant"}
```
A tick or a cross on the board (`part`: the part to mark — green when right, a shake when wrong). With
`auto_next` the board goes on by itself after Mab Cat's reply (`teach_next` with `auto: true`).

## 9. Voice-first conversation

The child talks to Mab Cat without buttons. Everything here also works by touch, and every message is
optional for a client: older firmware ignores what it does not know.

### Language

The conversation has one language at a time (speech-to-text route, reply language, voice and lesson
language change together). Every session starts in English (`MABCAT_DEFAULT_LANGUAGE`, or the `language`
of `session_start` when the console or robot sets one; the student's profile language does not decide it).
It changes when the child asks ("can you speak Malayalam?", "മലയാളത്തിൽ
പറയൂ", "हिंदी में बोलो", … in the six languages), and only then by default (`MABCAT_LANGUAGE_SWITCH=explicit`;
she still understands other languages). With `MABCAT_LANGUAGE_SWITCH=auto` it also changes after
`MABCAT_LANGUAGE_AUTO_AFTER` (2) utterances in a row in another language with audio language-ID confidence
of at least `MABCAT_LID_MIN` (0.75). One foreign word never switches.

```json
{"type":"language_changed","session_id":"…","language":"ml","name":"Malayalam","native":"മലയാളം","reason":"explicit","explicit":true}
```

The lesson stays on the same step; its steps are shown again in the new language (translated by the
language model when one is configured, else kept and only Mab Cat's words change).

### Barge-in and interruptions

```json
{"type":"interrupt","reason":"voice","played_ms":2140}
{"type":"interrupt_ack","session_id":"…","reason":"voice","unsaid_sentences":2}
{"type":"speech_resumed","session_id":"…","reason":"false_interruption","sentences":2}
```

* `interrupt` stops her voice. The server remembers the sentences not yet heard (from `played_ms`, else the
  time since the stream started) and the lesson step, and holds the lesson until the child says "continue"
  (or taps). A question asked in between is answered, then "Shall we go on with the lesson?".
* Nothing understandable within `MABCAT_FALSE_INTERRUPT_S` (2.5 s) — a cough, a door, her own echo — and she
  says the unheard sentences again (`speech_resumed`).
* The robot detects the child talking over her with its echo canceller (firmware `main/mc_aec.c`); the
  microphone stream itself stays off while she speaks. Voice barge-in is **off by default** on the robot
  (`bargein on` in its console turns it on); tapping her always interrupts.
* Her own voice is never answered: a transcript of 3 or more words that is mostly what she said in the last
  few seconds, in the same order (`conversation/self_echo.py`), is dropped with
  `{"type":"processing_status","status":"own_voice_ignored"}`, and if it had stopped her she goes on
  (`speech_resumed`). A child answering with some of her words ("seven plus five is twelve") is not dropped.

### Room to talk

While a question waits for an answer (after `quiz_question`, `quiz_help`, `board_show`, `board_hint`,
`board_rough` or a spoken help), the server's end-of-turn silence grows from `MABCAT_VAD_STOP_SECS` (1.2 s) to
`MABCAT_VAD_THINK_SECS` (2.2 s), so a child who stops to think is not cut off. It goes back on the next lesson
step (`teach_show`), a `board_result` with `next`, `board_close`, `teach_close` or the end of the session. Thinking aloud ("hmm, let me think") is never marked wrong.

### The lesson waits

```json
{"type":"teach_next","step":3,"auto":true}
{"type":"teach_held","session_id":"…","step":4,"reason":"paused"}
{"type":"lesson_paused","session_id":"…"}
{"type":"lesson_resumed","session_id":"…"}
```

"Wait" / "one minute" (six languages) pauses: `lesson_paused`, the step timer's `teach_next` (`auto:true`)
is answered with `teach_held`. `reason` is `paused`, `interrupted` (the child talked over Mab Cat) or
`waiting_for_student` (the step's question has not been answered: the timer never answers for the child). "Continue" resumes: `lesson_resumed`, then the step again (`teach_show`). A
tap on the board (no `auto`) always goes on.

The step timer never moves on before the reply: while the child is talking, or Mab Cat is thinking about what
they said, it waits (up to 30 s for her answer, then 15 s for her voice to start); after her answer the child gets
3 s more. A step that ends with a question waits 8 s after her voice for the child to answer. If no voice comes at
all (the voice server is slow or down), the step waits 45 s (robot) / 20 s (console) — `tts_error` goes on after
reading time.

### Connection dropped

The same robot back within `MABCAT_REJOIN_MINUTES` (10) minutes — Wi-Fi dropped, the server restarted — sends
`session_start` again: there is **no new greeting and no worksheet introduction**. The lesson or worksheet goes on
quietly: `lesson_update` `step: "resumed"`, then the same step (`teach_show`) or the same question (`quiz_question`
with `repeat: true`). Later than that, or from another robot, the greeting offers to continue (§9).

### Standby and the wake phrase

```json
{"type":"standby","on":true}
{"type":"standby","on":true,"session_id":"…"}
{"type":"standby_ignored","session_id":"…","utterance_id":"…-u7"}
{"type":"wake","session_id":"…","utterance_id":"…-u8"}
```

After a long silence the robot rests and sends `standby`. It opens the microphone only when its voice gate
hears someone. In standby the server transcribes each utterance **without storing, showing or teaching from
it**; if it has the wake phrase ("Mab Cat", "Hey Mab Cat", in the six languages' scripts) it sends `wake`
and handles the rest of the sentence ("Hey Mab Cat, can we start today's lesson?" starts the lesson),
otherwise `standby_ignored`. `standby` with `on:false` (or a tap, or any reply she speaks) ends it.

### Conversation (no new messages)

Greeting by name with the time of day and the last lesson, then "Shall we start a lesson, or do a worksheet?
Today's lesson is …" — "yes" / "lesson" starts the lesson, "worksheet" starts a worksheet (§8), a named lesson
("teach me about leaves") starts that one.

**Fun corner.** A child with no curriculum assigned yet is not taught made-up lessons. The greeting (and
"let's learn", "worksheet", a subject) says "Your teacher hasn't given me lessons yet, so let's play! Shall we
do some sums, or play What is this?" (`offer: "fun"`, `mode: "fun"`, `in_curriculum: false`). "Sums" /
"addition" / "കണക്ക്" opens the maths board with sums made up for the child's age; "yes", "What is this",
"let's play", "കളിക്കാം" (every launch language) starts the picture game on the lesson board:

- a `teach_show` with `kind: "fun"` (`total` 1, `auto_next` true, title "Fun corner", a star — not one of the
  answers), then 5 `quiz_question`s: "What is this?" in the child's language, a `picture` of one drawing and
  three names in `options`. Right: any launch language's name ("cat", "പൂച്ച", "അത് പൂച്ചയാണ്"), or a tap;
- stuck: a clue (`quiz_help` `hint`: "it starts with c"), then the name said together (`together`);
- the done screen has `fun: true`, the stars, and "Shall we do some sums, or play What is this?" (offer again).

A client without `"teach"` gets the sums. The answers are the drawings' own names, not curriculum facts.
Assigning a curriculum turns the fun corner off: "let's play" then starts a worksheet from it. Offers answered by "okay" / "no", subject
choice ("can we start mathematics?"), hints ("give me a hint"), "explain again", "bye" (ends the session):
all arrive as ordinary `teacher_response` / `teach_show` / `board_show` messages. Replies made by the
conversation layer have `engine: "conversation"`. Curiosity mode (off by default; `PUT
/api/v1/students/{id}/curiosity` by a parent, teacher or admin) marks its answers `mode: "curiosity"`.


## 10. Camera socket

`/ws/mabcat/camera/{device_id}` — a camera module paired with a robot ([VISION.md](VISION.md)). Optional: no
lesson waits for it.

**Authentication** (first message, within 10 s): `{"type": "auth", "token": "<camera device token>"}` for a
device registered with `kind: "camera"` and a `paired_device_id`; or `{"type": "auth", "user_token": "…"}` with
`{device_id}` = the parent's own **robot** (the browser's webcam standing in for the robot's camera). A camera
token on the teaching socket is refused with `camera_device`.

Server → camera:

| type | fields |
|---|---|
| `connected` | `robot_id`, `protocol`, `max_frame_bytes` (300 000) |
| `camera_mode` | `mode` off \| presence \| affect \| sign \| test, `fps` (0, 3, 3, 12, 5), `max_width` (320; 640 in test, and for one notebook picture) |
| `heartbeat_ack` | |
| `error` | `code` bad_frame \| frame_too_large \| auth_failed … |

Camera → server:

| type | fields |
|---|---|
| `camera_hello` | `firmware`, `sensor` (e.g. OV3660), `reset_reason` (poweron \| brownout \| …), `board` — send first |
| `camera_status` | any of `rssi`, `temp_c`, `capture_fail` (failed grabs in a row), `error` (e.g. `0x105` sensor not found), `fps` |
| `heartbeat` | every ≤ 30 s; the server closes after 90 s of silence |
| binary | MC header (§1) with **kind 3** + one JPEG (≤ 300 KB) |
| `frame` | `data`: base64 JPEG (clients that cannot send binary) |

Send pictures only while `camera_mode` asks for them (`fps` > 0), and light the camera LED while sending. A
picture that arrives in `off` is dropped unread. Pictures are never stored. A picture that arrives while the
previous one is still being read is dropped, never queued.

Teaching socket, consoles only (never the robot): `{"type": "vision_state", "mode", "state", "camera_ok",
"faults": [codes]}` when the state or the faults change. Mab Cat's camera reactions arrive as ordinary
`teacher_response` messages with `engine: "camera"` and `reason` welcome_back \| concentrate \| come_closer \| cant_see_signs.
