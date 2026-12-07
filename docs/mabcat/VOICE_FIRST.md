# Mab Cat as a voice-first teacher: what was built and how it was tested

This builds on the audit in `VOICE_FIRST_AUDIT.md` (gaps G1–G13). Branch `claude/friendly-bardeen-44kfct`
of both repositories (aivideo: server and consoles; mabcat: robot firmware). The existing parts were kept:
FastAPI, the Pipecat voice pipeline, the speech-to-text routing, the TTS engines, `TeacherEngine` and the
robot's state machine. The new parts sit in front of them.

Results are given separately for the **server**, the **browser console**, the **PC simulator** and the
**physical robot**. Nothing was run on the physical robot: there is no robot attached to this environment.
Everything marked "robot" below is built and host-tested, and needs the hardware checks in section 6.

## 1. Architecture

```
 robot (ESP32-S3)                                 server (FastAPI + Pipecat)
 ───────────────                                  ──────────────────────────
 mic ─► echo canceller (mc_aec) ─┬─► stream ─────► Silero VAD ─► STT router (+ audio language ID)
 speaker ◄─ play_task ◄──────────┼── TTS frames ◄─┐        │
   (clock never stops; every     │                │        ▼
    chunk is the echo reference) │                │   ConversationLanguageManager ── language_changed
                                 │                │        │
 barge-in detector ──► interrupt {reason, played_ms}       ▼
 standby voice gate ─► opens the stream ──► wake phrase?  ConversationOrchestrator (rules first, 6 languages)
 lesson board timer ─► teach_next {auto}                   │  greeting · offers · subjects · pause/resume
                                                           │  hints · explain again · bye · curiosity mode
                                                           ▼
                                                      TeacherEngine (lesson state; the model never changes it)
                                                           │  answer scaffold: hint → explain → easier question
                                                           │  → solve together → the child says it back
                                                           ▼
                                                      MabCatTTS (first clause first, latency measured)
```

* **Language** (`backend/conversation/language.py`): one conversation language, English at the start of
  every session. It changes only on an explicit request ("can you speak Malayalam?", in six languages; she
  still understands a child speaking another language), or, in `auto` mode, after two utterances in a row
  in another language with audio language-ID confidence ≥ 0.75. One foreign word never switches. Speech-to-
  text route, reply language, voice and lesson language change together; the lesson keeps its step.
* **Intents** (`backend/conversation/intents.py`): greeting, start_learning, select_subject,
  select_lesson, ask_question, request_explanation, request_hint, repeat_explanation, next_step,
  previous_step, pause_learning, resume_learning, change_language, stop_learning, end_session, plus yes/no
  for offers. Rules in six languages decide; nothing here asks a language model.
* **Orchestrator** (`backend/conversation/orchestrator.py`): runs inside the teacher's database
  transaction. It keeps its own state under `state["conv"]` (language, the open offer, paused, interrupted,
  memory) and only calls `TeacherEngine` methods to change the lesson.
* **Teaching policy**: lessons and answers come only from the student's assigned curricula (RAG); a question
  they do not cover gets "I couldn't find that in your lessons yet" and an offer to learn together.
  Curiosity mode is off by default; a parent, teacher or admin switches it on per student (`PUT
  /api/v1/students/{id}/curiosity`, audited); its answers say so and are kept out of the lesson context.
* **Interruptions**: what was not heard is kept (from the robot's `played_ms`); a false interruption (no
  words within 2.5 s) makes her say it again; a real one holds the lesson until "continue".
* **Her own voice**: a transcript that is mostly her own recent words (her echo sent back after a false
  barge-in) is not answered (`conversation/self_echo.py`); she goes on where she stopped. Voice barge-in is
  off by default on the robot until it is tuned with the robot's `barge-in:` log numbers.
* **Memory**: the last lesson per subject, and a lesson dropped by a disconnect (not ended by "bye") in the
  last 12 hours is offered again with its step.
* **Robot**: echo canceller and barge-in (`firmware/main/mc_aec.c`, `mc_audio.c`), standby with the wake
  phrase, the new messages and a language tag (`mc_app.c`, `mc_ui.c`).

Protocol changes: `WEBSOCKET_PROTOCOL.md` §3, §4 and §9 (`language_changed`, `teach_held`,
`lesson_paused`, `lesson_resumed`, `interrupt` with `reason`/`played_ms`, `interrupt_ack`,
`speech_resumed`, `standby`, `standby_ignored`, `wake`, `teach_next` with `auto`, latency on
`tts_sentence`, `support` on `answer_evaluation`, `mode` on `teacher_response`). Older clients ignore them.

## 2. What the child can say (examples)

| The child says | What happens |
|---|---|
| (session start) | "Hi Asha! Good afternoon! Last time we learned addition. Today, shall we learn subtraction?" |
| "Okay" / "Yes" / "ശരി" | starts the offered lesson; "No" / "later" gives a choice instead |
| "Hey Mab Cat, can we start today's lesson?" (resting) | wakes, then starts the next lesson |
| "Can we start mathematics?" | the next maths lesson in an assigned curriculum, or math practice on the board |
| "Wait" / "ഒരു മിനിറ്റ്" / "रुको" | pauses; the step timer is held |
| "Continue" / "where were we" | the step again |
| "Give me a hint" | a hint for the question on screen |
| "I don't understand" | the step or question explained another way |
| "Can you speak Malayalam?" | switches language, same step |
| "I don't know" (three times) | hint → explained another way with an easier question → solved together, then the child says it back |
| "Bye" | "Bye Asha! You did great today. See you soon!" and the session ends (no resume offer next time) |

## 3. Results: server (pytest)

`cd ~/Projects/Videos/ai\ video && . .venv/bin/activate && python -m pytest mabixai/tests -q`

**174 passed** in this environment (51 s), three runs in a row. The new `tests/test_conversation.py` covers:
language switching (explicit, auto after two, one word does not switch, the lesson keeps its step),
intents in six languages, wake phrase, every phrase present in six languages, greeting by name and time of
day, "okay" starts the offered lesson, wake + decline + another subject, maths by voice, pause and the held
timer, interruption + question + "continue", hints, the scaffold (no answer at once), resume after a
disconnect, goodbye, curiosity mode, standby, false interruption, latency fields.

### TTS latency (this container: 4 CPU cores, no GPU)

`python -m mabixai.backend.speech.tts.latency` (writes `<DATA_DIR>/benchmarks/tts_latency.md`):

| engine | language | first sentence (ms) | first clause (ms) | p90 first clause | whole reply (ms) | audio (s) | RTF |
|---|---|---|---|---|---|---|---|
| kokoro | en | 1088 | 681 | 1083 | 2350 | 6.6 | 0.36 |
| kokoro | hi | 1612 | 1037 | 1847 | 3018 | 8.0 | 0.38 |
| espeak | en | 16 | 13 | 14 | 39 | 7.6 | 0.01 |
| espeak | ml | 18 | 15 | 22 | 38 | 8.9 | 0.0 |
| espeak | hi | 19 | 15 | 19 | 38 | 8.5 | 0.0 |
| parler | ml / hi / en | not installed here | | | | | |

Splitting a long first sentence at its first comma (`MABCAT_TTS_FIRST_CLAUSE`, 70 characters) brought a
123-character sentence from 2342 ms to 1117 ms before the first sound. **Malayalam with Indic Parler-TTS
was not measured** (no model here); measure it on your PC:

`cd ~/Projects/Videos/ai\ video && . .venv/bin/activate && python -m mabixai.backend.speech.tts.latency --engines parler,espeak --languages ml,hi,en --runs 3`

In a live session the first `tts_sentence` of each reply carries `latency.first_audio_ms` (teacher text →
first audio) and `latency.since_speech_end_ms` (child stopped talking → first audio: end of turn + speech-
to-text + teacher + TTS); the console shows it, and `audio_stopped` carries the last 20.

## 4. Results: browser console

Teaching console against a local server with seeded data (Playwright, Chromium):

* The greeting "Hi Asha! Good afternoon! Shall we start with Photosynthesis?"; "Okay" starts the lesson.
* "Wait" holds the step (no step change in 9 s); "continue" shows it again.
* "Can you speak Malayalam?": the 🌐 മലയാളം chip, the language picker follows, Mab Cat answers in
  Malayalam. Without a language model the lesson steps stay in English (only her words change).
* "Bye" ends the session. No page errors.

## 5. Results: PC (host tests and simulators)

`cd ~/Projects/robotics/mabcat/firmware && sh test/host/run.sh ~/Projects/Videos/ai\ video`

**Echo canceller and barge-in** (`test/host/test_mc_aec.c`): her voice and a child's voice are synthesised
(pulse train through vowel resonators, in syllables); her voice comes back through an echo path with a
75 ms bulk delay, reflections and a reverberation tail longer than the filter, plus noise. The playback
side runs 4 chunks ahead, as on the robot.

| check | result |
|---|---|
| bulk delay found | 1176 samples = the 1200-sample delay minus the 24-sample margin, exact |
| echo removed (ERLE) | 14.3 dB (the reverberation beyond the 16 ms filter limits it) |
| false barge-ins, she talks alone (28 runs × 16 s) | **0** (the old level detector: about 8) |
| false barge-ins after 1.5 s of double talk | 0; ERLE afterwards ≥ 12.6 dB |
| delay changes by +50 ms | found again 1.3 s later, no false barge-in once learned |
| mild speaker distortion | 0 false barge-ins; **hard distortion: 2 in 24 s** (limitation) |
| standby gate | opens after 200 ms of voice; not for a fan, a knock or a loud steady room |

Child talking over her (4 voices per level; heard within 1 s):

| child vs her echo | echo canceller | old level detector |
|---|---|---|
| −12 dB | 2/4 | 0/4 |
| −9 dB | 4/4 | 0/4 |
| −6 dB | 4/4 | 2/4 |
| −3 dB | 4/4 | 2/4 |
| 0 dB | 4/4 (450 ms) | 2/4 |
| +3 dB | 4/4 | 2/4 |
| +6 dB | 4/4 (400 ms) | 3/4 |

**Board simulators** (real `mc_board.c` / `mc_lesson.c` on LVGL against the server code): both pass. The
math board now explains on the second wrong answer and solves together on the third.

**Firmware build**: ESP-IDF v5.5.5, no warnings; app 1.6 MB of a 6 MB slot; static internal RAM 59 %.

## 6. Results: physical robot — not run (no robot here). Checklist

Flash, then watch the log:

`cd ~/Projects/robotics/mabcat/firmware && . ~/esp/esp-idf/export.sh && idf.py -p /dev/ttyACM0 flash monitor`

1. After a reply the log shows `echo canceller: delay X ms, Y dB removed, Z us per 100 ms`. Expected: a
   delay between 0 and 200 ms that stays the same from reply to reply; Y above 10 dB after a few replies;
   Z below 15000 (15 % of one core). Send these three numbers back. `status` on the console shows them too.
2. Let her talk for a few minutes without speaking: she must not stop by herself. If she does, lower
   `volume` (a distorting speaker is the usual cause) and report the numbers from step 1.
3. Talk over her at a normal voice from about 50 cm: she stops within about half a second and answers what
   you said (your first words must be in the transcript). Then cough over her: she goes on with the
   sentence she was saying.
4. Stay quiet for 2 minutes: "Resting - say "Hey Mab Cat" or tap me". Talk without the phrase: she stays
   resting. Say "Hey Mab Cat, can we start today's lesson?": she wakes and starts the lesson.
5. "Can you speak Malayalam?": the tag next to the Wi-Fi icon shows ML and she answers in Malayalam.
6. In a lesson: "wait" (the board stops moving on), "continue" (the step again).
7. Pull the Wi-Fi for 30 s during a lesson: after reconnecting she offers to continue that lesson.

## 7. Settings

| setting | default | what it does |
|---|---|---|
| `MABCAT_DEFAULT_LANGUAGE` | `en` | language every session starts in (unless `session_start` names one) |
| `MABCAT_LANGUAGE_SWITCH` | `explicit` | switch only when the child asks; `auto`: also after two utterances in another language |
| `MABCAT_LANGUAGE_AUTO_AFTER` | 2 | utterances in another language before an automatic switch |
| `MABCAT_LID_MIN` | 0.75 | audio language-ID confidence needed for automatic switching |
| `MABCAT_VOICE_LID` | 1 | run audio language ID on robot utterances |
| `MABCAT_VAD_STOP_SECS` | 1.2 | silence that ends the child's turn (0.8 cut children off while thinking) |
| `MABCAT_VAD_THINK_SECS` | 2.2 | the same while a question waits for the child's answer (thinking time) |
| `MABCAT_VAD_MIN_VOLUME` | 0.6 | loudness that counts as speech; lower (0.4) if a quiet child's words are lost |
| `MABCAT_TIMEZONE` | Asia/Kolkata | for "good morning / afternoon / evening" |
| `MABCAT_RESUME_HOURS` | 12 | how long a dropped lesson is offered again |
| `MABCAT_OFFER_TTL_S` | 180 | how long "okay" can answer an offer |
| `MABCAT_FALSE_INTERRUPT_S` | 2.5 | silence after an interruption that counts as a false alarm |
| `MABCAT_TTS_FIRST_CLAUSE` | 70 | split a first sentence longer than this at its first comma |
| robot `bargein on\|off` | on | voice barge-in (touch always works) |

## 8. Limitations (honest list)

* **Nothing was measured on the physical robot**: echo canceller CPU time, ERLE in a real room, barge-in
  and standby behaviour need the checklist above. The simulated echo path is linear plus soft clipping; a
  real small speaker can distort more.
* A speaker driven hard into distortion leaves echo the linear filter cannot remove: barge-in can fire by
  itself (2 times in 24 s in the hard-distortion simulation). The server's false-interruption recovery
  then repeats what was cut, and `volume` / `bargein off` are the fixes.
* No wake-word model on the robot: the voice gate opens the stream for any voice, and the server checks for
  "Mab Cat". A TV makes the robot send audio (it backs off for 30 s after four misses). An ESP-SR WakeNet
  "Hey Mab Cat" model needs Espressif's customisation service.
* The microphone stream is still off while she speaks (half duplex to the server); the robot detects the
  barge-in and sends the kept frames. Full-duplex streaming would need the server's VAD to trust the
  residual.
* Without a language model, lesson steps are not translated when the language changes (her words are).
* Malayalam (Indic Parler-TTS) first-audio latency was not measured here.
* Phrases in Malayalam, Hindi, Tamil, Kannada and Telugu were written by us and need a native speaker's review.
* The robot's built-in font cannot show Indian scripts; captions in those languages show "Mab Cat is
  speaking …".
